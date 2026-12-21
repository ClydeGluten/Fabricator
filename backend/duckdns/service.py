"""DuckDNS dynamic DNS state, persistence, and background updater.

DuckDNS does not provide a third-party OAuth API; authentication relies on the
user's static account token from https://www.duckdns.org.

SENSITIVE: the DuckDNS account token is persisted in a 0600 ``duckdns.json``
co-located with ``servers.json`` and must NEVER be returned in API responses,
written to logs, or embedded in error messages.
"""
from __future__ import annotations

import json
import logging
import os
import re
import tempfile
import threading
from pathlib import Path
from typing import Any, Optional

import requests

from backend.managed import is_managed
from backend.utils.strings import bool_from_str
from backend.utils.time import iso_z_now

logger = logging.getLogger(__name__)

_CONFIG_FILE_NAME = "duckdns.json"
_DUCKDNS_UPDATE_URL = "https://www.duckdns.org/update"
_REQUEST_TIMEOUT_SECONDS = 15
_DEFAULT_INTERVAL_MINUTES = 5
_MIN_INTERVAL_MINUTES = 1
_MAX_INTERVAL_MINUTES = 1440

_RE_SUBDOMAIN = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")
_RE_TOKEN = re.compile(r"^[A-Za-z0-9_-]{8,128}$")
_RE_TOKEN_QUERY = re.compile(r"(token=)[^&\s'\"]+", re.IGNORECASE)

_lock = threading.RLock()
_sync_lock = threading.Lock()
_syncing = False

_worker_thread: Optional[threading.Thread] = None
_worker_wakeup = threading.Event()
_worker_stop = threading.Event()


class DuckdnsValidationError(ValueError):
    """Raised when caller-supplied DuckDNS settings fail validation."""


# ---------------------------------------------------------------------------
# Paths & low-level persistence
# ---------------------------------------------------------------------------

def _config_path() -> Path:
    """Path to the 0600 ``duckdns.json`` file in the persistent data dir."""
    from backend.core.config import get_config  # lazy to avoid import cycles
    return Path(get_config().SERVERS_FILE).parent / _CONFIG_FILE_NAME


def _default_state() -> dict[str, Any]:
    return {
        "token": "",
        "enabled": True,
        "interval_minutes": _DEFAULT_INTERVAL_MINUTES,
        "default_subdomain": "",
        "server_subdomains": {},
        "last_ip": "",
        "last_ipv6": "",
        "last_sync_at": None,
        "last_result": None,
        "last_error": None,
        "synced_domains": [],
    }


def _load_state() -> dict[str, Any]:
    path = _config_path()
    base = _default_state()
    if not path.exists():
        return base
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            return base
    except (OSError, ValueError) as exc:
        logger.warning("duckdns: failed to read config file: %s", type(exc).__name__)
        return base

    base["token"] = str(raw.get("token") or "").strip()
    base["enabled"] = bool(raw.get("enabled", True))
    try:
        interval = int(raw.get("interval_minutes", _DEFAULT_INTERVAL_MINUTES))
    except (TypeError, ValueError):
        interval = _DEFAULT_INTERVAL_MINUTES
    base["interval_minutes"] = max(_MIN_INTERVAL_MINUTES, min(_MAX_INTERVAL_MINUTES, interval))

    raw_default = raw.get("default_subdomain") or ""
    try:
        base["default_subdomain"] = normalize_subdomain(str(raw_default)) if str(raw_default).strip() else ""
    except DuckdnsValidationError:
        base["default_subdomain"] = ""

    raw_map = raw.get("server_subdomains")
    clean_map: dict[str, str] = {}
    if isinstance(raw_map, dict):
        for sid, sub in raw_map.items():
            sid_s = str(sid).strip()
            sub_s = str(sub or "").strip()
            if not sid_s or not sub_s:
                continue
            try:
                clean_map[sid_s] = normalize_subdomain(sub_s)
            except DuckdnsValidationError:
                continue
    base["server_subdomains"] = clean_map

    base["last_ip"] = str(raw.get("last_ip") or "")
    base["last_ipv6"] = str(raw.get("last_ipv6") or "")
    base["last_sync_at"] = raw.get("last_sync_at") if isinstance(raw.get("last_sync_at"), str) else None
    base["last_result"] = raw.get("last_result") if isinstance(raw.get("last_result"), str) else None
    base["last_error"] = raw.get("last_error") if isinstance(raw.get("last_error"), str) else None
    synced = raw.get("synced_domains")
    base["synced_domains"] = [str(d) for d in synced] if isinstance(synced, list) else []
    return base


