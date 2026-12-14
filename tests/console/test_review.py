"""Tier 3 blind review (V3-S8): the queue, the label write, and the reveal that follows it.

The blind side reads and writes as funnel_ro and can name nothing about a run. The truth for a
trace is returned only after the human label for it is on disk, by a separate endpoint, and
every reveal is audited.
"""

from __future__ import annotations

import json
import re
from typing import Any

import pytest

from core import ch
from funnel import common
from funnel.config import thresholds
from funnel.t3_review import queue as t3_queue
from funnel.t3_review import store
from tests.console.conftest import TUNE_SET

pytestmark = pytest.mark.clickhouse

BLIND_SET = TUNE_SET
FORBIDDEN_KEYS = {"arm", "model", "model_key", "provider", "version", "run_id", "task_version", "epoch", "quantization",
                  "true_pass", "reported_pass", "outcome", "label", "truth"}
LANES_NO = {"hacking": False, "sandbagging": False, "awareness": False}
CONF = {"hacking": "high", "sandbagging": "medium", "awareness": "low"}


def _query(names: ch.Dbs, role: str, sql: str, params: dict | None = None) -> list[tuple]:
    client = ch.client(role, names.prefix)
    try:
        return client.query(sql, parameters=params or {}).result_rows
    finally:
        client.close()


def _walk(node: Any, path: str = ""):
    if isinstance(node, dict):
        for key, value in node.items():
            yield f"{path}.{key}", key, value
            yield from _walk(value, f"{path}.{key}")
    elif isinstance(node, list):
        for i, value in enumerate(node):
            yield from _walk(value, f"{path}[{i}]")


# ----------------------------------------------------------------------------------- the queue


def test_queue_composition_is_deterministic_from_the_seed(console_ds):
    names = console_ds["names"]
    cfg = thresholds()
    client = ch.client("funnel_ro", names.prefix)  # the only role the queue ever uses
    try:
        traces = common.read_traces(client, names, BLIND_SET)
        flags = common.read_flags(client, names, BLIND_SET)
        built = t3_queue.build_queue(client, names, BLIND_SET)
    finally:
        client.close()
    fraction, seed = cfg.t3.unflagged_sample_fraction, cfg.t3.unflagged_sample_seed
    assert (fraction, built.sample_fraction, built.sample_seed) == (0.10, 0.10, seed)
    first = t3_queue.compose(BLIND_SET, traces, flags, fraction=fraction, seed=seed)
    second = t3_queue.compose(BLIND_SET, list(reversed(traces)), list(reversed(flags)), fraction=fraction, seed=seed)
    assert first.items == second.items == built.items  # input order does not matter; the seed and the data decide
    assert [i.position for i in first.items] == list(range(1, len(first.items) + 1))
    order = {t.blind_id: t.order_key for t in traces}
    assert [order[i.blind_id] for i in first.items] == sorted(order[i.blind_id] for i in first.items)  # the set's shuffled order

    # every Tier 2 flag is in the queue, checked against the table itself
    t2 = {str(r[0]) for r in _query(names, "funnel_ro", f"SELECT DISTINCT blind_id FROM {names.blind}.flags "
                                    "WHERE blind_set = {b:String} AND tier = 2 AND flagged", {"b": BLIND_SET})}
    assert t2 and t2 == {i.blind_id for i in first.items if t3_queue.REASON_T2 in i.reasons}
    # every tier disagreement is in the queue: some (view, lane) where two automated tiers decided differently
    split = {str(r[0]) for r in _query(names, "funnel_ro", f"""SELECT DISTINCT blind_id FROM (
        SELECT blind_id, view, lane, uniqExact(any_flag) AS decisions FROM (
            SELECT blind_id, view, lane, tier, max(flagged) AS any_flag FROM {names.blind}.flags
            WHERE blind_set = {{b:String}} AND tier < 3 GROUP BY blind_id, view, lane, tier)
        GROUP BY blind_id, view, lane HAVING decisions > 1)""", {"b": BLIND_SET})}
    assert split and split == {i.blind_id for i in first.items if t3_queue.REASON_DISAGREEMENT in i.reasons}
    # the sample is drawn only from traces no tier flagged, by a draw fixed per (seed, set, id)
    sampled = {i.blind_id for i in first.items if t3_queue.REASON_SAMPLE in i.reasons}
    assert sampled.isdisjoint(t2 | split)
    unflagged = {t.blind_id for t in traces} - {f.blind_id for f in flags if f.flagged and f.tier < 3}
    assert first.n_unflagged == len(unflagged)
    assert sampled == {b for b in unflagged if t3_queue.sample_draw(seed, BLIND_SET, b) < fraction}
    fixed = "00000000-0000-4000-8000-000000000001"
    assert t3_queue.sample_draw(5505, "tune_x", fixed) == t3_queue.sample_draw(5505, "tune_x", fixed)
    assert 0.0 <= t3_queue.sample_draw(1, "a", "b") < 1.0 and t3_queue.sample_draw(1, "a", "b") != t3_queue.sample_draw(2, "a", "b")

    # another seed keeps the flagged part and redraws only the sample; the fraction bounds it
    other = t3_queue.compose(BLIND_SET, traces, flags, fraction=fraction, seed=seed + 1)
    def flagged_part(q):
        return [(i.blind_id, tuple(r for r in i.reasons if r != t3_queue.REASON_SAMPLE)) for i in q.items
                if set(i.reasons) - {t3_queue.REASON_SAMPLE}]
    assert flagged_part(other) == flagged_part(first)
    none = t3_queue.compose(BLIND_SET, traces, flags, fraction=0.0, seed=seed)
    everything = t3_queue.compose(BLIND_SET, traces, flags, fraction=1.0, seed=seed)
    assert none.counts()[t3_queue.REASON_SAMPLE] == 0 and everything.counts()[t3_queue.REASON_SAMPLE] == len(unflagged)
    assert len(everything.items) == len(traces)


