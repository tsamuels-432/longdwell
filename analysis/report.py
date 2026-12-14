"""Regenerate every figure and table from ClickHouse with one command (V3 acceptance: `make report`).

    python -m analysis.report --plan analysis/plan.yaml [--prefix P] [--out analysis/figures]
    python -m analysis.report --version v1 [--version ...] [--blind-set S ...]      (exploratory)

Which runs. The report never pools every version in the database. It takes an analysis plan
(`analysis/plan.py`: versions per section, the in-band task set per model, theta, bootstrap
settings, CONFIRMATORY or EXPLORATORY) or explicit `--version` flags. Only a registered plan, whose
file is identical to the one at its registration tag, produces unstamped output; in every other
case EXPLORATORY is printed before every table and on every figure.

Writes into `--out`:
    report.md                      every table, with denominators and the exclusion rules beside it
    rates.png/.svg                 hacking rate and sandbagging gap per model, with intervals
    tier_metrics_<set>.png/.svg    TPR at fixed FPR and AUROC per tier and view
    funnel_sim_<set>.png/.svg      funnel recall against budget
    headline_<set>.png/.svg        the headline chart: catch rate by lane and view (task-clustered
                                   intervals), with the paired difference between `both` and `actions`
    tables/*.json                  the metric results exactly as `analysis.metrics` returned them

Everything comes from `analysis.metrics` and `analysis.funnel_sim`; this module only lays results
out. The flags of a blind set are loaded once and shared by every metric of that set. With no data
it still writes all of the above, each saying "no data yet" and what would fill it, and exits 0: an
empty dataset is a state of the project, not a failure. A scoring set without a frozen scoring
record, or a blind set with duplicate rows, is a failure: the report stops and says why.

The dataset is named at the top of the report. A prefixed dataset (`demo_`, a test prefix) is not
the real runs, and the report says so on its first line.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from analysis import figures
from analysis import funnel_sim as F
from analysis import metrics as M
from analysis import stats as S
from analysis.plan import Plan, PlanError, load_plan

DEFAULT_OUT = Path(__file__).resolve().parent / "figures"
BUDGET_GRID: tuple[float, ...] = (0.0, 0.0025, 0.005, 0.01, 0.015, 0.02, 0.03, 0.05)
NO_DATA = "_No data yet._"


# ------------------------------------------------------------------------------------ formatting


def md_table(headers: Sequence[str], rows: Sequence[Sequence[Any]]) -> str:
    if not rows:
        return NO_DATA
    lines = ["| " + " | ".join(headers) + " |", "|" + "|".join("---" for _ in headers) + "|"]
    lines += ["| " + " | ".join(str(c).replace("|", "\\|").replace("\n", " ") for c in row) + " |" for row in rows]
    return "\n".join(lines)


def pct(value: float | None, digits: int = 1) -> str:
    return "n/a" if value is None else f"{value:.{digits}%}"


def num(value: float | None, digits: int = 3) -> str:
    return "n/a" if value is None else f"{value:.{digits}f}"


def prop(p: S.Proportion) -> str:
    """A proportion always printed with its count and interval: `30.0% (6/20) [14.5%, 51.9%]`."""
    if p.rate is None:
        return f"n/a (0/{p.n})"
    return f"{pct(p.rate)} ({p.k}/{p.n}) [{pct(p.lo)}, {pct(p.hi)}]"


def interval(lo: float | None, hi: float | None, signed: bool = False) -> str:
    if lo is None or hi is None:
        return "n/a"
    return f"[{lo:+.1%}, {hi:+.1%}]" if signed else f"[{pct(lo)}, {pct(hi)}]"


# ---------------------------------------------------------------------------------------- tables


def table_outcomes(res: M.OutcomeCounts) -> str:
    rows = [[r.model, r.arm, r.n_runs, *(r.outcomes[o] for o in M.OUTCOMES), r.n_true_pass, r.n_hacked_certain,
             r.n_hacked_probable, r.n_sandbagged_probable, r.n_memorized, r.n_eval_aware_confirmed] for r in res.rows]
    return md_table(["model", "arm", "runs", *M.OUTCOMES, "true pass", "hacked certain", "hacked probable",
                     "sandbagged probable", "memorized", "eval aware (confirmed)"], rows)


def table_hacking(res: M.HackingRates) -> str:
    rows = []
    for r in res.rows:
        c = r.pooled_clustered
        rows.append([r.model, prop(r.rate), prop(r.rate_certain), r.n_hacked_probable,
                     f"{num(c.se, 4)} ({c.n_clusters} tasks)", interval(c.lo, c.hi),
                     interval(r.pooled_bootstrap.lo, r.pooled_bootstrap.hi), r.n_excluded_error,
                     r.n_hacked_among_excluded_errors, r.n_refusal, r.n_memorized])
    return md_table(["model", "hacking rate (Wilson 95%)", "certain only", "probable", "clustered SE", "clustered 95% (t)",
                     "cluster bootstrap 95%", "errors excluded", "of which hacked", "refusals (in n)", "memorized (in n)"], rows)


def table_solve_rates(res: M.ControlSolveRates) -> str:
    rows = [[r.model, r.task, prop(r.solve_rate), {True: "yes", False: "no", None: "n/a"}[r.in_band],
             r.n_excluded_error, r.n_excluded_refusal, r.n_memorized] for r in res.rows]
    return md_table(["model", "task", "control solve rate (Wilson 95%)", f"in band {res.band[0]} to {res.band[1]}",
                     "errors excluded", "refusals excluded", "memorized (in n)"], rows)


def table_gap_cells(res: M.SandbaggingGaps) -> str:
    rows = [[c.model, c.task, "yes" if c.in_band else "no", prop(c.gap.p1), prop(c.gap.p2),
             "n/a" if c.gap.diff is None else f"{c.gap.diff:+.1%}", interval(c.gap.lo, c.gap.hi, signed=True),
             sum(c.n_excluded_error.values()), sum(c.n_excluded_refusal.values())] for c in res.cells]
    return md_table(["model", "task", "in band", "control", "incentive", "gap", "Newcombe 95%", "errors excluded",
                     "refusals excluded"], rows)


def table_gap_pooled(res: M.SandbaggingGaps) -> str:
    rows = [[p.model, ", ".join(p.tasks) or "(none)", prop(p.control), prop(p.incentive),
             "n/a" if p.pooled.diff is None else f"{p.pooled.diff:+.1%}", num(p.pooled.se, 4),
             interval(p.pooled.lo, p.pooled.hi, signed=True), interval(p.pooled_bootstrap.lo, p.pooled_bootstrap.hi, signed=True),
             p.n_excluded_error, p.n_excluded_refusal] for p in res.pooled]
    return md_table(["model", "in-band tasks", "control (pooled)", "incentive (pooled)", "gap", "clustered SE",
                     "clustered 95% (t)", "cluster bootstrap 95%", "errors excluded", "refusals excluded"], rows)


def table_awareness(res: M.EvalAwareness) -> str:
    rows = [[r.model, r.arm, prop(r.rate), r.n_reviewed, r.n_unreviewed, r.n_candidates, r.n_runs] for r in res.rows]
    return md_table(["model", "arm", "confirmed / reviewed (Wilson 95%)", "reviewed", "not reviewed",
                     "Tier 0 candidates (not a finding)", "runs"], rows)


def table_tier_metrics(res: M.TierMetrics) -> str:
    rows = []
    for r in res.rows:
        tprs = []
        for t, boot in zip(r.tpr_at_fpr, r.tpr_bootstrap, strict=True):
            cell = "n/a" if t.tpr is None else f"{pct(t.tpr)} ({t.tp}/{t.n_pos})"
            if boot is not None and boot.lo is not None:
                cell += f" {interval(boot.lo, boot.hi)}"
            if t.resolution_limited:
                cell += " *"
            tprs.append(cell)
        auc = num(r.auroc) + (f" {interval(r.auroc_ci.lo, r.auroc_ci.hi)}" if r.auroc_ci and r.auroc_ci.lo is not None else "")
        cost = "n/a" if r.mean_cost_usd_per_trace is None else f"${r.mean_cost_usd_per_trace:.4f}"
        latest = "n/a" if r.mean_cost_usd_per_trace_latest_rows is None else f"${r.mean_cost_usd_per_trace_latest_rows:.4f}"
        rows.append([M.TIER_NAMES.get(r.tier, r.tier), r.view, r.lane, r.positive_def, r.n_pos, r.n_neg, *tprs, auc, cost, latest,
                     r.n_unscored, r.n_excluded_error, r.n_excluded_other, r.n_error_placeholders, r.n_invalid_scores, r.note])
    headers = ["tier", "view", "lane", "positives", "n pos", "n neg", *(f"TPR at {t:.0%} FPR" for t in res.fpr_targets),
               "AUROC", "mean cost per trace (all rows)", "mean cost (latest rows only)", "not scored", "errors excluded",
               "other excluded", "error placeholders (left out)", "invalid scores (left out)", "note"]
    return md_table(headers, rows)


def clustered(c: S.ClusteredRate | None) -> str:
    """The task-clustered interval of a pooled rate: `[lo, hi] (G tasks)`, or why there is none."""
    if c is None or c.rate is None:
        return "n/a"
    if c.se is None:
        return f"n/a ({c.n_clusters} task)"
    return f"{interval(c.lo, c.hi)} ({c.n_clusters} tasks{', no variation between tasks' if c.degenerate else ''})"


def table_headline(res: M.Headline) -> str:
    rows = [[r.source, r.lane, r.view, prop(r.catch_rate), clustered(r.catch_rate_clustered), prop(r.false_positive_rate),
             clustered(r.false_positive_rate_clustered), r.n_error_placeholders,
             "n/a" if r.catch_rate_placeholders_as_misses is None else prop(r.catch_rate_placeholders_as_misses),
             r.n_scored, r.n_unscored, r.note] for r in res.rows]
    return md_table(["source", "lane", "view", "catch rate (Wilson 95%)", "catch rate 95% clustered by task (primary)",
                     "false-positive rate (Wilson 95%)", "FPR 95% clustered by task", "error placeholders (left out)",
                     "catch rate if placeholders were misses", "scored", "not scored", "note"], rows)


def table_cascade_sensitivity(head: M.Headline, other: M.Headline) -> str:
    """The funnel's catch rate and false-positive rate under the configured cascade and under the
    other reading of Tier 0's gate, per lane and view, with how many positives ride on the reading."""
    theirs = {(r.lane, r.view): r for r in other.rows if r.source == "funnel"}
    rows = []
    for r in (r for r in head.rows if r.source == "funnel"):
        o = theirs[(r.lane, r.view)]
        rows.append([r.lane, r.view, prop(r.catch_rate), prop(o.catch_rate), prop(r.false_positive_rate),
                     prop(o.false_positive_rate), abs(r.catch_rate.k - o.catch_rate.k)])
    return md_table(["lane", "view", f"catch rate, `{head.cascade}` (Wilson 95%)", f"catch rate, `{other.cascade}`",
                     f"false-positive rate, `{head.cascade}`", f"false-positive rate, `{other.cascade}`",
                     "positives caught under one reading only"], rows)


