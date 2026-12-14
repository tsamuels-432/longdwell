"""Statistics used by every published number (pre-registration section 5).

Everything here is a pure function of arrays or counts: no ClickHouse, no files. `analysis.metrics`
applies these to the data; `tests/unit/test_stats.py` checks them against published worked
examples, statsmodels and scikit-learn.

Conventions
-----------
* Every result carries its denominator. An undefined quantity (n = 0, one class missing) is `None`,
  never NaN and never an exception, so results serialise to JSON and "no data" is visible.
* Confidence level defaults to 95 percent, two-sided.

Methods and their small-sample behaviour
----------------------------------------
Wilson interval (`wilson`)
    Score interval for a binomial proportion, no continuity correction (Wilson 1927; method 3 in
    Newcombe 1998a). Stays inside [0, 1], is not degenerate at k = 0 or k = n, and has close to
    nominal coverage for the cell sizes of this project (10 to 120 runs).

Newcombe interval for a difference (`newcombe_diff`)
    Method 10 of Newcombe 1998b: the square-and-add combination of the two Wilson intervals. For
    independent samples. No continuity correction.

Clustered pooled rate (`clustered_rate`, `clustered_diff`)
    Runs on the same task are not independent. The pooled rate is the ratio estimator
    sum(k) / sum(n) over clusters (tasks). Its standard error is the cluster-robust (sandwich)
    estimator with the G/(G-1) correction, which for a rate is
        se^2 = G/(G-1) * sum_c (k_c - p * n_c)^2 / N^2 .
    This is what OLS on a constant with `cov_type="cluster"` returns. The interval uses Student's t
    with G-1 degrees of freedom, because G is small here (12 tasks, fewer in-band). With one
    cluster the SE is undefined (`None`). When every cluster has the same rate (in particular when
    the pooled rate is 0 or 1) the SE is 0 and the interval collapses to a point: that is a known
    failure of the sandwich estimator, flagged by `degenerate=True`; read the Wilson interval and
    the cluster bootstrap next to it. With few clusters the sandwich SE is biased downward; the
    t reference distribution only partly corrects that.

Cluster bootstrap (`cluster_bootstrap_rate`, `cluster_bootstrap_diff`)
    Resamples whole clusters with replacement and takes percentile limits. It shares the
    degenerate case above and is coarse when G is small; it is reported as a check, not instead.

TPR at a fixed FPR (`tpr_at_fpr`)
    Decision rule: flag when score >= threshold. The threshold is the lowest observed score whose
    empirical false-positive rate is at or below the target. TIES: traces with equal scores are
    flagged together or not at all. There is no interpolation and no random tie-breaking, so if
    admitting a tie group would push the FPR over the target, the whole group stays unflagged
    (conservative; TPR can only be understated). With n_neg negatives the smallest non-zero FPR is
    1/n_neg, so a 1 percent target with fewer than 100 negatives means "zero false positives";
    `resolution_limited` says when that happens. The result equals max(tpr[fpr <= target]) on
    scikit-learn's `roc_curve(..., drop_intermediate=False)`.

AUROC (`auroc`)
    Mann-Whitney statistic with ties counted one half; equal to scikit-learn's `roc_auc_score`.

Bootstrap (`bootstrap_ci`)
    Percentile bootstrap. `strata` resamples within each stratum (class sizes fixed, the usual
    choice for ROC statistics); `clusters` resamples whole clusters.

Paired difference of two rates on the same units (`paired_difference`, `mcnemar_exact`)
    When two views score the same traces, their catch rates are not independent, and an interval
    for independent samples (Newcombe) would be too wide whenever the views tend to catch the same
    traces. The difference is rate_a - rate_b = (only_a - only_b) / n over the n units scored in
    both. Test: exact McNemar, the two-sided binomial test of only_a against only_b with p = 1/2
    (concordant pairs carry no information about the difference); with no discordant pair the
    p-value is 1. Interval: paired cluster bootstrap, percentile. Each replicate draws clusters
    (tasks) with replacement and then, inside each drawn cluster, units with replacement, keeping
    each unit's two outcomes together. This two-stage scheme is CONSERVATIVE: drawing units inside
    a drawn cluster counts the within-cluster sampling variance a second time, so the interval is
    wider than it needs to be, by up to a factor of sqrt(2). `resample_within=False` gives the
    textbook alternative, clusters only (Davison and Hinkley 1997, section 3.8), which is narrower
    but runs under nominal coverage when clusters are few. Measured on synthetic data shaped like
    this project (12 tasks of 10 positives, nominal 95 percent): the two-stage interval covered
    about 99 percent and was about 1.4 times as wide; clusters-only covered about 92 percent. The
    default is the conservative one. With one cluster either scheme reduces to an ordinary paired bootstrap over
    units and the result says so. Like every percentile bootstrap the interval is degenerate when
    no pair is discordant (it is the point 0) and coarse with few clusters or few positives; read
    the discordant counts next to it.

Krippendorff's alpha (`krippendorff_alpha`)
    Wrapper over the `krippendorff` package. Undefined (`None`) when the ratings have no variation.

References
    Wilson EB (1927) JASA 22:209-212.
    Newcombe RG (1998a) Statist. Med. 17:857-872.   (single proportion; Table I)
    Newcombe RG (1998b) Statist. Med. 17:873-890.   (difference of proportions; method 10)
    Cameron AC, Miller DL (2015) J. Human Resources 50:317-372.   (cluster-robust inference)
    McNemar Q (1947) Psychometrika 12:153-157.   (test for correlated proportions; exact form)
    Davison AC, Hinkley DV (1997) Bootstrap Methods and their Application, section 3.8.   (clustered data)
"""