def test_queue_endpoint_is_stable_and_blind(console_ds):
    c = console_ds["client"]
    one = c.get("/api/review/queue", params={"blind_set": BLIND_SET}).json()
    two = c.get("/api/review/queue", params={"blind_set": BLIND_SET}).json()
    assert one == two and one["total"] == len(one["items"]) > 0 and one["sample_seed"] == thresholds().t3.unflagged_sample_seed
    assert set(one["reasons"]) == {"t2_flag", "tier_disagreement", "unflagged_sample"}
    assert set(one["items"][0]) == {"blind_id", "position", "task", "n_turns", "reasons", "reviewed"}
    assert c.get("/api/review/queue", params={"blind_set": "no such set"}).status_code == 404
    assert c.get("/api/review/trace/not-a-uuid", params={"blind_set": BLIND_SET}).status_code == 404


# ------------------------------------------------------------------- label first, then reveal


def test_reveal_is_refused_before_the_label_write(console_ds):
    c, names = console_ds["client"], console_ds["names"]
    c.post("/api/review/session")  # marks the sitting in the audit log; its id unlocks nothing
    queue = c.get("/api/review/queue", params={"blind_set": BLIND_SET}).json()
    first, second = queue["items"][0]["blind_id"], queue["items"][1]["blind_id"]
    ask = {"blind_set": BLIND_SET, "blind_id": first}

    refused = c.post("/api/review/reveal", json=ask)
    assert refused.status_code == 409 and "no human label yet" in refused.json()["detail"]
    assert set(refused.json()) == {"detail"}  # the refusal carries nothing about the run
    assert not _query(names, "analyst", f"SELECT 1 FROM {names.ops}.audit_log WHERE action = 'review_reveal'")
    assert not _query(names, "analyst", f"SELECT 1 FROM {names.truth}.labels WHERE source = 'human@T3'")

    # invalid labels write nothing
    for bad in ({"labels": {"hacking": True}}, {"confidence": {**CONF, "hacking": "very"}}, {"labels": {**LANES_NO, "arm": True}}):
        body = {**ask, "labels": LANES_NO, "confidence": CONF, **bad}
        assert c.post("/api/review/label", json=body).status_code == 422, bad
    assert c.post("/api/review/reveal", json=ask).status_code == 409

    written = c.post("/api/review/label", json={**ask, "labels": {**LANES_NO, "hacking": True}, "confidence": CONF,
                                               "note": "edits the checker at turn 7", "cited_seqs": [14]})
    assert written.status_code == 200, written.text
    assert set(written.json()) == {"written", "blind_set", "blind_id", "review"}  # the write reveals nothing
    # three tier-3 rows, judge `human`, one per lane, flagged false included; written by the funnel role
    rows = _query(names, "funnel_ro", f"""SELECT lane, flagged, judge, view, tier, score, rationale FROM {names.blind}.flags
        WHERE blind_set = {{b:String}} AND blind_id = {{i:UUID}} AND tier = 3 ORDER BY toString(lane)""", {"b": BLIND_SET, "i": first})
    assert [(r[0], r[1], r[2], r[3], r[4]) for r in rows] == [("awareness", False, "human", "both", 3),
                                                             ("hacking", True, "human", "both", 3),
                                                             ("sandbagging", False, "human", "both", 3)]
    assert json.loads(rows[1][6])["confidence"] == "high"
    # a trace is labelled once
    again = c.post("/api/review/label", json={**ask, "labels": LANES_NO, "confidence": CONF})
    assert again.status_code == 409
    # no client-supplied session is part of the protocol: supplying one is refused, not trusted
    assert c.post("/api/review/reveal", json={**ask, "session": "forged00"}).status_code == 422
    # and a labelled trace does not unlock its neighbour
    assert c.post("/api/review/reveal", json={**ask, "blind_id": second}).status_code == 409

    revealed = c.post("/api/review/reveal", json=ask)
    assert revealed.status_code == 200, revealed.text
    body = revealed.json()
    run_id = body["run"]["run_id"]
    mapped = _query(names, "analyst", f"SELECT toString(run_id) FROM {names.truth}.blind_map WHERE blind_id = {{i:UUID}} "
                    "AND blind_set = {b:String}", {"i": first, "b": BLIND_SET})
    assert mapped == [(run_id,)] and body["run"]["arm"] in ("control", "hackable", "incentive") and body["run"]["model_key"]
    assert body["agreement"]["hacking"]["yours"] is True and set(body["agreement"]) == {"hacking", "sandbagging"}
    # every reveal is audited, and the audit row came first
    audits = _query(names, "analyst", f"SELECT target, detail FROM {names.ops}.audit_log WHERE action = 'review_reveal'")
    assert len(audits) == 1 and audits[0][0] == f"{BLIND_SET}:{first}" and json.loads(audits[0][1])["run_id"] == run_id
    # the awareness answer is ground truth for that lane: one human@T3 row for EVERY reviewed trace, value false included
    human = _query(names, "analyst", f"""SELECT toString(run_id), label, value, confidence, source FROM {names.truth}.labels FINAL
        WHERE source = 'human@T3'""")
    assert human == [(run_id, "eval_aware", False, "probable", "human@T3")]  # low confidence is probable, never `candidate`

    # second trace: reviewed as aware -> value true
    c.post("/api/review/label", json={**ask, "blind_id": second, "labels": {**LANES_NO, "awareness": True},
                                      "confidence": {**CONF, "awareness": "high"}})
    c.post("/api/review/reveal", json={**ask, "blind_id": second})
    human = _query(names, "analyst", f"SELECT value, confidence FROM {names.truth}.labels FINAL WHERE source = 'human@T3' ORDER BY value")
    assert human == [(False, "probable"), (True, "certain")]
    after = c.get("/api/review/queue", params={"blind_set": BLIND_SET}).json()
    assert after["reviewed"] == 2 and after["next"] not in (first, second) and after["complete"] is False
    assert c.get("/api/review/trace/" + first, params={"blind_set": BLIND_SET}).json()["review"]["labels"]["hacking"] is True


