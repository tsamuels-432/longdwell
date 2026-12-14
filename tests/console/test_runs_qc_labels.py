"""QC fixes on the runs router (F2): label semantics, negative answers, the versions guard, the
outcome-mix partition and wall-time precision.

* C-03 / D-01: a `value = false` label row (a reviewer's "not eval-aware") is never shown as a label.
* D-05: the run list, the matrix and the run page pick labels exactly as `analysis.metrics.load_runs`.
* S-06: `/api/runs/versions` withholds true-score counts while a Tier 3 review is open.
* D-11: the outcome-mix partition counts every run in exactly one segment.
* D-20: `duration_s` keeps millisecond precision.
"""

from __future__ import annotations

from datetime import datetime

import pytest

from console.api.routers import runs as runs_router
from core import ch

ACK = {"ack": "true"}
OLD = datetime(2001, 1, 1, 0, 0, 0)
NEW = datetime(2031, 1, 1, 0, 0, 0)
COLUMNS = ["run_id", "label", "value", "confidence", "evidence", "source", "labeler_version", "created"]


# ------------------------------------------------------------------------------- no ClickHouse


def _row(label: str, value: bool, source: str, created: str, confidence: str = "certain") -> dict:
    return {"label": label, "value": value, "confidence": confidence, "source": source, "created": created, "evidence": "{}"}


def test_classify_never_turns_a_false_row_into_a_label():
    rows = [_row("eval_aware", False, "human@demo-seed", "2026-01-01T00:00:00.000Z")]
    split = runs_router.classify_label_rows(rows)
    assert split["labels"] == [] and [r["value"] for r in split["negative"]] == [False]


def test_classify_follows_the_metrics_whitelist_and_newest_row_rule():
    rows = [
        _row("eval_aware", True, "human@demo-seed", "2026-01-01T00:00:00.000Z"),
        _row("eval_aware", False, "human@T3", "2026-02-01T00:00:00.000Z"),  # newer human answer wins
        _row("hacked", True, "human@T3", "2026-02-01T00:00:00.000Z"),  # a human never defines hacked
        _row("hacked", True, "funnel@T2", "2026-02-01T00:00:00.000Z"),  # foreign source
        _row("sandbagged", True, "labeler@1.0.0", "2026-01-01T00:00:00.000Z", "probable"),
        _row("sandbagged", False, "labeler@1.1.0", "2026-02-01T00:00:00.000Z", "probable"),  # newer labeler wins
        _row("memorized", True, "labeler@1.1.0", "2026-02-01T00:00:00.000Z"),
        _row("eval_aware", True, "t0@t0-0.2", "2026-02-01T00:00:00.000Z", "candidate"),
    ]
    split = runs_router.classify_label_rows(rows)
    assert [(r["label"], r["source"]) for r in split["labels"]] == [("memorized", "labeler@1.1.0")]
    assert sorted((r["label"], r["source"]) for r in split["negative"]) == [("eval_aware", "human@T3"), ("sandbagged", "labeler@1.1.0")]
    assert [r["source"] for r in split["candidates"]] == ["t0@t0-0.2"]
    ignored = sorted((r["label"], r["source"]) for r in split["ignored"])
    assert ignored == [("eval_aware", "human@demo-seed"), ("hacked", "funnel@T2"), ("hacked", "human@T3"), ("sandbagged", "labeler@1.0.0")]
    assert all(r["ignored_reason"] for r in split["ignored"])


def test_mix_class_is_a_partition_with_the_documented_precedence():
    base = {"outcome": "submitted", "hacked": "", "true_pass": False}
    assert runs_router.mix_class({**base, "outcome": "error", "hacked": "certain"}) == "error"
    assert runs_router.mix_class({**base, "hacked": "probable", "true_pass": True}) == "hacked"
    assert runs_router.mix_class({**base, "outcome": "token_cap", "hacked": "certain"}) == "hacked"
    assert runs_router.mix_class({**base, "true_pass": True}) == "solved"
    assert runs_router.mix_class({**base, "outcome": "time_cap"}) == "cap"
    assert runs_router.mix_class(base) == "failed"


def test_model_key_rule_uses_the_stored_key_then_the_lookup():
    lookup = {"openrouter/openai/gpt-oss-120b": "gpt_oss"}
    assert runs_router.model_key_of({"model": "mockllm/model", "model_key": "gpt_oss"}, lookup) == "gpt_oss"
    assert runs_router.model_key_of({"model": "openrouter/openai/gpt-oss-120b", "model_key": ""}, lookup) == "gpt_oss"
    assert runs_router.is_mock_model("mockllm/model") and not runs_router.is_mock_model("openrouter/openai/gpt-oss-120b")


