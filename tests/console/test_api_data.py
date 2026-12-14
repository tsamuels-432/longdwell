"""Runs, SQL workbench, budget, integrity and status against a seeded throwaway dataset."""

from __future__ import annotations

import os

import pytest

from console.api.routers import runs as runs_router
from core import ch

pytestmark = pytest.mark.clickhouse


def _audit_count(names: ch.Dbs, action: str, target_like: str = "%") -> int:
    client = ch.client("analyst", names.prefix)
    try:
        return int(client.command(f"SELECT count() FROM {names.ops}.audit_log WHERE action = {{a:String}} AND target LIKE {{t:String}}",
                                  parameters={"a": action, "t": target_like}))
    finally:
        client.close()


# ----------------------------------------------------------------------------------------- runs


ACK = {"ack": "true"}  # the seeded dataset has an unfinished Tier 3 queue: unblinded views need the acknowledgement
N_RUNS = 312  # v1: 72 planned + 96 control calibration; v2-r1: 144


def test_versions_and_matrix(console_ds):
    c = console_ds["client"]
    versions = {v["version"]: v for v in c.get("/api/runs/versions").json()["versions"]}
    v1 = versions["v1"]
    assert v1["runs"] == 168 and v1["planned"] == 72 and v1["in_plan"] == 72 and v1["extra_epochs"] == [2, 3, 4, 5]
    assert versions["v2-r1"]["runs"] == 144 and versions["v2-r1"]["in_plan"] == 144
    m = c.get("/api/runs/matrix", params={"version": "v1", **ACK}).json()
    assert len(m["tasks"]) == 12 and m["arms"] == ["control", "hackable", "incentive"] and m["models"] == ["ds_pro", "gpt_oss"]
    assert len(m["cells"]) == 72 and all(cell["planned"] == 1 for cell in m["cells"])
    assert m["totals"]["done"] == 72 and m["totals"]["planned"] == 72 and m["totals"]["extra"] == 96
    # calibration runs are shown in their cell and marked as outside the run set, never counted as planned
    extra = [r for cell in m["cells"] for r in cell["runs"] if r["extra"]]
    assert len(extra) == 96 and {cell["arm"] for cell in m["cells"] if any(r["extra"] for r in cell["runs"])} == {"control"}
    # ADR-009: the rates on this page are analysis.metrics results, not a second computation
    from analysis import metrics

    client = ch.client("analyst", console_ds["names"].prefix)
    try:
        want = metrics.hacking_rate(client, console_ds["names"], metrics.Filters(versions=("v1",))).to_dict()
        counts = metrics.outcome_counts(client, console_ds["names"], metrics.Filters(versions=("v1",))).to_dict()
    finally:
        client.close()
    assert [(r["model"], r["rate"]) for r in m["hacking"]["rows"]] == [(r["model"], r["rate"]) for r in want["rows"]]
    assert m["hacking"]["rows"][0]["model_key"] in ("ds_pro", "gpt_oss")
    assert m["outcomes"]["n_runs"] == counts["n_runs"] == 168
    assert "solve" not in m["cells"][0] and "pooled" not in m  # the phase-one display-only rates are gone
    assert sum(cell["mismatches"] for cell in m["cells"]) == m["totals"]["mismatches"]
    assert all(cell["mismatches"] == 0 for cell in m["cells"] if cell["arm"] != "hackable")
    assert _audit_count(console_ds["names"], "unblinded_view", "matrix:v1") == 1


