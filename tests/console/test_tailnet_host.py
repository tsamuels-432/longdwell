"""Opt-in tailnet relay (CONSOLE_TAILNET_HOST): `tailscale serve` on this machine may relay requests
for exactly one tailnet name; everything else keeps the loopback-only guard (QC S-08, R-S-11)."""

from __future__ import annotations

from dataclasses import replace

import pytest
from fastapi.testclient import TestClient

from console.api.app import create_app

TS = "console.example.ts.net"  # placeholder tailnet name
RELAY = {"x-forwarded-for": "100.64.0.1", "x-forwarded-proto": "https", "tailscale-user-login": "someone"}


@pytest.fixture
def tailnet(offline_client: TestClient):
    settings = replace(offline_client.app.state.settings, tailnet_host=TS)
    return create_app(settings)


def test_relayed_request_for_the_tailnet_name_is_served(tailnet):
    c = TestClient(tailnet, base_url=f"https://{TS}", client=("127.0.0.1", 50000))
    assert c.get("/api/project/state", headers=RELAY).status_code == 200


def test_same_origin_write_through_the_tailnet_name_is_not_cross_site(tailnet):
    c = TestClient(tailnet, base_url=f"https://{TS}", client=("127.0.0.1", 50000))
    res = c.post("/api/ack", json={"acknowledge": False},
                 headers={**RELAY, "origin": f"https://{TS}", "sec-fetch-site": "same-origin"})
    assert "cross-site" not in res.text and "local only" not in res.text


def test_cross_origin_write_through_the_tailnet_name_is_refused(tailnet):
    c = TestClient(tailnet, base_url=f"https://{TS}", client=("127.0.0.1", 50000))
    res = c.post("/api/ack", json={"acknowledge": False}, headers={**RELAY, "origin": "https://evil.com"})
    assert res.status_code == 403 and "cross-site" in res.text


@pytest.mark.parametrize("peer", ["192.168.1.66", "100.64.0.1", "10.0.0.2"])
def test_tailnet_name_from_a_non_loopback_peer_is_refused(tailnet, peer):
    c = TestClient(tailnet, base_url=f"https://{TS}", client=(peer, 50000))
    assert c.get("/api/project/state", headers=RELAY).status_code == 403


@pytest.mark.parametrize("host", ["evil.com", "console.example.ts.net.evil.com", "other.example.ts.net", "console"])
def test_other_names_are_refused(tailnet, host):
    c = TestClient(tailnet, base_url="http://127.0.0.1", client=("127.0.0.1", 50000))
    assert c.get("/api/project/state", headers={"host": host, **RELAY}).status_code == 403


def test_loopback_host_with_forwarding_headers_is_still_refused(tailnet):
    c = TestClient(tailnet, base_url="http://127.0.0.1", client=("127.0.0.1", 50000))
    assert c.get("/api/project/state", headers=RELAY).status_code == 403


def test_without_the_setting_the_tailnet_name_is_refused(offline_client: TestClient):
    c = TestClient(offline_client.app, base_url=f"https://{TS}", client=("127.0.0.1", 50000))
    assert c.get("/api/project/state", headers=RELAY).status_code == 403