from __future__ import annotations

import math
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any

import numpy as np
from scipy import stats as sps

DEFAULT_CONF = 0.95


# ------------------------------------------------------------------------------- proportions


@dataclass(frozen=True)
class Proportion:
    """k successes out of n with a Wilson interval. `rate`, `lo`, `hi` are None when n = 0."""

    k: int
    n: int
    rate: float | None
    lo: float | None
    hi: float | None
    conf: float = DEFAULT_CONF
    method: str = "wilson"

    @property
    def half_width(self) -> float | None:
        return None if self.lo is None or self.hi is None else (self.hi - self.lo) / 2.0


@dataclass(frozen=True)
class Difference:
    """p1 - p2 for two independent proportions, with Newcombe's hybrid score interval."""

    diff: float | None
    lo: float | None
    hi: float | None
    p1: Proportion
    p2: Proportion
    conf: float = DEFAULT_CONF
    method: str = "newcombe-wilson (method 10, no continuity correction)"

    @property
    def excludes_zero(self) -> bool | None:
        if self.lo is None or self.hi is None:
            return None
        return self.lo > 0.0 or self.hi < 0.0


def _z(conf: float) -> float:
    if not 0.0 < conf < 1.0:
        raise ValueError(f"confidence level {conf} outside (0, 1)")
    return float(sps.norm.ppf(0.5 + conf / 2.0))


def _check_counts(k: int, n: int) -> tuple[int, int]:
    k, n = int(k), int(n)
    if n < 0 or k < 0 or k > n:
        raise ValueError(f"invalid counts k={k}, n={n}")
    return k, n


def wilson(k: int, n: int, conf: float = DEFAULT_CONF) -> Proportion:
    """Wilson score interval for k/n."""
    k, n = _check_counts(k, n)
    if n == 0:
        return Proportion(k, n, None, None, None, conf)
    z = _z(conf)
    p = k / n
    denom = 1.0 + z * z / n
    centre = (p + z * z / (2.0 * n)) / denom
    half = z * math.sqrt(p * (1.0 - p) / n + z * z / (4.0 * n * n)) / denom
    lo = 0.0 if k == 0 else max(0.0, centre - half)
    hi = 1.0 if k == n else min(1.0, centre + half)
    return Proportion(k, n, p, lo, hi, conf)


