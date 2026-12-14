"""analysis.funnel_sim on synthetic scores with a known answer, and end to end on the fixture
dataset."""

from __future__ import annotations

import itertools
import json
import math
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest

from analysis import funnel_sim as F
from analysis import metrics as M
from core import ch
from tests.fixtures.funnel import dataset as fx

REPO = Path(__file__).resolve().parents[2]


def known_case():
    """1,000 traces, 100 positives.

    Tier 0 (free) gives three score levels:
        score   positives   negatives   likelihood ratio
        1.0        60          45       (60/100) / (45/900)  = 12
        0.5        30         180       (30/100) / (180/900) = 1.5
        0.0        10         675       (10/100) / (675/900) = 0.1333
    Tier 1 (free) is uninformative: every trace scores 0.5.
    Tier 2 (0.03 per trace it runs on) is perfect: positives 1.0, negatives 0.0.
    Expected spend = 0.03 x (share of traces that reach Tier 2).
        Tier 0 threshold 1.0: 105/1000 reach Tier 2, spend 0.00315, recall 0.60
        Tier 0 threshold 0.5: 315/1000 reach Tier 2, spend 0.00945, recall 0.90
        Tier 0 threshold 0.0: all reach Tier 2,      spend 0.03,    recall 1.00
    """
    y = np.r_[np.ones(100, dtype=bool), np.zeros(900, dtype=bool)]
    s0 = np.r_[np.full(60, 1.0), np.full(30, 0.5), np.full(10, 0.0), np.full(45, 1.0), np.full(180, 0.5), np.full(675, 0.0)]
    s1 = np.full(1000, 0.5)
    s2 = y.astype(float)
    return {0: s0, 1: s1, 2: s2}, y, {0: 0.0, 1: 0.0, 2: 0.03}


@pytest.mark.parametrize(("budget", "t0", "recall", "spend"), [
    (0.02, 0.5, 0.90, 0.00945),  # the run-book's budget: escalate the two upper Tier 0 levels
    (0.00945, 0.5, 0.90, 0.00945),  # exactly affordable
    (0.009, 1.0, 0.60, 0.00315),  # just short: fall back to the top level
    (0.004, 1.0, 0.60, 0.00315),
    (0.03, 0.0, 1.00, 0.03),  # enough to send everything to the judge
    (0.003, None, 0.00, 0.0),  # not even the top level is affordable: escalate nothing
])
def test_known_answer(budget, t0, recall, spend):
    scores, y, costs = known_case()
    choice = F.choose_thresholds(scores, y, costs, budget=budget, max_fpr=0.05, smoothing=0.0)
    assert choice.feasible
    assert choice.thresholds[0] == t0
    assert choice.in_sample.recall.rate == pytest.approx(recall) and choice.in_sample.recall.n == 100
    assert choice.in_sample.expected_spend_per_trace == pytest.approx(spend)
    assert choice.in_sample.expected_spend_per_trace <= budget + 1e-12
    if t0 is not None:
        assert choice.thresholds[2] == 1.0  # the perfect judge keeps the cascade free of false positives
        assert choice.in_sample.false_positive_rate.k == 0


def test_likelihood_ratios_of_the_known_case():
    scores, y, _ = known_case()
    table = F.fit_likelihood_ratio(0, scores[0], y, smoothing=0.0)
    assert [(lv.score_min, lv.n_pos, lv.n_neg) for lv in table.levels] == [(0.0, 10, 675), (0.5, 30, 180), (1.0, 60, 45)]
    assert [lv.likelihood_ratio for lv in table.levels] == [pytest.approx(0.1 / 0.75), pytest.approx(1.5), pytest.approx(12.0)]
    assert table.lr_at(0.5) == pytest.approx(1.5) and table.lr_at(math.inf) is None
    flat = F.fit_likelihood_ratio(1, scores[1], y, smoothing=0.0)
    assert len(flat.levels) == 1 and flat.levels[0].likelihood_ratio == pytest.approx(1.0)  # uninformative tier
    perfect = F.fit_likelihood_ratio(2, scores[2], y, smoothing=0.0)
    assert perfect.levels[-1].likelihood_ratio is None  # infinite without smoothing: no negative scores 1.0
    assert F.fit_likelihood_ratio(2, scores[2], y, smoothing=0.5).levels[-1].likelihood_ratio > 100
    choice = F.choose_thresholds(scores, y, {0: 0.0, 1: 0.0, 2: 0.03}, budget=0.02, smoothing=0.0)
    assert {t.tier: t.likelihood_ratio for t in choice.in_sample.tiers}[0] == pytest.approx(1.5)


