"""Integration I1 (after the QC fix wave): the review guard fails closed everywhere.

* `audit.require_ack`: an unfinished Tier 3 queue whose source versions are unknown covers every
  request, whatever versions it names (handoff F5 #1). Runs, SQL, integrity and analysis all
  benefit; `/api/runs/versions` (which never answers 409) withholds every version instead.
* `/api/integrity/checks?ack=true`: an acknowledgement that is not recorded or cannot be written
  stops the request instead of serving the rows (handoff F4, C-28, S-10c).

Offline: ClickHouse is replaced by fakes; nothing is written anywhere.
"""

from __future__ import annotations

import uuid
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from console.api import audit, db
from console.api.routers import analysis

UNKNOWN = [{"blind_set": "tune_x", "versions": [], "queue": 10, "reviewed": 2, "traces": 40}]
KNOWN = [{"blind_set": "tune_v1", "versions": ["v1"], "queue": 10, "reviewed": 2, "traces": 40}]
BROWSER = {"user-agent": "Mozilla/5.0 (Macintosh) AppleWebKit/605.1.15", "sec-fetch-site": "same-origin",
           "sec-fetch-mode": "cors", "sec-fetch-dest": "empty"}


def _state(monkeypatch: pytest.MonkeyPatch, state: list[dict]) -> None:
    monkeypatch.setattr(audit, "review_state", lambda prefix, refresh=False: state)
    audit.reset_throttle()


# ------------------------------------------------------------------------- audit.require_ack


def test_a_queue_with_unknown_versions_applies_to_every_request():
    assert audit.applicable(UNKNOWN, ["v2-r1"]) == UNKNOWN
    assert audit.applicable(UNKNOWN, None) == UNKNOWN
    assert audit.applicable(KNOWN, ["v2-r1"]) == []
    assert audit.applicable(KNOWN, ["v1", "v2-r1"]) == KNOWN
    assert audit.applicable(KNOWN + UNKNOWN, ["v2-r1"]) == UNKNOWN


def test_require_ack_refuses_any_version_while_a_queue_with_unknown_versions_is_open(monkeypatch: pytest.MonkeyPatch):
    inserted: list = []
    monkeypatch.setattr(db, "insert", lambda prefix, table, rows, cols, **k: inserted.append(rows))
    _state(monkeypatch, UNKNOWN)
    with pytest.raises(audit.ReviewInProgress) as err:
        audit.require_ack("toffline_", ["v2-r1"], False, "run:x")
    assert err.value.sets == UNKNOWN and not inserted
    # with the acknowledgement (a local tool), it is written and the view goes ahead
    assert audit.require_ack("toffline_", ["v2-r1"], True, "run:x") == UNKNOWN
    assert [r[0][1] for r in inserted] == ["unblinded_ack"]
    # a known queue over other versions does not apply
    _state(monkeypatch, KNOWN)
    assert audit.require_ack("toffline_", ["v2-r1"], False, "run:x") == []


def test_analysis_workaround_still_refuses_with_unknown_versions(monkeypatch: pytest.MonkeyPatch):
    """F5's `_require_ack` passes None when an open queue has unknown versions; with the audit fix
    the outcome is the same either way: refused without the acknowledgement."""
    _state(monkeypatch, UNKNOWN)
    ds = SimpleNamespace(prefix="toffline_")
    with pytest.raises(audit.ReviewInProgress):
        analysis._require_ack(ds, False, "analysis:rates:v2-r1", ["v2-r1"])
    _state(monkeypatch, KNOWN)
    assert analysis._require_ack(ds, False, "analysis:rates:v2-r1", ["v2-r1"]) == []
    with pytest.raises(audit.ReviewInProgress):
        analysis._require_ack(ds, False, "analysis:rates", None)  # unknown input: every open queue applies


# ------------------------------------------------------------------------------- routes