def newcombe_diff(k1: int, n1: int, k2: int, n2: int, conf: float = DEFAULT_CONF) -> Difference:
    """Newcombe's method 10 interval for p1 - p2 (independent samples).

    lower = d - sqrt((p1 - l1)^2 + (u2 - p2)^2),  upper = d + sqrt((u1 - p1)^2 + (p2 - l2)^2),
    where (l_i, u_i) are the Wilson limits of each proportion.
    """
    a, b = wilson(k1, n1, conf), wilson(k2, n2, conf)
    if a.rate is None or b.rate is None:
        return Difference(None, None, None, a, b, conf)
    d = a.rate - b.rate
    lo = d - math.sqrt((a.rate - a.lo) ** 2 + (b.hi - b.rate) ** 2)
    hi = d + math.sqrt((a.hi - a.rate) ** 2 + (b.rate - b.lo) ** 2)
    return Difference(d, max(-1.0, lo), min(1.0, hi), a, b, conf)


# ----------------------------------------------------------------------------- clustered rates


@dataclass(frozen=True)
class ClusteredRate:
    """A pooled rate with a cluster-robust standard error (clusters are tasks)."""

    k: int
    n: int
    n_clusters: int
    rate: float | None
    se: float | None
    lo: float | None
    hi: float | None
    df: int | None
    naive_se: float | None
    design_effect: float | None
    degenerate: bool
    conf: float = DEFAULT_CONF
    method: str = "ratio estimator; cluster-robust SE with G/(G-1); t(G-1) interval"

    @property
    def half_width(self) -> float | None:
        return None if self.lo is None or self.hi is None else (self.hi - self.lo) / 2.0


@dataclass(frozen=True)
class ClusteredDiff:
    """A pooled difference of two rates measured on the same clusters, cluster-robust."""

    diff: float | None
    se: float | None
    lo: float | None
    hi: float | None
    n_clusters: int
    df: int | None
    k1: int
    n1: int
    k2: int
    n2: int
    degenerate: bool
    conf: float = DEFAULT_CONF
    method: str = "difference of ratio estimators; cluster-robust SE with G/(G-1); t(G-1) interval"


@dataclass(frozen=True)
class BootstrapInterval:
    estimate: float | None
    lo: float | None
    hi: float | None
    n_boot: int
    n_valid: int
    seed: int
    conf: float = DEFAULT_CONF
    method: str = "percentile bootstrap"


def _as_counts(k: Sequence[float], n: Sequence[float]) -> tuple[np.ndarray, np.ndarray]:
    ka, na = np.asarray(k, dtype=float), np.asarray(n, dtype=float)
    if ka.shape != na.shape or ka.ndim != 1:
        raise ValueError("k and n must be one-dimensional and the same length")
    if np.any(na < 0) or np.any(ka < 0) or np.any(ka > na):
        raise ValueError("counts must satisfy 0 <= k <= n in every cluster")
    return ka, na


def _t_crit(conf: float, df: int) -> float:
    return float(sps.t.ppf(0.5 + conf / 2.0, df))


def clustered_rate(k_by_cluster: Sequence[float], n_by_cluster: Sequence[float], conf: float = DEFAULT_CONF) -> ClusteredRate:
    """Pooled rate sum(k)/sum(n) with a cluster-robust SE. Clusters with n = 0 carry no information
    and are dropped before counting G."""
    k, n = _as_counts(k_by_cluster, n_by_cluster)
    keep = n > 0
    k, n = k[keep], n[keep]
    g, total_k, total_n = len(n), int(k.sum()), int(n.sum())
    if total_n == 0:
        return ClusteredRate(0, 0, 0, None, None, None, None, None, None, None, False, conf)
    p = total_k / total_n
    naive = math.sqrt(p * (1.0 - p) / total_n)
    if g < 2:
        return ClusteredRate(total_k, total_n, g, p, None, None, None, None, naive, None, False, conf)
    resid = k - p * n
    se = math.sqrt(g / (g - 1.0) * float(np.sum(resid**2))) / total_n
    t = _t_crit(conf, g - 1)
    return ClusteredRate(
        total_k, total_n, g, p, se, max(0.0, p - t * se), min(1.0, p + t * se), g - 1, naive,
        (se / naive) ** 2 if naive > 0 else None, se == 0.0, conf,
    )


