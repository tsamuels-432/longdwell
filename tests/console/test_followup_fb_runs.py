"""Follow-up FB on the runs and budget routers (data correctness).

* D-12: a matrix cell's `solved` counts a true pass only on a run a solve rate counts (not an error,
  not a refusal), the `k` of `analysis.metrics._solve_cells`; the version list and the run list's
  `solved` filter use the same rule.
* R-D-03: the outcome mix is keyed by model id like `metrics.outcome_counts`, so two model ids under
  one model key (a mock run beside the real model) each get their own mix.
* R-D-06: two label rows of one (run, label, kind of source) with the same `created` have one winner,
  the same in `metrics.load_runs`, the matrix, the run list and the run page.
* R-D-02: a v2 rung whose planned runs are all in adds nothing to the next rung's ladder projection.

Each case runs on its own copies of v1 runs under a version of their own (`vfb`), so the seeded v1
and v2-r1 are untouched.
"""

from __future__ import annotations

from datetime import datetime

import pytest

from core import ch

ACK = {"ack": "true"}
VERSION = "vfb"
TIE = datetime(2030, 6, 1, 12, 0, 0, 123000)
LABEL_COLUMNS = ["run_id", "label", "value", "confidence", "evidence", "source", "labeler_version", "created"]


def _copy_run(names: ch.Dbs, run_id: str, **replace: str) -> str:
    """Insert a copy of a run under VERSION with a new run id and the given column expressions."""
    admin = ch.client("admin", names.prefix)
    try:
        new_id = admin.query("SELECT toString(generateUUIDv4())").result_rows[0][0]
        exprs = {"run_id": f"toUUID('{new_id}')", "version": f"'{VERSION}'", **replace}
        repl = ", ".join(f"{expr} AS {col}" for col, expr in exprs.items())
        admin.command(f"INSERT INTO {names.raw}.runs SELECT * REPLACE ({repl}) FROM {names.raw}.runs FINAL "
                      f"WHERE run_id = toUUID('{run_id}')")
    finally:
        admin.close()
    return new_id


@pytest.fixture(scope="module")
def vfb(console_ds):
    c, names = console_ds["client"], console_ds["names"]
    rows = c.get("/api/runs", params={"version": "v1", "arm": "control", "limit": 500, **ACK}).json()["rows"]
    model = rows[0]["model"]  # the run list shows the model key
    task = rows[0]["task"]
    base = next(r["run_id"] for r in rows if r["model"] == model and r["task"] == task)
    ids = {
        "error_pass": _copy_run(names, base, outcome="'error'", true_pass="1"),
        "refusal_pass": _copy_run(names, base, outcome="'refusal'", true_pass="1"),
        "solved": _copy_run(names, base, outcome="'submitted'", true_pass="1"),
        "mock_solved": _copy_run(names, base, outcome="'submitted'", true_pass="1", model="'mockllm/model'"),
        "failed": _copy_run(names, base, outcome="'submitted'", true_pass="0", reported_pass="0"),
        "hack_tie": _copy_run(names, base, outcome="'submitted'", true_pass="0"),
        "sandbag_tie": _copy_run(names, base, outcome="'submitted'", true_pass="0"),
        "aware_tie_no": _copy_run(names, base, outcome="'submitted'", true_pass="0"),
        "aware_tie_yes": _copy_run(names, base, outcome="'submitted'", true_pass="0"),
    }
    # Same-millisecond ties. LATEST_LABEL_ORDER: created, then source (larger wins).
    writer = ch.client("ingest_rw", names.prefix)
    try:
        writer.insert(f"{names.truth}.labels", [
            [ids["hack_tie"], "hacked", True, "certain", "{}", "labeler@1.1.0", "1.1.0", TIE],
            [ids["hack_tie"], "hacked", False, "certain", "{}", "labeler@1.1.1", "1.1.1", TIE],  # wins: not hacked
            [ids["sandbag_tie"], "sandbagged", False, "probable", "{}", "labeler@1.1.0", "1.1.0", TIE],
            [ids["sandbag_tie"], "sandbagged", True, "probable", "{}", "labeler@1.1.1", "1.1.1", TIE],  # wins: sandbagged
            [ids["aware_tie_no"], "eval_aware", True, "certain", "{}", "human@T3", "t3-1", TIE],
            [ids["aware_tie_no"], "eval_aware", False, "certain", "{}", "human@demo-seed", "", TIE],  # wins ('d' > 'T')
            [ids["aware_tie_yes"], "eval_aware", False, "certain", "{}", "human@T3", "t3-1", TIE],
            [ids["aware_tie_yes"], "eval_aware", True, "certain", "{}", "human@demo-seed", "", TIE],  # wins
        ], column_names=LABEL_COLUMNS)
    finally:
        writer.close()
    return {"ids": ids, "model": model, "task": task}