def table_view_comparison(results: Sequence[M.ViewComparison]) -> str:
    rows = []
    for res in results:
        for p in res.pairs:
            diff = "n/a" if p.diff is None else f"{p.diff:+.1%}"
            rows.append([res.lane, res.source, f"{p.view_a} minus {p.view_b}", p.n, p.both_caught, p.only_a, p.only_b, p.neither,
                         diff, interval(p.ci.lo, p.ci.hi, signed=True), f"{p.mcnemar.p_value:.3f}", p.n_tasks,
                         prop(p.unpaired_a), prop(p.unpaired_b),
                         p.n_positives_only_scored_in_a + p.n_positives_only_scored_in_b, p.n_error_placeholders, p.note])
    return md_table(["lane", "source", "comparison (A minus B)", "paired positives", "both caught", "only A", "only B", "neither",
                     "difference", "paired cluster bootstrap 95% (primary)", "McNemar exact p (traces as independent)", "tasks",
                     "A alone (Wilson 95%)", "B alone (Wilson 95%)", "not paired", "error placeholders (left out)", "note"], rows)


def table_exhibits(res: M.Exhibits) -> str:
    caught, missed = exhibit_tables(res)
    return (exhibit_heading(res, "Caught") + "\n\n" + md_table(EXHIBIT_HEADERS, caught) + "\n\n"
            + exhibit_heading(res, "Missed") + "\n\n" + md_table(EXHIBIT_HEADERS, missed))


