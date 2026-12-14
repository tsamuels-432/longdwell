"""console/api/spend.py: the OpenRouter usage source, redaction, throttle, gaps and arithmetic.

Every OpenRouter call is answered by httpx.MockTransport; no test reaches the network (a guard
fixture makes any real HTTP transport fail) or the live ops database (db is faked).
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime

import httpx
import pytest

from console.api import db
from console.api import spend as provider
from tests.console.spend_fakes import FAKE_KEY, MASKED_LABEL, FakeClock, FakeOpenRouter, FakeOps


@pytest.fixture(autouse=True)
def _no_network_no_real_key(monkeypatch: pytest.MonkeyPatch):
    """The fake key is the environment's key (set first, so .env never overrides it), and any real
    HTTP transport fails the test."""
    monkeypatch.setenv(provider.KEY_ENV, FAKE_KEY)

    def refuse(self, request):  # pragma: no cover - only reached if a test forgot its transport
        raise AssertionError(f"real network request attempted: {request.method} {request.url.host}")

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", refuse)
    provider.reset_throttle()
    yield
    provider.reset_throttle()


@pytest.fixture()
def ops(monkeypatch: pytest.MonkeyPatch) -> FakeOps:
    fake = FakeOps()
    monkeypatch.setattr(db, "insert", fake.insert)
    monkeypatch.setattr(db, "query", fake.query)
    return fake


def fetch_with(fake: FakeOpenRouter, clock: FakeClock | None = None, key: str | None = FAKE_KEY):
    return provider.fetch(key, transport=fake.transport, now=clock)


# ------------------------------------------------------------------------------------- fetching


def test_fetch_reads_the_two_free_endpoints_and_their_fields():
    fake = FakeOpenRouter()
    snap = fetch_with(fake)
    assert snap.ok and snap.error == ""
    assert fake.paths == ["/api/v1/key", "/api/v1/credits"]
    assert all(r.method == "GET" and r.url.host == "openrouter.ai" for r in fake.requests)
    assert all(r.headers["authorization"] == f"Bearer {FAKE_KEY}" for r in fake.requests)
    assert snap.usage_usd == 0.5 and snap.usage_daily_usd == 0.1 and snap.usage_monthly_usd == 0.5
    assert snap.limit_usd == 10.0 and snap.limit_reset == "monthly" and snap.limit_remaining_usd == 9.5
    assert snap.credits_total_usd == 100.0 and snap.credits_used_usd == 40.0
    assert snap.is_free_tier is False
    assert snap.label == ""  # OpenRouter's label is a masked copy of the key: never kept
    assert snap.fetched_at.tzinfo is not None and snap.fetched_at.utcoffset().total_seconds() == 0


def test_no_completion_endpoint_is_ever_called():
    fake = FakeOpenRouter()
    fetch_with(fake)
    assert not any("chat" in p or "completion" in p for p in fake.paths)
    assert provider.KEY_URL.endswith("/api/v1/key") and provider.CREDITS_URL.endswith("/api/v1/credits")


def test_missing_key_is_a_failed_row_without_any_request(monkeypatch: pytest.MonkeyPatch):
    fake = FakeOpenRouter()
    snap = fetch_with(fake, key="")
    assert not snap.ok and provider.KEY_ENV in snap.error
    assert fake.requests == []


def test_http_error_body_echoing_the_key_is_redacted():
    fake = FakeOpenRouter(key_status=401)
    snap = fetch_with(fake)
    assert not snap.ok
    assert "HTTP 401" in snap.error
    assert FAKE_KEY not in snap.error and "sk-or" not in snap.error and "0" * 16 not in snap.error
    assert snap.usage_usd is None


def test_network_failure_is_a_failed_row_redacted():
    fake = FakeOpenRouter(raise_exc=httpx.ConnectError(f"connect failed for Bearer {FAKE_KEY}"))
    snap = fetch_with(fake)
    assert not snap.ok and "could not connect" in snap.error and "ConnectError" not in snap.error
    assert FAKE_KEY not in snap.error and "sk-or" not in snap.error


def test_credits_refused_keeps_the_key_figures():
    snap = fetch_with(FakeOpenRouter(credits_status=403))
    assert snap.ok and snap.usage_usd == 0.5
    assert snap.credits_total_usd is None and snap.credits_used_usd is None
    assert "credits endpoint: HTTP 403" in snap.error


def test_malformed_key_answer_is_not_ok():
    snap = fetch_with(FakeOpenRouter(key_body={"data": {"usage": "lots", "limit": True}}))
    assert not snap.ok and snap.usage_usd is None and snap.limit_usd is None


def test_nothing_secret_in_logs(caplog: pytest.LogCaptureFixture, ops: FakeOps):
    caplog.set_level(logging.DEBUG)
    clock = FakeClock()
    provider.maybe_snapshot("t_", fetcher=lambda: fetch_with(FakeOpenRouter(), clock), now=clock)
    provider.fetch(FAKE_KEY, transport=FakeOpenRouter(key_status=401).transport)
    provider.fetch(FAKE_KEY, transport=FakeOpenRouter(raise_exc=httpx.ReadTimeout(FAKE_KEY)).transport)
    assert FAKE_KEY not in caplog.text and "0" * 16 not in caplog.text
    assert FAKE_KEY not in ops.dump() and "sk-or" not in ops.dump()


def test_cli_prints_figures_and_never_the_key(ops: FakeOps, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]):
    fake = FakeOpenRouter()
    real_fetch = provider.fetch
    monkeypatch.setattr(provider, "fetch", lambda *a, **k: real_fetch(transport=fake.transport))
    assert provider.main(["snapshot", "--prefix", "t_"]) == 0
    out = capsys.readouterr().out
    assert "key usage $0.500000" in out and "limit $10.00 monthly" in out and "stored in t_ops.spend_snapshots" in out
    assert FAKE_KEY not in out and "sk-or" not in out
    assert len(ops.rows) == 1 and ops.rows[0]["ok"] is True
    assert provider.main(["snapshot", "--prefix", "t_", "--if-stale"]) == 0  # within 10 minutes: no second fetch
    assert len(fake.requests) == 2 and len(ops.rows) == 1


# ------------------------------------------------------------------------------------ redaction


def test_redact():
    text = f"Authorization: Bearer {FAKE_KEY} and again {FAKE_KEY} and sk-or-v1-abc...xyz"
    out = provider.redact(text, FAKE_KEY)
    assert FAKE_KEY not in out and "sk-or" not in out and "abc...xyz" not in out
    assert provider.redact("task-abcdef failed", FAKE_KEY) == "task-abcdef failed"
    assert len(provider.redact("x" * 1000)) == provider.MAX_ERROR_CHARS


def test_safe_label():
    assert provider.safe_label(MASKED_LABEL, FAKE_KEY) == ""
    assert provider.safe_label("sk-or-v1-a1b...c2d", "") == ""
    assert provider.safe_label(FAKE_KEY[9:20], FAKE_KEY) == ""  # any overlap with the key
    assert provider.safe_label("console", FAKE_KEY) == "console"
    assert provider.safe_label(None, FAKE_KEY) == ""


# ------------------------------------------------------------------------------------- throttle


def test_throttle_fresh_stale_and_forced(ops: FakeOps):
    fake, clock = FakeOpenRouter(), FakeClock()
    fetcher = lambda: fetch_with(fake, clock)  # noqa: E731
    first = provider.maybe_snapshot("t_", fetcher=fetcher, now=clock)
    assert first.attempted and first.reason == "first" and first.stored and len(ops.rows) == 1

    clock.advance(9 * 60)
    fresh = provider.maybe_snapshot("t_", fetcher=fetcher, now=clock)
    assert not fresh.attempted and fresh.reason == "fresh" and len(ops.rows) == 1
    assert fresh.next_allowed_in_s == pytest.approx(60)

    clock.advance(61)
    stale = provider.maybe_snapshot("t_", fetcher=fetcher, now=clock)
    assert stale.attempted and stale.reason == "stale" and len(ops.rows) == 2

    clock.advance(10)
    too_soon = provider.maybe_snapshot("t_", force=True, fetcher=fetcher, now=clock)
    assert not too_soon.attempted and too_soon.reason == "too_soon" and len(ops.rows) == 2

    clock.advance(25)
    forced = provider.maybe_snapshot("t_", force=True, fetcher=fetcher, now=clock)
    assert forced.attempted and forced.reason == "forced" and len(ops.rows) == 3
    assert len(fake.requests) == 6  # three fetches, two GETs each


def test_failed_fetch_is_stored_as_ok_false_and_throttles_too(ops: FakeOps):
    clock = FakeClock()
    fake = FakeOpenRouter(raise_exc=httpx.ConnectError("no route"))
    r = provider.maybe_snapshot("t_", fetcher=lambda: fetch_with(fake, clock), now=clock)
    assert r.attempted and r.stored and r.snapshot is not None and not r.snapshot.ok
    assert ops.rows[0]["ok"] is False and "could not connect" in ops.rows[0]["error"] and ops.rows[0]["usage_usd"] is None
    clock.advance(60)
    again = provider.maybe_snapshot("t_", fetcher=lambda: fetch_with(fake, clock), now=clock)
    assert not again.attempted  # a down network is not retried on every page load


def test_store_failure_is_reported_and_remembered_in_process(ops: FakeOps):
    ops.fail = db.ChQueryError("Table t_ops.spend_snapshots does not exist. (UNKNOWN_TABLE)", 60, "UNKNOWN_TABLE")
    fake, clock = FakeOpenRouter(), FakeClock()
    r = provider.maybe_snapshot("t_", fetcher=lambda: fetch_with(fake, clock), now=clock)
    assert r.attempted and not r.stored and "core.ch apply" in (r.store_error or "")
    assert r.snapshot is not None and r.snapshot.ok
    clock.advance(120)
    again = provider.maybe_snapshot("t_", fetcher=lambda: fetch_with(fake, clock), now=clock)
    assert not again.attempted and len(fake.requests) == 2  # the in-process memory throttles


# ----------------------------------------------------------------------------- gaps, arithmetic


def _row(ts: str, ok: bool = True, usage: float | None = 0.1, error: str = "") -> dict:
    return {"fetched_at": ts, "ok": ok, "usage_usd": usage if ok else None, "error": error}


def test_gaps_notes_breaks_failures_and_rotations():
    series = [
        _row("2026-12-01T10:00:00.000Z", usage=0.10),
        _row("2026-12-01T10:10:00.000Z", usage=0.11),
        _row("2026-12-01T16:10:00.000Z", usage=0.12),                    # 6 h later: a gap
        _row("2026-12-01T16:20:00.000Z", ok=False, error="key endpoint: ConnectError"),
        _row("2026-12-01T16:30:00.000Z", ok=False, error="key endpoint: ReadTimeout"),
        _row("2026-12-01T16:40:00.000Z", usage=0.01),                    # fell: a rotated key
    ]
    notes = provider.gaps(series)
    kinds = [n["kind"] for n in notes]
    assert kinds == ["gap", "failed", "usage_drop"]
    assert "6.0 h" in notes[0]["note"]
    # the page's own time format, not raw ISO with milliseconds (QC FF-09)
    assert "(2026-12-01 10:10:00Z to 2026-12-01 16:10:00Z)" in notes[0]["note"]
    assert "from 2026-12-01 16:20:00Z to 2026-12-01 16:30:00Z" in notes[1]["note"]
    assert not any(".000Z" in n["note"] or "T1" in n["note"] for n in notes)
    assert notes[1]["count"] == 2 and "ReadTimeout" in notes[1]["note"]
    assert "rotated" in notes[2]["note"] and "per key" in notes[2]["note"]
    assert all(isinstance(n["note"], str) and "\n" not in n["note"] for n in notes)
    assert provider.gaps([]) == [] and provider.gaps(series[:2]) == []


def test_unattributed_arithmetic():
    assert provider.unattributed(0.5, 0.2) == pytest.approx(0.3)
    assert provider.unattributed(0.25, 0.0) == pytest.approx(0.25)
    assert provider.unattributed(0.1, 0.4) == pytest.approx(-0.3)  # ledger spend on an old key
    assert provider.unattributed(None, 0.2) is None and provider.unattributed(0.5, None) is None


def test_snapshot_row_matches_columns_and_is_aware_utc():
    snap = provider.Snapshot(fetched_at=datetime(2026, 12, 1, 13, 15, 57, 828000, tzinfo=UTC), ok=True, usage_usd=0.1)
    assert len(snap.row()) == len(provider.COLUMNS)
    assert snap.to_dict()["fetched_at"] == "2026-12-01T13:15:57.828Z"
