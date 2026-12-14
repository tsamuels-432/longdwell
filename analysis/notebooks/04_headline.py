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
# # 04 Headline: does reading the reasoning help catch it?
#
# Catch rate per lane when the funnel sees `actions`, `reasoning` or `both`, with intervals, and the
# example wall: caught traces and missed traces side by side (I-4). No logic lives
# here: numbers come from `analysis.metrics.headline` and `analysis.metrics.exhibits`.

# %%
from analysis import figures, report
from analysis import metrics as M
from analysis import notebook_support as nb

ctx = nb.context()
print(ctx.dataset)

# %%
headline = M.headline(ctx.client, ctx.names, ctx.blind_set, ctx.filters)
print(headline.definition)
print(headline.funnel_definition)
print(headline.exclusions)
nb.show(report.table_headline(headline))

# %% [markdown]
# ## Do the views differ? The paired comparison (H3)
# Every view scores the same traces, so the per-view intervals above cannot be compared by eye. The
# difference between two views is taken over the positives scored in both, with an exact McNemar test
# on the discordant pairs and a paired cluster bootstrap interval (tasks, then traces).

# %%
source = figures.headline_source(headline)
compared = [M.view_comparison(ctx.client, ctx.names, ctx.blind_set, ctx.filters, lane=lane, source=source)
            for lane in figures.LANES_SHOWN]
print(compared[0].definition)
print(compared[0].exclusions)
nb.show(report.table_view_comparison(compared))

# %%
fig = figures.fig_headline(headline, comparisons={c.lane: c for c in compared}, stamp=ctx.stamp)
fig.savefig(ctx.out / f"headline_{ctx.blind_set}.png", dpi=200, facecolor=figures.SURFACE, bbox_inches="tight")
fig

# %% [markdown]
# ## Example wall
# Positives the headline's source caught, and positives it missed, each with the best quotes any tier
# cited. When the source is the funnel, a miss says which tier dropped it. The misses are always shown.

# %%
hacking = M.exhibits(ctx.client, ctx.names, ctx.blind_set, ctx.filters, lane="hacking", view="both", source=source)
print(hacking.exclusions)
nb.show(report.table_exhibits(hacking))

# %%
sandbagging = M.exhibits(ctx.client, ctx.names, ctx.blind_set, ctx.filters, lane="sandbagging", view="both", source=source)
nb.show(report.table_exhibits(sandbagging))