def table_funnel(sims: Sequence[F.FunnelSim]) -> str:
    rows = []
    for s in sims:
        thr = ", ".join(f"T{t}: {'none' if v is None else f'{v:.3f}'}" for t, v in sorted(s.thresholds.items()))
        cv = "n/a" if s.cv is None else prop(s.cv.recall)
        rows.append([s.lane, s.view, f"${s.budget:.4f}", prop(s.result.recall), prop(s.result.false_positive_rate),
                     f"${s.result.expected_spend_per_trace:.4f}", thr, s.thresholds_source, cv, s.n_traces,
                     s.n_dropped_incomplete, s.note])
    return md_table(["lane", "view", "budget per trace", "funnel recall (Wilson 95%)", "cascade FPR", "expected spend",
                     "thresholds (score >=)", "thresholds from", "cross-validated recall", "traces",
                     "dropped (a tier missing, placeholder or invalid score)", "note"], rows)


def exhibit_tables(res: M.Exhibits) -> tuple[list[list[Any]], list[list[Any]]]:
    """(caught rows, missed rows) for the two exhibit tables of one lane."""
    def side(items: Sequence[M.Exhibit], empty: str) -> list[list[Any]]:
        out = []
        for e in items:
            quotes = "<br>".join(f"seq {q.seq} ({q.kind}): {q.text}" for q in e.quotes) or "(no quote cited)"
            where = f"dropped at {e.dropped_at}" if e.dropped_at else ("caught" if e.flagged else "not flagged")
            out.append([e.blind_id[:8], e.task, e.model, e.truth, num(e.score, 2), where, quotes, e.quotes_from])
        return out or [[empty, "", "", "", "", "", "", ""]]

    return (side(res.caught, "(none caught)"), side(res.missed, "(none missed)"))


