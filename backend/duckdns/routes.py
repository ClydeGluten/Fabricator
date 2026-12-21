"""HTTP endpoints for DuckDNS dynamic DNS management."""
from __future__ import annotations

from flask import Blueprint, jsonify, request

from backend.managed import is_managed

from . import service
from .service import DuckdnsValidationError

duckdns_bp = Blueprint("duckdns", __name__, url_prefix="/api/duckdns")

_MANAGED_403 = ({"error": "DuckDNS is disabled in managed mode"}, 403)


@duckdns_bp.route("/status", methods=["GET"])
def status():
    return jsonify(service.get_status())


@duckdns_bp.route("/config", methods=["PUT"])
def update_config():
    if is_managed():
        body, code = _MANAGED_403
        return jsonify(body), code

    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({"error": "JSON body is required"}), 400

    token = data.get("token")
    if token is not None and not isinstance(token, str):
        return jsonify({"error": "token must be a string"}), 400
    if isinstance(token, str) and not token.strip():
        token = None

    default_subdomain = data.get("default_subdomain")
    if default_subdomain is not None and not isinstance(default_subdomain, str):
        return jsonify({"error": "default_subdomain must be a string"}), 400

    enabled = data.get("enabled")
    if enabled is not None and not isinstance(enabled, bool):
        return jsonify({"error": "enabled must be a boolean"}), 400

    interval_minutes = data.get("interval_minutes")
    sync = data.get("sync", True)
    if not isinstance(sync, bool):
        return jsonify({"error": "sync must be a boolean"}), 400

    try:
        snapshot = service.update_config(
            token=token,
            default_subdomain=default_subdomain,
            enabled=enabled,
            interval_minutes=interval_minutes,
            sync=sync,
        )
    except DuckdnsValidationError as exc:
        return jsonify({"error": str(exc)}), 400

    return jsonify(snapshot)


@duckdns_bp.route("/servers/<server_id>", methods=["PUT"])
def set_server_subdomain(server_id: str):
    if is_managed():
        body, code = _MANAGED_403
        return jsonify(body), code

    data = request.get_json(silent=True)
    if not isinstance(data, dict) or "subdomain" not in data:
        return jsonify({"error": "subdomain field is required"}), 400

    subdomain = data.get("subdomain")
    if not isinstance(subdomain, str):
        return jsonify({"error": "subdomain must be a string"}), 400

    sync = data.get("sync", True)
    if not isinstance(sync, bool):
        return jsonify({"error": "sync must be a boolean"}), 400

    try:
        snapshot = service.set_server_subdomain(server_id, subdomain, sync=sync)
    except DuckdnsValidationError as exc:
        return jsonify({"error": str(exc)}), 400

    return jsonify(snapshot)


@duckdns_bp.route("/sync", methods=["POST"])
def sync_now():
    if is_managed():
        body, code = _MANAGED_403
        return jsonify(body), code

    try:
        snapshot = service.sync_now()
    except DuckdnsValidationError as exc:
        return jsonify({"error": str(exc)}), 400

    return jsonify(snapshot)


@duckdns_bp.route("/reset", methods=["POST"])
def reset():
    if is_managed():
        body, code = _MANAGED_403
        return jsonify(body), code

    return jsonify(service.reset())
