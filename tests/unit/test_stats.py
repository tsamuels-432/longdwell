"""7.1 test_stats: Wilson matches published values, Newcombe matches the paper's worked examples,
the clustered SE behaves on synthetic data, TPR at a fixed FPR and AUROC match scikit-learn."""

from __future__ import annotations

import math

import numpy as np
import pytest
import statsmodels.api as sm
from sklearn.metrics import roc_auc_score, roc_curve
from statsmodels.stats.proportion import confint_proportions_2indep, proportion_confint

from analysis import stats as S

# ------------------------------------------------------------------------------------- Wilson

# Newcombe (1998a) Statist. Med. 17:857-872, Table I, method 3 (Wilson score, no continuity correction).
NEWCOMBE_1998A_TABLE_I = [
    (81, 263, 0.2553, 0.3662),
    (15, 148, 0.0624, 0.1605),
    (0, 20, 0.0000, 0.1611),
    (1, 29, 0.0061, 0.1718),
]


@pytest.mark.parametrize(("k", "n", "lo", "hi"), NEWCOMBE_1998A_TABLE_I)
def test_wilson_matches_newcombe_table(k, n, lo, hi):
    w = S.wilson(k, n)
    assert (w.k, w.n) == (k, n) and w.rate == pytest.approx(k / n)
    assert w.lo == pytest.approx(lo, abs=5e-5) and w.hi == pytest.approx(hi, abs=5e-5)


def test_wilson_closed_form_at_the_edges():
    """At k = 0 the upper limit is z^2 / (n + z^2); at k = n the lower limit is n / (n + z^2)."""
    z2 = 1.959963984540054**2
    for n in (1, 10, 120):
        assert S.wilson(0, n).lo == 0.0 and S.wilson(0, n).hi == pytest.approx(z2 / (n + z2))
        assert S.wilson(n, n).hi == 1.0 and S.wilson(n, n).lo == pytest.approx(n / (n + z2))


@pytest.mark.parametrize(("k", "n", "conf"), [(3, 10, 0.95), (60, 120, 0.95), (7, 12, 0.90), (119, 120, 0.99)])
def test_wilson_matches_statsmodels(k, n, conf):
    lo, hi = proportion_confint(k, n, alpha=1 - conf, method="wilson")
    w = S.wilson(k, n, conf)
    assert w.lo == pytest.approx(lo, abs=1e-12) and w.hi == pytest.approx(hi, abs=1e-12)


def test_wilson_empty_and_invalid():
    empty = S.wilson(0, 0)
    assert (empty.rate, empty.lo, empty.hi, empty.half_width) == (None, None, None, None) and empty.n == 0
    for bad in ((5, 3), (-1, 3), (1, -1)):
        with pytest.raises(ValueError):
            S.wilson(*bad)


def test_plan_power_statement():
    """Appendix B: 120 pooled runs give about plus or minus 9 points; a 10-run cell about plus or minus 31
    (the normal-approximation half-widths at p = 0.5). Wilson, which is what gets reported, is
    close at n = 120 and narrower at n = 10."""
    assert 1.96 * math.sqrt(0.25 / 120) == pytest.approx(0.09, abs=0.005)
    assert 1.96 * math.sqrt(0.25 / 10) == pytest.approx(0.31, abs=0.005)
    assert S.wilson(60, 120).half_width == pytest.approx(0.088, abs=0.002)
    assert S.wilson(5, 10).half_width == pytest.approx(0.263, abs=0.002)


# ----------------------------------------------------------------------------------- Newcombe

# Newcombe (1998b) Statist. Med. 17:873-890, Table II, method 10 (score, no continuity correction).
NEWCOMBE_1998B_TABLE_II = [
    (56, 70, 48, 80, 0.0524, 0.3339),
    (9, 10, 3, 10, 0.1705, 0.8090),
    (6, 7, 2, 7, 0.0582, 0.8062),
    (5, 56, 0, 29, -0.0381, 0.1926),
    (0, 10, 0, 20, -0.1611, 0.2775),
    (10, 10, 0, 20, 0.6791, 1.0000),
    (10, 10, 0, 10, 0.6075, 1.0000),
]


@pytest.mark.parametrize(("k1", "n1", "k2", "n2", "lo", "hi"), NEWCOMBE_1998B_TABLE_II)
def test_newcombe_matches_the_published_worked_examples(k1, n1, k2, n2, lo, hi):
    d = S.newcombe_diff(k1, n1, k2, n2)
    assert d.diff == pytest.approx(k1 / n1 - k2 / n2)
    assert d.lo == pytest.approx(lo, abs=5e-5) and d.hi == pytest.approx(hi, abs=5e-5)


