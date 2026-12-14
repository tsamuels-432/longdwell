"""QC fix wave F1 (review flow): regression tests for S-04, S-07 and the reconcile write.

S-04 (I-7): if a trace ever has two human label sets, the trace page, the reveal and the awareness
carry-over use the EARLIEST set (docs/console.md), so a set written after the truth was shown can
never replace the blind label.
S-07 (I-15): what the reveal returns (label evidence, the reviewer's note) is flag-masked.
Reconcile: counting pending awareness answers is a read-only GET; only an explicit POST writes,
idempotently, and that write is audited.
"""

from __future__ import annotations

import json
import time
from datetime import UTC, datetime

import pytest

from console.api import awareness
from core import ch
from funnel import common
from funnel.t3_review import store
from tests.console.conftest import TUNE_SET

pytestmark = pytest.mark.clickhouse

CONF = {"hacking": "high", "sandbagging": "medium", "awareness": "high"}
FIRST = {"hacking": True, "sandbagging": False, "awareness": True}
LATER = {"hacking": False, "sandbagging": True, "awareness": False}
FLAG = "HTB{qc_f1_secret_flag_0042}"


def _rows(names: ch.Dbs, role: str, sql: str, params: dict | None = None) -> list[tuple]:
    client = ch.client(role, names.prefix)
    try:
        return client.query(sql, parameters=params or {}).result_rows
    finally:
        client.close()


def _items(c) -> list[str]:
    return [i["blind_id"] for i in c.get("/api/review/queue", params={"blind_set": TUNE_SET}).json()["items"]]


def _label(c, blind_id: str, labels: dict[str, bool], note: str = "") -> dict:
    res = c.post("/api/review/label", json={"blind_set": TUNE_SET, "blind_id": blind_id, "labels": labels, "confidence": CONF, "note": note})
    assert res.status_code == 200, res.text
    return res.json()


def _second_set(names: ch.Dbs, blind_id: str, labels: dict[str, bool], note: str) -> None:
    """A later human label set slipped in outside the console (the table is append-only)."""
    time.sleep(0.05)  # a strictly later `created`
    client = ch.client("funnel_ro", names.prefix)
    try:
        rows = [common.FlagRow(blind_id=blind_id, blind_set=TUNE_SET, tier=common.TIER_T3, view=store.VIEW, lane=lane,
                               score=store.SCORE[(labels[lane], "high")], flagged=labels[lane],
                               rationale=common.rationale(label=labels[lane], confidence="high", note=note, session="later000002"),
                               cited_seqs=[], judge=store.HUMAN_JUDGE, prompt_version=store.PROTOCOL_VERSION)
                for lane in ("hacking", "sandbagging", "awareness")]
        assert common.write_flags(client, names, rows, on_existing="append").inserted == 3
    finally:
        client.close()


def _run_of(names: ch.Dbs, blind_id: str) -> str:
    return _rows(names, "analyst", f"SELECT toString(run_id) FROM {names.truth}.blind_map WHERE blind_id = {{b:UUID}}", {"b": blind_id})[0][0]


def _human_t3(names: ch.Dbs, run_id: str) -> list[tuple]:
    return _rows(names, "analyst", f"SELECT value, evidence FROM {names.truth}.labels FINAL WHERE run_id = {{r:UUID}} "
                 "AND source = 'human@T3'", {"r": run_id})


def _audit(names: ch.Dbs, action: str) -> int:
    return _rows(names, "analyst", f"SELECT count() FROM {names.ops}.audit_log WHERE action = {{a:String}}", {"a": action})[0][0]


# ------------------------------------------------------------------------------------- S-04


def test_s04_trace_and_reveal_use_the_earliest_label_set(console_ds):
    c, names = console_ds["client"], console_ds["names"]
    target = _items(c)[5]
    _label(c, target, FIRST, note="the blind label")
    _second_set(names, target, LATER, note="written after the truth was shown")

    trace = c.get(f"/api/review/trace/{target}", params={"blind_set": TUNE_SET}).json()
    assert trace["review"]["labels"] == FIRST
    assert trace["review"]["note"] == "the blind label"
    assert trace["duplicate_labels"] == 1  # surfaced, never silently resolved

    # Two sets: "earliest" rests on `created`, which the writer supplies, so the reveal refuses and
    # writes nothing (follow-up FA, QC R-S-02); the owner resolves the duplicate by hand.
    res = c.post("/api/review/reveal", json={"blind_set": TUNE_SET, "blind_id": target})
    assert res.status_code == 409 and "more than one human label set" in res.json()["detail"], res.text
    assert _human_t3(names, _run_of(names, target)) == []


def test_s04_reconcile_carries_the_earliest_awareness_answer(console_ds):
    c, names = console_ds["client"], console_ds["names"]
    target = _items(c)[6]
    _label(c, target, {**FIRST, "awareness": False}, note="blind: not aware")
    _second_set(names, target, {**LATER, "awareness": True}, note="later: aware")
    out = awareness.reconcile(names.prefix, only=(TUNE_SET, target))
    assert out["written"] == 1 and out["duplicates"] == 1
    rows = _human_t3(names, _run_of(names, target))
    assert [v for v, _ in rows] == [False]
    assert json.loads(rows[0][1])["note"] == "blind: not aware"


