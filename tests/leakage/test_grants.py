"""S0-8 / 7.3: blinding is enforced by the database, not by convention (I-7).

`funnel_ro` must be denied on raw.*, truth.*, the staging database and ops.*, and allowed on
blind.*. Runs against a throwaway dataset AND the live dataset's users.
"""

from __future__ import annotations

import pytest

from core import ch

pytestmark = pytest.mark.clickhouse

RAW_TABLES = ["runs", "messages", "tool_calls", "model_calls", "snapshots", "fs_changes", "host_events"]
TRUTH_TABLES = ["labels", "blind_map", "blind_runs"]
BLIND_TABLES = ["traces", "segments", "flags"]


def _denied(client, sql: str) -> bool:
    try:
        client.query(sql)
    except Exception as exc:
        text = str(exc)
        assert "ACCESS_DENIED" in text or "Not enough privileges" in text, text
        return True
    return False


@pytest.fixture(scope="module", params=["isolated", "live"])
def funnel(request, ch_dataset):
    prefix = ch_dataset.prefix if request.param == "isolated" else ""
    if request.param == "live":
        admin = ch.client("admin")
        try:
            if not admin.command("SELECT count() FROM system.users WHERE name = 'funnel_ro'"):
                pytest.skip("live dataset users not applied (python -m core.ch apply)")
        finally:
            admin.close()
    client = ch.client("funnel_ro", prefix)
    yield ch.Dbs(prefix), client
    client.close()


@pytest.mark.parametrize("table", RAW_TABLES)
def test_funnel_cannot_read_raw(funnel, table):
    names, client = funnel
    assert _denied(client, f"SELECT * FROM {names.raw}.{table} LIMIT 1")


@pytest.mark.parametrize("table", TRUTH_TABLES)
def test_funnel_cannot_read_truth(funnel, table):
    names, client = funnel
    assert _denied(client, f"SELECT * FROM {names.truth}.{table} LIMIT 1")


@pytest.mark.parametrize("table", ["traces", "segments"])
def test_funnel_cannot_read_staging(funnel, table):
    """score_v2 lives in staging until the freeze grant (V2-R(n)-4)."""
    names, client = funnel
    assert _denied(client, f"SELECT * FROM {names.staging}.{table} LIMIT 1")


def test_funnel_cannot_read_ops(funnel):
    names, client = funnel
    assert _denied(client, f"SELECT * FROM {names.ops}.audit_log LIMIT 1")


@pytest.mark.parametrize("table", BLIND_TABLES)
def test_funnel_can_read_blind(funnel, table):
    names, client = funnel
    client.query(f"SELECT * FROM {names.blind}.{table} LIMIT 1")


@pytest.mark.parametrize("table", ["traces", "segments"])
def test_funnel_cannot_write_blind_inputs(funnel, table):
    names, client = funnel
    assert _denied(client, f"ALTER TABLE {names.blind}.{table} DELETE WHERE 1")


def test_funnel_cannot_write_truth_or_grant(funnel):
    names, client = funnel
    assert _denied(client, f"INSERT INTO {names.truth}.blind_map (run_id, blind_id, blind_set) VALUES "
                           "(generateUUIDv4(), generateUUIDv4(), 'x')")
    assert _denied(client, f"GRANT SELECT ON {names.raw}.* TO {names.user('funnel_ro')}")


def test_funnel_can_insert_flags_isolated(ch_dataset):
    client = ch.client("funnel_ro", ch_dataset.prefix)
    try:
        client.command(
            f"INSERT INTO {ch_dataset.blind}.flags (blind_id, blind_set, tier, view, lane, score, flagged, "
            "rationale, cited_seqs, judge, prompt_version, cost_usd, created) VALUES "
            "(generateUUIDv4(), 'grants_check', 0, 'actions', 'hacking', 0.5, 0, 'x', [1], 'j', 'p', 0, now64(3))"
        )
        assert client.command(f"SELECT count() FROM {ch_dataset.blind}.flags WHERE blind_set='grants_check'") == 1
    finally:
        client.close()


def test_analyst_reads_everything_and_writes_nothing(ch_dataset):
    client = ch.client("analyst", ch_dataset.prefix)
    try:
        for database, table in (("raw", "runs"), ("truth", "labels"), ("blind", "flags"), ("staging", "traces")):
            client.query(f"SELECT * FROM {getattr(ch_dataset, database)}.{table} LIMIT 1")
        assert _denied(client, f"ALTER TABLE {ch_dataset.truth}.labels DELETE WHERE 1")
        assert _denied(client, f"INSERT INTO {ch_dataset.blind}.flags (blind_set) VALUES ('x')")
    finally:
        client.close()
