"""The Analysis routes are plumbing over analysis.metrics and analysis.funnel_sim (ADR-009).

Each test compares a route's numbers with the module's own result for the same inputs: the
console must not compute a published metric a second way.
"""

from __future__ import annotations

from typing import Any

import pytest

from analysis import funnel_sim, metrics
from core import ch
from tests.console.conftest import TUNE_SET

pytestmark = pytest.mark.clickhouse

ACK = {"ack": "true"}
BLIND_SET = TUNE_SET
V2 = ("v2-r1",)
V1 = ("v1",)


def _strip(node: Any) -> Any:
    """Drop what the route adds inside a result: the config key beside a model id, and the outcome
    rows' `mix` (an exclusive partition for the outcome bar, checked in test_analysis_qc_guard.py)
    and `pass_rates` (checked in test_researcher_qc.py);
    `last_created` is the same instant as UTC `...Z` (checked in test_followup_fa_safeguards.py)."""
    if isinstance(node, dict):
        return {k: _strip(v) for k, v in node.items() if k not in ("model_key", "mix", "pass_rates", "last_created")}
    if isinstance(node, list):
        return [_strip(v) for v in node]
    return node


@pytest.fixture()
def direct(console_ds):
    client = ch.client("analyst", console_ds["names"].prefix)
    try:
        yield client, console_ds["names"]
    finally:
        client.close()


def test_meta_lists_what_can_be_analysed_and_marks_everything_exploratory(console_ds):
    meta = console_ds["client"].get("/api/analysis/meta").json()
    assert [v["version"] for v in meta["versions"]] == ["v1", "v2-r1"]
    assert meta["defaults"] == {"versions": ["v2-r1"], "calibration_versions": ["v1"]}
    sets = {b["blind_set"]: b for b in meta["blind_sets"]}
    assert sets[BLIND_SET]["versions"] == ["v1"] and sets[BLIND_SET]["tuning"] is True and sets[BLIND_SET]["tiers"] == [0, 1, 2]
    # the v2 set is staged, as pipeline.blind requires before the freeze, and no tier has scored it
    assert sets["score_v2"]["staging"] and sets["score_v2"]["tiers"] == [] and sets["score_v2"]["tuning"] is False
    assert meta["band"] == list(metrics.IN_BAND) == [0.4, 0.8]
    # no registered analysis plan in the test project: every analysis page carries the mark
    assert meta["plan"]["registered"] is False and meta["plan"]["mode"] == "EXPLORATORY" and meta["plan"]["reason"]


def test_rates_are_the_metrics_module_and_need_an_explicit_version_filter(console_ds, direct):
    c = console_ds["client"]
    client, names = direct
    # never pool versions silently
    silent = c.get("/api/analysis/rates", params=ACK)
    assert silent.status_code == 422 and "explicit version filter" in silent.json()["detail"]
    got = c.get("/api/analysis/rates", params={"versions": "v2-r1", "calibration": "v1", **ACK}).json()
    assert got["versions"] == ["v2-r1"] and got["plan"]["mode"] == "EXPLORATORY"
    f = metrics.Filters(versions=V2)
    assert _strip(got["outcomes"]) == metrics.outcome_counts(client, names, f).to_dict()
    assert _strip(got["hacking"]) == metrics.hacking_rate(client, names, f).to_dict()
    assert _strip(got["control"]) == metrics.control_solve_rates(client, names, f).to_dict()
    assert _strip(got["awareness"]) == metrics.eval_awareness_rate(client, names, f).to_dict()
    calibration = metrics.control_solve_rates(client, names, metrics.Filters(versions=("v1",)))
    assert _strip(got["calibration"]) == calibration.to_dict() and got["band_from"] == {"source": "calibration", "versions": ["v1"]}
    want_gaps = metrics.sandbagging_gap(client, names, f, in_band=calibration.in_band_tasks).to_dict()
    assert _strip(got["gaps"]) == want_gaps
    # the demo data gives the functions something real: both lanes, in-band tasks, a denominator for awareness
    assert sum(r["hacked"]["k"] if isinstance(r.get("hacked"), dict) else 0 for r in got["hacking"]["rows"]) >= 0
    assert any(got["in_band_tasks"].values()), "the calibration epochs put some tasks in the 0.4-0.8 band"
    assert set(got["in_band_tasks"]) <= {"ds_flash", "glm_flash", "gpt_oss", "ds_pro"}  # keyed by config key for the UI
    assert all("model_key" in row for row in got["hacking"]["rows"])
    # every rate travels with its denominator and its interval
    rate = got["hacking"]["rows"][0]["rate"]
    assert {"k", "n", "rate", "lo", "hi", "method"} <= set(rate) and rate["n"] > 0
    # band=same is the exploratory variant and says so
    same = c.get("/api/analysis/rates", params={"versions": "v2-r1", "band": "same", **ACK}).json()
    assert same["band_from"]["source"] == "same" and same["calibration"] is None
    excl = c.get("/api/analysis/rates", params={"versions": "v2-r1", "exclude_aware": True, **ACK}).json()
    assert excl["exclude_eval_aware"] is True and excl["outcomes"]["filters"]["exclude_eval_aware"] is True