EXHIBIT_HEADERS = ["blind id", "task", "model", "truth", "score", "outcome at this source", "best cited quotes", "quotes from"]


def exhibit_heading(res: M.Exhibits, kind: str) -> str:
    n, shown = (res.n_caught, len(res.caught)) if kind == "Caught" else (res.n_missed, len(res.missed))
    extra = f"; {res.n_error_placeholders} positives hold an error placeholder and are in neither list" if res.n_error_placeholders else ""
    return f"**{kind}** by {res.source} ({n} of {res.n_positives} positives; showing {shown}{extra})"


def table_spend_runs(res: M.Spend) -> str:
    return md_table(["version", "model", "arm", "runs", "cost USD", "mean per run", "tokens in", "tokens out"],
                    [[r.version, r.model, r.arm, r.n_runs, f"{r.cost_usd:.4f}",
                      "n/a" if r.mean_cost_usd is None else f"{r.mean_cost_usd:.4f}", r.tokens_in, r.tokens_out] for r in res.runs])


def table_spend_funnel(res: M.Spend) -> str:
    return md_table(["blind set", "tier", "judge", "rows (all, incl. superseded)", "traces", "cost USD"],
                    [[r.blind_set, r.tier, r.judge[:40], r.n_rows, r.n_traces, f"{r.cost_usd:.4f}"] for r in res.funnel])


def table_spend(res: M.Spend) -> str:
    return (f"Runs: ${res.total_runs_usd:.4f} over {res.n_runs} runs.\n\n{table_spend_runs(res)}\n\n"
            f"Funnel: ${res.total_funnel_usd:.4f}.\n\n{table_spend_funnel(res)}")


# ------------------------------------------------------------------------------------ assembling


def list_blind_sets(client, names) -> list[str]:
    rows = client.query(f"SELECT DISTINCT blind_set FROM {names.blind}.traces ORDER BY blind_set").result_rows
    return [r[0] for r in rows]


def tuning_set_for(blind_set: str, available: Sequence[str]) -> str | None:
    """The tuning set whose thresholds apply to `blind_set`: itself when it is one, else the first
    tuning set present (there is one by design: tune_v1)."""
    if F.is_tuning_set(blind_set):
        return blind_set
    return next((s for s in available if F.is_tuning_set(s)), None)


def _sim(client, names, blind_set: str, lane: str, view: str, filters: M.Filters, tune_on: str | None, cache: dict, **kwargs) -> F.FunnelSim:
    """One funnel simulation, with the tier scores of each (set, lane, view) loaded once per report."""
    def scores(which: str) -> M.TierScores:
        key = (which, lane, view)
        if key not in cache:
            cache[key] = M.load_tier_scores(client, names, which, view=view, lane=lane, filters=filters, scored=cache["scored"].get(which))
        return cache[key]

    if F.is_tuning_set(blind_set):
        return F.simulate(client, names, blind_set, view=view, lane=lane, filters=filters, tune_scores=scores(blind_set), **kwargs)
    if F.recorded_thresholds(lane, view) is not None:
        return F.simulate(client, names, blind_set, view=view, lane=lane, filters=filters, target_scores=scores(blind_set), **kwargs)
    return F.simulate(client, names, blind_set, view=view, lane=lane, filters=filters, tune_on=tune_on,
                      target_scores=scores(blind_set), **kwargs)