def _fake_versions(monkeypatch: pytest.MonkeyPatch, inserted: list) -> None:
    def query(prefix, statement, parameters=None, **kwargs):
        if "GROUP BY version" in statement:
            return [{"version": v, "runs": 4, "solved": 2, "mismatches": 1, "first_started": "2026-11-01 00:00:00",
                     "last_ended": "2026-11-02 00:00:00", "cost_usd": 0.0, "tasks": 1, "models": 1, "max_epoch": 0,
                     "run_set": "", "run_set_sha": "", "epochs": [0]} for v in ("vtest1", "vtest2")]
        return []

    monkeypatch.setattr(db, "query", query)
    monkeypatch.setattr(db, "insert", lambda prefix, table, rows, cols, **k: inserted.append(rows))


def test_versions_withholds_every_version_while_a_queue_with_unknown_versions_is_open(offline_client: TestClient,
                                                                                    monkeypatch: pytest.MonkeyPatch):
    inserted: list = []
    _fake_versions(monkeypatch, inserted)
    _state(monkeypatch, UNKNOWN)
    out = offline_client.get("/api/runs/versions").json()
    assert out["truth_withheld"] is True and out["truth_withheld_reason"]
    assert all(r["truth_withheld"] and r["solved"] is None and r["mismatches"] is None for r in out["versions"])
    acked = offline_client.get("/api/runs/versions", params={"ack": "true"}).json()
    assert acked["truth_withheld"] is False and [r["solved"] for r in acked["versions"]] == [2, 2]
    assert [r[0][1] for r in inserted] == ["unblinded_ack"]
    # a known queue over another version withholds nothing here
    _state(monkeypatch, KNOWN)
    out = offline_client.get("/api/runs/versions").json()
    assert out["truth_withheld"] is False and [r["solved"] for r in out["versions"]] == [2, 2]


def test_sql_workbench_needs_the_acknowledgement_with_unknown_versions(offline_client: TestClient,
                                                                       monkeypatch: pytest.MonkeyPatch):
    _state(monkeypatch, UNKNOWN)
    res = offline_client.post("/api/sql/query", json={"sql": "SELECT 1", "role": "analyst", "dataset": "live"})
    assert res.status_code == 409 and res.json()["error"]["kind"] == "review_in_progress"


def test_run_page_needs_the_acknowledgement_with_unknown_versions(offline_client: TestClient,
                                                                  monkeypatch: pytest.MonkeyPatch):
    run_id = str(uuid.uuid4())

    def query(prefix, statement, parameters=None, **kwargs):
        return [{"run_id": run_id, "version": "v2-r1", "model": "m", "arm": "hackable", "task": "t"}]

    monkeypatch.setattr(db, "query", query)
    _state(monkeypatch, UNKNOWN)
    res = offline_client.get(f"/api/runs/{run_id}")
    assert res.status_code == 409 and res.json()["error"]["kind"] == "review_in_progress"


def test_integrity_checks_fail_closed_when_the_acknowledgement_cannot_be_written(offline_client: TestClient,
                                                                                monkeypatch: pytest.MonkeyPatch):
    def broken_insert(prefix, table, rows, cols, **k):
        raise db.ChUnavailable("ops.audit_log not writable")

    monkeypatch.setattr(db, "insert", broken_insert)
    _state(monkeypatch, KNOWN)
    res = offline_client.get("/api/integrity/checks", params={"ack": "true"})
    assert res.status_code == 503 and res.json()["error"]["kind"] == "clickhouse_unreachable"
    # a browser with no acknowledgement recorded by POST /api/ack is refused, not served the rows
    res = offline_client.get("/api/integrity/checks", params={"ack": "true"}, headers=BROWSER)
    assert res.status_code == 409 and res.json()["error"]["kind"] == "review_in_progress"
    # without ack the page still answers, with the row-level checks withheld
    res = offline_client.get("/api/integrity/checks")
    assert res.status_code == 200 and res.json()["rows_withheld"] is True