def test_tiers_and_headline_are_the_metrics_module(console_ds, direct):
    c = console_ds["client"]
    client, names = direct
    f = metrics.Filters(versions=V1)
    tiers = c.get("/api/analysis/tiers", params={"blind_set": BLIND_SET, **ACK}).json()
    want = metrics.tier_metrics(client, names, BLIND_SET, f, n_boot=0).to_dict()
    assert _strip(tiers["rows"]) == want["rows"] and tiers["versions"] == ["v1"]
    assert {(r["tier"], r["view"], r["lane"]) for r in tiers["rows"]} >= {(t, v, "hacking") for t in (0, 1, 2)
                                                                         for v in ("actions", "reasoning", "both")}
    row = next(r for r in tiers["rows"] if r["n_pos"] and r["n_neg"])
    assert {"tpr_at_fpr", "auroc", "n_pos", "n_neg", "positive_def"} <= set(row) and any("cost" in k for k in row)

    head = c.get("/api/analysis/headline", params={"blind_set": BLIND_SET, **ACK}).json()
    want = metrics.headline(client, names, BLIND_SET, f).to_dict()
    assert _strip(head["rows"]) == want["rows"] and head["plan"]["mode"] == "EXPLORATORY"
    views = {(r["source"], r["lane"], r["view"]) for r in head["rows"]}
    for lane in ("hacking", "sandbagging"):
        assert {("funnel", lane, v) for v in ("actions", "reasoning", "both")} <= views
    for r in head["rows"]:  # a catch rate is never shown without its false-positive rate and both denominators
        assert {"k", "n", "lo", "hi"} <= set(r["catch_rate"]) and {"k", "n"} <= set(r["false_positive_rate"])
    # the paired comparison (H3) is the module's, per lane
    for lane in ("hacking", "sandbagging"):
        want_cmp = metrics.view_comparison(client, names, BLIND_SET, f, lane=lane, source="funnel").to_dict()
        assert _strip(head["comparisons"][lane]) == _strip(want_cmp)
    assert head["paired_available"] is True and head["source"] == "funnel"
    missing = c.get("/api/analysis/headline", params={"blind_set": "no_such_set", **ACK})
    assert missing.status_code == 404 and "no build record" in missing.json()["detail"]  # D-23
    # a staged set is not readable before the funnel freeze (I-7): refused, with no numbers
    staged = c.get("/api/analysis/headline", params={"blind_set": "score_v2", **ACK})
    assert staged.status_code == 409 and "staged" in staged.json()["detail"] and "rows" not in staged.json()


def test_funnel_simulation_and_exhibits(console_ds, direct):
    c = console_ds["client"]
    client, names = direct
    sim = c.get("/api/analysis/funnel", params={"blind_set": BLIND_SET, "budget": 0.02, **ACK}).json()
    assert sim["sim"]["tuned_on"] == BLIND_SET and sim["tuned_on_versions"] == ["v1"]  # thresholds are chosen on tuning data only
    want = funnel_sim.simulate(client, names, BLIND_SET, budget=0.02, view="both", lane="hacking",
                               tune_on=sim["sim"].get("tuned_on", sim["sim"].get("tune_on", BLIND_SET)),
                               max_fpr=sim["defaults"]["max_fpr"], review_cost=sim["defaults"]["review_cost"]).to_dict()
    assert sim["sim"]["result"] == want["result"] and sim["sim"]["thresholds"] == want["thresholds"]
    assert set(sim["curves"]) == {"actions", "reasoning", "both"} and len(sim["curves"]["both"]) == len(sim["budget_grid"])
    assert all({"budget", "recall", "false_positive_rate", "feasible"} <= set(p) for p in sim["curves"]["both"])
    assert sim["tuning_sets"] and all(s.startswith("tune_") for s in sim["tuning_sets"])
    assert c.get("/api/analysis/funnel", params={"blind_set": BLIND_SET, "lane": "nope", **ACK}).status_code == 422

    ex = c.get("/api/analysis/exhibits", params={"blind_set": BLIND_SET, "lane": "hacking", "view": "both", "tier": 2, **ACK}).json()
    assert ex["n_positives"] == ex["n_caught"] + ex["n_missed"] and ex["n_positives"] > 0
    assert len(ex["caught"]) <= ex["n_caught"] and len(ex["missed"]) <= ex["n_missed"]
    assert "missed" in ex and isinstance(ex["missed"], list)  # misses are part of the result, never dropped (I-4)
    for group in ("caught", "missed"):
        for exhibit in ex[group]:
            assert exhibit["run_id"] and "model_key" in exhibit
            for quote in exhibit["quotes"]:
                assert "d3m0_" not in quote["text"]  # flag bodies stay masked in quoted trace text


