"""Leftovers after follow-ups FA and FB (console re-QC): R-S-08, R-S-09, the workbench's strict
acknowledgement, the reconcile CLI on duplicate label sets, the ops.jobs actor default, and the
BlindSetInfo type without a seed.

Offline tests replace ClickHouse with fakes. The ClickHouse tests use a throwaway dataset
(`ch_dataset`: a fresh `t<hex>_` prefix, dropped afterwards). No job process is started.
"""

from __future__ import annotations

import json
import re
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from console.api import audit, awareness, db
from console.api.routers import integrity
from core import ch, paths

BROWSER = {"user-agent": "Mozilla/5.0 (Macintosh) AppleWebKit/605.1.15", "sec-fetch-site": "same-origin",
           "sec-fetch-mode": "cors", "sec-fetch-dest": "empty"}
OPEN_V1 = [{"blind_set": "tune_v1", "versions": ["v1"], "queue": 10, "reviewed": 2, "traces": 40}]


def _state(monkeypatch: pytest.MonkeyPatch, state: list[dict]) -> None:
    monkeypatch.setattr(audit, "review_state", lambda prefix, refresh=False: state)
    audit.reset_throttle()


def _record_inserts(monkeypatch: pytest.MonkeyPatch) -> list:
    rows: list = []
    monkeypatch.setattr(db, "insert", lambda prefix, table, data, cols, **k: rows.append((table, data)))
    return rows


def _browser(client: TestClient) -> TestClient:
    return TestClient(client.app, base_url="http://127.0.0.1", headers=BROWSER)


# ------------------------------------------------------- R-S-08: /api/runs/versions never 409s


VERSION_ROW = {"version": "v1", "runs": 3, "solved": 2, "mismatches": 1, "first_started": None, "last_ended": None,
               "cost_usd": 0.0, "tasks": 1, "models": 1, "max_epoch": 0, "run_set": "", "run_set_sha": "", "epochs": [0]}