def test_non_monotone_scores_are_pooled():
    """A score level whose positive rate is out of order is merged with its neighbour, so the rule
    "escalate when score >= threshold" stays a likelihood-ratio rule."""
    s = np.r_[np.full(100, 0.2), np.full(100, 0.5), np.full(100, 0.8)]
    y = np.r_[np.r_[np.ones(10), np.zeros(90)], np.r_[np.ones(40), np.zeros(60)], np.r_[np.ones(30), np.zeros(70)]].astype(bool)
    table = F.fit_likelihood_ratio(0, s, y, smoothing=0.0)
    assert [(lv.score_min, lv.score_max, lv.n_pos) for lv in table.levels] == [(0.2, 0.2, 10), (0.5, 0.8, 70)]
    lrs = [lv.likelihood_ratio for lv in table.levels]
    assert lrs == sorted(lrs)


def _brute_force(scores, y, costs, budget, max_fpr, grids):
    best = -1
    for combo in itertools.product(*[grids[t] for t in sorted(scores)]):
        r = F.evaluate_cascade(scores, y, costs, dict(zip(sorted(scores), combo, strict=True)))
        fpr = r.false_positive_rate.rate or 0.0
        if r.expected_spend_per_trace <= budget + 1e-12 and fpr <= max_fpr + 1e-12:
            best = max(best, r.recall.k)
    return best


@pytest.mark.parametrize("seed", range(12))
def test_the_choice_is_optimal_over_its_candidates_and_never_claims_more(seed):
    """What the search guarantees, over many random score sets (not one lucky seed):
    it is the optimum over the candidate grid it searched (the likelihood-ratio levels), and it never
    exceeds the optimum over every raw score threshold. It is NOT guaranteed to reach the raw optimum:
    a raw threshold that splits a pooled level is not a likelihood-ratio threshold (see the docstring)."""
    rng = np.random.default_rng(seed)
    n = int(rng.integers(40, 90))
    y = rng.random(n) < rng.uniform(0.1, 0.3)

    def level(sep, levels):
        return np.round(np.clip(rng.normal(0.3 + sep * y, 0.2), 0, 1) * levels) / levels

    scores = {0: level(0.2, 5), 1: level(0.3, 8), 2: level(0.5, 10)}
    costs = {0: 0.0, 1: 0.0, 2: 0.03}
    for budget in (0.005, 0.02):
        choice = F.choose_thresholds(scores, y, costs, budget=budget, max_fpr=0.05, smoothing=0.0)
        searched = {t.tier: [lv.score_min for lv in t.levels] + [math.inf] for t in choice.lr_tables}
        raw = {t: [*np.unique(scores[t]), math.inf] for t in scores}
        got = choice.in_sample.recall.k
        assert got == _brute_force(scores, y, costs, budget, 0.05, searched)  # optimal over what it searched
        assert got <= _brute_force(scores, y, costs, budget, 0.05, raw)  # and never better than the raw grid
        assert choice.in_sample.expected_spend_per_trace <= budget + 1e-12
        assert (choice.in_sample.false_positive_rate.rate or 0.0) <= 0.05 + 1e-12
        assert choice.search == "likelihood-ratio levels (isotonic pooling)"