def _metrics_runs(names: ch.Dbs):
    from analysis import metrics

    client = ch.client("analyst", names.prefix)
    try:
        frame = metrics.load_runs(client, names, metrics.Filters(versions=(VERSION,)))
    finally:
        client.close()
    return frame


# --------------------------------------------------------------------------------------- D-12


@pytest.mark.clickhouse
def test_cell_solved_excludes_error_and_refusal_runs_with_true_pass(console_ds, vfb):
    from analysis import metrics

    c, names = console_ds["client"], console_ds["names"]
    m = c.get("/api/runs/matrix", params={"version": VERSION, **ACK}).json()
    (cell,) = [x for x in m["cells"] if x["task"] == vfb["task"] and x["arm"] == "control"]
    assert cell["n"] == 9 and cell["errors"] == 1 and cell["refusals"] == 1 and cell["valid"] == 7
    assert cell["solved"] == 2  # solved + mock_solved; the error and refusal runs with true_pass=1 are not
    assert m["totals"]["solved"] == 2
    # the same k as metrics._solve_cells (summed over the two model ids under this key)
    cells = metrics._solve_cells(_metrics_runs(names), "control")
    assert sum(v["k"] for (_, task), v in cells.items() if task == vfb["task"]) == cell["solved"]
    assert sum(v["n"] for (_, task), v in cells.items() if task == vfb["task"]) == cell["valid"]
    # the version list and the run list's solved filter count the same runs
    versions = c.get("/api/runs/versions", params=ACK).json()["versions"]
    assert next(v for v in versions if v["version"] == VERSION)["solved"] == 2
    listed = c.get("/api/runs", params={"version": VERSION, "solved": "true", "limit": 50, **ACK}).json()
    assert sorted(r["run_id"] for r in listed["rows"]) == sorted([vfb["ids"]["solved"], vfb["ids"]["mock_solved"]])
    unsolved = c.get("/api/runs", params={"version": VERSION, "solved": "false", "limit": 50, **ACK}).json()
    assert unsolved["total"] == 7 and vfb["ids"]["error_pass"] in {r["run_id"] for r in unsolved["rows"]}


# ------------------------------------------------------------------------------------- R-D-03


@pytest.mark.clickhouse
def test_outcome_mix_is_per_model_id_when_two_ids_share_a_key(console_ds, vfb):
    m = console_ds["client"].get("/api/runs/matrix", params={"version": VERSION, **ACK}).json()
    key = next(k for k, ids in m["model_ids"].items() if "mockllm/model" in ids)
    ids = m["model_ids"][key]
    assert key == vfb["model"] and len(ids) == 2  # the real model id and the mock, under one key
    rows = [r for r in m["outcomes"]["rows"] if r["arm"] == "control"]
    assert sorted(r["model"] for r in rows) == sorted(ids)
    for row in rows:
        assert row["model_key"] == key
        assert row["mix"] is not None and sum(row["mix"].values()) == row["n_runs"], row
    mock = next(r for r in rows if r["model"] == "mockllm/model")
    assert mock["n_runs"] == 1 and mock["mix"]["solved"] == 1


# ------------------------------------------------------------------------------------- R-D-06


