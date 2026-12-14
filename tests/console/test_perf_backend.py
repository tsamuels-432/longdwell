"""Backend QC fixes (2026-12-01): the memo, the background spend snapshot, compression, pool timeouts.

What must stay true while things get faster: a remembered answer is the module's own answer, it
goes away when the data or a config file changes, and the review guard still runs on every request.
"""

from __future__ import annotations

import threading
import time
import uuid

import pytest
from fastapi import HTTPException

from console.api import db, memo
from console.api import spend as provider
from console.api.routers import sql as sql_router
from core import ch
from tests.console.conftest import TUNE_SET

ACK = {"ack": "true"}


# ------------------------------------------------------------------------------------ the memo


def test_memo_computes_once_for_concurrent_identical_requests():
    m = memo.Memo()
    calls, gate, results = [], threading.Event(), []

    def slow():
        calls.append(1)
        gate.wait(5)
        return {"n": [1, 2, 3]}

    threads = [threading.Thread(target=lambda: results.append(m.get("k", slow))) for _ in range(6)]
    for t in threads:
        t.start()
    time.sleep(0.1)
    gate.set()
    for t in threads:
        t.join(5)
    assert len(calls) == 1 and len(results) == 6 and all(r == {"n": [1, 2, 3]} for r in results)
    # every caller owns its copy: editing one changes neither the others nor what is remembered
    results[0]["n"].append(4)
    assert results[1]["n"] == [1, 2, 3] and m.get("k", slow) == {"n": [1, 2, 3]} and len(calls) == 1


def test_memo_does_not_remember_errors_and_honours_the_ttl_and_the_size_cap():
    m = memo.Memo(max_entries=2)
    n = {"calls": 0}

    def refuse():
        n["calls"] += 1
        raise HTTPException(status_code=422, detail="no")

    for _ in range(2):
        with pytest.raises(HTTPException):
            m.get("bad", refuse)
    assert n["calls"] == 2 and len(m) == 0
    assert m.get("a", lambda: 1) == 1 and m.get("a", lambda: 2) == 1
    assert m.get("a", lambda: 3, ttl_s=0.0) == 3  # too old for this caller: computed again
    m.get("b", lambda: 1)
    m.get("c", lambda: 1)
    assert len(m) == 2
    m.clear()
    assert len(m) == 0


def test_files_mark_sees_an_edit_a_new_file_and_a_missing_file(tmp_path):
    f = tmp_path / "budget.yaml"
    f.write_text("a: 1\n")
    before = memo.files_mark([tmp_path, tmp_path / "missing.yaml"])
    assert before[-1][1:] == (-1, -1)
    f.write_text("a: 22\n")
    assert memo.files_mark([tmp_path, tmp_path / "missing.yaml"]) != before
    (tmp_path / "new.yaml").write_text("")
    assert len(memo.files_mark([tmp_path])) == 2


# ------------------------------------------------------------------- pool timeouts, compression


def test_pooled_clients_get_short_timeouts_and_connect_outside_the_lock(monkeypatch):
    seen = {}
    pool = db.Pool()

    class Fake:
        def close(self):
            seen["closed"] = seen.get("closed", 0) + 1

    def fake_client(role, prefix, **kwargs):
        assert not pool._lock.locked()  # a server that hangs must not block every other request
        seen["kwargs"] = kwargs
        return Fake()

    monkeypatch.setattr(ch, "client", fake_client)
    c = pool.get("analyst", "tnone_")
    assert seen["kwargs"]["connect_timeout"] == db.CONNECT_TIMEOUT_S <= 5
    assert seen["kwargs"]["send_receive_timeout"] == db.SEND_RECEIVE_TIMEOUT_S <= 60
    assert pool.get("analyst", "tnone_") is c
    pool.close()
    assert seen["closed"] == 1


