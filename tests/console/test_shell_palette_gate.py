"""The status bar's gate is the current stage's (tour QC #1); the palette resolves a run id prefix (tour QC #3)."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from console.api import mddocs
from console.api.routers import runs as runs_router

SRC = Path(__file__).resolve().parents[2] / "console" / "web" / "src"


def _state(version: str, gate: str) -> str:
    return f"# STATE (updated: 2026-12-01T22:00Z by session S-0002)\n\nVersion: {version}        Gate: {gate}\nStage: x\n"


@pytest.mark.parametrize(("version", "gate", "expected"), [
    ("v0 (first paid run done)", "gates/s0.md signed; gates/v0.md 10/12 ticked, unsigned", "v0"),
    ("v2-r3", "gates/v2.md 3/9", "v2"),
    ("Stage 0 (Bootstrap)", "gates/s0.md 4/7", "s0"),
    ("", "gates/v1.md", "v1"),  # no stage in the Version line: the first gate named
])
def test_gate_follows_the_stage(version: str, gate: str, expected: str):
    assert mddocs.parse_state(_state(version, gate))["gate_id"] == expected


def test_resolve_a_run_id_prefix(offline_client: TestClient, monkeypatch: pytest.MonkeyPatch):
    seen = {}

    def query(prefix, statement, params=None, **k):
        seen.update(params or {})
        return [{"run_id": "a6653cfa-83c1-4dee-abb1-3d53b3c07628"}]

    monkeypatch.setattr(runs_router.db, "query", query)
    body = offline_client.get("/api/runs/resolve", params={"prefix": "A6653CFA-83c1"}).json()
    assert body["run_ids"] == ["a6653cfa-83c1-4dee-abb1-3d53b3c07628"] and body["more"] is False
    assert seen["p"] == "a6653cfa83c1"  # dashes are optional in what you paste


@pytest.mark.parametrize("prefix", ["a665", "not-a-run", "a6653cfa' OR 1"])
def test_resolve_refuses_a_short_or_odd_prefix(offline_client: TestClient, prefix: str):
    assert offline_client.get("/api/runs/resolve", params={"prefix": prefix}).status_code == 422


def test_palette_resolves_prefixes_instead_of_opening_them_raw():
    palette = (SRC / "shell" / "CommandPalette.tsx").read_text()
    assert 'apiGet<{ run_ids: string[]; more: boolean }>("/runs/resolve", { prefix, dataset })' in palette
    assert "navigate(href(`/runs/run/${q}`))" not in palette
