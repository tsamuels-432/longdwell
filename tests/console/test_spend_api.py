"""The Spend router (console/api/routers/spend.py) in a fixture app.

The router is not wired into console/api/routers ROUTERS yet (that is a handoff), so the fixture
builds the real app with `create_app` and the router added to its list: every middleware check
(Host, peer, proxy headers, same-origin writes, security headers) applies exactly as it will once
wired. OpenRouter is a MockTransport, the ops table a fake, the ledger a stub, except where a test
says otherwise. A ClickHouse-marked test at the end round-trips a row through the real DDL.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime

import httpx
import pytest
from fastapi.testclient import TestClient

from console.api import app as app_module
from console.api import db
from console.api import spend as provider
from console.api.routers import spend as spend_router
from console.api.settings import ConsoleSettings
from tests.console.spend_fakes import FAKE_KEY, FakeClock, FakeOpenRouter, FakeOps, ledger_stub

PREFIX = "tspendfake_"
REAL_LEDGER = spend_router.ledger


def gate_spend_stub(spent: dict[str, tuple[float, int, float]] | None = None):
    """`gate_spend` without ClickHouse: key -> (spent incl. funnel, runs, funnel). Default: v0 $0.20."""
    table = {"v0": (0.2, 3, 0.0)} if spent is None else spent

    def gate_spend(settings, budget):
        out = {}
        for key in budget.gates:
            usd, runs, funnel = table.get(key, (0.0, 0, 0.0))
            out[key] = {"runs": runs, "runs_usd": usd - funnel, "funnel_usd": funnel, "spent_usd": usd,
                        "pooled_keys": [], "pooled_spent_usd": usd, "data_versions": [], "unknown": None}
        return out, None
    return gate_spend


@pytest.fixture()
def env(project_copy, monkeypatch: pytest.MonkeyPatch):
    yield from make_env(project_copy, monkeypatch)


def make_env(project_copy, monkeypatch: pytest.MonkeyPatch):
    """The fixture app (a plain generator so other test modules can build their own `env` from it)."""
    monkeypatch.setenv(provider.KEY_ENV, FAKE_KEY)

    def refuse(self, request):  # pragma: no cover
        raise AssertionError("real network request attempted")

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", refuse)
    provider.reset_throttle()
    ops = FakeOps()
    monkeypatch.setattr(db, "insert", ops.insert)
    monkeypatch.setattr(db, "query", ops.query)
    fake, clock = FakeOpenRouter(), FakeClock(datetime.now(UTC))
    real_fetch = provider.fetch
    monkeypatch.setattr(provider, "fetch", lambda *a, **k: real_fetch(transport=fake.transport, now=clock))
    real_maybe = provider.maybe_snapshot
    monkeypatch.setattr(provider, "maybe_snapshot", lambda prefix, **k: real_maybe(prefix, now=clock, **k))
    monkeypatch.setattr(spend_router, "ledger", ledger_stub(total_runs=0.2))
    monkeypatch.setattr(spend_router, "gate_spend", gate_spend_stub())
    monkeypatch.setattr(app_module, "ROUTERS", [*app_module.ROUTERS, spend_router.router])
    settings = ConsoleSettings(repo_root=project_copy, web_dist=project_copy / "dist", audit_prefix=PREFIX,
                               datasets={"live": PREFIX, "demo": PREFIX})
    client = TestClient(app_module.create_app(settings), base_url="http://127.0.0.1")
    yield {"client": client, "ops": ops, "fake": fake, "clock": clock}
    provider.reset_throttle()


def no_key(text: str) -> None:
    assert FAKE_KEY not in text
    assert "sk-or" not in text
    assert "0" * 16 not in text


def test_get_takes_a_snapshot_and_returns_everything(env):
    r = env["client"].get("/api/spend")
    assert r.status_code == 200
    body = r.json()
    assert body["scope"] == "real OpenRouter account spend (not dataset-specific)"
    assert body["refresh"]["attempted"] and body["refresh"]["reason"] == "first" and body["refresh"]["stored"]
    assert body["ops_database"] == f"{PREFIX}ops"
    assert len(body["series"]) == 1 and body["series"][0]["ok"] and body["series"][0]["stored"]
    assert body["latest"]["usage_usd"] == 0.5 and body["latest"]["fetched_at"].endswith("Z")
    assert body["provider_limit"]["limit_usd"] == 10.0 and body["provider_limit"]["limit_reset"] == "monthly"
    assert body["provider_limit"]["limit_remaining_usd"] == 9.5
    assert body["ledger"]["total_usd"] == pytest.approx(0.2) and body["ledger"]["source"] == "analysis.metrics.spend"
    assert body["unattributed"]["usd"] == pytest.approx(0.3)
    assert "per key" in body["unattributed"]["note"] and "rotated" in body["unattributed"]["note"]
    assert body["account"]["credits_used_usd"] == 40.0 and body["account"]["used_since_first_snapshot_usd"] == 0.0
    assert body["gaps"] == []
    no_key(r.text)
    no_key(env["ops"].dump())
    assert env["ops"].rows[0]["label"] == ""


def test_ceilings_mark_spent_and_next(env):
    body = env["client"].get("/api/spend").json()
    by_key = {c["key"]: c for c in body["ceilings"]}
    assert by_key["v0"]["ceiling_usd"] == 2.0 and by_key["v0"]["ledger_spent_usd"] == pytest.approx(0.2)
    assert by_key["v0"]["relevant"] and by_key["v1"]["relevant"]  # spent, and the next one
    assert not by_key["v2-r1"]["relevant"] and not by_key["v3"]["relevant"]
    assert by_key["v2-r3"]["pooled_with"] == ["v2-r1", "v2-r3"]
    assert body["budget_error"] is None


def test_page_loads_are_throttled(env):
    client, fake, clock = env["client"], env["fake"], env["clock"]
    client.get("/api/spend")
    clock.advance(5 * 60)
    second = client.get("/api/spend").json()
    assert not second["refresh"]["attempted"] and second["refresh"]["reason"] == "fresh"
    assert len(fake.requests) == 2 and len(env["ops"].rows) == 1
    clock.advance(6 * 60)
    fake.usage, fake.credits_used = 0.75, 40.5
    third = client.get("/api/spend").json()
    assert third["refresh"]["reason"] == "stale" and len(third["series"]) == 2
    assert third["latest"]["usage_usd"] == 0.75 and third["unattributed"]["usd"] == pytest.approx(0.55)
    assert third["account"]["used_since_first_snapshot_usd"] == pytest.approx(0.5)


def test_refresh_post_and_its_limit(env):
    client, clock = env["client"], env["clock"]
    client.get("/api/spend")
    clock.advance(5)
    soon = client.post("/api/spend/refresh").json()
    assert not soon["refresh"]["attempted"] and soon["refresh"]["reason"] == "too_soon"
    clock.advance(40)
    later = client.post("/api/spend/refresh")
    assert later.status_code == 200 and later.json()["refresh"]["reason"] == "forced"
    assert len(env["ops"].rows) == 2
    no_key(later.text)


def test_refresh_refuses_cross_site_and_foreign_hosts(env):
    client = env["client"]
    assert client.post("/api/spend/refresh", headers={"Origin": "http://evil.example"}).status_code == 403
    assert client.post("/api/spend/refresh", headers={"Sec-Fetch-Site": "cross-site"}).status_code == 403
    assert client.get("/api/spend", headers={"Sec-Fetch-Site": "cross-site"}).status_code == 403
    assert client.get("/api/spend", headers={"Host": "evil.example"}).status_code == 403
    assert client.post("/api/spend/refresh", headers={"X-Forwarded-For": "10.0.0.1"}).status_code == 403
    assert env["fake"].requests == []  # none of these reached OpenRouter
    ok = client.post("/api/spend/refresh", headers={"Origin": "http://127.0.0.1", "Sec-Fetch-Site": "same-origin"})
    assert ok.status_code == 200
    assert ok.headers["X-Frame-Options"] == "DENY" and "default-src 'self'" in ok.headers["Content-Security-Policy"]
    assert ok.headers["Cache-Control"] == "no-store"


def test_network_failure_never_breaks_the_page(env):
    env["fake"].raise_exc = httpx.ConnectError(f"down, Bearer {FAKE_KEY}")
    r = env["client"].get("/api/spend")
    assert r.status_code == 200
    body = r.json()
    assert body["latest"] is None and body["unattributed"]["usd"] is None
    assert body["latest_attempt"]["ok"] is False and "could not connect" in body["latest_attempt"]["error"]
    assert "ConnectError" not in r.text  # no exception class name reaches the page
    assert env["ops"].rows[0]["ok"] is False
    assert [g["kind"] for g in body["gaps"]] == ["failed"]
    no_key(r.text)
    no_key(env["ops"].dump())


def test_missing_table_still_shows_the_fetch(env):
    env["ops"].fail = db.ChQueryError("Table tspendfake_ops.spend_snapshots does not exist. (UNKNOWN_TABLE)", 60, "UNKNOWN_TABLE")
    r = env["client"].get("/api/spend")
    assert r.status_code == 200
    body = r.json()
    assert "core.ch apply" in body["snapshots_error"]
    assert body["latest"]["usage_usd"] == 0.5 and body["series"][0]["stored"] is False


def test_unreadable_ledger_is_a_state(env, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(spend_router, "ledger", REAL_LEDGER)

    def down(prefix, fn, *args, **kwargs):
        raise db.ChUnavailable("ClickHouse is not reachable")

    monkeypatch.setattr(db, "call", down)
    r = env["client"].get("/api/spend")
    assert r.status_code == 200
    body = r.json()
    assert "could not be read" in body["ledger"]["error"] and body["ledger"]["total_usd"] is None
    assert body["latest"]["usage_usd"] == 0.5 and body["unattributed"]["usd"] is None


def test_real_ledger_reads_metrics_spend_on_the_live_dataset(env, monkeypatch: pytest.MonkeyPatch):
    seen = {}

    class FakeSpend:
        def to_dict(self):
            return {"total_runs_usd": 0.25, "total_funnel_usd": 0.05, "n_runs": 4, "by_version": {"v0": 0.25}}

    def call(prefix, fn, names, **kwargs):
        seen.update(prefix=prefix, fn=fn.__module__ + "." + fn.__name__, names=names.prefix)
        return FakeSpend()

    monkeypatch.setattr(db, "call", call)
    led = REAL_LEDGER(env["client"].app.state.settings)
    assert seen == {"prefix": PREFIX, "fn": "analysis.metrics.spend", "names": PREFIX}
    assert led["total_usd"] == pytest.approx(0.30) and led["funnel_usd"] == pytest.approx(0.05) and led["by_version"] == {"v0": 0.25}


def test_no_route_returns_the_key_with_a_failing_key(env):
    env["fake"].key_status = 401
    r = env["client"].get("/api/spend")
    assert r.status_code == 200 and "HTTP 401" in r.json()["latest_attempt"]["error"]
    no_key(r.text)
    no_key(json.dumps(env["ops"].rows, default=str))


@pytest.mark.clickhouse
def test_round_trip_through_the_real_table(ch_dataset):
    """sql/schema_spend.sql is applied by core.ch.apply_schema (the schema_*.sql glob)."""
    prefix = ch_dataset.prefix
    provider.reset_throttle()
    try:
        t = datetime(2026, 12, 1, 13, 15, 57, 828000, tzinfo=UTC)
        snap = provider.Snapshot(fetched_at=t, ok=True, usage_usd=0.25, usage_daily_usd=0.25,
                                 usage_monthly_usd=0.25, limit_usd=10.0, limit_reset="monthly",
                                 limit_remaining_usd=9.75, credits_total_usd=100.0, credits_used_usd=40.0,
                                 is_free_tier=False)
        provider.store(prefix, snap)
        provider.store(prefix, provider.Snapshot(fetched_at=t.replace(minute=30), error="key endpoint: ConnectError"))
        rows = provider.read_series(prefix)
        assert [r["fetched_at"] for r in rows] == ["2026-12-01T13:15:57.828Z", "2026-12-01T13:30:57.828Z"]
        assert rows[0]["ok"] is True and rows[0]["usage_usd"] == pytest.approx(0.25) and rows[0]["limit_usd"] == 10.0
        assert rows[1]["ok"] is False and rows[1]["usage_usd"] is None and rows[1]["is_free_tier"] is None
        assert provider.latest_attempt_ms(prefix) == int(t.replace(minute=30).timestamp() * 1000)
    finally:
        db.POOL.close()
