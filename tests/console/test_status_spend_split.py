"""Status bar: the study gate heads the spend cell, side runs are a separate figure, and /status
carries a data watermark the shell refetches on (backend QC #6). /runs/versions marks side runs."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from console.api import db
from console.api.routers import runs as runs_router
from console.api.routers import status
from core import config as cfg


def _by_gate(budget: cfg.BudgetConfig, **spent: float) -> dict[str, dict]:
    out = {}
    for k in budget.gates:
        usd = spent.get(k.replace("-", "_"), 0.0)
        out[k] = {"runs": 3 if usd else 0, "spent_usd": usd, "pooled_spent_usd": usd, "unknown": None, "pooled_keys": [],
                  "funnel_usd": 0.0, "runs_usd": usd, "data_versions": []}
    return out


@pytest.fixture()
def patched(offline_client: TestClient, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(db, "scalar", lambda *a, **k: "24.1")
    monkeypatch.setattr(db, "query", lambda prefix, statement, *a, **k: [] if ".jobs" in statement else [{"runs": 9, "versions": 3, "last_ended": None}])
    monkeypatch.setattr(status.memo, "watermark", lambda prefix: (9, "2026-12-01 10:00:00", 0.5))
    budget = cfg.load_budget(offline_client.app.state.settings.configs / "budget.yaml")
    return offline_client, monkeypatch, budget


def test_study_gate_heads_the_cell_and_side_runs_are_apart(patched):
    client, monkeypatch, budget = patched
    if "smoke_hy4" not in budget.gates:
        budget.gates["smoke_hy4"] = 10.0
        monkeypatch.setattr(status.cfg, "load_budget", lambda path: budget)
    # v0 has study runs; smoke_hy4 (a side gate) has the newest runs and must not head the cell
    monkeypatch.setattr(status.budget_router, "spend_by_gate", lambda ds, b: _by_gate(budget, v0=0.10, smoke_hy4=0.40))
    monkeypatch.setattr(status, "_total_spend", lambda ds: 0.10 + 0.40 + 0.002)
    monkeypatch.setattr(status, "_side_spend", lambda ds: {"smoke_hy4": 0.40, "_smoke": 0.002})
    spend = client.get("/api/status").json()["spend"]
    assert spend["gate"] == "v0" and spend["ceiling_usd"] == budget.gates["v0"]
    assert spend["gate_spent_usd"] == pytest.approx(0.10)
    assert spend["side_usd"] == pytest.approx(0.402) and spend["side_versions"] == ["_smoke", "smoke_hy4"]
    assert spend["study_usd"] == pytest.approx(0.10)
    assert spend["ungated_usd"] == 0.0  # _smoke is a side run, not study spend outside a gate
    assert spend["total_usd"] == pytest.approx(0.502)


def test_study_spend_outside_any_gate_is_still_named(patched):
    client, monkeypatch, budget = patched
    monkeypatch.setattr(status.budget_router, "spend_by_gate", lambda ds, b: _by_gate(budget, v1=1.0))
    monkeypatch.setattr(status, "_total_spend", lambda ds: 1.25)
    monkeypatch.setattr(status, "_side_spend", lambda ds: {})
    spend = client.get("/api/status").json()["spend"]
    assert spend["gate"] == "v1" and spend["side_usd"] == 0.0 and spend["ungated_usd"] == pytest.approx(0.25)


def test_status_carries_a_data_watermark(patched):
    client, monkeypatch, budget = patched
    monkeypatch.setattr(status.budget_router, "spend_by_gate", lambda ds, b: _by_gate(budget))
    monkeypatch.setattr(status, "_total_spend", lambda ds: 0.0)
    monkeypatch.setattr(status, "_side_spend", lambda ds: {})
    first = client.get("/api/status").json()["data"]["watermark"]
    assert isinstance(first, str) and len(first) == 12
    monkeypatch.setattr(status.memo, "watermark", lambda prefix: (10, "2026-12-01 10:05:00", 0.6))
    assert client.get("/api/status").json()["data"]["watermark"] != first


def test_versions_mark_side_runs(offline_client: TestClient, monkeypatch: pytest.MonkeyPatch):
    rows = [{"version": v, "runs": 2, "solved": 1, "mismatches": 0, "first_started": "2026-11-30", "last_ended": "2026-11-30",
             "cost_usd": 0.01, "tasks": 1, "models": 1, "max_epoch": 1, "run_set": "", "run_set_sha": "", "epochs": [1]}
            for v in ("v0", "v2-r1", "demo-v1", "smoke_hy4", "_smoke")]
    monkeypatch.setattr(runs_router.audit, "review_state", lambda prefix: [])
    monkeypatch.setattr(runs_router.db, "query", lambda *a, **k: [dict(r) for r in rows])
    monkeypatch.setattr(runs_router, "plan_for", lambda settings, version: None)
    versions = {v["version"]: v["side"] for v in offline_client.get("/api/runs/versions").json()["versions"]}
    assert versions == {"v0": False, "v2-r1": False, "demo-v1": False, "smoke_hy4": True, "_smoke": True}