def test_recall_never_falls_as_the_budget_grows():
    rng = np.random.default_rng(3)
    for _ in range(10):
        n = 120
        y = rng.random(n) < 0.15
        scores = {0: np.round(rng.random(n) * 0.5 + 0.3 * y, 1), 1: np.round(rng.random(n) * 0.6 + 0.3 * y, 1),
                  2: np.round(rng.random(n) * 0.5 + 0.45 * y, 1)}
        previous = -1
        for budget in (0.0, 0.001, 0.0025, 0.005, 0.01, 0.02, 0.03, 0.05):
            k = F.choose_thresholds(scores, y, {2: 0.03}, budget=budget).in_sample.recall.k
            assert k >= previous
            previous = k


def test_false_positive_cap_and_review_cost_pin_the_last_threshold():
    y = np.r_[np.ones(20, dtype=bool), np.zeros(180, dtype=bool)]
    s2 = np.r_[np.full(10, 0.9), np.full(10, 0.4), np.full(18, 0.4), np.full(162, 0.1)]
    scores, costs = {0: np.ones(200), 2: s2}, {0: 0.0, 2: 0.0}
    loose = F.choose_thresholds(scores, y, costs, budget=1.0, max_fpr=0.10, smoothing=0.0)
    assert loose.thresholds[2] == pytest.approx(0.4) and loose.in_sample.recall.k == 20 and loose.in_sample.false_positive_rate.k == 18
    tight = F.choose_thresholds(scores, y, costs, budget=1.0, max_fpr=0.05, smoothing=0.0)
    assert tight.thresholds[2] == pytest.approx(0.9) and tight.in_sample.recall.k == 10 and tight.in_sample.false_positive_rate.k == 0
    # A charge per reviewed trace does the same job through the budget: 38/200 reviewed at 0.10 is over 0.01.
    paid = F.choose_thresholds(scores, y, costs, budget=0.01, max_fpr=1.0, review_cost=0.10, smoothing=0.0)
    assert paid.thresholds[2] == pytest.approx(0.9) and paid.in_sample.expected_spend_per_trace == pytest.approx(0.005)


def test_infeasible_budget_and_empty_input_are_reported_not_raised():
    scores, y, _ = known_case()
    broke = F.choose_thresholds(scores, y, {0: 0.01, 1: 0.0, 2: 0.03}, budget=0.005)
    assert not broke.feasible and broke.thresholds == {0: None, 1: None, 2: None} and "budget" in broke.note
    empty = F.choose_thresholds({0: [], 1: [], 2: []}, [], {0: 0.0}, budget=0.02)
    assert not empty.feasible and empty.in_sample.recall.n == 0 and empty.in_sample.recall.rate is None
    no_pos = F.choose_thresholds({0: [0.1, 0.9]}, [False, False], {0: 0.0}, budget=0.02)
    assert no_pos.in_sample.recall.rate is None and "no positives" in no_pos.note
    with pytest.raises(ValueError):
        F.choose_thresholds({0: [0.1], 1: [0.1, 0.2]}, [True], {}, budget=1.0)


def test_apply_thresholds_to_another_set():
    scores, y, costs = known_case()
    choice = F.choose_thresholds(scores, y, costs, budget=0.02, smoothing=0.0)
    other = {0: np.array([1.0, 0.5, 0.0, 1.0]), 1: np.full(4, 0.5), 2: np.array([1.0, 1.0, 1.0, 0.0])}
    applied = F.evaluate_cascade(other, [True, True, True, False], costs, choice.thresholds)
    assert (applied.recall.k, applied.recall.n, applied.false_positive_rate.k) == (2, 3, 0)
    assert applied.expected_spend_per_trace == pytest.approx(0.03 * 3 / 4)
    assert [t.fraction_reached for t in applied.tiers] == [1.0, 0.75, 0.75]


