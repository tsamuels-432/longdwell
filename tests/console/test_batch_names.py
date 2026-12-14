"""/api/runs/versions carries what the two-queue batch names need (2026-12-02): `first_started`
(the Dispatched numbering) and `model_keys` (the short model names in the one-line subtitle)."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from console.api import db
from tests.console.test_integration_i1_guards import KNOWN, _state


def test_versions_rows_carry_first_start_and_short_model_names(offline_client: TestClient, monkeypatch: pytest.MonkeyPatch):
    def query(prefix, statement, parameters=None, **kwargs):
        if "GROUP BY version" in statement:
            assert "model_pairs" in statement
            return [{"version": "smoke_quick_x", "runs": 3, "solved": 1, "mismatches": 0, "first_started": "2026-12-02 04:12:30",
                     "last_ended": "2026-12-02 04:20:00", "cost_usd": 0.1, "tasks": 1, "models": 2, "max_epoch": 0,
                     "run_set": "", "run_set_sha": "", "epochs": [0],
                     "model_pairs": [("openrouter/some/model-b", "zeta"), ("openrouter/some/model-a", "alpha"), ("openrouter/some/model-a", "alpha")]}]
        return []

    monkeypatch.setattr(db, "query", query)
    monkeypatch.setattr(db, "insert", lambda *a, **k: None)
    _state(monkeypatch, KNOWN)
    row = offline_client.get("/api/runs/versions").json()["versions"][0]
    assert row["first_started"].startswith("2026-12-02")
    assert row["model_keys"] == ["alpha", "zeta"]  # stored keys, de-duplicated and sorted
    assert "model_pairs" not in row  # the raw pairs stay server-side