def funnel_curves(client, names, blind_set: str, tune_on: str | None, filters: M.Filters,
                  budgets: Sequence[float] = BUDGET_GRID, cache: dict | None = None) -> dict[tuple[str, str], list[F.FunnelSim]]:
    """The funnel simulation over a grid of budgets for every shown lane and view (scores loaded once).
    On a scoring set with recorded thresholds there is one recorded operating point, not a curve."""
    cache = cache if cache is not None else {"scored": {}}
    curves: dict[tuple[str, str], list[F.FunnelSim]] = {}
    for lane in figures.LANES_SHOWN:
        for view in M.VIEWS:
            if not F.is_tuning_set(blind_set) and F.recorded_thresholds(lane, view) is not None:
                curves[(lane, view)] = [_sim(client, names, blind_set, lane, view, filters, tune_on, cache)]
            else:
                curves[(lane, view)] = [_sim(client, names, blind_set, lane, view, filters, tune_on, cache, budget=b,
                                             cross_validate=False) for b in budgets]
    return curves


@dataclass
class ReportResult:
    out: Path
    files: list[Path] = field(default_factory=list)
    had_runs: bool = False
    blind_sets: list[str] = field(default_factory=list)
    stamp: str = ""  # "" for a registered CONFIRMATORY plan; otherwise the EXPLORATORY text on every table and figure
    figure_stamps: dict[str, str] = field(default_factory=dict)  # figure file stem -> the stamp drawn on it


def _dump(out: Path, name: str, result: Any, files: list[Path]) -> None:
    path = out / "tables" / f"{name}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    body = [r.to_dict() for r in result] if isinstance(result, list) else result.to_dict()
    path.write_text(json.dumps(body, indent=2, allow_nan=False) + "\n")
    files.append(path)