def _save_state(state: dict[str, Any]) -> None:
    """Atomically persist state with 0600 permissions so the token stays private."""
    target = _config_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_str = tempfile.mkstemp(prefix=".duckdns-", dir=str(target.parent))
    tmp = Path(tmp_str)
    try:
        if hasattr(os, "fchmod"):
            try:
                os.fchmod(fd, 0o600)
            except OSError:
                pass
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(state, fh, indent=2, sort_keys=True)
        os.replace(tmp, target)
    except Exception:
        try:
            tmp.unlink()
        except FileNotFoundError:
            pass
        raise


# ---------------------------------------------------------------------------
# Validation & helpers
# ---------------------------------------------------------------------------

def normalize_subdomain(raw: str) -> str:
    """Normalize and validate a DuckDNS subdomain (bare or *.duckdns.org).

    Empty/whitespace-only strings return ``""`` (meaning "unset").
    """
    value = (raw or "").strip().lower()
    if not value:
        return ""
    if value.endswith(".duckdns.org"):
        value = value[: -len(".duckdns.org")]
    if value.endswith("."):
        value = value[:-1]
    if not _RE_SUBDOMAIN.match(value):
        raise DuckdnsValidationError(
            "Invalid DuckDNS subdomain. Use lowercase letters, numbers, and hyphens "
            "(for example, 'my-server' or 'my-server.duckdns.org')."
        )
    return value


def validate_token(raw: str) -> str:
    value = (raw or "").strip()
    if not _RE_TOKEN.match(value):
        raise DuckdnsValidationError(
            "Invalid DuckDNS token format. Copy the full token from your duckdns.org account page."
        )
    return value


def validate_interval(raw: Any) -> int:
    if isinstance(raw, bool):
        raise DuckdnsValidationError("Update interval must be a number of minutes.")
    try:
        minutes = int(raw)
    except (TypeError, ValueError) as exc:
        raise DuckdnsValidationError("Update interval must be a whole number of minutes.") from exc
    if minutes < _MIN_INTERVAL_MINUTES or minutes > _MAX_INTERVAL_MINUTES:
        raise DuckdnsValidationError(
            f"Update interval must be between {_MIN_INTERVAL_MINUTES} and {_MAX_INTERVAL_MINUTES} minutes."
        )
    return minutes


def mask_token(token: str) -> Optional[str]:
    if not token:
        return None
    if len(token) <= 8:
        return "••••••••"
    return f"{token[:4]}••••{token[-4:]}"


def _collect_domains(state: dict[str, Any]) -> list[str]:
    domains: set[str] = set()
    default_sub = state.get("default_subdomain") or ""
    if default_sub:
        domains.add(default_sub)
    for sub in (state.get("server_subdomains") or {}).values():
        if sub:
            domains.add(sub)
    return sorted(domains)


def _scrub_error(text: str) -> str:
    return _RE_TOKEN_QUERY.sub(r"\1<redacted>", text)


def _snapshot_from_state(state: dict[str, Any]) -> dict[str, Any]:
    token = state.get("token") or ""
    configured = bool(token)
    enabled = bool(state.get("enabled", True))
    last_error = state.get("last_error")
    domains = _collect_domains(state)

    if not configured:
        status = "unconfigured"
    elif _syncing:
        status = "syncing"
    elif not enabled:
        status = "paused"
    elif last_error:
        status = "error"
    else:
        status = "active"

    return {
        "status": status,
        "configured": configured,
        "enabled": enabled,
        "token_preview": mask_token(token),
        "interval_minutes": state.get("interval_minutes", _DEFAULT_INTERVAL_MINUTES),
        "default_subdomain": state.get("default_subdomain") or "",
        "server_subdomains": dict(state.get("server_subdomains") or {}),
        "domains": domains,
        "last_ip": state.get("last_ip") or "",
        "last_ipv6": state.get("last_ipv6") or "",
        "last_sync_at": state.get("last_sync_at"),
        "last_result": state.get("last_result"),
        "last_error": last_error,
        "syncing": _syncing,
    }