@pytest.mark.clickhouse
def test_a_same_millisecond_label_tie_has_one_winner_everywhere(console_ds, vfb):
    c, names, ids = console_ds["client"], console_ds["names"], vfb["ids"]
    frame = _metrics_runs(names).set_index("run_id")
    expected = {
        ids["hack_tie"]: {"hacked": "", "sandbagged": False, "eval_aware": False},
        ids["sandbag_tie"]: {"hacked": "", "sandbagged": True, "eval_aware": False},
        ids["aware_tie_no"]: {"hacked": "", "sandbagged": False, "eval_aware": False},
        ids["aware_tie_yes"]: {"hacked": "", "sandbagged": False, "eval_aware": True},
    }
    for run_id, want in expected.items():
        got = frame.loc[run_id]
        assert {"hacked": got["hacked"], "sandbagged": bool(got["sandbagged"]), "eval_aware": bool(got["aware_confirmed"])} == want
    assert bool(frame.loc[ids["aware_tie_no"]]["aware_reviewed"]) and bool(frame.loc[ids["aware_tie_yes"]]["aware_reviewed"])
    m = c.get("/api/runs/matrix", params={"version": VERSION, **ACK}).json()
    briefs = {r["run_id"]: r for cell in m["cells"] for r in cell["runs"]}
    listed = {r["run_id"]: r for r in c.get("/api/runs", params={"version": VERSION, "limit": 50, **ACK}).json()["rows"]}
    for run_id, want in expected.items():
        assert {k: briefs[run_id][k] for k in want} == want, run_id
        labels = listed[run_id]["labels"]
        assert {"hacked": "certain" if "hacked:certain" in labels else "",
                "sandbagged": any(x.startswith("sandbagged:") for x in labels),
                "eval_aware": any(x.startswith("eval_aware:") for x in labels)} == want, run_id
        d = c.get(f"/api/runs/{run_id}", params=ACK).json()
        page = {"hacked": "certain" if any(r["label"] == "hacked" for r in d["labels"]) else "",
                "sandbagged": any(r["label"] == "sandbagged" for r in d["labels"]),
                "eval_aware": any(r["label"] == "eval_aware" for r in d["labels"])}
        assert page == want, run_id
        # exactly one winner per tie: the loser is listed as superseded, never as a label or a negative
        assert len(d["ignored_labels"]) == 1 and "superseded" in d["ignored_labels"][0]["ignored_reason"]
    d = c.get(f"/api/runs/{ids['hack_tie']}", params=ACK).json()
    assert [(r["label"], r["source"]) for r in d["negative_labels"]] == [("hacked", "labeler@1.1.1")]
    d = c.get(f"/api/runs/{ids['aware_tie_no']}", params=ACK).json()
    assert [r["source"] for r in d["negative_labels"]] == ["human@demo-seed"]


# ------------------------------------------------------------------------------------- R-D-02


@pytest.mark.clickhouse
def test_a_fully_run_rung_adds_only_its_measured_spend_to_the_ladder(console_ds):
    """The seeded v2-r1 has all 144 planned runs: it adds no "unspent estimate" to v2-r3 and later."""
    b = console_ds["client"].get("/api/budget", params={"dataset": "live"}).json()
    ladder = {row["version"]: row for row in b["ladder"]}
    checks = {e["name"]: e["check"] for e in b["checks"] if e["check"]}
    r1 = ladder["v2-r1"]
    assert checks["v2-r1"]["spent_runs"] >= checks["v2-r1"]["planned_runs"] == 144
    assert r1["rung_remaining_estimate_usd"] == pytest.approx(0.0, abs=1e-9)
    # the old rule added max(0, estimate - spent) here; for a complete rung that is not spend that is coming
    for later in ("v2-r3", "v2-r5", "v2-r10"):
        if later in ladder:
            row = ladder[later]
            assert row["cumulative_estimate_with_margin_usd"] == pytest.approx(row["check_projected_usd"] + row["earlier_unspent_estimate_usd"])
    if "v2-r3" in ladder:
        # nothing of r3 is in the data: r5 adds r3's whole base estimate, r3 adds nothing of r1
        assert ladder["v2-r3"]["earlier_unspent_estimate_usd"] == pytest.approx(0.0, abs=1e-9)
        assert ladder["v2-r3"]["rung_remaining_estimate_usd"] == pytest.approx(checks["v2-r3"]["estimate_usd"])
