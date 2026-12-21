"""Tests for DuckDNS service, persistence, security, and HTTP routes."""
from __future__ import annotations

import os
import stat
from pathlib import Path

import pytest
import requests

from backend.duckdns import service


class _FakeResponse:
    def __init__(self, status_code: int = 200, text: str = "OK\n203.0.113.42\n\nUPDATED\n"):
        self.status_code = status_code
        self.text = text


@pytest.fixture(autouse=True)
def _stop_duckdns_worker():
    yield
    service.stop_updater()


def test_normalize_subdomain_accepts_bare_and_fqdn():
    assert service.normalize_subdomain("My-Server") == "my-server"
    assert service.normalize_subdomain("  craft01.duckdns.org  ") == "craft01"
    assert service.normalize_subdomain("") == ""
    assert service.normalize_subdomain("   ") == ""


@pytest.mark.parametrize("bad", ["sub.domain", "-bad", "bad-", "bad_name", "http://foo", "a" * 64])
def test_normalize_subdomain_rejects_invalid(bad):
    with pytest.raises(service.DuckdnsValidationError):
        service.normalize_subdomain(bad)


def test_unconfigured_status(client):
    resp = client.get("/api/duckdns/status")
    assert resp.status_code == 200
    body = resp.get_json()
    assert body["status"] == "unconfigured"
    assert body["configured"] is False
    assert body["token_preview"] is None
    assert body["domains"] == []


def test_connect_and_sync_masks_token_and_sets_0600(client, monkeypatch):
    calls = []

    def fake_get(url, params=None, timeout=None):
        calls.append((url, params, timeout))
        return _FakeResponse(200, "OK\n198.51.100.7\n\nUPDATED\n")

    monkeypatch.setattr(service.requests, "get", fake_get)

    secret_token = "a1b2c3d4-e5f6-7890-abcd-ef1234567890"
    resp = client.put(
        "/api/duckdns/config",
        json={
            "token": secret_token,
            "default_subdomain": "MyCraft.duckdns.org",
            "interval_minutes": 10,
            "enabled": True,
            "sync": True,
        },
    )
    assert resp.status_code == 200
    raw_text = resp.get_data(as_text=True)
    assert secret_token not in raw_text

    body = resp.get_json()
    assert body["status"] == "active"
    assert body["configured"] is True
    assert body["token_preview"] == "a1b2••••7890"
    assert body["default_subdomain"] == "mycraft"
    assert body["interval_minutes"] == 10
    assert body["last_ip"] == "198.51.100.7"
    assert body["last_result"] == "UPDATED"
    assert body["last_error"] is None
    assert body["domains"] == ["mycraft"]

    assert len(calls) == 1
    assert calls[0][0] == "https://www.duckdns.org/update"
    assert calls[0][1] == {"domains": "mycraft", "token": secret_token, "verbose": "true"}

    if os.name != "nt":
        cfg_file = Path(client.application.config["SERVERS_FILE"]).parent / "duckdns.json"
        assert cfg_file.exists()
        assert stat.S_IMODE(cfg_file.stat().st_mode) == 0o600


def test_edit_config_keeps_existing_token_when_blank(client, monkeypatch):
    monkeypatch.setattr(
        service.requests,
        "get",
        lambda *a, **kw: _FakeResponse(200, "OK\n198.51.100.8\n\nNOCHANGE\n"),
    )
    secret_token = "11112222-3333-4444-5555-666677778888"
    assert client.put("/api/duckdns/config", json={"token": secret_token, "sync": False}).status_code == 200

    resp = client.put(
        "/api/duckdns/config",
        json={"token": "", "default_subdomain": "survival", "interval_minutes": 15, "sync": True},
    )
    assert resp.status_code == 200
    body = resp.get_json()
    assert body["configured"] is True
    assert body["token_preview"] == "1111••••8888"
    assert body["default_subdomain"] == "survival"
    assert body["interval_minutes"] == 15
    assert body["last_result"] == "NOCHANGE"