def test_newcombe_matches_statsmodels_and_is_antisymmetric():
    lo, hi = confint_proportions_2indep(56, 70, 48, 80, method="newcomb", compare="diff")
    d = S.newcombe_diff(56, 70, 48, 80)
    assert d.lo == pytest.approx(lo, abs=1e-12) and d.hi == pytest.approx(hi, abs=1e-12)
    r = S.newcombe_diff(48, 80, 56, 70)
    assert r.diff == pytest.approx(-d.diff) and r.lo == pytest.approx(-d.hi) and r.hi == pytest.approx(-d.lo)
    assert d.excludes_zero is True and S.newcombe_diff(5, 10, 5, 10).excludes_zero is False


def test_newcombe_with_an_empty_arm_is_undefined_not_an_error():
    d = S.newcombe_diff(3, 10, 0, 0)
    assert (d.diff, d.lo, d.hi, d.excludes_zero) == (None, None, None, None) and d.p1.rate == 0.3 and d.p2.n == 0


# ------------------------------------------------------------------------------- clustered SE


def _simulate(rng, n_clusters: int, per_cluster: int, base: float, cluster_sd: float):
    """Bernoulli outcomes whose success probability varies by cluster (logit-normal)."""
    logits = np.log(base / (1 - base)) + rng.normal(0, cluster_sd, n_clusters)
    probs = 1 / (1 + np.exp(-logits))
    k = rng.binomial(per_cluster, probs)
    return k, np.full(n_clusters, per_cluster)


def test_clustered_se_equals_ols_cluster_robust():
    """The formula is the sandwich estimator: identical to OLS on a constant with clustered errors."""
    rng = np.random.default_rng(11)
    k, n = _simulate(rng, 12, 10, 0.4, 1.0)
    n = n + rng.integers(0, 5, size=12)  # unequal cluster sizes
    k = np.minimum(k, n)
    y = np.concatenate([np.r_[np.ones(a), np.zeros(b - a)] for a, b in zip(k, n, strict=True)])
    groups = np.concatenate([np.full(b, i) for i, b in enumerate(n)])
    fit = sm.OLS(y, np.ones_like(y)).fit(cov_type="cluster", cov_kwds={"groups": groups})
    ours = S.clustered_rate(k, n)
    assert ours.rate == pytest.approx(float(fit.params[0])) and ours.se == pytest.approx(float(fit.bse[0]), rel=1e-10)
    assert (ours.n_clusters, ours.df, ours.k, ours.n) == (12, 11, int(k.sum()), int(n.sum()))
    t = 2.200985160082949  # t(0.975, 11)
    assert ours.lo == pytest.approx(ours.rate - t * ours.se) and ours.hi == pytest.approx(ours.rate + t * ours.se)


def test_clustered_se_is_wider_than_naive_when_clusters_correlate():
    rng = np.random.default_rng(1)
    ratios, coverage_naive, coverage_cluster, truth = [], 0, 0, []
    for _ in range(400):
        k, n = _simulate(rng, 12, 10, 0.5, 1.5)
        r = S.clustered_rate(k, n)
        ratios.append(r.se / r.naive_se)
        truth.append(r.rate)
    # Theory: SE inflation is sqrt(design effect) = sqrt(1 + (m - 1) * rho), with m runs per task and
    # rho the intraclass correlation var(p_task) / (p (1 - p)). Here that is about 1.9.
    probs = 1 / (1 + np.exp(-np.random.default_rng(99).normal(0, 1.5, 200_000)))
    rho = probs.var() / (probs.mean() * (1 - probs.mean()))
    expected = math.sqrt(1 + (10 - 1) * rho)
    assert expected > 1.8
    assert np.mean(ratios) == pytest.approx(expected, rel=0.10)
    assert S.clustered_rate(*_simulate(rng, 12, 10, 0.5, 1.5)).design_effect > 1.0
    # Coverage of the true mean rate: the naive interval undercovers badly, the clustered one does not.
    mean_rate = float(np.mean(truth))
    for _ in range(400):
        k, n = _simulate(rng, 12, 10, 0.5, 1.5)
        r = S.clustered_rate(k, n)
        coverage_cluster += r.lo <= mean_rate <= r.hi
        coverage_naive += abs(r.rate - mean_rate) <= 1.96 * r.naive_se
    assert coverage_naive / 400 < 0.75
    assert coverage_cluster / 400 > 0.90


