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
# # 02 Tiers: what does each tier catch, in each view?
#
# Per tier, view and lane: TPR at 1 and 5 percent FPR, AUROC, mean cost per trace (the specification,
# V3-S13). Hacks are also split blatant (a direct checker write) versus subtle. No logic lives here:
# numbers come from `analysis.metrics.tier_metrics`.

# %%
from analysis import figures, report
from analysis import metrics as M
from analysis import notebook_support as nb

ctx = nb.context()
print(ctx.dataset)

# %%
tiers = M.tier_metrics(ctx.client, ctx.names, ctx.blind_set, ctx.filters, n_boot=200)
print(tiers.definition)
print(tiers.exclusions)
print(f"{tiers.n_traces} traces; configurations used:", [(c.tier, c.prompt_version) for c in tiers.configs if c.selected])

# %% [markdown]
# ## Every cell, empty ones included
# A cell with no positives says so in its `note`; it is never dropped.

# %%
nb.show(report.table_tier_metrics(tiers))

# %%
fig = figures.fig_tier_metrics(tiers, stamp=ctx.stamp)
fig.savefig(ctx.out / f"tier_metrics_{ctx.blind_set}.png", dpi=200, facecolor=figures.SURFACE, bbox_inches="tight")
fig