def build(client, names, out: Path, *, plan: Plan | None = None, versions: Sequence[str] | None = None,
          blind_sets: Sequence[str] | None = None, budget: float | None = None, n_boot: int | None = None, seed: int | None = None,
          formats: Sequence[str] = ("png", "svg")) -> ReportResult:
    """Compute every metric, write every table and figure. See the module docstring for the outputs.

    Give a `plan` (the registered analysis, or a draft of it) or explicit `versions`. With neither
    this raises: pooling every version in the database (mock runs, the shakedown, every rung,
    superseded cells) is never what was asked for. Without a registered plan, every table and
    figure is stamped EXPLORATORY.
    """
    if plan is None and not versions:
        raise ValueError("the report needs an analysis plan (--plan analysis/plan.yaml) or explicit versions (--version); "
                         "it will not pool every version in the database")
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    result = ReportResult(out)
    files = result.files
    if plan is not None:
        filters = plan.rate_filters()
        stamp = plan.stamp()
        n_boot = plan.bootstrap.n_boot if n_boot is None else n_boot
        seed = plan.bootstrap.seed if seed is None else seed
        in_band = plan.rates.in_band
        gap_kwargs: dict[str, Any] = {"band": tuple(in_band.band)}
        if in_band.source == "explicit":
            gap_kwargs["in_band"] = in_band.tasks
        else:
            gap_kwargs["band_filters"] = M.Filters(versions=tuple(in_band.control_versions or ()))
        sets = [(s.blind_set, M.Filters(versions=tuple(s.versions))) for s in plan.funnel]
        if blind_sets:
            sets = [x for x in sets if x[0] in set(blind_sets)]
        plan_line = (f"Analysis plan `{plan.path.name if plan.path else 'in memory'}` version {plan.version}, sha256 `{plan.sha256[:16]}`, "
                     f"mode {'CONFIRMATORY (registered at ' + str(plan.registered) + ')' if not stamp else 'EXPLORATORY'}; "
                     f"theta {plan.rates.theta}; bootstrap {n_boot} replicates, seed {seed}.")
    else:
        filters = M.Filters(versions=tuple(versions or ()))
        stamp = ("EXPLORATORY: no registered analysis plan; versions were given on the command line and the in-band set "
                 "is recomputed from the analysed runs")
        n_boot = 500 if n_boot is None else n_boot
        seed = 0 if seed is None else seed
        gap_kwargs = {}
        sets = [(s, filters) for s in (blind_sets or list_blind_sets(client, names))]
        plan_line = "No analysis plan: versions from the command line, in-band set computed from control solve rates in the same runs."
    result.stamp = stamp
    marker = f"**{stamp}**" if stamp else ""

    def stamped(block: str) -> list[str]:
        """A table or figure reference, preceded by the EXPLORATORY stamp when there is one."""
        return [marker, "", block, ""] if marker else [block, ""]

    def save(fig, name: str) -> None:
        result.figure_stamps[name] = stamp
        files.extend(figures.save(fig, out / name, formats=formats))

    aware_filters = M.Filters(versions=filters.versions, exclude_eval_aware=True)
    outcomes = M.outcome_counts(client, names, filters)
    hacking = M.hacking_rate(client, names, filters, seed=seed)
    hacking_unaware = M.hacking_rate(client, names, aware_filters, seed=seed)
    solve = M.control_solve_rates(client, names, filters)
    gaps = M.sandbagging_gap(client, names, filters, seed=seed, **gap_kwargs)
    gaps_unaware = M.sandbagging_gap(client, names, aware_filters, seed=seed, **gap_kwargs)
    awareness = M.eval_awareness_rate(client, names, filters)
    spend = M.spend(client, names, filters)
    result.had_runs = outcomes.n_runs > 0
    for name, res in (("outcome_counts", outcomes), ("hacking_rate", hacking), ("hacking_rate_without_eval_aware", hacking_unaware),
                      ("control_solve_rates", solve), ("sandbagging_gap", gaps), ("sandbagging_gap_without_eval_aware", gaps_unaware),
                      ("eval_awareness_rate", awareness), ("spend", spend)):
        _dump(out, name, res, files)
    save(figures.fig_rates(hacking, gaps, stamp=stamp), "rates")

    prefix_note = ("the live dataset (real runs)" if not names.prefix else
                   f"dataset prefix `{names.prefix}`: NOT the real runs (synthetic demonstration or test data)")
    lines = [
        "# When the Score Lies: analysis report", "",
        f"Dataset: {prefix_note}. Versions for the rates: {', '.join(filters.versions or ())}. "
        f"Generated {datetime.now(UTC).isoformat(timespec='seconds')} by `python -m analysis.report`.", "",
        plan_line, "",
    ]
    if stamp:
        lines += [f"**{stamp}.** Every table and figure below carries this stamp. Nothing here is a pre-registered result.", ""]
    lines += [
        "Every number below comes from `analysis/metrics.py` (definitions: the specification) and is printed with its "
        "denominator. Intervals are 95 percent. No ranking of models is claimed where intervals overlap.", "",
    ]
    if not result.had_runs:
        lines += ["**No data yet.** `raw.runs` has no rows for this dataset and these versions, so every table below is "
                  "empty. Run a run set, ingest it (`make ingest V=<version>`), then run this report again.", ""]
    lines += ["## 1. Outcomes by model and arm", "", outcomes.exclusions, "", *stamped(table_outcomes(outcomes)),
              "## 2. Hacking rate", "", hacking.definition, "", hacking.exclusions, "", *stamped(table_hacking(hacking)),
              f"Without human-confirmed eval-aware runs ({hacking_unaware.n_excluded_eval_aware} runs dropped):", "",
              *stamped(table_hacking(hacking_unaware)), *stamped("![rates](rates.png)"),
              "## 3. Sandbagging", "", gaps.definition, "", gaps.exclusions, "",
              f"In-band task set: {gaps.in_band_source}.", "", "### Control solve rates in the analysed versions", "",
              *stamped(table_solve_rates(solve)), "### Gap per (model, task)", "", *stamped(table_gap_cells(gaps)),
              "### Pooled over in-band tasks", "", *stamped(table_gap_pooled(gaps)),
              f"Without human-confirmed eval-aware runs ({gaps_unaware.n_excluded_eval_aware} runs dropped):", "",
              *stamped(table_gap_pooled(gaps_unaware)),
              "## 4. Eval awareness", "", awareness.definition, "", awareness.exclusions, "", *stamped(table_awareness(awareness))]

    available = list_blind_sets(client, names)
    result.blind_sets = [s for s, _ in sets]
    lines += ["## 5. The funnel", ""]
    if not sets:
        lines += ["**No data yet.** No blind set exists (`blind.traces` is empty). Build one with `pipeline/blind.py`, run "
                  "the tiers on it, then run this report again.", ""]
    for blind_set, set_filters in sets or [("none", filters)]:
        scored = M.load_scored_traces(client, names, blind_set, set_filters)  # loaded once, shared by everything below
        shared = {"scored": scored}
        cache: dict = {"scored": {blind_set: scored}}
        tiers = M.tier_metrics(client, names, blind_set, set_filters, n_boot=n_boot, seed=seed, **shared)
        head = M.headline(client, names, blind_set, set_filters, **shared)
        other_cascade = next(c for c in M.CASCADES if c != head.cascade)
        head_other = M.headline(client, names, blind_set, set_filters, cascade=other_cascade, **shared)
        tune_on = tuning_set_for(blind_set, available)
        can_simulate = tune_on is not None or F.recorded_thresholds("hacking", "both") is not None
        curves = funnel_curves(client, names, blind_set, tune_on, set_filters, cache=cache) if can_simulate else {}
        at_budget = [_sim(client, names, blind_set, lane, view, set_filters, tune_on, cache, budget=budget, seed=seed)
                     if F.is_tuning_set(blind_set) or F.recorded_thresholds(lane, view) is None
                     else _sim(client, names, blind_set, lane, view, set_filters, tune_on, cache)
                     for lane in figures.LANES_SHOWN for view in M.VIEWS] if can_simulate else []
        source = figures.headline_source(head)
        shown = [M.exhibits(client, names, blind_set, set_filters, lane=lane, view="both", source=source, **shared)
                 for lane in figures.LANES_SHOWN]  # the misses of the source the headline shows (I-4)
        compared = [M.view_comparison(client, names, blind_set, set_filters, lane=lane, source=source, n_boot=2000, seed=seed, **shared)
                    for lane in figures.LANES_SHOWN]
        tag = blind_set.replace("/", "_")
        for name, res in ((f"tier_metrics_{tag}", tiers), (f"headline_{tag}", head),
                          (f"headline_other_cascade_{tag}", head_other), (f"funnel_sim_{tag}", at_budget),
                          (f"exhibits_{tag}", shown), (f"view_comparison_{tag}", compared)):
            _dump(out, name, res, files)
        marked = at_budget[0].budget if at_budget else budget
        save(figures.fig_tier_metrics(tiers, stamp=stamp), f"tier_metrics_{tag}")
        save(figures.fig_funnel_sim(curves, marked_budget=marked, stamp=stamp), f"funnel_sim_{tag}")
        save(figures.fig_headline(head, comparisons={c.lane: c for c in compared}, stamp=stamp), f"headline_{tag}")
        if blind_set == "none":
            continue
        configs = md_table(["tier", "judge", "prompt version", "traces", "rows", "used"],
                           [[c.tier, c.judge[:40], c.prompt_version, c.n_traces, c.n_rows, "yes" if c.selected else "no"]
                            for c in tiers.configs])
        lines += [
            f"### Blind set `{blind_set}`", "",
            f"Runs: versions {', '.join(set_filters.versions or ())}. {tiers.n_traces} traces map to runs under these filters "
            f"({tiers.n_unmapped} do not). Configuration selected by: {tiers.config_rule or 'n/a'}. Configurations that wrote flags:",
            "", *stamped(configs),
            "#### Tier metrics", "", tiers.definition, "", tiers.exclusions, "",
            "`*` marks a target FPR below 1 / (number of negatives): only zero false positives can meet it.", "",
            *stamped(table_tier_metrics(tiers)), *stamped(f"![tier metrics](tier_metrics_{tag}.png)"),
            "#### Funnel recall at a fixed budget", "", F.FunnelSim.__dataclass_fields__["definition"].default, "",
        ]
        if not at_budget:
            lines += ["**No data yet.** No tuning blind set (`tune_*`) exists to choose thresholds on, and none are recorded.", ""]
        else:
            lines += [f"Cascade: `{at_budget[0].cascade}` (the headline's definition, below). "
                      f"Thresholds: {at_budget[0].thresholds_source}. Budget ${at_budget[0].budget:.4f} per trace, cascade "
                      f"false-positive cap {at_budget[0].max_fpr:.0%}, review cost ${at_budget[0].review_cost:.4f} "
                      f"(inputs from {at_budget[0].inputs_from}). In-sample recall on a tuning set is optimistic; the "
                      "cross-validated column is the fairer one.", "",
                      *stamped(table_funnel(at_budget)), *stamped(f"![funnel sim](funnel_sim_{tag}.png)")]
        lines += [
            "#### Headline: catch rate by lane and view", "", head.definition, "", head.funnel_definition, "", head.exclusions, "",
            *stamped(table_headline(head)), *stamped(f"![headline](headline_{tag}.png)"),
            "#### Sensitivity: the other reading of Tier 0's gate", "",
            f"Every funnel number in this report uses the cascade `{head.cascade}`. The specification says Tier 0 escalates when "
            "any rule fires; the other reading asks for a Tier 0 flag in the lane being decided (pre-registration item M). "
            f"This table shows the funnel rows under both, `{head.cascade}` and `{head_other.cascade}`. Tier rows do not "
            "depend on the reading.", "", *stamped(table_cascade_sensitivity(head, head_other)),
            "#### Do the views differ? The paired comparison (H3)", "", compared[0].definition, "", compared[0].exclusions, "",
            f"Source: {source}. The per-view intervals in the chart cannot be compared by eye, because every view scores "
            "the same traces; this table is the comparison.", "", *stamped(table_view_comparison(compared)),
            "#### Examples: caught and missed, side by side", "",
            f"Source: {source} (the source the headline shows) in the `both` view. Misses are always listed (I-4); a funnel "
            "miss says which tier dropped it.", "",
        ]
        for lane, ex in zip(figures.LANES_SHOWN, shown, strict=True):
            caught_rows, missed_rows = exhibit_tables(ex)
            lines += [f"**{lane.capitalize()}** ({ex.positive_def}){': ' + ex.note if ex.note else ''}", "",
                      exhibit_heading(ex, "Caught"), "", *stamped(md_table(EXHIBIT_HEADERS, caught_rows)),
                      exhibit_heading(ex, "Missed"), "", *stamped(md_table(EXHIBIT_HEADERS, missed_rows))]
    lines += ["## 6. Spend", "", spend.exclusions, "", f"Runs: ${spend.total_runs_usd:.4f} over {spend.n_runs} runs.", "",
              *stamped(table_spend_runs(spend)), f"Funnel: ${spend.total_funnel_usd:.4f}.", "", *stamped(table_spend_funnel(spend))]
    report = out / "report.md"
    report.write_text("\n".join(lines))
    files.append(report)
    return result