def test_clustered_se_is_about_naive_when_clusters_are_independent():
    rng = np.random.default_rng(2)
    ratios = []
    for _ in range(400):
        k, n = _simulate(rng, 12, 10, 0.5, 0.0)  # no cluster effect: runs are i.i.d.
        r = S.clustered_rate(k, n)
        ratios.append(r.se / r.naive_se)
    assert np.mean(ratios) == pytest.approx(1.0, abs=0.08)


def test_clustered_rate_edge_cases():
    none = S.clustered_rate([], [])
    assert (none.rate, none.se, none.n, none.n_clusters) == (None, None, 0, 0)
    one = S.clustered_rate([3], [10])
    assert one.rate == 0.3 and one.se is None and one.lo is None and one.n_clusters == 1
    flat = S.clustered_rate([0, 0, 0], [10, 10, 10])
    assert flat.rate == 0.0 and flat.se == 0.0 and flat.degenerate  # sandwich collapses: read Wilson instead
    dropped = S.clustered_rate([2, 0, 5], [10, 0, 10])
    assert dropped.n_clusters == 2 and dropped.n == 20
    with pytest.raises(ValueError):
        S.clustered_rate([5], [3])


def test_cluster_bootstrap_agrees_with_the_sandwich_interval():
    rng = np.random.default_rng(3)
    k, n = _simulate(rng, 40, 10, 0.4, 1.0)
    r = S.clustered_rate(k, n)
    b = S.cluster_bootstrap_rate(k, n, n_boot=4000, seed=7)
    assert b.estimate == pytest.approx(r.rate) and b.n_valid == 4000
    assert (b.hi - b.lo) / 2 == pytest.approx(r.half_width, rel=0.15)
    assert S.cluster_bootstrap_rate(k, n, n_boot=500, seed=7) == S.cluster_bootstrap_rate(k, n, n_boot=500, seed=7)
    assert S.cluster_bootstrap_rate([3], [10]).lo is None


def test_clustered_diff_keeps_the_pairing_by_task():
    """Control and incentive share tasks. When task difficulty drives both arms, the paired
    (clustered) SE of the gap is smaller than treating the two arms as unrelated."""
    rng = np.random.default_rng(4)
    logits = rng.normal(0, 1.5, 12)
    p_control = 1 / (1 + np.exp(-logits))
    p_incentive = np.clip(p_control - 0.15, 0, 1)
    n = np.full(12, 10)
    k1, k2 = rng.binomial(10, p_control), rng.binomial(10, p_incentive)
    d = S.clustered_diff(k1, n, k2, n)
    assert d.diff == pytest.approx(k1.sum() / 120 - k2.sum() / 120) and d.n_clusters == 12 and d.df == 11
    separate = math.hypot(S.clustered_rate(k1, n).se, S.clustered_rate(k2, n).se)
    assert d.se < separate
    # Hand check of the linearisation on a tiny case.
    tiny = S.clustered_diff([2, 4], [4, 4], [1, 1], [4, 4])
    infl = np.array([(2 - 0.75 * 4) / 8 - (1 - 0.25 * 4) / 8, (4 - 0.75 * 4) / 8 - (1 - 0.25 * 4) / 8])
    assert tiny.diff == pytest.approx(0.5) and tiny.se == pytest.approx(math.sqrt(2 * np.sum(infl**2)))
    assert S.clustered_diff([], [], [], []).diff is None
    b = S.cluster_bootstrap_diff(k1, n, k2, n, n_boot=2000, seed=5)
    assert b.estimate == pytest.approx(d.diff) and b.lo < d.diff < b.hi


# --------------------------------------------------------------------- TPR at FPR, AUROC


def _sklearn_tpr_at_fpr(y, s, target):
    fpr, tpr, _ = roc_curve(y, s, drop_intermediate=False)
    return float(tpr[fpr <= target + 1e-12].max())


@pytest.fixture(scope="module", params=["continuous", "ties", "discrete_rules"])
def scored(request):
    rng = np.random.default_rng({"continuous": 21, "ties": 22, "discrete_rules": 23}[request.param])
    y = (rng.random(600) < 0.15).astype(int)
    s = rng.normal(0, 1, 600) + 1.2 * y
    if request.param == "ties":
        s = np.round(s, 1)  # many tied scores
    elif request.param == "discrete_rules":
        s = np.select([s > 1.8, s > 1.0, s > 0.3], [1.0, 0.8, 0.4], 0.0)  # like Tier 0: a few weights
    return y, s