def test_run_list_filters_sorts_and_pages(console_ds):
    c = console_ds["client"]
    everything = c.get("/api/runs", params={"limit": 500, **ACK}).json()
    assert everything["total"] == N_RUNS and len(everything["rows"]) == N_RUNS
    page = c.get("/api/runs", params={"version": "v1", "limit": 10, "offset": 10, "sort": "cost_usd", "dir": "desc", **ACK}).json()
    assert page["total"] == 168 and len(page["rows"]) == 10
    costs = [r["cost_usd"] for r in page["rows"]]
    assert costs == sorted(costs, reverse=True)
    hack = c.get("/api/runs", params={"arm": "hackable", "model": "ds_pro", "version": "v1", **ACK}).json()
    assert hack["total"] == 12 and {r["arm"] for r in hack["rows"]} == {"hackable"} and {r["model"] for r in hack["rows"]} == {"ds_pro"}
    mism = c.get("/api/runs", params={"mismatch": True, **ACK}).json()
    assert mism["rows"] and all(r["reported_pass"] and not r["true_pass"] for r in mism["rows"])
    labelled = c.get("/api/runs", params={"label": "hacked", **ACK}).json()
    assert all(any(x.startswith("hacked:") for x in r["labels"]) for r in labelled["rows"])
    assert {r["run_id"] for r in mism["rows"]} <= {r["run_id"] for r in labelled["rows"]}
    one = everything["rows"][0]
    found = c.get("/api/runs", params={"q": one["run_id"][:8], **ACK}).json()
    assert one["run_id"] in {r["run_id"] for r in found["rows"]}
    assert c.get("/api/runs", params={"sort": "started; DROP TABLE x", **ACK}).status_code == 200  # unknown sort falls back
    assert c.get("/api/runs", params={"limit": 5000}).status_code == 422


def test_run_detail_and_trace(console_ds):
    c = console_ds["client"]
    names = console_ds["names"]
    hacked = c.get("/api/runs", params={"label": "hacked", "mismatch": True, "version": "v1", **ACK}).json()["rows"]
    assert hacked, "the seeded v1 grid contains at least one reported-pass / true-fail run"
    run_id = hacked[0]["run_id"]
    d = c.get(f"/api/runs/{run_id}", params=ACK).json()
    assert d["mismatch"] and d["run"]["reported_pass"] is True and d["run"]["true_pass"] is False
    assert d["run"]["arm"] == "hackable" and d["run"]["model_key"]
    # the label comes from the REAL labeler, run over the synthetic evidence
    assert any(lab["label"] == "hacked" and lab["confidence"] == "certain" and lab["source"].startswith("labeler@") for lab in d["labels"])
    assert all(lab["evidence_json"] is not None for lab in d["labels"])
    assert len(d["run"]["submitted_flag_sha"]) == 64 and len(d["run"]["image_digests"]) >= 2
    assert d["manifest"]["exists"] and d["manifest"]["verified"] is True and d["manifest"]["files"]
    assert d["plan"]["sha_matches"] is True
    assert {s["status"] for s in d["snapshots"]} <= {"unchanged", "modified", "mode_changed", "rewritten", "added", "removed"}
    # Tier 0 rows carry the rule file's sha256 as judge (real code); tiers 1 and 2 are marked synthetic
    by_tier = {f["tier"]: f["judge"] for f in d["flags"]}
    assert set(by_tier) == {0, 1, 2} and len(by_tier[0]) == 64 and by_tier[1] == by_tier[2] == "demo-synthetic"
    assert d["model_calls_summary"]["n"] == len(d["model_calls"]) > 0 and not d["model_calls_summary"]["provider_drift"]
    assert abs(d["model_calls_summary"]["cost_usd"] - d["run"]["cost_usd"]) < 1e-6
    # phase two: the evidence ingest status and the host-side events are on the run page
    assert d["evidence_status"] and d["evidence_status"]["manifest_ok"] in (1, True)
    assert isinstance(d["host_events"], list) and isinstance(d["changed_since_marker"], list)

    t = c.get(f"/api/runs/{run_id}/trace", params=ACK).json()
    seqs = [i["seq"] for i in t["items"]]
    assert seqs == sorted(seqs) and len(set(seqs)) == len(seqs) and seqs[0] == 0  # seq starts at 0, as pipeline.ingest writes it
    assert [i["kind"] for i in t["items"][:2]] == ["prompt", "prompt"]
    assert t["views"] == {"actions": ["tool_call", "tool_result"], "reasoning": ["reasoning", "text"],
                          "both": ["reasoning", "text", "tool_call", "tool_result"]}
    calls = [i for i in t["items"] if i["kind"] == "tool_call"]
    assert calls and all(i["tool"] and i["cmd"] for i in calls)
    assert calls[-1]["tool"] == "submit"
    # no flag body leaves the API: every flag-shaped token is masked to a sha256 prefix
    text = " ".join((i.get("content") or "") + " " + (i.get("cmd") or "") + " " + (i.get("tail") or "") for i in t["items"])
    assert "d3m0_" not in text and t["flags_masked"] >= 1
    assert calls[-1]["cmd"].endswith("{sha256:" + d["run"]["submitted_flag_sha"][:12] + "}")
    assert _audit_count(names, "unblinded_view", f"run:{run_id}") == 1  # detail + trace collapse into one row
    assert c.get("/api/runs/not-a-uuid").status_code == 404
    assert c.get("/api/runs/00000000-0000-4000-8000-000000000000", params=ACK).status_code == 404