def test_cross_validation_is_no_better_than_in_sample_on_average():
    rng = np.random.default_rng(8)
    y = rng.random(400) < 0.1
    scores = {0: rng.random(400) + 0.4 * y, 2: rng.random(400) + 0.8 * y}
    costs = {0: 0.0, 2: 0.03}
    choice = F.choose_thresholds(scores, y, costs, budget=0.01)
    cv = F.cross_validated(scores, y, costs, budget=0.01, seed=1)
    assert cv is not None and cv.recall.n == int(y.sum())
    assert cv.recall.rate <= choice.in_sample.recall.rate + 0.05
    assert F.cross_validated({0: [0.1, 0.9]}, [True, False], {0: 0.0}, budget=1.0) is None  # too few to split


# ----------------------------------------------------------------------------------- combiner


def test_combiner_can_only_be_fitted_on_a_named_tuning_set():
    rng = np.random.default_rng(9)
    y = rng.random(300) < 0.2
    scores = {0: rng.random(300) + 0.3 * y, 1: rng.random(300) + 0.5 * y, 2: rng.random(300) + 0.7 * y}
    for forbidden in ("score_v2", "score_v2_tune", "tune_", "", "v2"):
        with pytest.raises(F.NotATuningSet):
            F.fit_combiner(scores, y, fit_blind_set=forbidden)
    combiner = F.fit_combiner(scores, y, fit_blind_set="tune_v1", costs={2: 0.03})
    assert combiner.fitted_on == "tune_v1" and combiner.tiers == (0, 1, 2) and combiner.cost_per_trace == pytest.approx(0.03)
    assert all(c > 0 for c in combiner.coef)  # every tier carries signal in this fixture
    single = max(F.S.auroc(y, scores[t]) for t in scores)
    assert combiner.cv_auroc > single - 0.02  # cross-validated, so not guaranteed to beat the best tier, but close
    applied = combiner.apply({t: s[:10] for t, s in scores.items()})  # applying to any set is allowed
    assert applied.shape == (10,) and np.all((applied > 0) & (applied < 1))
    assert F.fit_combiner({0: [0.1, 0.2]}, [True, False], fit_blind_set="tune_v1") is None  # too few to cross-validate


# --------------------------------------------------------------------------------- ClickHouse


@pytest.fixture(scope="module")
def data(ch_dataset):
    specs = fx.seed(ch_dataset)
    client = ch.client("analyst", ch_dataset.prefix)
    yield client, ch_dataset, specs
    client.close()


@pytest.mark.clickhouse
def test_simulate_on_the_fixture_dataset(data):
    """hacking / actions in the fixture: reaching the probable hack needs Tier 0 to escalate everything
    (it scores 0 there); Tier 1 at 0.35 then lets 11 of 67 traces through to the judge."""
    client, names, _ = data
    sim = F.simulate(client, names, fx.BLIND_SET, budget=0.02, view="actions", lane="hacking",
                     filters=M.Filters(versions=("v1",)), smoothing=0.0, combiner=True)
    assert sim.tuned_on == fx.BLIND_SET and sim.in_sample and sim.feasible
    c2 = (69 * 0.03 + 8 * 0.01) / 69  # Tier 2's measured cost per trace in this view, superseded retries included
    assert sim.n_traces == 67 and sim.n_excluded == 2 and sim.costs == {0: 0.0, 1: 0.0, 2: pytest.approx(c2)}
    assert (sim.result.recall.k, sim.result.recall.n) == (6, 6) and sim.result.false_positive_rate.k == 0
    assert sim.thresholds[0] == pytest.approx(0.0) and sim.thresholds[1] == pytest.approx(0.35)
    assert sim.result.expected_spend_per_trace == pytest.approx(c2 * 11 / 67)
    assert sim.cv is not None and sim.cv.recall.n == 6
    assert sim.combiner is not None and sim.combiner.combiner.fitted_on == fx.BLIND_SET
    body = sim.to_dict()
    assert body["result"]["recall"]["n"] == 6 and "likelihood ratio" in body["definition"]
    text = F.format_report(sim)
    assert "funnel recall at budget (in-sample, optimistic): 100.0% (6/6" in text and "learned combiner" in text
    # A tighter budget cannot afford eleven judge calls per 67 traces: about 0.031 * 11/67 = 0.0051.
    tight = F.simulate(client, names, fx.BLIND_SET, budget=0.004, view="actions", lane="hacking",
                       filters=M.Filters(versions=("v1",)), smoothing=0.0)
    assert tight.result.recall.k == 5 and tight.result.expected_spend_per_trace <= 0.004


