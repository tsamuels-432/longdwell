"""Pre-measurement cost estimate for a run set, from `scripts.estimate_cost`.

The console has no estimator of its own. This is a thin shape adapter over
`scripts.estimate_cost.estimate_run_set` called without measured costs, so it returns the token
model figure the budget check starts from. The launch decision is made by
`scripts/budget_check.py`, never by the console (I-14).
"""

from __future__ import annotations

from typing import Any

from core import config as cfg

SOURCE = "scripts.estimate_cost.estimate_run_set (token model, no measured costs)"


def for_run_set(run_set: cfg.RunSet, prices: cfg.PricesConfig, margin: float) -> dict[str, Any]:
    """Estimated spend for one run set, per model and in total, with the launch margin applied."""
    from scripts import estimate_cost

    try:
        result = estimate_cost.estimate_run_set(run_set, prices, margin)
    except Exception as exc:  # a model with no price, a changed config: say so, do not guess
        return {"source": SOURCE, "error": f"{type(exc).__name__}: {exc}", "by_model": [], "total_usd": None,
                "margin": margin, "total_with_margin_usd": None}
    by_model = [{"model": m.model_key, "runs": int(m.runs), "per_run_usd": float(m.per_run), "usd": float(m.total),
                 "source": str(m.source)} for m in result.models]
    return {"source": SOURCE, "error": None, "by_model": by_model, "total_usd": float(result.base), "margin": margin,
            "total_with_margin_usd": float(result.with_margin)}
