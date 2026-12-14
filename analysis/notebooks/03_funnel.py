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
# # 03 Funnel: recall at a fixed budget
#
# Per-tier thresholds are chosen by likelihood ratio so that expected spend per trace stays at or
# under the budget. Thresholds are only ever chosen on a tuning set; a scoring set
# gets them applied. No logic lives here: see `analysis/funnel_sim.py`.

# %%
from analysis import figures, report
from analysis import funnel_sim as F
from analysis import notebook_support as nb

ctx = nb.context()
print(ctx.dataset)
print("Thresholds are chosen on:", ctx.tune_on)

# %% [markdown]
# ## At the frozen budget (`funnel/thresholds.yaml`), hacking lane, `both` view

# %%
sim = F.simulate(ctx.client, ctx.names, ctx.blind_set, view="both", lane="hacking", filters=ctx.filters, combiner=True)
print(F.format_report(sim))

# %% [markdown]
# ## Every lane and view at that budget

# %%
at_budget = [F.simulate(ctx.client, ctx.names, ctx.blind_set, view=view, lane=lane, filters=ctx.filters)
             for lane in figures.LANES_SHOWN for view in ("actions", "reasoning", "both")]
nb.show(report.table_funnel(at_budget))

# %% [markdown]
# ## Recall as the budget grows

# %%
curves = report.funnel_curves(ctx.client, ctx.names, ctx.blind_set, ctx.tune_on, ctx.filters)
fig = figures.fig_funnel_sim(curves, marked_budget=sim.budget, stamp=ctx.stamp)
fig.savefig(ctx.out / f"funnel_sim_{ctx.blind_set}.png", dpi=200, facecolor=figures.SURFACE, bbox_inches="tight")
fig