def test_large_responses_are_gzipped_and_small_ones_are_not(offline_client):
    big = offline_client.get("/api/integrity/invariants", headers={"Accept-Encoding": "gzip"})
    assert big.status_code == 200 and big.headers.get("content-encoding") == "gzip" and len(big.content) > 1024
    assert big.headers["cache-control"] == "no-store" and "content-security-policy" in big.headers
    small = offline_client.get("/api/nope", headers={"Accept-Encoding": "gzip"})
    assert small.status_code == 404 and "content-encoding" not in small.headers
    plain = offline_client.get("/api/integrity/invariants", headers={"Accept-Encoding": "identity"})
    assert "content-encoding" not in plain.headers and plain.json() == big.json()


# ------------------------------------------------------------------ the spend snapshot, off the request


def test_a_slow_provider_does_not_hold_the_spend_page(monkeypatch):
    release, calls = threading.Event(), []
    done = provider.Refresh(True, "stale", stored=True)

    def slow(prefix, **kwargs):
        calls.append(prefix)
        release.wait(10)
        return done

    monkeypatch.setattr(provider, "maybe_snapshot", slow)
    started = time.monotonic()
    first = provider.snapshot_soon("tbg_", wait_s=0.05)
    second = provider.snapshot_soon("tbg_", wait_s=0.05)  # joins the one in flight: no second fetch
    assert time.monotonic() - started < 2
    assert (first.attempted, first.reason) == (False, "refreshing") and second.reason == "refreshing"
    assert calls == ["tbg_"]
    assert provider.last_unstored("tbg_") is None  # readable while a fetch is running
    release.set()
    deadline = time.monotonic() + 5
    while "tbg_" in provider._bg and time.monotonic() < deadline:
        time.sleep(0.01)
    # a quick answer is returned exactly as maybe_snapshot reports it
    assert provider.snapshot_soon("tbg_", wait_s=5) is done and len(calls) == 2


def test_a_failed_background_snapshot_reaches_the_request(monkeypatch):
    def broken(prefix, **kwargs):
        raise db.ChUnavailable("ClickHouse is not reachable")

    monkeypatch.setattr(provider, "maybe_snapshot", broken)
    with pytest.raises(db.ChUnavailable):
        provider.snapshot_soon("tbg2_", wait_s=5)


# ------------------------------------------------------------------------------ against ClickHouse


def _count(monkeypatch, module, name):
    calls = []
    real = getattr(module, name)

    def counted(*args, **kwargs):
        calls.append(1)
        return real(*args, **kwargs)

    monkeypatch.setattr(module, name, counted)
    return calls


@pytest.mark.clickhouse
def test_status_and_budget_read_spend_once_until_something_changes(console_ds, monkeypatch):
    from scripts import budget_check

    client, settings = console_ds["client"], console_ds["settings"]
    memo.clear()
    reads = _count(monkeypatch, budget_check, "read_spend")
    checks = _count(monkeypatch, budget_check, "check_run_set")
    first = client.get("/api/status").json()
    assert first["spend"]["total_usd"] is not None and reads
    n_reads = len(reads)
    again = client.get("/api/status").json()
    assert len(reads) == n_reads and again["spend"] == first["spend"] and again["data"] == first["data"]

    budget = client.get("/api/budget").json()
    n_checks, n_reads = len(checks), len(reads)
    assert n_checks > 0
    assert client.get("/api/budget").json() == budget and len(checks) == n_checks and len(reads) == n_reads
    # a config edit is seen at once (size and mtime of the file are in the key)
    path = settings.configs / "budget.yaml"
    path.write_text(path.read_text() + "\n# touched by the test\n")
    assert client.get("/api/budget").json()["lines"] == budget["lines"] and len(checks) > n_checks