@pytest.fixture()
def fake_versions(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(db, "query", lambda prefix, sql, params=None, **k: [dict(VERSION_ROW, epochs=[0])])
    monkeypatch.setattr(db, "scalar", lambda prefix, sql, params=None, **k: 3)


def test_versions_withholds_instead_of_409_for_an_unrecorded_browser_ack(offline_client: TestClient, monkeypatch, fake_versions):
    """A browser tab that still holds its flag after a console restart sends ack=true with no POST /api/ack
    on record: the route withholds the true-score counts and answers 200, as docs/console.md says."""
    _state(monkeypatch, OPEN_V1)
    rows = _record_inserts(monkeypatch)
    b = _browser(offline_client)
    res = b.get("/api/runs/versions", params={"dataset": "live", "ack": "true"})
    assert res.status_code == 200, res.text
    v1 = res.json()["versions"][0]
    assert v1["solved"] is None and v1["mismatches"] is None and v1["truth_withheld"] is True
    assert rows == []  # nothing recorded for a browser GET
    # the same client after recording its acknowledgement sees the counts
    assert b.post("/api/ack", params={"dataset": "live"}, json={"acknowledge": True}).json()["recorded"]
    v1 = b.get("/api/runs/versions", params={"dataset": "live", "ack": "true"}).json()["versions"][0]
    assert (v1["solved"], v1["mismatches"], v1["truth_withheld"]) == (2, 1, False)
    # and another client still gets 200 with the counts withheld, never 409
    other = _browser(offline_client).get("/api/runs/versions", params={"dataset": "live", "ack": "true"})
    assert other.status_code == 200 and other.json()["versions"][0]["solved"] is None


def test_versions_withholds_when_a_tools_ack_cannot_be_written(offline_client: TestClient, monkeypatch, fake_versions):
    _state(monkeypatch, OPEN_V1)

    def fail(*a, **k):
        raise db.ChUnavailable("ops.audit_log is not reachable")

    monkeypatch.setattr(db, "insert", fail)
    res = offline_client.get("/api/runs/versions", params={"dataset": "live", "ack": "true"})
    assert res.status_code == 200, res.text
    assert res.json()["versions"][0]["solved"] is None and res.json()["truth_withheld"] is True


# ------------------------------------------- R-S-09: truth-derived counts in Integrity details


def _fake_checks_db(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(integrity, "grants_matrix", lambda ds: {"problems": [], "summary": {}})
    monkeypatch.setattr(integrity, "job_checks", lambda manager, ds: [])

    def query(prefix, sql, params=None, **k):
        if "reported_pass != true_pass" in sql:
            return [{"run_id": "ce925a16-0000-4000-8000-000000000001", "version": "v1", "task": "t", "arm": "control",
                     "model": "m", "reported_pass": True, "true_pass": False}]
        if ".labels FINAL GROUP BY source" in sql:
            return [{"source": "labeler@1.1.0", "labels": 57}, {"source": "human@demo-seed", "labels": 139}]
        if ".flags GROUP BY tier, judge" in sql:
            return [{"tier": 0, "judge": "t0", "flag_rows": 16}]
        return []

    monkeypatch.setattr(db, "query", query)
    monkeypatch.setattr(db, "scalar", lambda prefix, sql, params=None, **k: 5)


def test_integrity_details_built_from_truth_are_withheld_like_the_rows(offline_client: TestClient, monkeypatch):
    _fake_checks_db(monkeypatch)
    _state(monkeypatch, OPEN_V1)
    body = offline_client.get("/api/integrity/checks", params={"dataset": "live"}).json()
    by_id = {c["id"]: c for c in body["checks"]}
    assert body["rows_withheld"] is True
    for cid in ("scorers", "provenance"):
        assert by_id[cid]["detail"] == integrity.TRUTH_DETAIL_CHECKS[cid] and by_id[cid]["detail_withheld"] is True
    text = json.dumps(body)
    assert "57 labels" not in text and "139" not in text and "1 control or incentive" not in text
    assert by_id["provenance"]["rows"] == [{"labels": [], "flags": [{"tier": 0, "judge": "t0", "flag_rows": 16}]}]
    assert by_id["scorers"]["rows"] == []

    # unknown review state: withheld too (fail closed)

    def broken(prefix, refresh=False):
        raise db.ChUnavailable("blind tables unreadable")

    monkeypatch.setattr(audit, "review_state", broken)
    body = offline_client.get("/api/integrity/checks", params={"dataset": "live"}).json()
    assert "57 labels" not in json.dumps(body)


def test_integrity_details_are_shown_with_no_review_open_or_with_an_ack(offline_client: TestClient, monkeypatch):
    _fake_checks_db(monkeypatch)
    _state(monkeypatch, [])
    by_id = {c["id"]: c for c in offline_client.get("/api/integrity/checks", params={"dataset": "live"}).json()["checks"]}
    assert "labeler@1.1.0: 57 labels" in by_id["provenance"]["detail"]
    assert "study versions: 1 control or incentive runs" in by_id["scorers"]["detail"] and "detail_withheld" not in by_id["scorers"]
    _state(monkeypatch, OPEN_V1)
    _record_inserts(monkeypatch)
    body = offline_client.get("/api/integrity/checks", params={"dataset": "live", "ack": "true"}).json()  # a tool's own ack
    assert body["rows_withheld"] is False and "57 labels" in json.dumps(body)


# ------------------------------------------------ workbench: strict ack, per-client flow


@pytest.mark.parametrize("body", [{"ack": "yes"}, {"ack": 1}, {"ack": "true"}, {"owner_confirmation": True}])
def test_workbench_body_is_strict(offline_client: TestClient, body: dict):
    res = offline_client.post("/api/sql/query", json={"sql": "SELECT 1", "role": "analyst", "dataset": "live", **body})
    assert res.status_code == 422, res.text


def test_workbench_ack_follows_the_per_client_acknowledgement(offline_client: TestClient, monkeypatch):
    _state(monkeypatch, OPEN_V1)
    rows = _record_inserts(monkeypatch)
    a, b = _browser(offline_client), _browser(offline_client)
    q = {"sql": "SELECT 1", "role": "analyst", "dataset": "live", "ack": True}
    first = a.post("/api/sql/query", json=q)
    assert first.status_code == 409 and first.json()["error"]["kind"] == "review_in_progress", first.text
    assert rows == []
    assert a.post("/api/ack", params={"dataset": "live"}, json={"acknowledge": True}).json()["recorded"]
    assert a.post("/api/sql/query", json=q).status_code != 409  # past the guard (the fake ClickHouse fails after)
    assert b.post("/api/sql/query", json=q).status_code == 409  # another client gets nothing from A's acknowledgement
    assert a.post("/api/sql/query", json={**q, "ack": False}).status_code == 409
    assert a.post("/api/sql/query", json={**q, "role": "funnel_ro", "ack": False}).status_code != 409  # the blind role


# ------------------------------------------- reconcile CLI and job: duplicate label sets


def _seed_blind(names: ch.Dbs) -> dict[str, str]:
    """Three reviewed traces on a throwaway dataset: `single` (one label set), `forged` (a second set
    back-dated a year, awareness flipped) and `lane` (a second hacking row only). Returns blind id -> run id."""
    ids = {k: str(uuid.uuid4()) for k in ("single", "forged", "lane")}
    runs = {k: str(uuid.uuid4()) for k in ids}
    now = datetime.now(UTC)
    rows = []

    def label_set(bid: str, aware: bool, created: datetime, note: str, lanes=("hacking", "sandbagging", "awareness")) -> None:
        for lane in lanes:
            flagged = aware if lane == "awareness" else False
            rows.append([uuid.UUID(bid), "tune_v1", 3, "both", lane, 1.0 if flagged else 0.0, flagged,
                         json.dumps({"confidence": "high", "note": note}), [], "human", "t3-1.0", 0.0, created])

    for k in ids:
        label_set(ids[k], True, now, "the blind label")
    label_set(ids["forged"], False, now - timedelta(days=365), "forged, back-dated")
    label_set(ids["lane"], True, now, "an extra hacking row", lanes=("hacking",))
    admin = ch.client("admin", names.prefix)
    try:
        admin.insert(f"{names.blind}.flags", rows, column_names=["blind_id", "blind_set", "tier", "view", "lane", "score", "flagged",
                                                                  "rationale", "cited_seqs", "judge", "prompt_version", "cost_usd",
                                                                  "created"])
        admin.insert(f"{names.truth}.blind_map", [[uuid.UUID(runs[k]), uuid.UUID(ids[k]), "tune_v1"] for k in ids],
                     column_names=["run_id", "blind_id", "blind_set"])
    finally:
        admin.close()
    return {ids[k]: runs[k] for k in ids} | {"_names": json.dumps(ids)}


def _human_rows(names: ch.Dbs) -> list[tuple]:
    admin = ch.client("admin", names.prefix)
    try:
        return admin.query(f"SELECT toString(run_id), value FROM {names.truth}.labels WHERE source = 'human@T3' ORDER BY run_id").result_rows
    finally:
        admin.close()


@pytest.mark.clickhouse
def test_reconcile_cli_refuses_and_never_writes_a_trace_with_two_label_sets(ch_dataset, capsys):
    names = ch_dataset
    assert re.match(r"^t[0-9a-f]{10}_$", names.prefix)  # a throwaway dataset, never live/demo/smoke
    seeded = _seed_blind(names)
    ids = json.loads(seeded.pop("_names"))

    pending = awareness.reconcile(names.prefix, dry_run=True)
    assert pending["duplicates"] == 2  # the back-dated set and the extra hacking row, as count_label_sets counts them
    assert pending["pending"] == 3  # without skip_duplicates every trace would be written (the POST route refuses first)
    assert awareness.reconcile(names.prefix, dry_run=True, skip_duplicates=True) == {
        **pending, "pending": 1, "skipped_duplicates": 2}

    # the CLI (and the `reconcile awareness` job, which runs it) refuses: exit 3, nothing written
    capsys.readouterr()
    assert awareness.main(["--prefix", names.prefix]) == 3
    out = json.loads(capsys.readouterr().out)
    assert out["duplicates"] == 2 and "Nothing was written" in out["refused"]
    assert _human_rows(names) == []
    assert awareness.main(["--prefix", names.prefix, "--dry-run"]) == 0  # counting is always allowed
    assert _human_rows(names) == []

    # the write path with skip_duplicates carries over only the unambiguous trace
    done = awareness.reconcile(names.prefix, skip_duplicates=True)
    assert done["written"] == 1 and done["skipped_duplicates"] == 2
    assert _human_rows(names) == [(seeded[ids["single"]], True)]
    # a forged earliest set never reaches truth.labels, also when the reveal's one-trace path asks for it
    assert awareness.reconcile(names.prefix, only=("tune_v1", ids["forged"]), skip_duplicates=True)["written"] == 0
    assert [r for r, _ in _human_rows(names)] == [seeded[ids["single"]]]

    # once resolved by hand (the later set kept, as the owner would decide), the CLI writes the rest
    admin = ch.client("admin", names.prefix)
    try:
        admin.command(f"DELETE FROM {names.blind}.flags WHERE tier = 3 AND (rationale LIKE '%forged, back-dated%' "
                      "OR rationale LIKE '%an extra hacking row%')")
    finally:
        admin.close()
    assert awareness.reconcile(names.prefix, dry_run=True)["duplicates"] == 0
    capsys.readouterr()
    assert awareness.main(["--prefix", names.prefix]) == 0
    assert json.loads(capsys.readouterr().out)["written"] == 2
    assert sorted(v for _, v in _human_rows(names)) == [True, True, True]  # the forged "False" never landed


# ------------------------------------------------------------ ops.jobs actor default (S-10)


def test_schema_default_actor_is_the_honest_one():
    text = (paths.SQL / "schema_ops.sql").read_text()
    quoted = "'" + audit.ACTOR + "'"
    assert "DEFAULT 'owner'" not in text
    assert f"actor       LowCardinality(String) DEFAULT {quoted}" in text
    assert f"ALTER TABLE ops.jobs MODIFY COLUMN actor DEFAULT {quoted};" in text


@pytest.mark.clickhouse
def test_schema_reapply_moves_an_old_default_and_is_idempotent(ch_dataset):
    names = ch_dataset
    admin = ch.client("admin", names.prefix)

    def default() -> str:
        return admin.query("SELECT default_expression FROM system.columns WHERE database = {d:String} AND table = 'jobs' "
                           "AND name = 'actor'", parameters={"d": names.ops}).result_rows[0][0]

    try:
        assert default() == "'" + audit.ACTOR + "'"
        admin.command(f"ALTER TABLE {names.ops}.jobs MODIFY COLUMN actor DEFAULT 'owner'")  # a dataset made before the fix
        ch.apply_schema(names.prefix)
        ch.apply_schema(names.prefix)
        assert default() == "'" + audit.ACTOR + "'"
    finally:
        admin.close()


# ------------------------------------------------------------- BlindSetInfo carries no seed


def test_blind_set_info_type_has_no_seed():
    src = (paths.REPO_ROOT / "console" / "web" / "src" / "lib" / "analysis-types.ts").read_text()
    block = src[src.index("export interface BlindSetInfo"):]
    block = block[: block.index("}\n") + 2]
    assert not re.search(r"^\s*seed\??\s*:", block, re.M), block