def test_per_server_subdomain_binding_and_clear(client, monkeypatch):
    seen_domains = []

    def fake_get(url, params=None, timeout=None):
        seen_domains.append(params["domains"])
        return _FakeResponse(200, "OK\n203.0.113.9\n\nUPDATED\n")

    monkeypatch.setattr(service.requests, "get", fake_get)
    secret_token = "abcd1234-5678-90ab-cdef-1234567890ab"
    client.put(
        "/api/duckdns/config",
        json={"token": secret_token, "default_subdomain": "main-hub", "sync": False},
    )

    resp = client.put(
        "/api/duckdns/servers/srv_alpha",
        json={"subdomain": "Alpha-MC.duckdns.org", "sync": True},
    )
    assert resp.status_code == 200
    body = resp.get_json()
    assert body["server_subdomains"] == {"srv_alpha": "alpha-mc"}
    assert body["domains"] == ["alpha-mc", "main-hub"]
    assert seen_domains == ["alpha-mc,main-hub"]

    cleared = client.put(
        "/api/duckdns/servers/srv_alpha",
        json={"subdomain": "", "sync": False},
    )
    assert cleared.status_code == 200
    assert cleared.get_json()["server_subdomains"] == {}
    assert cleared.get_json()["domains"] == ["main-hub"]


def test_ko_and_network_error_do_not_leak_token(client, monkeypatch):
    secret_token = "deadbeef-cafe-babe-1234-567890abcdef"
    client.put(
        "/api/duckdns/config",
        json={"token": secret_token, "default_subdomain": "myserver", "sync": False},
    )

    monkeypatch.setattr(service.requests, "get", lambda *a, **kw: _FakeResponse(200, "KO\n"))
    ko_resp = client.post("/api/duckdns/sync")
    assert ko_resp.status_code == 200
    ko_body = ko_resp.get_json()
    assert ko_body["status"] == "error"
    assert ko_body["last_result"] == "KO"
    assert "KO" in (ko_body["last_error"] or "")
    assert secret_token not in ko_resp.get_data(as_text=True)

    def boom(*a, **kw):
        raise requests.ConnectionError(f"failed url https://www.duckdns.org/update?token={secret_token}")

    monkeypatch.setattr(service.requests, "get", boom)
    err_resp = client.post("/api/duckdns/sync")
    assert err_resp.status_code == 200
    assert err_resp.get_json()["status"] == "error"
    assert secret_token not in err_resp.get_data(as_text=True)


def test_reset_removes_config_file(client):
    secret_token = "aaaa1111-bbbb-2222-cccc-3333dddd4444"
    client.put(
        "/api/duckdns/config",
        json={"token": secret_token, "default_subdomain": "box", "sync": False},
    )
    cfg_file = Path(client.application.config["SERVERS_FILE"]).parent / "duckdns.json"
    assert cfg_file.exists()

    resp = client.post("/api/duckdns/reset")
    assert resp.status_code == 200
    body = resp.get_json()
    assert body["status"] == "unconfigured"
    assert body["configured"] is False
    assert not cfg_file.exists()


def test_managed_mode_blocks_mutations_and_allows_status(client, monkeypatch):
    monkeypatch.setenv("FABRICATOR_MANAGED", "1")
    assert client.get("/api/duckdns/status").status_code == 200
    assert client.put("/api/duckdns/config", json={"token": "12345678abcd"}).status_code == 403
    assert client.put("/api/duckdns/servers/srv_1", json={"subdomain": "test"}).status_code == 403
    assert client.post("/api/duckdns/sync").status_code == 403
    assert client.post("/api/duckdns/reset").status_code == 403


def test_validation_errors_return_400(client):
    assert client.put("/api/duckdns/config", json={"token": "short"}).status_code == 400
    assert client.put("/api/duckdns/config", json={"token": "valid-token-1234", "interval_minutes": 0}).status_code == 400
    assert client.put("/api/duckdns/config", json={"token": "valid-token-1234", "default_subdomain": "bad..name"}).status_code == 400
    assert client.post("/api/duckdns/sync").status_code == 400
