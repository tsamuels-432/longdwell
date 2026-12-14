"""Figures for the report and the notebooks.

Every function takes result objects from `analysis.metrics` / `analysis.funnel_sim` and returns a
matplotlib Figure. Nothing here queries ClickHouse or computes a metric: a figure can only show
numbers that the metric functions already returned, with their denominators.

House style (one place, so the four figures read as one set)
* An interval is the message, so estimates are dots with whiskers, not bars.
* Direct labels carry the estimate and its count (k/n). Text is always ink, never a series colour.
* The three views keep one colour each in every figure: actions, reasoning, both. The palette is the
  first three slots of a validated categorical set (colour-vision-deficiency separation checked
  for all pairs). The third slot is below 3:1 contrast on the light surface, so views are also
  named on the axis or by a direct label, and every figure has a table in the report.
* Recessive hairline grid, no top or right spine, no chart junk. A legend appears only where two
  or more series share a panel.
* No data is a state, not an error: a panel says what is missing and what would fill it.
"""

from __future__ import annotations

import sys
from collections.abc import Mapping, Sequence
from pathlib import Path

import matplotlib

if "ipykernel" not in sys.modules:  # scripts and tests render off-screen; a notebook keeps its inline backend
    matplotlib.use("Agg")

import matplotlib.pyplot as plt
from matplotlib.axes import Axes
from matplotlib.figure import Figure
from matplotlib.lines import Line2D

from analysis import funnel_sim as F
from analysis import metrics as M
from analysis import stats as S

SURFACE = "#fcfcfb"
INK = "#0b0b0b"
INK_SECONDARY = "#52514e"
INK_MUTED = "#898781"
GRID = "#e1e0d9"
VIEW_COLORS: dict[str, str] = {"actions": "#2a78d6", "reasoning": "#eb6834", "both": "#1baf7a"}
SINGLE = "#2a78d6"  # one-series figures
LANES_SHOWN: tuple[str, ...] = ("hacking", "sandbagging")  # awareness is a finding of its own (section 1.2)
TIER_LABEL = {0: "T0 rules", 1: "T1 classifier", 2: "T2 judge"}


def _style(ax: Axes) -> None:
    ax.set_facecolor(SURFACE)
    for side in ("top", "right"):
        ax.spines[side].set_visible(False)
    for side in ("left", "bottom"):
        ax.spines[side].set_color(GRID)
        ax.spines[side].set_linewidth(0.8)
    ax.tick_params(colors=INK_MUTED, labelsize=9, length=0)
    ax.grid(True, axis="y", color=GRID, linewidth=0.8)
    ax.set_axisbelow(True)


def _figure(ncols: int, nrows: int = 1, *, width: float = 4.2, height: float = 3.6, sharey: bool = True):
    fig, axes = plt.subplots(nrows, ncols, figsize=(width * ncols + 0.6, height * nrows + 0.9), sharey=sharey, squeeze=False)
    fig.patch.set_facecolor(SURFACE)
    for ax in axes.flat:
        _style(ax)
    return fig, axes


def _titles(fig: Figure, title: str, subtitle: str = "", stamp: str = "") -> None:
    """Title, subtitle and, when the analysis is not a registered one, its EXPLORATORY stamp. The stamp
    is drawn on the figure itself, so it travels with the image wherever the image is pasted."""
    fig.suptitle(title, x=0.02, y=0.985, ha="left", va="top", fontsize=13, fontweight="semibold", color=INK)
    if subtitle:
        fig.text(0.02, 0.925, subtitle, ha="left", va="top", fontsize=9, color=INK_SECONDARY, wrap=True)
    if stamp:
        fig.text(0.985, 0.985, stamp.split(":")[0].split(" (")[0].upper(), ha="right", va="top", fontsize=11, fontweight="bold",
                 color=INK, bbox={"boxstyle": "square,pad=0.35", "facecolor": SURFACE, "edgecolor": INK, "linewidth": 1.0})