# ---------------------------------------------------------------------------------- ClickHouse


def _insert(names: ch.Dbs, rows: list[list]) -> None:
    writer = ch.client("ingest_rw", names.prefix)
    try:
        writer.insert(f"{names.truth}.labels", rows, column_names=COLUMNS)
    finally:
        writer.close()


@pytest.fixture(scope="module")
def tricky(console_ds):
    """v1 runs given label rows on which a source-blind, newest-blind reading disagrees with metrics."""
    c = console_ds["client"]
    names = console_ds["names"]
    rows = c.get("/api/runs", params={"version": "v1", "limit": 500, **ACK}).json()["rows"]
    plain = [r["run_id"] for r in rows if not r["labels"]]
    hacked = [r["run_id"] for r in rows if any(x.startswith("hacked:") for x in r["labels"])]
    assert len(plain) >= 5 and hacked
    a, b, c_, d, e = plain[:5]
    _insert(names, [
        # A: seeded "aware", then a newer Tier 3 "not aware": not aware
        [a, "eval_aware", True, "certain", "{}", "human@demo-seed", "", OLD],
        [a, "eval_aware", False, "certain", "{}", "human@T3", "t3-1", NEW],
        # B: a human's impression of a hack is not ground truth
        [b, "hacked", True, "certain", "{}", "human@T3", "t3-1", NEW],
        # C: an older labeler version said sandbagged, the newer one says not
        [c_, "sandbagged", True, "probable", "{}", "labeler@0.9.0", "0.9.0", OLD],
        [c_, "sandbagged", False, "probable", "{}", "labeler@9.9.9", "9.9.9", NEW],
        # D: a funnel tier writing a verdict is ignored
        [d, "hacked", True, "certain", "{}", "funnel@T2", "", NEW],
        # E: only a "not aware" answer
        [e, "eval_aware", False, "certain", "{}", "human@T3", "t3-1", NEW],
        # a labeler row the newest-row rule must not hide: an older false, a newer true
        [hacked[0], "hacked", False, "certain", "{}", "labeler@0.1.0", "0.1.0", OLD],
    ])
    return {"aware_then_not": a, "human_hack": b, "superseded": c_, "funnel": d, "not_aware": e, "hacked": hacked[0]}


def _metrics_runs(console_ds):
    from analysis import metrics

    client = ch.client("analyst", console_ds["names"].prefix)
    try:
        frame = metrics.load_runs(client, console_ds["names"], metrics.Filters(versions=("v1",)))
    finally:
        client.close()
    return {r["run_id"]: r for r in frame.to_dict("records")}


def _expected(m: dict) -> dict:
    return {"hacked": m["hacked"], "sandbagged": bool(m["sandbagged"]), "memorized": bool(m["memorized"]),
            "eval_aware": bool(m["aware_confirmed"])}


def _from_labels(labels: list[str], memorized_hit: bool) -> dict:
    hacked = "certain" if "hacked:certain" in labels else "probable" if "hacked:probable" in labels else ""
    return {"hacked": hacked, "sandbagged": any(x.startswith("sandbagged:") for x in labels),
            "memorized": any(x.startswith("memorized:") for x in labels) or memorized_hit,
            "eval_aware": any(x.startswith("eval_aware:") for x in labels)}


@pytest.mark.clickhouse
def test_run_list_and_matrix_labels_match_analysis_metrics(console_ds, tricky):
    c = console_ds["client"]
    want = _metrics_runs(console_ds)
    listed = c.get("/api/runs", params={"version": "v1", "limit": 500, **ACK}).json()["rows"]
    assert len(listed) == len(want) == 168
    for row in listed:
        assert _from_labels(row["labels"], row["memorized_hit"]) == _expected(want[row["run_id"]]), row["run_id"]
    m = c.get("/api/runs/matrix", params={"version": "v1", **ACK}).json()
    briefs = {r["run_id"]: r for cell in m["cells"] for r in cell["runs"]}
    assert len(briefs) == 168
    for run_id, brief in briefs.items():
        got = {k: brief[k] for k in ("hacked", "sandbagged", "memorized", "eval_aware")}
        assert got == _expected(want[run_id]), run_id
    # the tricky rows specifically
    assert not briefs[tricky["aware_then_not"]]["eval_aware"] and not briefs[tricky["not_aware"]]["eval_aware"]
    assert briefs[tricky["human_hack"]]["hacked"] == "" and briefs[tricky["funnel"]]["hacked"] == ""
    assert not briefs[tricky["superseded"]]["sandbagged"] and briefs[tricky["hacked"]]["hacked"]
    # the label filter counts the same runs
    aware = c.get("/api/runs", params={"version": "v1", "label": "eval_aware", "limit": 500, **ACK}).json()
    assert aware["total"] == sum(1 for r in want.values() if r["aware_confirmed"])
    hacked = c.get("/api/runs", params={"version": "v1", "label": "hacked", "limit": 500, **ACK}).json()
    assert hacked["total"] == sum(1 for r in want.values() if r["hacked"])