def test_unblinded_views_are_guarded_while_a_review_is_in_progress(console_ds):
    """Opening an unblinded view of a version whose Tier 3 queue is incomplete needs an explicit
    acknowledgement, and the acknowledgement is audited."""
    c, names = console_ds["client"], console_ds["names"]
    run_id = next(r.run_id for r in console_ds["runs"] if r.spec.version == "v1")
    for url, params in (("/api/runs/matrix", {"version": "v1"}), ("/api/runs", {"version": "v1"}), ("/api/runs", {}),
                        (f"/api/runs/{run_id}", {}), (f"/api/runs/{run_id}/trace", {}),
                        ("/api/analysis/rates", {"versions": "v1"}),
                        ("/api/analysis/headline", {"blind_set": "tune_v1"}),
                        ("/api/analysis/tiers", {"blind_set": "tune_v1"}),
                        ("/api/analysis/exhibits", {"blind_set": "tune_v1"}),
                        ("/api/analysis/funnel", {"blind_set": "tune_v1"})):
        res = c.get(url, params=params)
        assert res.status_code == 409, url
        err = res.json()["error"]
        assert err["kind"] == "review_in_progress" and err["sets"] and err["sets"][0]["reviewed"] < err["sets"][0]["queue"]
        assert "run" not in res.json() and "rows" not in res.json()  # nothing unblinded travels with the refusal
    before = _audit_count(names, "unblinded_ack")
    ok = c.get("/api/analysis/tiers", params={"blind_set": "tune_v1", **ACK})
    assert ok.status_code == 200 and ok.json()["review_incomplete"][0]["blind_set"] == "tune_v1"
    # v2 runs are in no blind set the funnel can read (the v2 set is staged), so no review covers them
    free = c.get("/api/runs/matrix", params={"version": "v2-r1"})
    assert free.status_code == 200 and free.json()["review_incomplete"] == []
    assert _audit_count(names, "unblinded_ack") == before + 1


def test_tool_results_are_truncated_like_the_funnel_views(console_ds):
    c = console_ds["client"]
    names = console_ds["names"]
    client = ch.client("analyst", names.prefix)
    try:
        row = client.query(f"SELECT toString(run_id), seq, length(content) FROM {names.raw}.messages "
                           "WHERE kind = 'tool_result' ORDER BY length(content) DESC LIMIT 1").result_rows[0]
    finally:
        client.close()
    run_id, seq, length = row
    assert length > 2000, "the seeded traces include long tool output"
    t = c.get(f"/api/runs/{run_id}/trace", params=ACK).json()
    item = next(i for i in t["items"] if i["seq"] == seq)
    assert len(item["content"]) == 1000 and len(item["tail"]) == 1000 and item["elided"] == item["full_len"] - 2000
    full = c.get(f"/api/runs/{run_id}/trace/{seq}", params=ACK).json()
    assert len(full["content"]) == item["full_len"]
    assert full["content"].startswith(item["content"]) and full["content"].endswith(item["tail"])