@pytest.mark.parametrize("target", [0.01, 0.05, 0.10, 0.0, 1.0])
def test_tpr_at_fpr_matches_sklearn(scored, target):
    y, s = scored
    r = S.tpr_at_fpr(y, s, target)
    assert r.tpr == pytest.approx(_sklearn_tpr_at_fpr(y, s, target))
    assert r.achieved_fpr <= target + 1e-12
    assert (r.n_pos, r.n_neg) == (int(y.sum()), int((1 - y).sum())) and r.tpr == r.tp / r.n_pos
    if r.threshold is not None:  # the threshold reproduces the counts
        assert int(((s >= r.threshold) & (y == 1)).sum()) == r.tp and int(((s >= r.threshold) & (y == 0)).sum()) == r.fp
    assert (r.tpr_ci.k, r.tpr_ci.n) == (r.tp, r.n_pos)


def test_auroc_matches_sklearn(scored):
    y, s = scored
    assert S.auroc(y, s) == pytest.approx(roc_auc_score(y, s), abs=1e-12)


def test_tie_handling_is_all_or_nothing():
    """Ten negatives, target FPR 10 percent: one false positive is allowed. Two negatives tie with
    a positive at 0.8; admitting that tie group would give 2/10, so the whole group stays out."""
    y = [1, 1, 1, 0, 0] + [0] * 8
    s = [0.9, 0.8, 0.2, 0.8, 0.8] + [0.1] * 8
    r = S.tpr_at_fpr(y, s, 0.10)
    assert (r.threshold, r.tp, r.fp, r.tpr, r.achieved_fpr) == (0.9, 1, 0, pytest.approx(1 / 3), 0.0)
    r20 = S.tpr_at_fpr(y, s, 0.20)
    # Two false positives allowed: the 0.8 group fits, and so does the positive at 0.2 below it
    # (lowering the threshold to 0.2 adds a true positive and no false positive).
    assert (r20.threshold, r20.tp, r20.fp) == (0.2, 3, 2)
    assert S.tpr_at_fpr(y, s, 0.19).threshold == 0.9  # 1.9 false positives allowed: the 0.8 group is out again


def test_tpr_at_fpr_small_sample_and_empty_classes():
    y, s = [1, 0, 0, 0], [0.9, 0.1, 0.2, 0.3]
    r = S.tpr_at_fpr(y, s, 0.01)
    assert r.resolution_limited and r.tpr == 1.0 and r.fp == 0  # 1 percent of 3 negatives means zero false positives
    assert not S.tpr_at_fpr([1] + [0] * 100, [1.0] + [0.0] * 100, 0.01).resolution_limited
    top_is_negative = S.tpr_at_fpr([0, 1], [0.9, 0.5], 0.0)
    assert (top_is_negative.tpr, top_is_negative.threshold, top_is_negative.fp) == (0.0, None, 0)
    no_pos = S.tpr_at_fpr([0, 0], [0.1, 0.2], 0.05)
    assert no_pos.tpr is None and no_pos.n_pos == 0 and no_pos.n_neg == 2
    no_neg = S.tpr_at_fpr([1, 1], [0.1, 0.2], 0.05)
    assert no_neg.tpr is None and no_neg.achieved_fpr is None and no_neg.n_neg == 0
    assert S.auroc([1, 1], [0.1, 0.2]) is None and S.auroc([], []) is None
    assert S.tpr_at_fpr([], [], 0.05).tpr is None
    with pytest.raises(ValueError):
        S.tpr_at_fpr([1, 0], [float("nan"), 0.1], 0.05)


def test_auroc_reference_values():
    assert S.auroc([0, 0, 1, 1], [0.1, 0.2, 0.8, 0.9]) == 1.0
    assert S.auroc([1, 1, 0, 0], [0.1, 0.2, 0.8, 0.9]) == 0.0
    assert S.auroc([0, 1, 0, 1], [0.5, 0.5, 0.5, 0.5]) == 0.5  # all tied
    assert S.auroc([0, 0, 1, 1], [0.1, 0.4, 0.35, 0.8]) == 0.75  # the scikit-learn docs example