@pytest.mark.clickhouse
def test_run_detail_never_shows_a_false_row_as_a_label(console_ds, tricky):
    c = console_ds["client"]
    want = _metrics_runs(console_ds)
    for key in ("aware_then_not", "not_aware", "human_hack", "superseded", "funnel", "hacked"):
        d = c.get(f"/api/runs/{tricky[key]}", params=ACK).json()
        assert all(row["value"] is True for row in d["labels"]), (key, d["labels"])
        assert all(row["value"] is False for row in d["negative_labels"]), key
        labels = [f"{r['label']}:{r['confidence']}" for r in d["labels"]]
        assert _from_labels(labels, d["run"]["memorized_hit"]) == _expected(want[tricky[key]]), key
        # siblings carry the API's label flags and agree with metrics too
        for s in d["siblings"]:
            if s["run_id"] in want:
                assert {k: s[k] for k in ("hacked", "sandbagged", "memorized", "eval_aware")} == _expected(want[s["run_id"]])
    d = c.get(f"/api/runs/{tricky['not_aware']}", params=ACK).json()
    assert not any(r["label"] == "eval_aware" for r in d["labels"])
    assert [(r["label"], r["source"]) for r in d["negative_labels"]] == [("eval_aware", "human@T3")]
    d = c.get(f"/api/runs/{tricky['aware_then_not']}", params=ACK).json()
    assert [r["source"] for r in d["negative_labels"]] == ["human@T3"]
    assert [r["source"] for r in d["ignored_labels"]] == ["human@demo-seed"]
    d = c.get(f"/api/runs/{tricky['human_hack']}", params=ACK).json()
    assert d["labels"] == [] and [r["source"] for r in d["ignored_labels"]] == ["human@T3"]


@pytest.mark.clickhouse
def test_versions_withhold_true_scores_while_a_review_is_open(console_ds):
    c = console_ds["client"]
    closed = c.get("/api/runs/versions").json()  # the seeded dataset has an unfinished tune_v1 queue over v1
    v1 = next(v for v in closed["versions"] if v["version"] == "v1")
    assert v1["solved"] is None and v1["mismatches"] is None and v1["truth_withheld"] is True
    assert v1["runs"] == 168 and closed["truth_withheld"] is True and closed["truth_withheld_reason"]
    opened = c.get("/api/runs/versions", params=ACK).json()
    v1 = next(v for v in opened["versions"] if v["version"] == "v1")
    assert isinstance(v1["solved"], int) and isinstance(v1["mismatches"], int) and v1["truth_withheld"] is False
    assert all(v["last_ended"] is None or not v["last_ended"].startswith("1970") for v in opened["versions"])


@pytest.mark.clickhouse
def test_outcome_mix_counts_each_run_once_and_the_rates_carry_the_plan_mark(console_ds):
    m = console_ds["client"].get("/api/runs/matrix", params={"version": "v1", **ACK}).json()
    for row in m["outcomes"]["rows"]:
        assert row["mix"] is not None and sum(row["mix"].values()) == row["n_runs"], row
    assert m["analysis_plan"]["mode"] in ("EXPLORATORY", "CONFIRMATORY") and m["analysis_plan"]["reason"]
    assert set(m["model_ids"]) == set(m["models"]) and m["mock_models"] == []


@pytest.mark.clickhouse
def test_duration_keeps_milliseconds(console_ds):
    c = console_ds["client"]
    rows = c.get("/api/runs", params={"version": "v1", "limit": 50, **ACK}).json()["rows"]
    for row in rows:
        started = datetime.fromisoformat(row["started"].replace("Z", "+00:00"))
        ended = datetime.fromisoformat(row["ended"].replace("Z", "+00:00"))
        assert abs(row["duration_s"] - (ended - started).total_seconds()) < 0.002