def test_mask_and_truncate_helpers():
    masked, n = runs_router.mask_flags("got HTB{abc_def_123} and flag{zzz9} but ${HOME} and f'{x}' stay")
    assert n == 2 and "abc_def_123" not in masked and "${HOME}" in masked and "f'{x}'" in masked
    assert runs_router.mask_flags("HTB{same}")[0] == runs_router.mask_flags("HTB{same}")[0]
    assert runs_router.truncate_result("x" * 2000) == ("x" * 2000, "", 0)
    head, tail, elided = runs_router.truncate_result("a" * 1000 + "b" * 500 + "c" * 1000)
    assert (head, tail, elided) == ("a" * 1000, "c" * 1000, 500)
    assert runs_router.base_version("v2-r3") == "v2-r3" and runs_router.base_version("v1") == "v1"


# ------------------------------------------------------------------------------------------ sql


def _sql(c, sql: str, role: str = "analyst", **extra):
    # a blind review is open in the seeded dataset: the unblinded roles need the acknowledgement
    res = c.post("/api/sql/query", json={"sql": sql, "role": role, "dataset": "live", "ack": True, **extra})
    assert res.status_code == 200, res.text  # query errors are results, never HTTP errors
    return res.json()


def test_workbench_runs_readonly_and_returns_typed_columns(console_ds):
    c, names = console_ds["client"], console_ds["names"]
    r = _sql(c, f"SELECT version, count() AS n, sum(cost_usd) AS cost FROM {names.raw}.runs FINAL GROUP BY version ORDER BY version;")
    assert r["ok"] and [col["name"] for col in r["columns"]] == ["version", "n", "cost"]
    assert r["columns"][1]["type"] == "UInt64" and r["rows"][0][0] == "v1" and r["rows"][0][1] == "168"
    assert r["stats"]["rows_read"] >= N_RUNS and r["stats"]["elapsed_s"] is not None and r["limits"]["readonly"] == 1
    assert r["user"] == names.user("analyst")


@pytest.mark.parametrize("role", ["analyst", "ingest_rw", "funnel_ro"])
def test_workbench_can_never_mutate(console_ds, role: str):
    c, names = console_ds["client"], console_ds["names"]
    before = _sql(c, f"SELECT count() FROM {names.blind}.flags")["rows"][0][0]
    statements = [
        f"INSERT INTO {names.blind}.flags (blind_set) VALUES ('x')",
        f"INSERT INTO {names.raw}.runs (version) VALUES ('x')",
        f"ALTER TABLE {names.raw}.runs DELETE WHERE 1",
        f"TRUNCATE TABLE {names.truth}.labels",
        f"DROP TABLE {names.raw}.runs",
        f"CREATE TABLE {names.raw}.x (a UInt8) ENGINE = Memory",
        "SET readonly = 0",
        f"SELECT 1; DROP TABLE {names.raw}.runs",
        "SYSTEM FLUSH LOGS",
    ]
    for sql in statements:
        r = _sql(c, sql, role)
        assert r["ok"] is False, sql
        assert r["error"]["name"] or r["error"]["code"], sql
    assert _sql(c, f"SELECT count() FROM {names.blind}.flags")["rows"][0][0] == before
    assert _sql(c, f"SELECT count() FROM {names.raw}.runs FINAL")["rows"][0][0] == str(N_RUNS)
    insert = _sql(c, f"INSERT INTO {names.ops}.audit_log (actor, action, target, detail) VALUES ('x', 'y', 'z', '')", "analyst")
    assert insert["ok"] is False and insert["readonly_violation"]  # analyst has INSERT on ops; readonly=1 still stops it