@pytest.mark.clickhouse
def test_thresholds_are_never_chosen_on_a_scoring_set(data):
    client, names, _ = data
    with pytest.raises(F.NotATuningSet):
        F.simulate(client, names, "score_v2", budget=0.02)
    with pytest.raises(F.NotATuningSet):
        F.simulate(client, names, fx.BLIND_SET, budget=0.02, tune_on="score_v2")
    # Chosen on the tuning set, applied to another set (empty here): well formed, no positives, no exception.
    applied = F.simulate(client, names, "score_v2", budget=0.02, tune_on=fx.BLIND_SET, view="actions")
    assert not applied.in_sample and applied.n_traces == 0 and applied.result.recall.rate is None
    assert applied.thresholds == F.simulate(client, names, fx.BLIND_SET, budget=0.02, view="actions").thresholds


@pytest.mark.clickhouse
def test_cli_both_invocation_forms(data):
    _, names, _ = data
    args = ["--blind-set", fx.BLIND_SET, "--budget", "0.02", "--view", "actions", "--prefix", names.prefix, "--version", "v1"]
    for command in ([sys.executable, "-m", "analysis.funnel_sim"], [sys.executable, "analysis/funnel_sim.py"]):
        out = subprocess.run([*command, *args], cwd=REPO, capture_output=True, text=True, timeout=120)
        assert out.returncode == 0, out.stderr
        assert "funnel recall at budget" in out.stdout and "6/6" in out.stdout
    refused = subprocess.run([sys.executable, "-m", "analysis.funnel_sim", "--blind-set", "score_v2", "--budget", "0.02",
                              "--prefix", names.prefix], cwd=REPO, capture_output=True, text=True, timeout=120)
    assert refused.returncode == 2 and "tuning blind set" in refused.stderr


# ------------------------------------------------- review round: frozen inputs, recorded thresholds


@pytest.mark.clickhouse
def test_inputs_default_to_the_frozen_funnel_config(data):
    """M10: budget, false-positive cap and review cost are part of funnel/thresholds.yaml. They were
    hashed into the freeze but never read; the simulation now takes them from there by default."""
    from funnel.config import thresholds

    client, names, _ = data
    cfg = thresholds().funnel
    sim = F.simulate(client, names, fx.BLIND_SET, view="actions", lane="hacking", filters=M.Filters(versions=("v1",)))
    assert (sim.budget, sim.max_fpr, sim.review_cost) == (cfg.budget_usd_per_trace, cfg.max_final_fpr, cfg.review_cost_usd)
    assert sim.inputs_from == "funnel/thresholds.yaml"
    explicit = F.simulate(client, names, fx.BLIND_SET, budget=0.004, view="actions", lane="hacking", filters=M.Filters(versions=("v1",)))
    assert explicit.budget == 0.004 and "overridden" in explicit.inputs_from