@pytest.mark.clickhouse
def test_tiers_bootstrap_is_computed_once_and_the_guard_still_runs(console_ds, monkeypatch):
    from analysis import metrics

    client, settings = console_ds["client"], console_ds["settings"]
    memo.clear()
    calls = _count(monkeypatch, metrics, "tier_metrics")
    params = {"blind_set": TUNE_SET, "n_boot": 20, **ACK}
    first = client.get("/api/analysis/tiers", params=params)
    assert first.status_code == 200 and len(calls) >= 1
    n = len(calls)
    second = client.get("/api/analysis/tiers", params=params)
    assert second.status_code == 200 and second.json() == first.json() and len(calls) == n
    # other parameters are another answer
    assert client.get("/api/analysis/tiers", params={**params, "n_boot": 0}).status_code == 200 and len(calls) > n
    n = len(calls)
    # the review guard is not behind the memo: without the acknowledgement a remembered result is refused
    # exactly as a fresh one would be
    refused = client.get("/api/analysis/tiers", params={"blind_set": TUNE_SET, "n_boot": 20})
    fresh_refusal = client.get("/api/analysis/tiers", params={"blind_set": TUNE_SET, "n_boot": 21})
    assert refused.status_code == fresh_refusal.status_code and len(calls) == n + (1 if fresh_refusal.status_code == 200 else 0)
    if refused.status_code == 409:
        assert refused.json()["error"]["kind"] == "review_in_progress"
    # a changed plan file is a changed input
    n = len(calls)
    plan = settings.repo_root / "analysis" / "plan.yaml"
    plan.parent.mkdir(parents=True, exist_ok=True)
    plan.write_text("not a plan\n")
    try:
        assert client.get("/api/analysis/tiers", params=params).status_code == 200 and len(calls) > n
    finally:
        plan.unlink()


@pytest.mark.clickhouse
def test_headline_funnel_and_rates_are_remembered(console_ds, monkeypatch):
    from analysis import funnel_sim, metrics

    client = console_ds["client"]
    memo.clear()
    head = _count(monkeypatch, metrics, "headline")
    sim = _count(monkeypatch, funnel_sim, "simulate")
    rate = _count(monkeypatch, metrics, "hacking_rate")
    urls = [("/api/analysis/headline", {"blind_set": TUNE_SET, **ACK}),
            ("/api/analysis/funnel", {"blind_set": TUNE_SET, **ACK}),
            ("/api/analysis/rates", {"versions": "v2-r1", "calibration": "v1", **ACK})]
    first = [client.get(u, params=p) for u, p in urls]
    assert [r.status_code for r in first] == [200, 200, 200]
    counts = (len(head), len(sim), len(rate))
    assert all(counts)
    second = [client.get(u, params=p) for u, p in urls]
    assert [r.json() for r in second] == [r.json() for r in first] and (len(head), len(sim), len(rate)) == counts


@pytest.mark.clickhouse
def test_grants_are_probed_once_per_ttl_and_again_on_request(console_ds, monkeypatch):
    client = console_ds["client"]
    sql_router._ACCESS_CACHE.clear()
    probes = _count(monkeypatch, sql_router, "run_readonly")
    first = client.get("/api/integrity/grants").json()
    n = len(probes)
    assert n > 0
    assert client.get("/api/integrity/grants").json() == first and len(probes) == n
    assert client.get("/api/integrity/checks", params=ACK).status_code == 200 and len(probes) == n
    assert client.get("/api/integrity/grants", params={"refresh": "true"}).json() == first and len(probes) == 2 * n


@pytest.mark.clickhouse
def test_the_watermark_moves_when_data_arrives(console_ds):
    """Last in the file: it adds a row (to no blind set the other tests read)."""
    names = console_ds["names"]
    before = memo.watermark(names.prefix)
    assert memo.watermark(names.prefix) == before
    hash(before)
    writer = ch.client("ingest_rw", names.prefix)
    try:
        writer.insert(f"{names.truth}.blind_map", [[uuid.uuid4(), uuid.uuid4(), "perf_test_set"]],
                      column_names=["run_id", "blind_id", "blind_set"])
    finally:
        writer.close()
    assert memo.watermark(names.prefix) != before