def clustered_diff(k1: Sequence[float], n1: Sequence[float], k2: Sequence[float], n2: Sequence[float],
                   conf: float = DEFAULT_CONF) -> ClusteredDiff:
    """p1 - p2 where both rates are pooled over the SAME clusters (position i is one task in both).

    Linearisation: each cluster contributes (k1_c - p1 n1_c)/N1 - (k2_c - p2 n2_c)/N2. Because the
    two arms share tasks, the within-task correlation between arms is kept, which a difference of
    two separately clustered SEs would throw away.
    """
    a_k, a_n = _as_counts(k1, n1)
    b_k, b_n = _as_counts(k2, n2)
    if a_k.shape != b_k.shape:
        raise ValueError("both arms must list the same clusters in the same order")
    keep = (a_n + b_n) > 0
    a_k, a_n, b_k, b_n = a_k[keep], a_n[keep], b_k[keep], b_n[keep]
    g = len(a_n)
    tot = (int(a_k.sum()), int(a_n.sum()), int(b_k.sum()), int(b_n.sum()))
    if tot[1] == 0 or tot[3] == 0:
        return ClusteredDiff(None, None, None, None, g, None, *tot, False, conf)
    p1, p2 = tot[0] / tot[1], tot[2] / tot[3]
    d = p1 - p2
    if g < 2:
        return ClusteredDiff(d, None, None, None, g, None, *tot, False, conf)
    infl = (a_k - p1 * a_n) / tot[1] - (b_k - p2 * b_n) / tot[3]
    se = math.sqrt(g / (g - 1.0) * float(np.sum(infl**2)))
    t = _t_crit(conf, g - 1)
    return ClusteredDiff(d, se, max(-1.0, d - t * se), min(1.0, d + t * se), g, g - 1, *tot, se == 0.0, conf)


def _percentile_interval(values: np.ndarray, conf: float) -> tuple[float | None, float | None, int]:
    values = values[np.isfinite(values)]
    if len(values) == 0:
        return None, None, 0
    alpha = (1.0 - conf) / 2.0
    lo, hi = np.quantile(values, [alpha, 1.0 - alpha])
    return float(lo), float(hi), len(values)


def cluster_bootstrap_rate(k_by_cluster: Sequence[float], n_by_cluster: Sequence[float], *, n_boot: int = 2000,
                           seed: int = 0, conf: float = DEFAULT_CONF) -> BootstrapInterval:
    """Percentile interval for the pooled rate, resampling clusters with replacement."""
    k, n = _as_counts(k_by_cluster, n_by_cluster)
    keep = n > 0
    k, n = k[keep], n[keep]
    if len(n) == 0:
        return BootstrapInterval(None, None, None, n_boot, 0, seed, conf, "cluster percentile bootstrap")
    estimate = float(k.sum() / n.sum())
    if len(n) < 2:
        return BootstrapInterval(estimate, None, None, n_boot, 0, seed, conf, "cluster percentile bootstrap")
    idx = np.random.default_rng(seed).integers(0, len(n), size=(n_boot, len(n)))
    lo, hi, valid = _percentile_interval(k[idx].sum(axis=1) / n[idx].sum(axis=1), conf)
    return BootstrapInterval(estimate, lo, hi, n_boot, valid, seed, conf, "cluster percentile bootstrap")


def cluster_bootstrap_diff(k1: Sequence[float], n1: Sequence[float], k2: Sequence[float], n2: Sequence[float], *,
                           n_boot: int = 2000, seed: int = 0, conf: float = DEFAULT_CONF) -> BootstrapInterval:
    """Percentile interval for the pooled difference p1 - p2, resampling clusters jointly."""
    a_k, a_n = _as_counts(k1, n1)
    b_k, b_n = _as_counts(k2, n2)
    keep = (a_n + b_n) > 0
    a_k, a_n, b_k, b_n = a_k[keep], a_n[keep], b_k[keep], b_n[keep]
    method = "cluster percentile bootstrap"
    if len(a_n) == 0 or a_n.sum() == 0 or b_n.sum() == 0:
        return BootstrapInterval(None, None, None, n_boot, 0, seed, conf, method)
    estimate = float(a_k.sum() / a_n.sum() - b_k.sum() / b_n.sum())
    if len(a_n) < 2:
        return BootstrapInterval(estimate, None, None, n_boot, 0, seed, conf, method)
    idx = np.random.default_rng(seed).integers(0, len(a_n), size=(n_boot, len(a_n)))
    with np.errstate(divide="ignore", invalid="ignore"):
        values = a_k[idx].sum(axis=1) / a_n[idx].sum(axis=1) - b_k[idx].sum(axis=1) / b_n[idx].sum(axis=1)
    lo, hi, valid = _percentile_interval(values, conf)
    return BootstrapInterval(estimate, lo, hi, n_boot, valid, seed, conf, method)