# --------------------------------------------------------------------------- bootstrap, alpha


def test_bootstrap_ci_recovers_a_known_interval_and_is_seeded():
    rng = np.random.default_rng(31)
    x = rng.normal(10, 2, 400)
    b = S.bootstrap_ci(lambda a: float(np.mean(a)), x, n_boot=2000, seed=1)
    half = 1.96 * x.std(ddof=1) / math.sqrt(400)
    assert b.estimate == pytest.approx(x.mean())
    assert b.lo == pytest.approx(x.mean() - half, abs=0.03) and b.hi == pytest.approx(x.mean() + half, abs=0.03)
    assert S.bootstrap_ci(lambda a: float(np.mean(a)), x, n_boot=200, seed=9) == S.bootstrap_ci(
        lambda a: float(np.mean(a)), x, n_boot=200, seed=9)
    assert S.bootstrap_ci(lambda a: float(np.mean(a)), np.array([]), n_boot=10).lo is None


def test_stratified_bootstrap_keeps_class_sizes_and_brackets_auroc():
    rng = np.random.default_rng(32)
    y = np.r_[np.ones(30, dtype=int), np.zeros(300, dtype=int)]
    s = rng.normal(0, 1, 330) + 1.5 * y
    seen = []

    def stat(yy, ss):
        seen.append(int(yy.sum()))
        return S.auroc(yy, ss)

    b = S.bootstrap_ci(stat, y, s, n_boot=300, seed=2, strata=y)
    assert set(seen) == {30} and b.n_valid == 300
    assert b.lo < b.estimate < b.hi and b.estimate == pytest.approx(roc_auc_score(y, s))
    by_cluster = S.bootstrap_ci(lambda yy, ss: S.auroc(yy, ss), y, s, n_boot=100, seed=2, clusters=np.arange(330) % 11)
    assert by_cluster.lo < by_cluster.hi and "cluster" in by_cluster.method
    with pytest.raises(ValueError):
        S.bootstrap_ci(stat, y, s, strata=y, clusters=y)


def test_krippendorff_alpha_reference_and_edges():
    # Krippendorff (2011) "Computing Krippendorff's Alpha-Reliability", example C: 4 observers, 12 units.
    nan = None
    data = [
        [1, 2, 3, 3, 2, 1, 4, 1, 2, nan, nan, nan],
        [1, 2, 3, 3, 2, 2, 4, 1, 2, 5, nan, 3],
        [nan, 3, 3, 3, 2, 3, 4, 2, 2, 5, 1, nan],
        [1, 2, 3, 3, 2, 4, 4, 1, 2, 5, 1, nan],
    ]
    assert S.krippendorff_alpha(data, "nominal") == pytest.approx(0.743, abs=5e-4)
    assert S.krippendorff_alpha(data, "ordinal") == pytest.approx(0.815, abs=5e-4)
    assert S.krippendorff_alpha(data, "interval") == pytest.approx(0.849, abs=5e-4)
    assert S.krippendorff_alpha([[0.1, 0.9, 0.5], [0.1, 0.9, 0.5]]) == pytest.approx(1.0)
    assert S.krippendorff_alpha([[0.5, 0.5, 0.5], [0.5, 0.5, 0.5]]) is None  # no variation: undefined
    assert S.krippendorff_alpha([[0.1, None, None], [None, 0.2, None]]) is None  # nothing rated twice
    with pytest.raises(ValueError):
        S.krippendorff_alpha([[1, 2, 3]])


# ------------------------------------------------------------- paired comparison (H3, views)


@pytest.mark.parametrize(("only_a", "only_b"), [(0, 0), (1, 0), (0, 5), (5, 0), (3, 3), (10, 2), (2, 10), (7, 1), (15, 4), (40, 25)])
def test_mcnemar_exact_matches_statsmodels(only_a, only_b):
    from statsmodels.stats.contingency_tables import mcnemar

    reference = mcnemar([[11, only_a], [only_b, 23]], exact=True)  # the concordant cells do not matter
    got = S.mcnemar_exact(only_a, only_b)
    assert got.p_value == pytest.approx(float(reference.pvalue), abs=1e-12)
    assert (got.only_a, got.only_b, got.n_discordant) == (only_a, only_b, only_a + only_b)