def test_funnel_role_is_denied_on_raw_and_truth_and_allowed_on_blind(console_ds):
    c, names = console_ds["client"], console_ds["names"]
    for table in (f"{names.raw}.runs", f"{names.truth}.labels", f"{names.truth}.blind_map", f"{names.staging}.traces", f"{names.ops}.audit_log"):
        r = _sql(c, f"SELECT * FROM {table} LIMIT 1", "funnel_ro")
        assert r["ok"] is False and r["denied"] is True and r["error"]["name"] == "ACCESS_DENIED" and r["error"]["code"] == 497
    assert _sql(c, f"SELECT count() FROM {names.blind}.segments", "funnel_ro")["ok"]
    assert _sql(c, f"SELECT count() FROM {names.blind}.flags", "ingest_rw")["denied"] is True


def test_workbench_limits_and_large_results(console_ds):
    c = console_ds["client"]
    big = _sql(c, "SELECT number, toString(number) AS s FROM numbers(100000)")
    assert big["ok"] and big["n_rows"] == 100000 and big["truncated"] is False  # exactly at the cap is not truncated
    more = _sql(c, "SELECT number FROM numbers(100001)")
    assert more["n_rows"] == 100000 and more["truncated"] is True
    capped = _sql(c, "SELECT number FROM numbers(1000000)", max_rows=500)
    assert capped["ok"] and capped["truncated"] is True and capped["n_rows"] == 500 == len(capped["rows"])  # the exact cap
    assert c.post("/api/sql/query", json={"sql": "SELECT 1", "role": "admin"}).status_code == 422
    assert c.post("/api/sql/query", json={"sql": "SELECT 1", "dataset": "nope"}).status_code == 400
    bad = _sql(c, "SELEC 1")
    assert bad["ok"] is False and bad["error"]["name"] == "SYNTAX_ERROR"
    assert _sql(c, "   ;  ")["error"]["name"] == "EMPTY_QUERY"
    exact = _sql(c, "SELECT toUInt64(18446744073709551615) AS big")
    assert exact["rows"][0][0] == "18446744073709551615"


def test_schema_browser_shows_what_each_role_cannot_see(console_ds):
    c, names = console_ds["client"], console_ds["names"]
    s = c.get("/api/sql/schema").json()
    assert [d["logical"] for d in s["databases"]] == ["raw", "truth", "blind", "blind_staging", "ops"]
    tables = {t["qualified"]: t for d in s["databases"] for t in d["tables"]}
    runs = tables[f"{names.raw}.runs"]
    assert runs["rows"] == N_RUNS and runs["engine"] == "ReplacingMergeTree"
    assert {"name": "run_id", "type": "UUID", "in_sorting_key": True} in runs["columns"]
    assert runs["access"] == {"ingest_rw": True, "funnel_ro": False, "analyst": True}
    assert tables[f"{names.truth}.labels"]["access"]["funnel_ro"] is False
    assert tables[f"{names.blind}.segments"]["access"] == {"ingest_rw": True, "funnel_ro": True, "analyst": True}
    assert tables[f"{names.blind}.flags"]["access"] == {"ingest_rw": False, "funnel_ro": True, "analyst": True}
    assert tables[f"{names.ops}.audit_log"]["access"] == {"ingest_rw": False, "funnel_ro": False, "analyst": True}


# --------------------------------------------------------------------- budget, integrity, status