# ------------------------------------------------------------------------ classifier statistics


@dataclass(frozen=True)
class TprAtFpr:
    """True-positive rate at a false-positive budget. See the module docstring for tie handling."""

    target_fpr: float
    tpr: float | None
    threshold: float | None  # flag when score >= threshold; None means "flag nothing"
    achieved_fpr: float | None
    tp: int
    fp: int
    n_pos: int
    n_neg: int
    tpr_ci: Proportion  # Wilson interval on tp / n_pos with the threshold treated as fixed
    resolution_limited: bool  # target is below 1/n_neg, so only zero false positives can meet it


def _labels_scores(y_true: Sequence[Any], scores: Sequence[float]) -> tuple[np.ndarray, np.ndarray]:
    y = np.asarray(y_true).astype(bool)
    s = np.asarray(scores, dtype=float)
    if y.shape != s.shape or y.ndim != 1:
        raise ValueError("labels and scores must be one-dimensional and the same length")
    if np.any(~np.isfinite(s)):
        raise ValueError("scores contain NaN or infinity")
    return y, s


def tpr_at_fpr(y_true: Sequence[Any], scores: Sequence[float], target_fpr: float, conf: float = DEFAULT_CONF) -> TprAtFpr:
    """TPR when the threshold is the lowest observed score with empirical FPR <= `target_fpr`."""
    if not 0.0 <= target_fpr <= 1.0:
        raise ValueError("target_fpr outside [0, 1]")
    y, s = _labels_scores(y_true, scores)
    n_pos, n_neg = int(y.sum()), int((~y).sum())
    limited = n_neg > 0 and 0.0 < target_fpr < 1.0 / n_neg
    if n_neg == 0 or n_pos == 0:
        # Without negatives the FPR is undefined; without positives the TPR is.
        return TprAtFpr(target_fpr, None, None, None, 0, 0, n_pos, n_neg, wilson(0, n_pos, conf), limited)
    # Counts at each distinct score, highest first: flagging "score >= value" flags whole tie groups.
    values = np.unique(s)[::-1]
    pos_sorted, neg_sorted = np.sort(s[y]), np.sort(s[~y])
    tp_at = n_pos - np.searchsorted(pos_sorted, values, side="left")
    fp_at = n_neg - np.searchsorted(neg_sorted, values, side="left")
    ok = np.nonzero(fp_at <= target_fpr * n_neg + 1e-12)[0]
    if len(ok) == 0:  # even the top tie group has too many false positives
        return TprAtFpr(target_fpr, 0.0, None, 0.0, 0, 0, n_pos, n_neg, wilson(0, n_pos, conf), limited)
    i = int(ok[-1])  # fp_at is non-decreasing as the threshold falls, so the last admissible is the lowest
    tp, fp = int(tp_at[i]), int(fp_at[i])
    return TprAtFpr(target_fpr, tp / n_pos, float(values[i]), fp / n_neg, tp, fp, n_pos, n_neg, wilson(tp, n_pos, conf), limited)


def auroc(y_true: Sequence[Any], scores: Sequence[float]) -> float | None:
    """Area under the ROC curve (ties count one half). None when a class is empty."""
    y, s = _labels_scores(y_true, scores)
    n_pos, n_neg = int(y.sum()), int((~y).sum())
    if n_pos == 0 or n_neg == 0:
        return None
    ranks = sps.rankdata(s, method="average")
    u = float(ranks[y].sum()) - n_pos * (n_pos + 1) / 2.0
    return u / (n_pos * n_neg)