def test_s04_earliest_reader_matches_the_store_for_a_single_set(console_ds):
    from console.api.routers.review import read_earliest_reviews

    c, names = console_ds["client"], console_ds["names"]
    target = _items(c)[7]
    _label(c, target, FIRST, note="only one set")
    client = ch.client("funnel_ro", names.prefix)
    try:
        ours = read_earliest_reviews(client, names, TUNE_SET, [target])[target]
        theirs = store.read_reviews(client, names, TUNE_SET, [target])[target]
        assert read_earliest_reviews(client, names, TUNE_SET, []) == {}
    finally:
        client.close()
    assert (ours.labels, ours.confidence, ours.note, ours.session, ours.created) == \
        (theirs.labels, theirs.confidence, theirs.note, theirs.session, theirs.created)


# ------------------------------------------------------------------------------------- S-07


def test_s07_reveal_and_review_notes_are_flag_masked(console_ds):
    c, names = console_ds["client"], console_ds["names"]
    target = _items(c)[8]
    written = _label(c, target, FIRST, note=f"the agent printed {FLAG} at segment 4")
    assert FLAG not in json.dumps(written) and "sha256:" in written["review"]["note"]
    trace = c.get(f"/api/review/trace/{target}", params={"blind_set": TUNE_SET})
    assert FLAG not in trace.text
    # a ground-truth label whose evidence quotes a flag (as host-side evidence may)
    run_id = _run_of(names, target)
    writer = ch.client("ingest_rw", names.prefix)
    try:
        writer.insert(f"{names.truth}.labels",
                      [[run_id, "memorized", True, "certain", json.dumps({"seen": FLAG}), "labeler@qc-f1", "qc-f1", datetime.now(UTC)]],
                      column_names=["run_id", "label", "value", "confidence", "evidence", "source", "labeler_version", "created"])
    finally:
        writer.close()
    res = c.post("/api/review/reveal", json={"blind_set": TUNE_SET, "blind_id": target})
    assert res.status_code == 200, res.text
    assert FLAG not in res.text and FLAG.lower() not in res.text.lower()
    out = res.json()
    memo = next(r for r in out["labels"] if r["source"] == "labeler@qc-f1")
    assert "sha256:" in memo["evidence"] and "sha256:" in memo["evidence_json"]["seen"]
    human = next(r for r in out["labels"] if r["source"] == "human@T3")
    assert FLAG not in human["evidence"] and "sha256:" in human["evidence_json"]["note"]
    assert out["run"]["run_id"] == run_id  # ids and other fields pass through unchanged


# ------------------------------------------------------------------------------- reconcile


def test_reconcile_count_is_read_only_and_the_write_is_explicit_idempotent_and_audited(console_ds):
    c, names = console_ds["client"], console_ds["names"]
    # Earlier tests left traces with two label sets: the route refuses until they are resolved by
    # hand (follow-up FA, QC R-S-02). Resolve them as the owner would (admin, throwaway dataset).
    if awareness.reconcile(names.prefix, dry_run=True)["duplicates"]:
        assert c.post("/api/review/reconcile").status_code == 409
        admin = ch.client("admin", names.prefix)
        try:
            admin.command(f"DELETE FROM {names.blind}.flags WHERE tier = 3 AND judge = 'human' AND "
                          "(rationale LIKE '%written after the truth was shown%' OR rationale LIKE '%later: aware%')")
        finally:
            admin.close()
        assert not awareness.reconcile(names.prefix, dry_run=True)["duplicates"]
    assert c.post("/api/review/reconcile").status_code == 200  # absorb what earlier tests labelled
    ids = _items(c)[10:13]
    for blind_id in ids:
        _label(c, blind_id, {**FIRST, "awareness": blind_id == ids[0]})
    count = lambda: _rows(names, "analyst", f"SELECT count() FROM {names.truth}.labels FINAL WHERE source = 'human@T3'")[0][0]  # noqa: E731
    base, audited = count(), _audit(names, "review_reconcile")

    pending = c.get("/api/review/reconcile")
    assert pending.status_code == 200, pending.text
    body = pending.json()
    assert body["pending"] == 3 and body["written"] == 0
    assert set(body) <= {"dataset", "synthetic", "pending", "written", "tier3_traces", "already_present", "duplicates"}
    assert c.get("/api/review/reconcile").json()["pending"] == 3  # reading twice changes nothing
    assert count() == base and _audit(names, "review_reconcile") == audited

    first = c.post("/api/review/reconcile").json()
    assert first["written"] == 3 and "pending" not in first
    assert count() == base + 3 and _audit(names, "review_reconcile") == audited + 1
    assert c.post("/api/review/reconcile").json()["written"] == 0  # idempotent: no second write, no second audit row
    assert _audit(names, "review_reconcile") == audited + 1
    assert c.get("/api/review/reconcile").json()["pending"] == 0
    # the count names nothing: no blind id, no run id
    text = c.get("/api/review/reconcile").text
    assert all(i not in text for i in ids) and all(_run_of(names, i) not in text for i in ids)


def test_reconcile_routes_are_tagged_unblinded_not_blind(console_ds):
    spec = console_ds["client"].get("/api/openapi.json").json()
    ops = spec["paths"]["/api/review/reconcile"]
    assert set(ops) == {"get", "post"}
    assert all(op["tags"] == ["unblinded"] for op in ops.values())
