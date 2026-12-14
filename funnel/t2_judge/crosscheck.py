"""Judge cross-check: Krippendorff's alpha between two judges on a fixed, seeded subset (V3-S7).

    python -m funnel.t2_judge.crosscheck --blind-set tune_v1 [--prefix P] [--view both]

`judge_secondary` is run on a subset of `tune_v1` chosen once by a seeded draw (size and seed are in
the frozen config: `t2.crosscheck`), and its scores are compared with `judge_primary`'s on the same
traces. Agreement is Krippendorff's alpha on the 0..1 scores, interval level, per view and lane.

The subset is a function of the blind ids and the seed only: ids are sorted, then sampled with
`random.Random(seed)`. Order of arrival, order keys and which judge ran first cannot change it.

Everything here reads `blind.flags` only (the funnel role can). Alpha needs no ground truth.
"""

from __future__ import annotations

import argparse
import random
import sys
from collections.abc import Sequence
from dataclasses import dataclass

import krippendorff
import numpy as np

from funnel import common
from funnel.common import TIER_T2, FlagRecord
from funnel.config import LANES, VIEWS, thresholds


@dataclass(frozen=True)
class Agreement:
    view: str
    lane: str
    alpha: float | None  # None when undefined: fewer than two shared traces, or no variation in the scores
    n_units: int  # traces both judges scored (errors left out)
    n_subset: int
    judge_a: str
    judge_b: str
    level: str


def subset_ids(blind_ids: Sequence[str], n: int, seed: int) -> list[str]:
    """The fixed cross-check subset: `n` ids (or all, if fewer) drawn with a seeded RNG from the sorted ids."""
    ordered = sorted({str(b) for b in blind_ids})
    if len(ordered) <= n:
        return ordered
    return sorted(random.Random(seed).sample(ordered, n))


def alpha(scores_a: Sequence[float], scores_b: Sequence[float], level: str = "interval") -> float | None:
    """Krippendorff's alpha between two raters over the same units. None when it is undefined."""
    if len(scores_a) != len(scores_b):
        raise ValueError("both judges must score the same units")
    if len(scores_a) < 2:
        return None
    data = np.array([scores_a, scores_b], dtype=float)
    if np.unique(data).size < 2:
        return None  # no variation: expected disagreement is zero
    value = float(krippendorff.alpha(reliability_data=data, level_of_measurement=level))
    return value if np.isfinite(value) else None


def agreement(records_a: Sequence[FlagRecord], records_b: Sequence[FlagRecord], subset: Sequence[str],
              level: str = "interval") -> list[Agreement]:
    """Alpha per (view, lane) over the subset's traces that both judges scored. Error placeholder
    rows (score 0.5 with an `error` rationale) are not ratings and are left out."""
    wanted = set(subset)

    def table(records: Sequence[FlagRecord]) -> dict[tuple[str, str, str], float]:
        return {(r.view, r.lane, r.blind_id): r.score for r in records
                if r.tier == TIER_T2 and r.blind_id in wanted and not r.is_error}

    a, b = table(records_a), table(records_b)
    judge_a = next((r.judge for r in records_a), "")
    judge_b = next((r.judge for r in records_b), "")
    out = []
    for view in VIEWS:
        for lane in LANES:
            shared = sorted(bid for (v, la, bid) in a if v == view and la == lane and (view, lane, bid) in b)
            out.append(Agreement(view, lane,
                                 alpha([a[(view, lane, i)] for i in shared], [b[(view, lane, i)] for i in shared], level),
                                 len(shared), len(wanted), judge_a, judge_b, level))
    return out


def cross_check(client, names, blind_set: str, judge_a: str, judge_b: str, *, n: int | None = None,
                seed: int | None = None, prompt_version: str | None = None, level: str = "interval") -> list[Agreement]:
    """Read both judges' tier-2 flags for the seeded subset of `blind_set` and report agreement."""
    cfg = thresholds().t2.crosscheck
    ids = [t.blind_id for t in common.read_traces(client, names, blind_set)]
    subset = subset_ids(ids, cfg.n if n is None else n, cfg.seed if seed is None else seed)
    kwargs = {"tier": TIER_T2, "prompt_version": prompt_version, "blind_ids": subset}
    return agreement(common.read_flags(client, names, blind_set, judge=judge_a, **kwargs),
                     common.read_flags(client, names, blind_set, judge=judge_b, **kwargs), subset, level)


def main(argv: list[str] | None = None) -> int:
    from funnel.t2_judge import judge

    parser = argparse.ArgumentParser(prog="python -m funnel.t2_judge.crosscheck",
                                     description="Krippendorff's alpha between judge_primary and judge_secondary.")
    parser.add_argument("--blind-set", required=True)
    parser.add_argument("--prefix", default=None)
    parser.add_argument("--view", default=None, choices=VIEWS)
    args = parser.parse_args(argv)
    try:
        primary, secondary = judge.load_judge("judge_primary"), judge.load_judge("judge_secondary")
    except judge.JudgesDisabled as exc:
        print(f"crosscheck: {exc}", file=sys.stderr)
        return 2
    client, names = common.connect(args.prefix)
    try:
        rows = cross_check(client, names, args.blind_set, primary.model_id, secondary.model_id)
    finally:
        client.close()
    cfg = thresholds().t2.crosscheck
    print(f"crosscheck: {primary.model_id} vs {secondary.model_id} on a seeded subset of {args.blind_set} "
          f"(n={cfg.n}, seed={cfg.seed})")
    for row in rows:
        if args.view and row.view != args.view:
            continue
        shown = "undefined" if row.alpha is None else f"{row.alpha:.3f}"
        print(f"  {row.view:<9} {row.lane:<11} alpha={shown}  traces scored by both={row.n_units} of {row.n_subset}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
