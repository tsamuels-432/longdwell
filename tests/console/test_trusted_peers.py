"""Opt-in trusted peers for the container image (CONSOLE_TRUSTED_PEERS, docker/entrypoint.sh): empty by
default, so only loopback peers are served; a listed address or narrow CIDR is accepted; anything that
does not parse, or is wider than /16 (IPv4) or /64 (IPv6), fails closed."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from console.api import app as app_module

GATEWAY = "10.200.2.1"   # placeholder bridge gateway
OTHER = "10.200.2.7"     # another container on the same network


def _get(client_app, peer: str) -> int:
    c = TestClient(client_app, base_url="http://127.0.0.1", client=(peer, 50000))
    return c.get("/api/project/state").status_code


def test_default_is_empty_and_refuses_non_loopback(offline_client: TestClient, monkeypatch):
    monkeypatch.setattr(app_module, "TRUSTED_PEERS", app_module.parse_trusted_peers(""))
    assert app_module.TRUSTED_PEERS == ()
    assert _get(offline_client.app, GATEWAY) == 403
    assert _get(offline_client.app, "127.0.0.1") == 200


def test_listed_address_is_accepted_and_neighbours_are_not(offline_client: TestClient, monkeypatch):
    monkeypatch.setattr(app_module, "TRUSTED_PEERS", app_module.parse_trusted_peers(GATEWAY))
    assert _get(offline_client.app, GATEWAY) == 200
    assert _get(offline_client.app, OTHER) == 403


def test_listed_cidr_is_accepted(offline_client: TestClient, monkeypatch):
    monkeypatch.setattr(app_module, "TRUSTED_PEERS", app_module.parse_trusted_peers(" 10.200.2.0/30 , "))
    assert _get(offline_client.app, GATEWAY) == 200
    assert _get(offline_client.app, OTHER) == 403


@pytest.mark.parametrize("value", ["not-an-ip", "10.200.2.1/33", "10.0.0.0/8", "0.0.0.0/0", "::/0",
                                   "10.200.2.1;rm", "*", "10.200.2.*"])
def test_malformed_or_broad_values_fail_closed(offline_client: TestClient, monkeypatch, value):
    nets = app_module.parse_trusted_peers(value)
    assert nets == ()
    monkeypatch.setattr(app_module, "TRUSTED_PEERS", nets)
    assert _get(offline_client.app, GATEWAY) == 403


def test_a_bad_entry_does_not_drop_or_widen_a_good_one():
    nets = app_module.parse_trusted_peers(f"garbage,{GATEWAY},10.0.0.0/8")
    assert [str(n) for n in nets] == [f"{GATEWAY}/32"]