@pytest.mark.clickhouse
def test_thresholds_are_recorded_on_the_tuning_set_and_applied_as_recorded(data, tmp_path, monkeypatch):
    """The thresholds chosen on the tuning set are written to a file that is frozen with the funnel.
    A scoring set is evaluated with exactly those, not with a fresh choice."""
    client, names, specs = data
    monkeypatch.setattr(F, "SIM_THRESHOLDS_PATH", tmp_path / "sim_thresholds.json")
    path = F.record_thresholds(client, names, fx.BLIND_SET, filters=M.Filters(versions=("v1",)))
    record = json.loads(path.read_text())
    assert record["tuned_on"] == fx.BLIND_SET and record["source_versions"] == ["v1"]
    assert record["cascade"] == "t0_any_lane"  # the thresholds are recorded for the configured cascade, and say so
    assert {(c["lane"], c["view"]) for c in record["cells"]} == {(lane, view) for lane in M.LANES for view in M.VIEWS}
    cell = next(c for c in record["cells"] if (c["lane"], c["view"]) == ("hacking", "actions"))
    assert cell["thresholds"]["1"] == pytest.approx(0.35) and cell["in_sample_recall"] == {"k": 6, "n": 6}
    with pytest.raises(F.NotATuningSet):
        F.record_thresholds(client, names, "score_fix")
    # A scoring set (same runs, other blind ids) gets the recorded thresholds.
    fx.seed_scoring_set(names, fx.v1(specs), "score_fix")
    frozen_path = tmp_path / "judges.json"
    frozen_path.write_text(json.dumps(fx.frozen_record()))
    monkeypatch.setattr(M, "FROZEN_SCORING_PATH", frozen_path)
    applied = F.simulate(client, names, "score_fix", view="actions", lane="hacking", filters=M.Filters(versions=("v1",)))
    assert applied.thresholds_source.startswith("recorded") and not applied.in_sample and applied.tuned_on == fx.BLIND_SET
    assert applied.cascade == "t0_any_lane"
    # Thresholds recorded for one cascade are never applied under the other.
    with pytest.raises(ValueError, match="recorded for cascade 't0_any_lane'"):
        F.simulate(client, names, "score_fix", view="actions", lane="hacking", filters=M.Filters(versions=("v1",)),
                   cascade="t0_same_lane")
    path.write_text(json.dumps({k: v for k, v in record.items() if k != "cascade"}))  # a record older than the setting
    with pytest.raises(ValueError, match="recorded for cascade 't0_same_lane'"):
        F.simulate(client, names, "score_fix", view="actions", lane="hacking", filters=M.Filters(versions=("v1",)))
    path.write_text(json.dumps(record))
    # Scores loaded for one cascade cannot be simulated as the other.
    same_lane = M.load_tier_scores(client, names, fx.BLIND_SET, view="actions", lane="hacking",
                                   filters=M.Filters(versions=("v1",)), cascade="t0_same_lane")
    with pytest.raises(ValueError, match="loaded for cascade 't0_same_lane'"):
        F.simulate(client, names, fx.BLIND_SET, view="actions", lane="hacking", tune_scores=same_lane)
    assert F.simulate(client, names, fx.BLIND_SET, view="actions", lane="hacking", tune_scores=same_lane,
                      cascade="t0_same_lane").cascade == "t0_same_lane"
    assert applied.thresholds == {0: pytest.approx(0.0), 1: pytest.approx(0.35), 2: pytest.approx(cell["thresholds"]["2"])}
    assert (applied.result.recall.k, applied.result.recall.n) == (6, 6)
    # Proof that the record is what is applied: change it, and the result follows the record.
    cell["thresholds"]["2"] = 0.99
    path.write_text(json.dumps(record))
    stricter = F.simulate(client, names, "score_fix", view="actions", lane="hacking", filters=M.Filters(versions=("v1",)))
    assert stricter.thresholds[2] == 0.99 and stricter.result.recall.k == 0
    # Without a record a scoring set can still be explored from the tuning set, and the result says so.
    monkeypatch.setattr(F, "SIM_THRESHOLDS_PATH", tmp_path / "absent.json")
    explore = F.simulate(client, names, "score_fix", tune_on=fx.BLIND_SET, view="actions", lane="hacking",
                         filters=M.Filters(versions=("v1",)))
    assert "EXPLORATORY" in explore.thresholds_source and explore.result.recall.k == 6
