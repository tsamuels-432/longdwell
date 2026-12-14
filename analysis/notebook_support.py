"""Plumbing for the four notebooks, so the notebooks themselves hold no logic.

A notebook calls `context()` once and then only `analysis.metrics`, `analysis.report` (tables) and
`analysis.figures`. A notebook is for looking, so everything it draws carries the EXPLORATORY stamp;
the registered numbers come from `python -m analysis.report --plan analysis/plan.yaml`. Which dataset it reads is set from outside, so the same notebook runs on the
real runs, on the demonstration dataset and on a test fixture:

    SCORELIES_NB_PREFIX      dataset prefix (default: CLICKHOUSE_DB_PREFIX, i.e. the live dataset)
    SCORELIES_NB_VERSIONS    comma list of raw.runs versions (default: all)
    SCORELIES_NB_BLIND_SET   blind set for the funnel notebooks (default: the first tuning set present)
    SCORELIES_NB_OUT         where figures are saved (default: analysis/figures)
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from analysis import funnel_sim, report
from analysis import metrics as M
from core import ch


@dataclass
class Context:
    client: Any  # ClickHouse client, `analyst` account
    names: ch.Dbs
    filters: M.Filters
    blind_set: str
    tune_on: str | None
    out: Path
    dataset: str  # a sentence naming the dataset, for the first cell's output
    stamp: str = "EXPLORATORY: notebook run (not the registered report)"  # drawn on every figure a notebook makes


def context() -> Context:
    prefix = os.environ.get("SCORELIES_NB_PREFIX")
    names = ch.dbs(prefix)
    client = ch.client("analyst", names.prefix)
    versions = [v for v in os.environ.get("SCORELIES_NB_VERSIONS", "").split(",") if v]
    available = report.list_blind_sets(client, names)
    blind_set = os.environ.get("SCORELIES_NB_BLIND_SET") or next(
        (s for s in available if funnel_sim.is_tuning_set(s)), available[0] if available else "none")
    dataset = ("the live dataset (real runs)" if not names.prefix
               else f"dataset prefix {names.prefix!r}: NOT the real runs (synthetic demonstration or test data)")
    out = Path(os.environ.get("SCORELIES_NB_OUT", report.DEFAULT_OUT))
    out.mkdir(parents=True, exist_ok=True)
    return Context(client, names, M.Filters(versions=versions or None), blind_set,
                   report.tuning_set_for(blind_set, available), out,
                   f"{dataset}; versions: {', '.join(versions) or 'all'}; blind set: {blind_set}")


def show(markdown: str) -> None:
    """Render a markdown table (from `analysis.report`) in the notebook."""
    from IPython.display import Markdown, display

    display(Markdown(markdown))