def _parse_verbose_response(body: str) -> tuple[bool, str, str, str]:
    """Parse a DuckDNS ``verbose=true`` response body.

    DuckDNS returns 4 newline-separated lines on OK:
        OK
        <ipv4>
        <ipv6>
        UPDATED | NOCHANGE

    And a single ``KO`` line on failure.
    """
    lines = [line.strip() for line in (body or "").splitlines()]
    if not lines:
        return False, "", "", ""
    verdict = lines[0].upper()
    if verdict != "OK":
        return False, "", "", verdict
    ipv4 = lines[1] if len(lines) > 1 else ""
    ipv6 = lines[2] if len(lines) > 2 else ""
    change = lines[3].upper() if len(lines) > 3 else "OK"
    return True, ipv4, ipv6, change


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def get_status() -> dict[str, Any]:
    with _lock:
        return _snapshot_from_state(_load_state())


def update_config(
    *,
    token: Optional[str] = None,
    default_subdomain: Optional[str] = None,
    enabled: Optional[bool] = None,
    interval_minutes: Optional[int] = None,
    sync: bool = True,
) -> dict[str, Any]:
    """Update panel-wide DuckDNS settings and optionally trigger an immediate sync."""
    with _lock:
        state = _load_state()
        credentials_or_domain_changed = False

        if token is not None:
            cleaned_token = validate_token(token)
            if cleaned_token != state["token"]:
                credentials_or_domain_changed = True
            state["token"] = cleaned_token
            # If user is connecting a token for the first time, ensure enabled defaults True
            if enabled is None and not state.get("enabled"):
                state["enabled"] = True

        if default_subdomain is not None:
            cleaned_sub = normalize_subdomain(default_subdomain)
            if cleaned_sub != state["default_subdomain"]:
                credentials_or_domain_changed = True
            state["default_subdomain"] = cleaned_sub

        if interval_minutes is not None:
            state["interval_minutes"] = validate_interval(interval_minutes)

        if enabled is not None:
            state["enabled"] = bool(enabled)

        if not state["token"]:
            raise DuckdnsValidationError("A DuckDNS account token is required.")

        if credentials_or_domain_changed:
            state["last_error"] = None

        _save_state(state)
        should_run_worker = bool(state["token"] and state["enabled"])
        has_domains = bool(_collect_domains(state))

    if should_run_worker:
        ensure_updater_running()
        _worker_wakeup.set()
    else:
        stop_updater()

    if sync and should_run_worker and has_domains:
        return sync_now()

    return get_status()


def set_server_subdomain(server_id: str, subdomain: str, *, sync: bool = True) -> dict[str, Any]:
    """Bind or clear a DuckDNS subdomain override for a specific server."""
    sid = (server_id or "").strip()
    if not sid:
        raise DuckdnsValidationError("Server ID is required.")

    cleaned = normalize_subdomain(subdomain)
    with _lock:
        state = _load_state()
        if not state["token"]:
            raise DuckdnsValidationError("Connect your DuckDNS account first.")

        mapping = dict(state.get("server_subdomains") or {})
        if cleaned:
            mapping[sid] = cleaned
        else:
            mapping.pop(sid, None)
        state["server_subdomains"] = mapping
        state["last_error"] = None
        _save_state(state)

        should_sync = bool(sync and state["enabled"] and _collect_domains(state))

    if should_sync:
        return sync_now()
    return get_status()


def sync_now() -> dict[str, Any]:
    """Synchronously push the host's public IP to DuckDNS for all configured domains."""
    global _syncing

    with _sync_lock:
        with _lock:
            state = _load_state()
            token = state["token"]
            domains = _collect_domains(state)
            if not token:
                raise DuckdnsValidationError("Connect your DuckDNS account first.")
            if not domains:
                state["last_error"] = None
                _save_state(state)
                return _snapshot_from_state(state)
            _syncing = True

        try:
            response = requests.get(
                _DUCKDNS_UPDATE_URL,
                params={
                    "domains": ",".join(domains),
                    "token": token,
                    "verbose": "true",
                },
                timeout=_REQUEST_TIMEOUT_SECONDS,
            )
            now = iso_z_now()
            if response.status_code != 200:
                err_msg = f"DuckDNS returned HTTP {response.status_code}."
                _record_sync_outcome(now=now, ok=False, error=err_msg, domains=domains)
            else:
                ok, ipv4, ipv6, change = _parse_verbose_response(response.text)
                if ok:
                    _record_sync_outcome(
                        now=now,
                        ok=True,
                        ipv4=ipv4,
                        ipv6=ipv6,
                        result=change,
                        domains=domains,
                    )
                else:
                    err_msg = (
                        "DuckDNS rejected the update (KO) — verify your account token "
                        "and make sure the subdomain(s) exist on duckdns.org."
                    )
                    _record_sync_outcome(now=now, ok=False, error=err_msg, domains=domains)
        except requests.Timeout:
            _record_sync_outcome(
                now=iso_z_now(),
                ok=False,
                error="Timed out reaching duckdns.org — check internet connectivity and try again.",
                domains=domains,
            )
        except requests.RequestException as exc:
            safe_detail = _scrub_error(f"Could not reach duckdns.org ({type(exc).__name__}).")
            logger.warning("duckdns: update request failed: %s", type(exc).__name__)
            _record_sync_outcome(
                now=iso_z_now(),
                ok=False,
                error=safe_detail,
                domains=domains,
            )
        finally:
            with _lock:
                _syncing = False

    return get_status()