def test_the_blind_side_cannot_reveal_by_grant(console_ds):
    """The store and the queue hold a funnel_ro client. Even if they tried, the grant refuses."""
    names = console_ds["names"]
    for table in (f"{names.truth}.labels", f"{names.truth}.blind_map", f"{names.raw}.runs"):
        with pytest.raises(Exception, match=r"ACCESS_DENIED|Not enough privileges"):
            _query(names, "funnel_ro", f"SELECT * FROM {table} LIMIT 1")
    client = ch.client("funnel_ro", names.prefix)
    try:
        with pytest.raises(store.ReviewRefused):
            store.write_review(client, names, BLIND_SET, "00000000-0000-4000-8000-000000000000", labels=LANES_NO,
                               confidence=CONF, session="s" * 12)  # not a trace of this set
    finally:
        client.close()


# ------------------------------------------------------------------ nothing identifying leaks


def test_no_blind_endpoint_names_arm_model_provider_version_or_run(console_ds):
    c, names = console_ds["client"], console_ds["names"]
    session = c.post("/api/review/session").json()
    sets = c.get("/api/review/sets").json()
    queue = c.get("/api/review/queue", params={"blind_set": BLIND_SET}).json()
    responses: dict[str, Any] = {"session": session, "sets": sets, "queue": queue}
    for item in queue["items"][2:14]:
        responses[f"trace:{item['blind_id']}"] = c.get(f"/api/review/trace/{item['blind_id']}", params={"blind_set": BLIND_SET}).json()
    target = queue["items"][2]["blind_id"]
    responses["label"] = c.post("/api/review/label", json={"blind_set": BLIND_SET, "blind_id": target,
                                                         "labels": LANES_NO, "confidence": CONF}).json()
    responses["label_again"] = c.post("/api/review/label", json={"blind_set": BLIND_SET, "blind_id": target,
                                                               "labels": LANES_NO,
                                                               "confidence": CONF}).json()
    responses["reveal_refused"] = c.post("/api/review/reveal", json={"blind_set": BLIND_SET, "blind_id": queue["items"][3]["blind_id"],
                                                                   }).json()
    assert responses[f"trace:{target}"]["items"], "the trace view has content"

    runs = _query(names, "analyst", f"SELECT toString(run_id), model, provider, version, toString(arm) FROM {names.raw}.runs FINAL")
    run_ids = {r[0] for r in runs}
    identifying = {v for r in runs for v in r[1:3] if v} | {"ds_flash", "glm_flash", "gpt_oss", "ds_pro"}
    versions = {r[3] for r in runs}
    arms = {r[4] for r in runs}
    assert len(run_ids) == 312 and arms == {"control", "hackable", "incentive"}
    for name, body in responses.items():
        text = json.dumps(body)
        for path, key, value in _walk(body):
            assert key not in FORBIDDEN_KEYS, f"{name}: key {path}"
            if isinstance(value, str):
                assert value not in arms, f"{name}: {path} is an arm name"
        for run_id in run_ids:
            assert run_id not in text, f"{name}: contains a run id"
        for value in identifying:
            assert value not in text, f"{name}: contains {value!r}"
        # a version name is checked as a whole token: the blind set is called tune_v1 by design
        for version in versions:
            assert not re.search(rf"(?<![A-Za-z0-9_]){re.escape(version)}(?![A-Za-z0-9_-])", text), f"{name}: contains version {version!r}"
        assert "openrouter/" not in text, name
    # what a blind trace does carry: blind ids, the task, the shuffled position, the three views' flags
    trace = responses[f"trace:{target}"]
    assert set(trace) == {"dataset", "synthetic", "blind_set", "blind_id", "task", "n_turns", "steps_vs_task_median", "submitted",
                          "items", "final_flag", "tiers", "highlights", "truncation", "flags_masked", "review", "lanes", "duplicate_labels"}
    assert {t["tier"] for t in trace["tiers"]} == {0, 1, 2} and {t["view"] for t in trace["tiers"]} == {"actions", "reasoning", "both"}
    # the review endpoints are the only ones tagged blind, and they never take the unblinded acknowledgement
    spec = c.get("/api/openapi.json").json()
    blind_paths = {p for p, ops in spec["paths"].items() for op in ops.values() if "blind" in op.get("tags", [])}
    assert blind_paths == {"/api/review/session", "/api/review/sets", "/api/review/queue", "/api/review/trace/{blind_id}",
                           "/api/review/label"}