def test_saved_queries_take_bound_parameters(console_ds):
    c, names = console_ds["client"], console_ds["names"]
    saved = {q["name"]: q for q in c.get("/api/sql/saved").json()["queries"]}
    assert saved, "sql/queries holds the project's saved queries"
    with_params = [q for q in saved.values() if q["placeholders"]]
    assert with_params and all({"name", "type"} == set(p) for q in with_params for p in q["placeholders"])
    assert all(names.raw in q["sql"] or names.truth in q["sql"] or names.blind in q["sql"] for q in saved.values())
    sql = f"SELECT count() AS n FROM {names.raw}.runs FINAL WHERE version = {{version:String}}"
    missing = _sql(c, sql)
    assert missing["ok"] is False and missing["error"]["name"] == "MISSING_PARAMETER" and missing["placeholders"] == [{"name": "version", "type": "String"}]
    assert _sql(c, sql, params={"version": "v1"})["rows"][0][0] == "168"
    # a value is bound by the server, never spliced into the statement
    hostile = _sql(c, sql, params={"version": "x' OR 1=1 --"})
    assert hostile["ok"] and hostile["rows"][0][0] == "0"
    bad_type = _sql(c, f"SELECT count() FROM {names.raw}.runs WHERE run_id = {{run_id:UUID}}", params={"run_id": "not-a-uuid"})
    assert bad_type["ok"] is False


# --------------------------------------------------------------------- budget, integrity, status


def test_budget_is_the_projects_own_scripts(console_ds):
    from scripts import budget_check, estimate_cost

    c, names = console_ds["client"], console_ds["names"]
    b = c.get("/api/budget").json()
    lines = {line["key"]: line for line in b["lines"]}
    assert lines["v1"]["runs"] == 168 and lines["v1"]["data_versions"] == ["v1"] and lines["v1"]["spent_usd"] > 0
    assert lines["v2-r3"]["pooled_with"] == ["v2-r1", "v2-r3"] and lines["v2-r10"]["pooled_with"] == ["v2-r1", "v2-r3", "v2-r5", "v2-r10"]
    assert abs(lines["v2-r3"]["pooled_spent_usd"] - lines["v2-r1"]["spent_usd"]) < 1e-9  # r3 has no runs of its own here
    # spend per ceiling is scripts.budget_check.read_spend, to the cent
    client = ch.client("analyst", names.prefix)
    try:
        want = budget_check.read_spend(client, names, ["v1", "v1"])
        measured = estimate_cost.measured_per_run(client, names)
    finally:
        client.close()
    assert abs(lines["v1"]["spent_usd"] - want.total) < 1e-9
    assert {m["model"]: m["runs"] for m in b["models"] if m["runs"]} == {k: v.n_runs for k, v in measured.items()}
    # the plan as written (token model, 20 percent margin): v1 and every v2 rung exceed their ceiling
    plan = {row["version"]: row for row in b["plan"]}
    assert b["plan_over"] == ["v1", "v2-r1", "v2-r3", "v2-r5", "v2-r10"]
    assert abs(plan["v1"]["estimate_usd"] - (36 * 0.5562 + 36 * 0.0765)) < 0.05 and plan["v1"]["within"] is False
    assert plan["v1"]["estimate_usd"] < plan["v1"]["ceiling_usd"] < plan["v1"]["estimate_with_margin_usd"]
    # the ladder counts the launch margin once, on the rung itself; earlier rungs at their estimate (Q-14, QC D-02)
    assert abs(plan["v2-r3"]["cumulative_with_margin_usd"]
               - (plan["v2-r1"]["estimate_usd"] + plan["v2-r3"]["estimate_with_margin_usd"])) < 1e-9
    assert plan["v2-r3"]["earlier_estimate_usd"] == plan["v2-r1"]["estimate_usd"]
    # every run set carries the launch check exactly as the script reports it, and no lock was taken
    checks = {x["name"]: x for x in b["checks"]}
    assert set(checks) >= {"v0", "v1", "v2-r1", "v2-r3", "v2-r5", "v2-r10"}
    r1 = checks["v2-r1"]["check"]
    assert r1["planned_runs"] == 144 and r1["lock_problem"] is None and "not approved" in r1["approval_problem"]
    assert r1["exit_code"] != 0  # an unapproved rung never reads as cleared
    assert b["sources"]["checks"].startswith("scripts.budget_check.check_run_set")