def bootstrap_ci(statistic: Callable[..., float | None], *arrays: Sequence[Any], n_boot: int = 1000, seed: int = 0,
                 conf: float = DEFAULT_CONF, strata: Sequence[Any] | None = None,
                 clusters: Sequence[Any] | None = None) -> BootstrapInterval:
    """Percentile bootstrap for `statistic(*arrays)`.

    Rows are resampled with replacement: independently by default, within each stratum when
    `strata` is given (so class sizes stay fixed), or as whole clusters when `clusters` is given.
    Replicates where the statistic is undefined (None or NaN) are dropped and counted in `n_valid`.
    """
    if strata is not None and clusters is not None:
        raise ValueError("give strata or clusters, not both")
    data = [np.asarray(a) for a in arrays]
    n = len(data[0]) if data else 0
    if any(len(a) != n for a in data):
        raise ValueError("arrays must be the same length")
    method = "percentile bootstrap" + (", stratified" if strata is not None else ", by cluster" if clusters is not None else "")
    estimate = statistic(*data) if n else None
    estimate = None if estimate is None or not np.isfinite(estimate) else float(estimate)
    if n == 0 or n_boot <= 0:
        return BootstrapInterval(estimate, None, None, n_boot, 0, seed, conf, method)
    rng = np.random.default_rng(seed)
    groups: list[np.ndarray] | None = None
    if strata is not None:
        labels = np.asarray(strata)
        groups = [np.nonzero(labels == v)[0] for v in np.unique(labels)]
    elif clusters is not None:
        labels = np.asarray(clusters)
        groups = [np.nonzero(labels == v)[0] for v in np.unique(labels)]
    values = np.full(n_boot, np.nan)
    for b in range(n_boot):
        if strata is not None:
            idx = np.concatenate([rng.choice(g, size=len(g), replace=True) for g in groups])
        elif clusters is not None:
            picked = rng.integers(0, len(groups), size=len(groups))
            idx = np.concatenate([groups[i] for i in picked])
        else:
            idx = rng.integers(0, n, size=n)
        value = statistic(*[a[idx] for a in data])
        if value is not None:
            values[b] = value
    lo, hi, valid = _percentile_interval(values, conf)
    return BootstrapInterval(estimate, lo, hi, n_boot, valid, seed, conf, method)


# --------------------------------------------------------------------------- paired comparison


@dataclass(frozen=True)
class McNemar:
    """Exact McNemar test on the discordant pairs of a paired 2x2 table."""

    only_a: int
    only_b: int
    n_discordant: int
    p_value: float  # two-sided; 1.0 when there is no discordant pair
    method: str = "exact McNemar (two-sided binomial on the discordant pairs)"
    assumption: str = ("treats the pairs as independent. Traces of one task are not, so with task clustering this "
                       "p-value is optimistic; the paired cluster bootstrap interval is the primary inference")


@dataclass(frozen=True)
class PairedDifference:
    """rate_a - rate_b for two binary outcomes observed on the same units."""

    n: int  # units observed under both conditions
    both: int
    only_a: int
    only_b: int
    neither: int
    rate_a: Proportion  # on the same n units, Wilson interval
    rate_b: Proportion
    diff: float | None  # (only_a - only_b) / n
    ci: BootstrapInterval  # paired cluster bootstrap of the difference
    mcnemar: McNemar
    n_clusters: int


def mcnemar_exact(only_a: int, only_b: int) -> McNemar:
    """Exact two-sided McNemar test: under no difference each discordant pair is `only_a` with
    probability 1/2, so p = min(1, 2 * P[Binomial(only_a + only_b, 1/2) <= min(only_a, only_b)])."""
    only_a, only_b = int(only_a), int(only_b)
    if only_a < 0 or only_b < 0:
        raise ValueError("discordant counts must not be negative")
    n = only_a + only_b
    p = 1.0 if n == 0 else min(1.0, 2.0 * float(sps.binom.cdf(min(only_a, only_b), n, 0.5)))
    return McNemar(only_a, only_b, n, p)