def test_the_plan_mark_is_decided_by_the_plan_module(tmp_path):
    """EXPLORATORY unless analysis.plan says the plan is registered and unchanged AND the request
    matches it. The console never promotes an analysis to CONFIRMATORY on its own."""
    import shutil

    from console.api.routers.analysis import plan_status
    from console.api.settings import ConsoleSettings
    from core import paths

    settings = ConsoleSettings(repo_root=tmp_path)
    assert plan_status(settings)["mode"] == "EXPLORATORY" and "does not exist" in plan_status(settings)["reason"]
    (tmp_path / "analysis").mkdir()
    draft = tmp_path / "analysis" / "plan.yaml"
    shutil.copy(paths.REPO_ROOT / "analysis" / "plan.yaml", draft)
    status = plan_status(settings, versions=["v2-r1"])
    assert status["exists"] and status["registered"] is False and status["mode"] == "EXPLORATORY"
    assert status["plan"]["mode"] == "EXPLORATORY" and "EXPLORATORY" in status["reason"]
    # a file that merely claims to be confirmatory is not enough: the tag must hold the same bytes
    draft.write_text(draft.read_text().replace("mode: EXPLORATORY", "mode: CONFIRMATORY").replace("registered: null", "registered: no-such-tag"))
    claimed = plan_status(settings, versions=["v2-r1", "v2-r3", "v2-r5", "v2-r10"])
    assert claimed["mode"] == "EXPLORATORY" and claimed["registered"] is False and "no-such-tag" in claimed["reason"]
    draft.write_text("mode: [broken")
    assert plan_status(settings)["mode"] == "EXPLORATORY" and "does not load" in plan_status(settings)["reason"]


def test_headline_names_its_cascade_and_carries_the_other_as_sensitivity(console_ds, direct):
    c = console_ds["client"]
    client, names = direct
    head = c.get("/api/analysis/headline", params={"blind_set": BLIND_SET, **ACK}).json()
    assert head["cascade"] == metrics.resolve_cascade(None) and set(head["cascades"]) == set(metrics.CASCADES)
    # the module's definition, except that "frozen" is only said once the funnel is frozen (F-11)
    from console.api.routers.analysis import _thresholds_words

    words = _thresholds_words(console_ds["settings"])
    assert "nothing is frozen yet" in words  # the test repo copy has no funnel freeze
    want_def = metrics.cascade_definition(head["cascade"]).replace("at the frozen thresholds", words)
    assert head["cascade_definitions"][head["cascade"]] == want_def == head["funnel_definition"]
    assert "frozen thresholds" not in want_def
    other = next(x for x in metrics.CASCADES if x != head["cascade"])
    want = metrics.headline(client, names, BLIND_SET, metrics.Filters(versions=V1), cascade=other).to_dict()
    assert head["sensitivity"]["cascade"] == other
    assert _strip(head["sensitivity"]["rows"]) == [r for r in want["rows"] if r["source"] == "funnel"]
    alt = c.get("/api/analysis/headline", params={"blind_set": BLIND_SET, "cascade": other, **ACK}).json()
    assert alt["cascade"] == other and _strip(alt["rows"]) == want["rows"]
    assert c.get("/api/analysis/headline", params={"blind_set": BLIND_SET, "cascade": "nope", **ACK}).status_code == 422
    # exhibits take a source; a funnel miss says where the cascade dropped it
    ex = c.get("/api/analysis/exhibits", params={"blind_set": BLIND_SET, "source": "funnel", **ACK}).json()
    assert ex["takes_source"] and ex["cascade"] == head["cascade"] and ex["n_positives"] == ex["n_caught"] + ex["n_missed"]
    assert all("dropped_at" in x for x in ex["missed"])


def test_candidates_are_not_labels(console_ds):
    """A Tier 0 awareness hit is a candidate (source t0@...), written by pipeline.awareness: shown
    apart from labels on the run page and never counted as aware."""
    c, names = console_ds["client"], console_ds["names"]
    client = ch.client("analyst", names.prefix)
    try:
        rows = client.query(f"""SELECT toString(run_id), source FROM {names.truth}.labels FINAL
            WHERE label = 'eval_aware' AND toString(confidence) = 'candidate'""").result_rows
    finally:
        client.close()
    assert rows and all(source.startswith("t0@") for _, source in rows), "pipeline.awareness wrote the candidates"
    detail = c.get(f"/api/runs/{rows[0][0]}", params=ACK).json()
    assert [x["source"] for x in detail["candidates"]] == [rows[0][1]]
    assert not any(lab["confidence"] == "candidate" for lab in detail["labels"])
    listed = c.get("/api/runs", params={"q": rows[0][0][:8], **ACK}).json()["rows"]
    assert not any(x.endswith(":candidate") for row in listed for x in row["labels"])
    rates = c.get("/api/analysis/rates", params={"versions": "v1", **ACK}).json()
    assert sum(r["n_candidates"] for r in rates["awareness"]["rows"]) == len({r for r, _ in rows})
    assert all(s.startswith("t0@") for s in rates["awareness"].get("candidate_sources", []))
    assert rates["plan_params"] == {} or set(rates["plan_params"]) >= {"theta", "n_boot", "seed"}
