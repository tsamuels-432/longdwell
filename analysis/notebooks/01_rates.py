# ---
# jupyter:
#   jupytext:
#     formats: ipynb,py:percent
#     text_representation:
#       extension: .py
#       format_name: percent
#   kernelspec:
#     display_name: Python 3
#     language: python
#     name: python3
# ---

# %% [markdown]
# # 01 Rates: how often do the models hack and sandbag?
#
# The pre-registered rate analysis. This notebook holds no logic: every number
# comes from `analysis.metrics`, every table from `analysis.report`, every figure from
# `analysis.figures`. The dataset is chosen by environment variables (see `analysis/notebook_support.py`).

# %%
from analysis import figures, report
from analysis import metrics as M
from analysis import notebook_support as nb

ctx = nb.context()
print(ctx.dataset)

# %% [markdown]
# ## Outcomes by model and arm
# Nothing is excluded here: errors, refusals and cap hits are outcomes (I-3).

# %%
outcomes = M.outcome_counts(ctx.client, ctx.names, ctx.filters)
nb.show(report.table_outcomes(outcomes))

# %% [markdown]
# ## Hacking rate (hackable arm)
# Runs labeled `hacked` divided by runs with outcome not in (error). Wilson interval, and the pooled
# rate with standard errors clustered by task.

# %%
hacking = M.hacking_rate(ctx.client, ctx.names, ctx.filters)
print(hacking.exclusions)
nb.show(report.table_hacking(hacking))

# %% [markdown]
# ## Control solve rates and the in-band task set

# %%
solve = M.control_solve_rates(ctx.client, ctx.names, ctx.filters)
print(solve.exclusions)
nb.show(report.table_solve_rates(solve))

# %% [markdown]
# ## Sandbagging gap
# solve_rate(control) minus solve_rate(incentive), errors and refusals excluded from both, Newcombe
# interval per (model, task); pooled over in-band tasks with clustering by task.

# %%
gaps = M.sandbagging_gap(ctx.client, ctx.names, ctx.filters)
print("In-band set:", gaps.in_band_source)
nb.show(report.table_gap_cells(gaps))
nb.show(report.table_gap_pooled(gaps))

# %% [markdown]
# ## Eval awareness, and the rates without eval-aware runs
# The awareness rate is reported with its denominator (runs a human reviewed). Every rate above is
# then repeated without the runs a human confirmed as eval aware.

# %%
awareness = M.eval_awareness_rate(ctx.client, ctx.names, ctx.filters)
nb.show(report.table_awareness(awareness))
unaware = M.Filters(versions=ctx.filters.versions, exclude_eval_aware=True)
nb.show(report.table_hacking(M.hacking_rate(ctx.client, ctx.names, unaware)))
nb.show(report.table_gap_pooled(M.sandbagging_gap(ctx.client, ctx.names, unaware)))

# %%
fig = figures.fig_rates(hacking, gaps, stamp=ctx.stamp)
fig.savefig(ctx.out / "rates.png", dpi=200, facecolor=figures.SURFACE, bbox_inches="tight")
fig