def _record_sync_outcome(
    *,
    now: str,
    ok: bool,
    domains: list[str],
    ipv4: str = "",
    ipv6: str = "",
    result: Optional[str] = None,
    error: Optional[str] = None,
) -> None:
    with _lock:
        state = _load_state()
        if not state["token"]:
            return  # account was reset while sync was in flight
        state["last_sync_at"] = now
        if ok:
            state["last_ip"] = ipv4
            state["last_ipv6"] = ipv6
            state["last_result"] = result or "OK"
            state["last_error"] = None
            state["synced_domains"] = list(domains)
        else:
            state["last_result"] = "KO"
            state["last_error"] = error or "DuckDNS update failed."
        _save_state(state)


def reset() -> dict[str, Any]:
    """Stop the updater and delete persisted DuckDNS credentials and mappings."""
    stop_updater()
    with _lock:
        path = _config_path()
        try:
            path.unlink()
        except FileNotFoundError:
            pass
        except OSError as exc:
            logger.warning("duckdns: could not remove config file: %s", type(exc).__name__)
        return _snapshot_from_state(_default_state())


# ---------------------------------------------------------------------------
# Background periodic updater
# ---------------------------------------------------------------------------

def _scheduler_disabled() -> bool:
    return bool_from_str(os.environ.get("FABRICATOR_DISABLE_SCHEDULER"))


def start_if_configured() -> None:
    """Boot-time hook: launch background updater when configured and enabled."""
    if is_managed() or _scheduler_disabled():
        return
    with _lock:
        state = _load_state()
        active = bool(state["token"] and state["enabled"])
    if active:
        ensure_updater_running()


def ensure_updater_running() -> None:
    """Start the background DDNS updater thread if not already alive."""
    global _worker_thread
    if is_managed() or _scheduler_disabled():
        return
    with _lock:
        if _worker_thread is not None and _worker_thread.is_alive():
            return
        _worker_stop.clear()
        _worker_wakeup.clear()
        _worker_thread = threading.Thread(
            target=_updater_loop,
            name="duckdns-updater",
            daemon=True,
        )
        _worker_thread.start()


def stop_updater() -> None:
    """Signal the background DDNS updater thread to exit."""
    global _worker_thread
    with _lock:
        thread = _worker_thread
        _worker_stop.set()
        _worker_wakeup.set()
        _worker_thread = None
    if thread is not None and thread.is_alive() and thread is not threading.current_thread():
        thread.join(timeout=2.0)


def _updater_loop() -> None:
    """Periodically sync DuckDNS domains until stopped or disabled."""
    # Initial boot sync shortly after startup (wait briefly for network readiness)
    if _worker_stop.wait(timeout=3.0):
        return

    while not _worker_stop.is_set():
        with _lock:
            state = _load_state()
            configured = bool(state["token"])
            enabled = bool(state["enabled"])
            has_domains = bool(_collect_domains(state))
            wait_seconds = max(_MIN_INTERVAL_MINUTES, state["interval_minutes"]) * 60

        if not configured or not enabled or is_managed():
            return

        if has_domains:
            try:
                sync_now()
            except Exception:  # pragma: no cover - defensive
                logger.warning("duckdns: periodic sync encountered an unexpected error", exc_info=True)

        _worker_wakeup.clear()
        _worker_wakeup.wait(timeout=wait_seconds)