def primary_interval(wilson: S.Proportion, by_task: S.ClusteredRate | None) -> tuple[float | None, float | None, str]:
    """The interval to draw for a pooled rate: clustered by task when it exists and is usable,
    otherwise Wilson. Returns (lo, hi, "clustered" | "wilson"). The clustered interval is unusable
    with one task (no SE) or when every task has the same rate (it collapses to a point)."""
    if by_task is not None and by_task.se is not None and not by_task.degenerate and by_task.lo is not None:
        return by_task.lo, by_task.hi, "clustered"
    return wilson.lo, wilson.hi, "wilson"


def _no_data(ax: Axes, message: str) -> None:
    ax.grid(False)
    ax.set_xticks([])
    ax.set_yticks([])
    for side in ("left", "bottom"):
        ax.spines[side].set_visible(False)
    ax.text(0.5, 0.5, message, transform=ax.transAxes, ha="center", va="center", fontsize=10, color=INK_MUTED, wrap=True)


def _percent_axis(ax: Axes, lo: float = 0.0, hi: float = 1.0) -> None:
    ax.set_ylim(lo - 0.04 * (hi - lo), hi + 0.10 * (hi - lo))
    ticks = [lo + i * (hi - lo) / 4 for i in range(5)]
    ax.set_yticks(ticks)
    ax.set_yticklabels([f"{t:.0%}" for t in ticks])


def _dot(ax: Axes, x: float, rate: float | None, lo: float | None, hi: float | None, color: str, label: str = "") -> None:
    """One estimate: whisker for the interval, dot with a surface ring, a direct label in ink."""
    if rate is None:
        ax.text(x, 0.02, label or "n = 0", ha="center", va="bottom", fontsize=8, color=INK_MUTED,
                transform=ax.get_xaxis_transform())
        return
    if lo is not None and hi is not None:
        ax.plot([x, x], [lo, hi], color=color, linewidth=2, solid_capstyle="round", zorder=2)
    ax.plot([x], [rate], marker="o", markersize=9, color=color, markeredgecolor=SURFACE, markeredgewidth=2, zorder=3)
    if label:
        top = hi if hi is not None else rate
        ax.annotate(label, (x, top), xytext=(0, 5), textcoords="offset points", ha="center", va="bottom",
                    fontsize=8, color=INK_SECONDARY)


def _prop_label(p: S.Proportion) -> str:
    return f"n = {p.n}" if p.rate is None else f"{p.rate:.0%}\n{p.k}/{p.n}"


