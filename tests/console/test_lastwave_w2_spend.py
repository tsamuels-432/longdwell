"""Last fixer wave W2: the Spend router and provider (QC FF-04, FF-09, FA11Y-06).

- FF-04: the ceilings table counts spend per version the way the Budget page does
  (`routers.budget.spend_by_gate`, i.e. `scripts.budget_check.read_spend`), so funnel judge spend
  is charged to v3 here exactly as there.
- FA11Y-06: storage and network failures read as words, never as an exception class name; with
  ClickHouse down, the figures of this server's newest unstored fetch stay on the page after the
  request that took them, and the page is told where they come from.
- FF-09: gap notes use the page's time format.
"""

from __future__ import annotations

from datetime import UTC, datetime

import httpx
import pytest

from console.api import db
from console.api import spend as provider
from console.api.routers import budget as budget_router
from console.api.routers import spend as spend_router
from tests.console.spend_fakes import FakeClock, FakeOpenRouter
from tests.console.test_spend_api import make_env

REAL_GATE_SPEND = spend_router.gate_spend  # captured before any fixture replaces it


@pytest.fixture()
def env(project_copy, monkeypatch: pytest.MonkeyPatch):
    """The Spend fixture app of test_spend_api (OpenRouter mocked, ops faked, gate_spend stubbed)."""
    yield from make_env(project_copy, monkeypatch)


def _gate(usd: float, runs: int, funnel: float, unknown: str | None = None) -> dict:
    return {"runs": runs, "runs_usd": usd - funnel, "funnel_usd": funnel, "spent_usd": usd, "pooled_keys": [],
            "pooled_spent_usd": usd, "data_versions": [], "unknown": unknown}


def test_funnel_spend_is_charged_to_v3_as_on_the_budget_page(env, monkeypatch: pytest.MonkeyPatch):
    seen: dict = {}

    def spend_by_gate(ds, budget):
        seen.update(name=ds.name, prefix=ds.prefix, keys=list(budget.gates))
        out = {k: _gate(0.0, 0, 0.0) for k in budget.gates}
        out["v0"] = _gate(0.2, 3, 0.0)
        out["v3"] = _gate(6.05, 0, 6.05)  # no v3 run yet: all of it is funnel spend on v1/v2 traces
        return out

    # the real gate_spend, reading through the Budget page's own function
    monkeypatch.setattr(spend_router, "gate_spend", REAL_GATE_SPEND)
    monkeypatch.setattr(budget_router, "spend_by_gate", spend_by_gate)
    body = env["client"].get("/api/spend").json()
    assert seen["name"] == "live" and "v3" in seen["keys"]
    by_key = {c["key"]: c for c in body["ceilings"]}
    assert by_key["v3"]["ledger_spent_usd"] == pytest.approx(6.05) and by_key["v3"]["funnel_usd"] == pytest.approx(6.05)
    assert by_key["v3"]["relevant"] and "funnel" in by_key["v3"]["why"] and by_key["v3"]["unknown"] is None
    assert by_key["v0"]["ledger_spent_usd"] == pytest.approx(0.2) and by_key["v0"]["funnel_usd"] == 0.0
    assert by_key["v1"]["relevant"] and by_key["v1"]["ledger_spent_usd"] is None  # the next ceiling
    assert not by_key["v2-r1"]["relevant"]


def test_unreadable_spend_per_version_is_unknown_not_zero(env, monkeypatch: pytest.MonkeyPatch):
    def down(ds, budget):
        raise db.ChUnavailable("ClickHouse is not reachable")

    monkeypatch.setattr(spend_router, "gate_spend", REAL_GATE_SPEND)
    monkeypatch.setattr(budget_router, "spend_by_gate", down)
    body = env["client"].get("/api/spend").json()
    for row in body["ceilings"]:
        assert row["ledger_spent_usd"] is None and not row["relevant"]
        assert row["unknown"] == "ClickHouse is not reachable"
    assert "ChUnavailable" not in str(body["ceilings"])