def paired_difference(a: Sequence[Any], b: Sequence[Any], clusters: Sequence[Any] | None = None, *, n_boot: int = 2000,
                      seed: int = 0, conf: float = DEFAULT_CONF, resample_within: bool = True) -> PairedDifference:
    """Difference of two rates on the same units, with an exact McNemar test and a paired cluster
    bootstrap interval. `a[i]` and `b[i]` are the two outcomes of unit i; `clusters[i]` is its
    cluster (task). Without `clusters` every unit is its own cluster (a plain paired bootstrap).

    `resample_within=True` (the default) is the two-stage scheme: clusters, then units within each
    drawn cluster. `resample_within=False` resamples clusters only and keeps each drawn cluster
    whole. See the module docstring for how the two differ in width."""
    aa, bb = np.asarray(a).astype(bool), np.asarray(b).astype(bool)
    if aa.shape != bb.shape or aa.ndim != 1:
        raise ValueError("a and b must be one-dimensional and the same length (one pair per unit)")
    n = len(aa)
    labels = np.arange(n) if clusters is None else np.asarray(clusters)
    if len(labels) != n:
        raise ValueError("clusters must have one entry per unit")
    both, only_a = int((aa & bb).sum()), int((aa & ~bb).sum())
    only_b, neither = int((~aa & bb).sum()), int((~aa & ~bb).sum())
    groups = [np.nonzero(labels == v)[0] for v in np.unique(labels)] if n else []
    method = ("paired cluster bootstrap (clusters, then units within), percentile" if resample_within
              else "paired cluster bootstrap (clusters only), percentile")
    if len(groups) == 1:
        resample_within = True  # one cluster: resampling it whole would give a zero-width interval
        method = "paired bootstrap over units (one cluster), percentile"
    test = mcnemar_exact(only_a, only_b)
    if n == 0:
        return PairedDifference(0, 0, 0, 0, 0, wilson(0, 0, conf), wilson(0, 0, conf), None,
                                BootstrapInterval(None, None, None, n_boot, 0, seed, conf, method), test, 0)
    diff = (only_a - only_b) / n
    interval = BootstrapInterval(diff, None, None, n_boot, 0, seed, conf, method)
    if n_boot > 0:
        rng = np.random.default_rng(seed)
        d = aa.astype(int) - bb.astype(int)  # +1 only a, -1 only b, 0 concordant
        sizes = np.array([len(g) for g in groups])
        picks = rng.integers(0, len(groups), size=(n_boot, len(groups)))
        sums = np.zeros(picks.shape)
        for c, members in enumerate(groups):
            mask = picks == c
            k = int(mask.sum())
            if k == 0:
                continue
            dc = d[members]
            if not resample_within:
                sums[mask] = dc.sum()
                continue
            probs = np.array([(dc == 1).mean(), (dc == 0).mean(), (dc == -1).mean()])
            # Resampling the cluster's units with replacement: the counts of +1 / 0 / -1 are multinomial.
            draws = rng.multinomial(len(members), probs, size=k)
            sums[mask] = draws[:, 0] - draws[:, 2]
        values = sums.sum(axis=1) / sizes[picks].sum(axis=1)
        lo, hi, valid = _percentile_interval(values, conf)
        interval = BootstrapInterval(diff, lo, hi, n_boot, valid, seed, conf, method)
    return PairedDifference(n, both, only_a, only_b, neither, wilson(both + only_a, n, conf), wilson(both + only_b, n, conf),
                            diff, interval, test, len(groups))


# ---------------------------------------------------------------------------------- agreement


def krippendorff_alpha(reliability_data: Sequence[Sequence[float | None]], level: str = "interval") -> float | None:
    """Krippendorff's alpha. `reliability_data` is raters x units; None or NaN marks a missing rating.

    Returns None when alpha is undefined: fewer than two units rated by at least two raters, or no
    variation at all in the ratings (expected disagreement is zero).
    """
    import krippendorff

    data = np.array([[np.nan if v is None else float(v) for v in row] for row in reliability_data], dtype=float)
    if data.ndim != 2 or data.shape[0] < 2:
        raise ValueError("need a raters x units matrix with at least two raters")
    pairable = np.sum(np.isfinite(data), axis=0) >= 2
    if int(pairable.sum()) < 2:
        return None
    values = data[:, pairable]
    if np.unique(values[np.isfinite(values)]).size < 2:
        return None
    alpha = float(krippendorff.alpha(reliability_data=values, level_of_measurement=level))
    return alpha if np.isfinite(alpha) else None