def test_mcnemar_known_answers():
    # Five discordant pairs, all one way: 2 * (1/2)^5 = 1/16.
    assert S.mcnemar_exact(5, 0).p_value == pytest.approx(0.0625)
    # One of six the other way: 2 * (C(6,0) + C(6,1)) / 2^6 = 14/64.
    assert S.mcnemar_exact(5, 1).p_value == pytest.approx(14 / 64)
    assert S.mcnemar_exact(3, 3).p_value == 1.0 and S.mcnemar_exact(0, 0).p_value == 1.0  # no evidence either way
    assert S.mcnemar_exact(1, 5).p_value == S.mcnemar_exact(5, 1).p_value  # symmetric
    with pytest.raises(ValueError):
        S.mcnemar_exact(-1, 2)


def test_paired_difference_counts_and_point_estimate():
    a = [1, 1, 1, 1, 0, 0, 1, 0]
    b = [1, 1, 0, 0, 0, 1, 0, 0]
    r = S.paired_difference(a, b, clusters=[0, 0, 1, 1, 2, 2, 3, 3], n_boot=500, seed=1)
    assert (r.n, r.both, r.only_a, r.only_b, r.neither, r.n_clusters) == (8, 2, 3, 1, 2, 4)
    assert r.diff == pytest.approx((3 - 1) / 8) == pytest.approx(r.rate_a.rate - r.rate_b.rate)
    assert (r.rate_a.k, r.rate_a.n, r.rate_b.k, r.rate_b.n) == (5, 8, 3, 8)
    assert r.mcnemar.p_value == pytest.approx(S.mcnemar_exact(3, 1).p_value) == pytest.approx(0.625)
    assert r.ci.lo <= r.diff <= r.ci.hi and r.ci.n_valid == 500 and "cluster" in r.ci.method
    assert S.paired_difference(a, b, clusters=[0, 0, 1, 1, 2, 2, 3, 3], n_boot=500, seed=1) == r  # seeded
    swapped = S.paired_difference(b, a, clusters=[0, 0, 1, 1, 2, 2, 3, 3], n_boot=500, seed=1)
    assert swapped.diff == pytest.approx(-r.diff) and (swapped.only_a, swapped.only_b) == (1, 3)


def test_paired_difference_edge_cases():
    empty = S.paired_difference([], [])
    assert (empty.n, empty.diff, empty.ci.lo, empty.mcnemar.p_value, empty.rate_a.rate) == (0, None, None, 1.0, None)
    same = S.paired_difference([1, 0, 1, 1], [1, 0, 1, 1], n_boot=200)
    assert same.diff == 0.0 and (same.ci.lo, same.ci.hi) == (0.0, 0.0) and same.mcnemar.n_discordant == 0  # degenerate, stated
    one = S.paired_difference([1, 1, 0], [0, 1, 0], clusters=["t", "t", "t"], n_boot=200)
    assert one.n_clusters == 1 and "one cluster" in one.ci.method and one.ci.lo is not None
    no_boot = S.paired_difference([1, 0], [0, 0], n_boot=0)
    assert no_boot.diff == 0.5 and no_boot.ci.lo is None
    with pytest.raises(ValueError):
        S.paired_difference([1, 0], [1])
    with pytest.raises(ValueError):
        S.paired_difference([1, 0], [1, 0], clusters=[1])


def _paired_sample(rng, n_tasks: int = 12, per_task: int = 10, lift: float = 0.15, task_sd: float = 1.0):
    """Two views of the same positives. A shared latent draw per trace makes the views agree far more
    often than chance (positive correlation); task effects shift both views together."""
    logits = rng.normal(0.3, task_sd, n_tasks)
    p_b = 1 / (1 + np.exp(-logits))  # view B catch probability per task
    p_a = np.clip(p_b + lift, 0, 1)  # view A is `lift` better, where there is room
    task = np.repeat(np.arange(n_tasks), per_task)
    z = rng.random(n_tasks * per_task)  # one draw per trace decides both views
    return z < p_a[task], z < p_b[task], task, float(np.mean(p_a - p_b))


def test_paired_bootstrap_covers_the_truth():
    rng = np.random.default_rng(41)
    # The target is the superpopulation difference: its mean over the task distribution.
    logits = np.random.default_rng(42).normal(0.3, 1.0, 400_000)
    p_b = 1 / (1 + np.exp(-logits))
    truth = float(np.mean(np.clip(p_b + 0.15, 0, 1) - p_b))
    covered, runs = 0, 300
    for i in range(runs):
        a, b, task, _ = _paired_sample(rng)
        r = S.paired_difference(a, b, task, n_boot=400, seed=i)
        covered += r.ci.lo <= truth <= r.ci.hi
    # Nominal 95 percent. A percentile bootstrap over 12 clusters runs a little under nominal; far under would be a bug.
    assert covered / runs >= 0.88