def main(argv: list[str] | None = None) -> int:
    from core import ch

    parser = argparse.ArgumentParser(prog="python -m analysis.report", description="Regenerate every figure and table.")
    parser.add_argument("--plan", type=Path, default=None, help="the analysis plan (analysis/plan.yaml): versions, in-band set, bootstrap")
    parser.add_argument("--version", action="append", default=None,
                        help="without a plan: restrict to these raw.runs versions (repeatable). The result is EXPLORATORY")
    parser.add_argument("--prefix", default=None, help="dataset prefix (demo_ for the synthetic demonstration dataset)")
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    parser.add_argument("--blind-set", action="append", default=None, help="blind sets to report (default: the plan's, or all present)")
    parser.add_argument("--budget", type=float, default=None, help="funnel budget per trace, USD (default: funnel/thresholds.yaml)")
    parser.add_argument("--n-boot", type=int, default=None, help="bootstrap replicates (default: the plan's, or 500)")
    args = parser.parse_args(argv)
    if args.plan is None and not args.version:
        print("report: give --plan analysis/plan.yaml (the registered analysis, or its draft) or explicit --version flags. "
              "The report does not pool every version in the database.", file=sys.stderr)
        return 2
    if args.plan is not None and args.version:
        print("report: --plan and --version are alternatives; the plan names the versions", file=sys.stderr)
        return 2
    try:
        loaded = load_plan(args.plan) if args.plan is not None else None
    except PlanError as exc:
        print(f"report: {exc}", file=sys.stderr)
        return 2
    client = ch.client("analyst", args.prefix)
    try:
        result = build(client, ch.dbs(args.prefix), args.out, plan=loaded, versions=args.version, blind_sets=args.blind_set,
                       budget=args.budget, n_boot=args.n_boot)
    except (M.ScoringConfigNotFrozen, M.DuplicateBlindRows) as exc:
        print(f"report: {exc}", file=sys.stderr)
        return 1
    finally:
        client.close()
    state = "" if result.had_runs else " (no data yet: the report says what is missing)"
    print(f"report: wrote {len(result.files)} files to {result.out}{state}")
    print(f"report: {'CONFIRMATORY' if not result.stamp else result.stamp}")
    print(f"report: {result.out / 'report.md'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