def test_budget_check_refusal_is_a_per_gate_unknown(env, monkeypatch: pytest.MonkeyPatch):
    def partly(ds, budget):
        out = {k: _gate(0.0, 0, 0.0) for k in budget.gates}
        out["v1"] = _gate(0.0, 0, 0.0, unknown="2 rows of raw.runs have a negative cost_usd")
        return out

    monkeypatch.setattr(spend_router, "gate_spend", REAL_GATE_SPEND)
    monkeypatch.setattr(budget_router, "spend_by_gate", partly)
    by_key = {c["key"]: c for c in env["client"].get("/api/spend").json()["ceilings"]}
    assert "negative cost_usd" in by_key["v1"]["unknown"] and by_key["v1"]["ledger_spent_usd"] is None
    assert by_key["v0"]["unknown"] is None and by_key["v0"]["relevant"]  # v0: the next ceiling


def test_db_error_has_no_class_name():
    assert provider.db_error(db.ChUnavailable("ClickHouse is not reachable")) == "ClickHouse is not reachable"
    missing = db.ChQueryError("Table t_ops.spend_snapshots does not exist. (UNKNOWN_TABLE)", 60, "UNKNOWN_TABLE")
    assert "core.ch apply" in provider.db_error(missing)
    assert provider.db_error(RuntimeError("")) == "the ops database gave no reason"


def test_network_errors_read_as_words():
    for exc, words in [(httpx.ConnectError("no route"), "could not connect"), (httpx.ReadTimeout("slow"), "timed out"),
                       (httpx.RemoteProtocolError("bad"), "request failed")]:
        snap = provider.fetch("k" * 20, transport=FakeOpenRouter(raise_exc=exc).transport, now=FakeClock())
        assert not snap.ok and words in snap.error
        assert type(exc).__name__ not in snap.error


def test_clickhouse_down_keeps_the_newest_unstored_fetch_on_the_page(env):
    """FA11Y-06: with the store down the first GET fetches (shown, not kept); a later GET within the
    throttle does not fetch again but still shows that fetch, labelled as an earlier one."""
    env["ops"].fail = db.ChUnavailable("ClickHouse is not reachable")
    first = env["client"].get("/api/spend").json()
    assert first["snapshots_error"] == "ClickHouse is not reachable"
    assert first["unstored_source"] == "this request" and first["latest"]["usage_usd"] == 0.5
    env["clock"].advance(60)
    second = env["client"].get("/api/spend").json()
    assert not second["refresh"]["attempted"] and len(env["fake"].requests) == 2  # one fetch: two endpoints
    assert second["unstored_source"] == "an earlier fetch by this server"
    assert second["latest"]["usage_usd"] == 0.5 and second["series"][0]["stored"] is False
    assert "ChUnavailable" not in str(second)
    # once ClickHouse is back and a fetch is stored, the remembered one is dropped
    env["ops"].fail = None
    env["clock"].advance(11 * 60)
    third = env["client"].get("/api/spend").json()
    assert third["refresh"]["stored"] and third["unstored_source"] is None
    assert provider.last_unstored(env["client"].app.state.settings.audit_prefix) is None


def test_gap_and_drop_notes_use_the_page_time_format():
    rows = [{"fetched_at": "2026-12-01T05:59:55.697Z", "ok": True, "usage_usd": 0.2, "error": ""},
            {"fetched_at": "2026-12-01T12:49:55.697Z", "ok": True, "usage_usd": 0.1, "error": ""},
            {"fetched_at": datetime(2026, 12, 1, 13, 49, 34, 218000, tzinfo=UTC), "ok": False, "usage_usd": None,
             "error": "key endpoint: could not connect"}]
    notes = {n["kind"]: n["note"] for n in provider.gaps(rows)}
    assert "(2026-12-01 05:59:55Z to 2026-12-01 12:49:55Z)" in notes["gap"]
    assert "between 2026-12-01 05:59:55Z and 2026-12-01 12:49:55Z" in notes["usage_drop"]
    assert notes["failed"].startswith("fetch failed at 2026-12-01 13:49:34Z: ")