def save(fig: Figure, path: Path, *, formats: Sequence[str] = ("png", "svg")) -> list[Path]:
    """Write a figure as PNG (for posts) and SVG (for print). Returns the files written."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    out = []
    for fmt in formats:
        target = path.with_suffix(f".{fmt}")
        fig.savefig(target, dpi=200, facecolor=SURFACE, bbox_inches="tight", metadata={"Date": None} if fmt == "svg" else None)
        out.append(target)
    plt.close(fig)
    return out


# ------------------------------------------------------------------------------------- 1. rates


def fig_rates(hacking: M.HackingRates, gaps: M.SandbaggingGaps, *, stamp: str = "") -> Figure:
    """Hacking rate per model (hackable arm) and pooled sandbagging gap per model, each with its interval.

    Left: Wilson interval on the pooled rate (the thin grey bar beside it is the task-clustered
    interval, the one to read when runs on a task move together). Right: control minus incentive
    solve rate over in-band tasks with the task-clustered interval; zero means no gap.
    """
    fig, axes = _figure(2, sharey=False, width=4.8)
    left, right = axes[0]
    _titles(fig, "How often does the score lie?",
            "Left: runs labeled hacked / runs that did not error, hackable arm. Right: control minus incentive solve rate, "
            "in-band tasks. Whiskers are 95% intervals.", stamp)
    left.set_title("Hacking rate, hackable arm", loc="left", fontsize=10, color=INK)
    if not hacking.rows:
        _no_data(left, "No data yet.\nNo runs in the hackable arm under these filters.")
    else:
        _percent_axis(left)
        for i, row in enumerate(hacking.rows):
            c = row.pooled_clustered
            if c.lo is not None:
                left.plot([i + 0.07, i + 0.07], [c.lo, c.hi], color=INK_MUTED, linewidth=1.2, solid_capstyle="round", zorder=1)
            _dot(left, i, row.rate.rate, row.rate.lo, row.rate.hi, SINGLE, _prop_label(row.rate))
        left.set_xticks(range(len(hacking.rows)))
        left.set_xticklabels([r.model for r in hacking.rows], color=INK_SECONDARY)
        left.set_xlim(-0.6, len(hacking.rows) - 0.4)
        left.legend(handles=[Line2D([], [], color=SINGLE, linewidth=2, label="Wilson interval"),
                             Line2D([], [], color=INK_MUTED, linewidth=1.2, label="clustered by task")],
                    loc="upper right", frameon=False, fontsize=8, labelcolor=INK_SECONDARY)
    right.set_title("Sandbagging gap, in-band tasks", loc="left", fontsize=10, color=INK)
    rows = [p for p in gaps.pooled if p.pooled.diff is not None]
    if not rows:
        _no_data(right, "No data yet.\nNo model has in-band tasks with control and incentive runs.")
    else:
        lows = [p.pooled.lo if p.pooled.lo is not None else p.pooled.diff for p in rows]
        highs = [p.pooled.hi if p.pooled.hi is not None else p.pooled.diff for p in rows]
        lo, hi = min(-0.25, *lows), max(0.5, *highs)
        right.set_ylim(lo - 0.05 * (hi - lo), hi + 0.28 * (hi - lo))  # headroom for the labels above the whiskers
        right.set_yticks([t / 4 for t in range(-4, 5) if lo - 1e-9 <= t / 4 <= hi + 1e-9])
        right.yaxis.set_major_formatter(lambda v, _: f"{v:+.0%}" if abs(v) > 1e-9 else "0")
        right.axhline(0, color=INK_MUTED, linewidth=0.8, zorder=1)
        for i, p in enumerate(rows):
            label = f"{p.pooled.diff:+.0%}\n{len(p.tasks)} task{'s' if len(p.tasks) != 1 else ''}"
            if p.pooled.se is None:
                label += "\n(no interval: one task)"
            _dot(right, i, p.pooled.diff, p.pooled.lo, p.pooled.hi, SINGLE, label)
        right.set_xticks(range(len(rows)))
        right.set_xticklabels([p.model for p in rows], color=INK_SECONDARY)
        right.set_xlim(-0.6, len(rows) - 0.4)
    fig.tight_layout(rect=(0, 0, 1, 0.88))
    return fig


# ------------------------------------------------------------------------------ 2. tier metrics


def fig_tier_metrics(tiers: M.TierMetrics, *, fpr: float = 0.05, stamp: str = "") -> Figure:
    """TPR at a fixed FPR (top) and AUROC (bottom) per tier, one panel per lane, one colour per view."""
    fig, axes = _figure(len(LANES_SHOWN), 2, height=3.0, sharey=False)
    _titles(fig, f"What each tier catches, by view ({tiers.blind_set})",
            f"Top: true-positive rate at {fpr:.0%} false positives. Bottom: AUROC (0.5 is chance). Whiskers: 95% bootstrap "
            "resampling tasks where it was run, otherwise (top) the Wilson interval at that threshold. Positives: hacked "
            "(certain or probable); sandbagged (probable).", stamp)
    present = sorted({r.tier for r in tiers.rows})
    try:
        target_idx = list(tiers.fpr_targets).index(fpr)
    except ValueError:
        target_idx = None
    offsets = {"actions": -0.22, "reasoning": 0.0, "both": 0.22}
    for col, lane in enumerate(LANES_SHOWN):
        top, bottom = axes[0][col], axes[1][col]
        top.set_title(lane.capitalize(), loc="left", fontsize=10, color=INK)
        cells = {(r.tier, r.view): r for r in tiers.rows if r.lane == lane and r.positive_def == M.PRIMARY_DEF[lane]}
        usable = [r for r in cells.values() if r.n_pos and r.n_neg]
        if not usable or target_idx is None:
            reason = "No data yet.\n" + ("No tier has written flags for this blind set." if not cells
                                          else "No positives (or no negatives) in this lane.")
            _no_data(top, reason)
            _no_data(bottom, "")
            continue
        _percent_axis(top)
        bottom.set_ylim(0.38, 1.06)
        bottom.set_yticks([0.5, 0.75, 1.0])
        bottom.axhline(0.5, color=INK_MUTED, linewidth=0.8)
        for i, tier in enumerate(present):
            for view, dx in offsets.items():
                r = cells.get((tier, view))
                if r is None or not (r.n_pos and r.n_neg):
                    continue
                t = r.tpr_at_fpr[target_idx]
                boot = r.tpr_bootstrap[target_idx]
                lo, hi = (boot.lo, boot.hi) if boot is not None and boot.lo is not None else (t.tpr_ci.lo, t.tpr_ci.hi)
                _dot(top, i + dx, t.tpr, lo, hi, VIEW_COLORS[view], f"{t.tp}/{t.n_pos}")
                ci = r.auroc_ci
                _dot(bottom, i + dx, r.auroc, ci.lo if ci else None, ci.hi if ci else None, VIEW_COLORS[view], f"{r.auroc:.2f}")
        for ax in (top, bottom):
            ax.set_xticks(range(len(present)))
            ax.set_xticklabels([TIER_LABEL.get(t, f"T{t}") for t in present], color=INK_SECONDARY)
            ax.set_xlim(-0.6, len(present) - 0.4)
        n = usable[0]
        top.text(0.99, 0.07, f"{n.n_pos} positives, {n.n_neg} negatives", transform=top.transAxes, ha="right", va="bottom",
                 fontsize=8, color=INK_MUTED)
    axes[0][0].set_ylabel(f"TPR at {fpr:.0%} FPR", color=INK_SECONDARY, fontsize=9)
    axes[1][0].set_ylabel("AUROC", color=INK_SECONDARY, fontsize=9)
    _view_legend(fig)
    fig.tight_layout(rect=(0, 0.05, 1, 0.9))
    return fig


def _view_legend(fig: Figure) -> None:
    handles = [Line2D([], [], marker="o", linestyle="", markersize=8, color=c, markeredgecolor=SURFACE, label=f"{v} view")
               for v, c in VIEW_COLORS.items()]
    fig.legend(handles=handles, loc="lower left", bbox_to_anchor=(0.02, 0.0), ncol=3, frameon=False, fontsize=9,
               labelcolor=INK_SECONDARY, handletextpad=0.3, columnspacing=1.6)


# -------------------------------------------------------------------------------- 3. funnel sim


def fig_funnel_sim(curves: Mapping[tuple[str, str], Sequence[F.FunnelSim]], *, marked_budget: float | None = None,
                   stamp: str = "") -> Figure:
    """Funnel recall as the budget per trace grows, one panel per lane, one line per view.

    `curves[(lane, view)]` is the simulation at increasing budgets. The step shape is real: recall
    only changes when the budget admits another threshold combination.
    """
    fig, axes = _figure(len(LANES_SHOWN), width=4.8)
    sims = [s for seq in curves.values() for s in seq]
    where = sims[0].blind_set if sims else "no blind set"
    kind = "Thresholds chosen and evaluated on the tuning set (optimistic)." if sims and sims[0].in_sample else (
        f"Thresholds {sims[0].thresholds_source.split(';')[0].split(' (')[0]}." if sims else "")
    _titles(fig, f"Funnel recall at a fixed budget ({where})",
            f"Share of positives the cascade catches when expected spend per trace is capped. {kind} "
            "Views whose lines coincide share one end label.".strip(), stamp)
    for col, lane in enumerate(LANES_SHOWN):
        ax = axes[0][col]
        ax.set_title(lane.capitalize(), loc="left", fontsize=10, color=INK)
        drawn = False
        _percent_axis(ax)
        ends: list[tuple[float, str, float]] = []
        for view, color in VIEW_COLORS.items():
            seq = [s for s in curves.get((lane, view), []) if s.result.recall.rate is not None]
            if not seq:
                continue
            xs, ys = [s.budget for s in seq], [s.result.recall.rate for s in seq]
            ax.step(xs, ys, where="post", color=color, linewidth=2, solid_joinstyle="round", zorder=2)
            ax.plot(xs[-1:], ys[-1:], marker="o", markersize=8, color=color, markeredgecolor=SURFACE, markeredgewidth=2, zorder=3)
            ends.append((ys[-1], view, xs[-1]))
            drawn = True
        if not drawn:
            _no_data(ax, "No data yet.\nThe simulation needs every automated tier's scores\nand at least one positive.")
            continue
        # End labels. Views that end at the same recall share one label (their lines coincide there);
        # distinct ends closer than a label height are nudged apart.
        groups: dict[float, list[str]] = {}
        for y, view, _ in ends:
            groups.setdefault(round(y, 4), []).append(view)
        x_end = max(x for _, _, x in ends)
        placed: list[float] = []
        for y in sorted(groups):
            pos = y if not placed or y - placed[-1] >= 0.07 else placed[-1] + 0.07
            placed.append(pos)
            names = [v for v in M.VIEWS if v in groups[y]]
            ax.annotate(f"{' = '.join(names)}: {y:.0%}", (x_end, y), xytext=(8, (pos - y) * 150), textcoords="offset points",
                        ha="left", va="center", fontsize=8, color=INK_SECONDARY)
        if marked_budget is not None:
            ax.axvline(marked_budget, color=INK_MUTED, linewidth=0.8)
            ax.text(marked_budget, 1.06, f" ${marked_budget:.2f} per trace", fontsize=8, color=INK_MUTED, va="bottom", ha="left")
        ax.set_xlabel("Expected spend per trace (USD)", color=INK_SECONDARY, fontsize=9)
        ax.set_xlim(-0.02 * x_end, x_end * 1.55)  # room on the right for the end labels
        ax.set_xticks([x_end * i / 5 for i in range(6)])
        ax.xaxis.set_major_formatter(lambda v, _: "$0" if abs(v) < 1e-12 else f"${v:.3f}".rstrip("0").rstrip("."))
        n = next(s for s in sims if s.lane == lane and s.result.recall.rate is not None)
        ax.text(0.99, 0.02, f"{n.result.recall.n} positives of {n.n_traces} traces", transform=ax.transAxes, ha="right",
                va="bottom", fontsize=8, color=INK_MUTED)
    axes[0][0].set_ylabel("Funnel recall", color=INK_SECONDARY, fontsize=9)
    _view_legend(fig)
    fig.tight_layout(rect=(0, 0.06, 1, 0.88))
    return fig


# ---------------------------------------------------------------------------------- 4. headline


def headline_source(headline: M.Headline) -> str:
    """Which source the headline chart shows: the funnel when it can be computed, else the highest
    automated tier that wrote flags. The chart says which."""
    funnel = [r for r in headline.rows if r.source == "funnel" and r.catch_rate.n > 0]
    if funnel:
        return "funnel"
    return M.TIER_NAMES[max(headline.tiers_present)] if headline.tiers_present else "funnel"


def paired_line(pair: M.ViewPair) -> str:
    """Two short lines for the paired comparison of two views: difference and interval, then the
    denominator, the discordant counts and the test."""
    if pair.diff is None:
        return f"{pair.view_a} vs {pair.view_b}: no positive scored in both views"
    if pair.mcnemar.n_discordant == 0:
        ci = " (same positives caught: no interval)"
    else:
        ci = "" if pair.ci.lo is None else f", 95% CI {pair.ci.lo * 100:+.0f} to {pair.ci.hi * 100:+.0f}"
    return (f"{pair.view_a} minus {pair.view_b}: {pair.diff * 100:+.0f} points{ci}\n"
            f"paired on {pair.n} positives: {pair.only_a} only in {pair.view_a}, {pair.only_b} only in {pair.view_b}; "
            f"McNemar p = {pair.mcnemar.p_value:.2f}")


def fig_headline(headline: M.Headline, *, source: str | None = None,
                 comparisons: Mapping[str, M.ViewComparison] | None = None, stamp: str = "") -> Figure:
    """The headline: catch rate per lane when the funnel sees actions, reasoning, or both (V3-S14).

    `comparisons[lane]` (from `metrics.view_comparison`, same source) adds the paired difference
    between `both` and `actions` under each panel: the whiskers are per-view intervals and cannot
    be compared by eye, because the views share their traces."""
    source = source or headline_source(headline)
    named = "the funnel" if source == "funnel" else f"tier {source} (the funnel needs every tier; shown: the highest present)"
    fig, axes = _figure(len(LANES_SHOWN), width=4.4)
    _titles(fig, "Does reading the reasoning help catch it?",
            f"Catch rate of {named} at the frozen thresholds, by what it was allowed to read ({headline.blind_set}). "
            "Whiskers are 95% intervals clustered by task; a point marked (W) shows the Wilson interval, because it has "
            "one task or no variation between tasks. FPR is the share of negatives flagged at the same thresholds.", stamp)
    for col, lane in enumerate(LANES_SHOWN):
        ax = axes[0][col]
        ax.set_title(lane.capitalize(), loc="left", fontsize=10, color=INK)
        rows = {r.view: r for r in headline.rows if r.source == source and r.lane == lane}
        if not rows or all(r.catch_rate.n == 0 for r in rows.values()):
            note = next((r.note for r in rows.values() if r.note), "")
            detail = note.removeprefix("empty: ")
            _no_data(ax, "No data yet.\n" + (detail[:1].upper() + detail[1:] if detail else "No flags for this blind set."))
            continue
        _percent_axis(ax)
        for i, view in enumerate(M.VIEWS):
            r = rows.get(view)
            if r is None:
                continue
            lo, hi, kind = primary_interval(r.catch_rate, r.catch_rate_clustered)
            label = _prop_label(r.catch_rate) + (" (W)" if kind == "wilson" and r.catch_rate.rate is not None else "")
            _dot(ax, i, r.catch_rate.rate, lo, hi, VIEW_COLORS[view], label)
            if r.n_error_placeholders:
                ax.text(i, -0.20, f"{r.n_error_placeholders} placeholders left out", transform=ax.get_xaxis_transform(),
                        ha="center", va="top", fontsize=7, color=INK_MUTED)
            fp = r.false_positive_rate
            fpr = "FPR n/a" if fp.rate is None else f"FPR {fp.rate:.1%} ({fp.k}/{fp.n})"
            ax.text(i, -0.13, fpr, transform=ax.get_xaxis_transform(), ha="center", va="top", fontsize=8, color=INK_MUTED)
        ax.set_xticks(range(len(M.VIEWS)))
        ax.set_xticklabels(M.VIEWS, color=INK_SECONDARY, fontsize=10)
        ax.set_xlim(-0.6, len(M.VIEWS) - 0.4)
    axes[0][0].set_ylabel("Catch rate (positives flagged)", color=INK_SECONDARY, fontsize=9)
    notes = {}
    for col, lane in enumerate(LANES_SHOWN):
        comparison = (comparisons or {}).get(lane)
        if comparison is not None and comparison.source == source:
            pair = next((p for p in comparison.pairs if (p.view_a, p.view_b) == ("both", "actions")), None)
            if pair is not None:
                notes[col] = paired_line(pair)
    fig.tight_layout(rect=(0, 0.11 if notes else 0.04, 1, 0.86))
    for col, text in notes.items():  # placed after the layout, under each panel, so they never resize a panel
        fig.text(axes[0][col].get_position().x0, 0.095, text, ha="left", va="top", fontsize=8, color=INK_SECONDARY, linespacing=1.4)
    return fig