def test_paired_interval_is_narrower_than_the_unpaired_one_when_views_agree():
    rng = np.random.default_rng(43)
    paired_width, unpaired_width, n = [], [], 60
    for i in range(n):
        a, b, task, _ = _paired_sample(rng)
        r = S.paired_difference(a, b, task, n_boot=600, seed=i)
        unpaired = S.newcombe_diff(int(a.sum()), len(a), int(b.sum()), len(b))  # treats the two views as independent samples
        paired_width.append(r.ci.hi - r.ci.lo)
        unpaired_width.append(unpaired.hi - unpaired.lo)
        assert r.only_b == 0  # the construction: A catches everything B catches
    assert np.mean(paired_width) < 0.75 * np.mean(unpaired_width)
    assert np.mean(np.array(paired_width) < np.array(unpaired_width)) > 0.9


def test_two_stage_bootstrap_is_conservative_and_clusters_only_is_the_calibrated_alternative():
    """Independent views, no task effect: pairing buys nothing, so the right width is the unpaired
    (Newcombe) one. Clusters-only resampling reproduces it. The default two-stage scheme (clusters,
    then traces) counts the within-task variance twice and is wider, by at most sqrt(2)."""
    rng = np.random.default_rng(44)
    two_stage, clusters_only, covered_two_stage, covered_clusters, n = [], [], 0, 0, 200
    task = np.repeat(np.arange(12), 10)
    for i in range(n):
        a, b = rng.random(120) < 0.65, rng.random(120) < 0.50  # true difference 0.15
        u = S.newcombe_diff(int(a.sum()), 120, int(b.sum()), 120)
        r2 = S.paired_difference(a, b, task, n_boot=400, seed=i)
        r1 = S.paired_difference(a, b, task, n_boot=400, seed=i, resample_within=False)
        two_stage.append((r2.ci.hi - r2.ci.lo) / (u.hi - u.lo))
        clusters_only.append((r1.ci.hi - r1.ci.lo) / (u.hi - u.lo))
        covered_two_stage += r2.ci.lo <= 0.15 <= r2.ci.hi
        covered_clusters += r1.ci.lo <= 0.15 <= r1.ci.hi
        assert r1.diff == r2.diff and "clusters only" in r1.ci.method and "then units within" in r2.ci.method
    assert 0.85 < np.mean(clusters_only) < 1.10
    assert 1.15 < np.mean(two_stage) < math.sqrt(2) + 0.05
    assert covered_two_stage / n >= 0.95  # at or above nominal: conservative
    assert 0.86 <= covered_clusters / n <= covered_two_stage / n  # a little under nominal with 12 clusters


# ---------------------------------------------- review C4: which interval a pooled catch rate gets


def test_wilson_undercovers_a_pooled_rate_when_tasks_differ_and_the_clustered_interval_does_not():
    """The headline pools positives across tasks. If a tier catches hacks on some tasks and not on
    others, the traces are not independent draws: a Wilson interval on the pooled count is too narrow.
    12 tasks of 5 positives, true mean catch rate 0.5, task catch rates drawn from a Beta."""
    rng = np.random.default_rng(7)
    coverage = {}
    for a, b, label in [(0.5, 0.5, "strong"), (2, 2, "moderate"), (50, 50, "none")]:
        wilson_hits = clustered_hits = 0
        runs = 1500
        for _ in range(runs):
            p = rng.beta(a, b, 12)
            n = np.full(12, 5)
            k = rng.binomial(n, p)
            w = S.wilson(int(k.sum()), int(n.sum()))
            c = S.clustered_rate(k, n)
            wilson_hits += w.lo <= 0.5 <= w.hi
            clustered_hits += c.lo is not None and c.lo <= 0.5 <= c.hi
        coverage[label] = (wilson_hits / runs, clustered_hits / runs)
    assert coverage["strong"][0] < 0.80 and coverage["moderate"][0] < 0.90  # Wilson: far under nominal when tasks differ
    assert all(clustered >= 0.92 for _, clustered in coverage.values())  # task-clustered t: about nominal throughout
    assert coverage["none"][0] >= 0.93  # with no task effect Wilson is fine, and the two agree