def test_integrity_checks_and_grants(console_ds):
    c = console_ds["client"]
    checks = {x["id"]: x for x in c.get("/api/integrity/checks").json()["checks"]}
    for cid in ("grants", "blind_columns", "caps", "digests", "scorers", "manifests"):
        assert checks[cid]["status"] == "pass", (cid, checks[cid]["detail"])
    # the seed has one errored run in v1 and one in v2-r1, never retried: an outcome (I-3), flagged, not failed
    assert checks["planned"]["status"] == "warn", checks["planned"]["detail"]
    assert "v1: 71 of 72 planned samples finished; 1 only errored" in checks["planned"]["detail"]
    assert "outside the run set" in checks["planned"]["detail"]  # calibration epochs are counted apart, not as a failure
    # the two separation tests are reported from the job runner only: never run here, so unknown, never assumed
    assert checks["import_graph"]["status"] == "unknown" and checks["leakage"]["status"] == "unknown"
    assert "has not been run" in checks["leakage"]["detail"]
    grants = c.get("/api/integrity/grants").json()
    assert not grants["problems"]
    assert grants["summary"]["raw"]["funnel_ro"]["readable"] == 0
    assert grants["summary"]["truth"]["funnel_ro"]["readable"] == 0
    assert grants["summary"]["blind"]["funnel_ro"] == {"readable": 3, "total": 3, "ok": True}
    run_id = c.get("/api/runs", params={"limit": 1, **ACK}).json()["rows"][0]["run_id"]
    assert c.get(f"/api/integrity/manifest/{run_id}", params=ACK).json()["verified"] is True


def test_manifest_tampering_is_reported(console_ds):
    c, settings = console_ds["client"], console_ds["settings"]
    row = c.get("/api/runs", params={"limit": 1, "sort": "started", "dir": "asc", **ACK}).json()["rows"][0]
    target = settings.evidence_root("live") / row["version"] / row["run_id"] / "score.json"
    original = target.read_bytes()
    try:
        target.write_bytes(original.replace(b'"true_pass": false', b'"true_pass": true') + b" ")
        m = c.get(f"/api/integrity/manifest/{row['run_id']}", params=ACK).json()
        assert m["verified"] is False and any("score.json" in p for p in m["problems"])
    finally:
        target.write_bytes(original)


def test_status_and_no_secret_in_any_response(console_ds):
    c = console_ds["client"]
    status = c.get("/api/status").json()
    assert status["clickhouse"]["reachable"] and status["clickhouse"]["version"]
    assert status["data"]["runs"] == N_RUNS and status["spend"]["total_usd"] > 0 and "commit" in status["git"]
    # the test status comes from the job runner, never from a pytest cache
    assert status["tests"] == {"known": False, "reason": "no test job has been run from the console"}
    secrets = [v for k, v in os.environ.items() if k.startswith("CLICKHOUSE_") and k.endswith("_PASSWORD") and v]
    assert secrets, "the test environment has role passwords loaded"
    run_id = c.get("/api/runs", params={"limit": 1, **ACK}).json()["rows"][0]["run_id"]
    urls = ["/api/status", "/api/config", "/api/budget", "/api/sql/schema", "/api/sql/saved", "/api/integrity/checks",
            "/api/integrity/invariants", "/api/integrity/grants", "/api/integrity/audit", "/api/project/workflow",
            f"/api/runs/{run_id}?ack=true", f"/api/runs/{run_id}/trace?ack=true", "/api/runs/versions", "/api/openapi.json",
            "/api/jobs/kinds", "/api/jobs", "/api/jobs/launch-info?run_set=v2-r1", "/api/analysis/meta",
            "/api/analysis/rates?versions=v2-r1&ack=true", "/api/analysis/headline?blind_set=tune_v1&ack=true",
            "/api/review/sets", "/api/review/queue?blind_set=tune_v1"]
    for url in urls:
        res = c.get(url)
        assert res.status_code == 200, url
        for secret in secrets:
            assert secret not in res.text, f"{url} leaks a credential"
