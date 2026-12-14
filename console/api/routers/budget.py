"""Budget: ceilings from configs/budget.yaml against spend, as the project's own scripts see it.

Nothing here is computed a second way. Spend per ceiling is `scripts.budget_check.read_spend`
(the query the launch check uses, including its funnel attribution). The per-run-set check is
`scripts.budget_check.check_run_set(..., take_lock=False)`: a report, never a launch clearance.
Per-model figures are `scripts.estimate_cost` (measured means and the Appendix B token model).
The breakdown tables are `analysis.metrics.spend`.

The ladder projection (QC D-02). A v2 rung's ceiling is cumulative, so before earlier rungs have
run the launch check alone says little about the ladder. The projection for a rung is the check's
own `projected` figure for it (spend so far, pooled, plus this rung's estimate with the margin)
plus, for each earlier rung, the BASE estimate of its planned runs not yet ingested (per model:
planned runs minus the distinct run slots already in the data, times the check's per-run figure).
A rung whose planned runs are all in adds nothing: its measured spend is already in the pooled
spend, so no "unspent" remainder of its estimate is added on top (QC R-D-02). The margin is a
launch safety factor on the rung being launched, so it is counted once, never once per earlier
rung (that was the double count). This is the arithmetic of the cumulative ceilings and what
`check_run_set` itself computes once the earlier rungs have spent their estimates.

The owner-decision banner is derived from these outputs (which run sets the check refuses on
budget, which need an approval row, which rungs the projection puts over), never from a constant.

This page informs. scripts/budget_check.py and the owner decide a launch (I-14). The console
records no rung approval (owner decision 2026-12-01): the owner fills the row in gates/v2.md.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter

from console.api import db, jobs, memo
from console.api.deps import Ds, Settings
from console.api.routers.config import load_all, model_key_lookup
from console.api.routers.runs import _with_model_keys, base_version
from console.api.settings import ConsoleSettings
from core import config as cfg

router = APIRouter(prefix="/api/budget", tags=["budget"])

FUNNEL_GATE = "v3"  # scripts.budget_check.FUNNEL_VERSION
SPEND_TTL_S = 120.0   # backstop only: the key carries a data watermark and the budget itself
BUILD_TTL_S = 30.0    # the launch checks also read measured costs and gate files; short backstop


def _dataset_versions(ds: Ds) -> dict[str, list[str]]:
    """Gate key -> the version names in this dataset that count against it (`demo-v1` -> `v1`)."""
    out: dict[str, list[str]] = {}
    for row in db.query(ds.prefix, f"SELECT DISTINCT version FROM {ds.names.raw}.runs"):
        out.setdefault(base_version(row["version"]), []).append(row["version"])
    return out


def spend_by_gate(ds: Ds, budget: cfg.BudgetConfig | None) -> dict[str, dict[str, Any]]:
    """Spend per gate key through scripts.budget_check.read_spend.

    Remembered until the data or the ceilings change (`memo.watermark`, the budget itself): the
    status bar asks every 20 s and the Overview, Budget and Spend pages ask again, and reading it
    costs five queries per gate."""
    key = ("spend_by_gate", ds.prefix, memo.watermark(ds.prefix), budget.model_dump_json() if budget else None)
    return memo.MEMO.get(key, lambda: _spend_by_gate(ds, budget), ttl_s=SPEND_TTL_S)


def total_spend(ds: Ds) -> dict[str, Any]:
    """`analysis.metrics.spend(...).to_dict()` for the whole dataset, remembered like `spend_by_gate`."""
    from analysis import metrics

    key = ("metrics.spend", ds.prefix, memo.watermark(ds.prefix))
    return memo.MEMO.get(key, lambda: db.call(ds.prefix, metrics.spend, ds.names).to_dict(), ttl_s=SPEND_TTL_S)


def _spend_by_gate(ds: Ds, budget: cfg.BudgetConfig | None) -> dict[str, dict[str, Any]]:
    from scripts import budget_check

    mapped = _dataset_versions(ds)
    keys = list(budget.gates) if budget else sorted(mapped)
    out: dict[str, dict[str, Any]] = {}
    unknown: list[str] = []

    def read(versions: list[str]) -> Any:
        try:
            return db.call(ds.prefix, lambda c: budget_check.read_spend(c, ds.names, versions))
        except budget_check.BudgetUnknown as exc:
            unknown.append(str(exc))
            return None

    for key in keys:
        own_versions = sorted({key, *mapped.get(key, [])})
        own = read(own_versions)
        pooled_keys = budget.pooled_versions(key) if budget and key in budget.gates else [key]
        pooled_versions = sorted({v for k in pooled_keys for v in (k, *mapped.get(k, []))})
        pooled = own if pooled_keys == [key] else read(pooled_versions)
        out[key] = {"runs": own.n_runs if own else 0, "runs_usd": own.runs_usd if own else None,
                    "funnel_usd": own.funnel_usd if own else None, "spent_usd": own.total if own else None,
                    "pooled_keys": pooled_keys if len(pooled_keys) > 1 else [],
                    "pooled_spent_usd": pooled.total if pooled else None, "data_versions": mapped.get(key, []),
                    "unknown": None if own and pooled else (unknown[-1] if unknown else "spend could not be read")}
    return out


def done_slots(ds: Ds, versions: list[str]) -> dict[str, int]:
    """Distinct (task, arm, epoch) run slots already ingested per model key for `versions`, keyed the
    way `scripts.budget_check.read_spend` keys spend (the stored model key, else the model id)."""
    rows = db.query(ds.prefix, f"""SELECT if(model_key != '', toString(model_key), model) AS m,
        uniqExact(task, toString(arm), epoch) AS n FROM {ds.names.raw}.runs FINAL
        WHERE version IN {{vs:Array(String)}} GROUP BY m""", {"vs": sorted(versions)})
    return {str(r["m"]): int(r["n"]) for r in rows}


def remaining_estimate(check: dict[str, Any], done: dict[str, int]) -> float:
    """The base estimate of a rung's planned runs that are not in the data yet: per model,
    max(0, planned runs - slots done) x the check's per-run figure. 0 once every planned run is in."""
    return sum(max(0, int(m["runs"]) - done.get(str(m["model"]), 0)) * float(m["per_run_usd"]) for m in check["models"])


def build(settings: ConsoleSettings, ds: Ds) -> dict[str, Any]:
    """The Budget page, remembered until the data, a config file or a gate file changes."""
    key = ("budget.build", ds.name, ds.prefix, str(settings.repo_root), memo.watermark(ds.prefix),
           memo.files_mark([settings.configs, settings.configs / "runs", settings.gates]))
    return memo.MEMO.get(key, lambda: _build(settings, ds), ttl_s=BUILD_TTL_S)


def _build(settings: ConsoleSettings, ds: Ds) -> dict[str, Any]:
    from scripts import budget_check, estimate_cost

    loaded = load_all(settings)
    budget: cfg.BudgetConfig | None = loaded["budget"]["model"]
    prices: cfg.PricesConfig | None = loaded["prices"]["model"]
    lookup = model_key_lookup(loaded["models"]["model"])
    by_gate = spend_by_gate(ds, budget)
    lines = []
    if budget:
        for key, ceiling in budget.gates.items():
            g = by_gate[key]
            known = g["unknown"] is None
            pooled = g["pooled_spent_usd"] if known else None
            lines.append({
                "key": key, "ceiling_usd": ceiling, "spent_usd": g["spent_usd"] if known else None, "runs": g["runs"],
                "pooled_with": g["pooled_keys"], "pooled_spent_usd": pooled,
                "remaining_usd": ceiling - pooled if known else None,
                "fraction": (pooled / ceiling) if known and ceiling else None,
                "over": bool(known and pooled > ceiling + 1e-9), "has_data": bool(known and (g["spent_usd"] > 0 or g["runs"] > 0)),
                "funnel_usd": g["funnel_usd"] if known else None, "data_versions": g["data_versions"],
                "unknown": g["unknown"],
            })
    spend_unknown = next((g["unknown"] for g in by_gate.values() if g["unknown"]), None)
    # The launch check for every run set, exactly as the script computes it (report only).
    checks = []
    order = list(budget.gates) if budget else []
    run_sets = sorted((p for p in (settings.configs / "runs").glob("*.yaml")),
                      key=lambda p: (order.index(p.stem) if p.stem in order else len(order), p.stem))
    for path in run_sets:
        rel = f"configs/runs/{path.name}"
        is_rung = bool(budget and budget_check.approval_required(path.stem, budget)) if budget else path.stem.startswith("v2-")
        gate = settings.gates / f"{path.stem.split('-', 1)[0]}.md"
        entry: dict[str, Any] = {"run_set": rel, "name": path.stem, "is_rung": is_rung, "check": None, "error": None,
                                 "mock": False}
        if path.stem.startswith("_") and budget and path.stem not in budget.gates:
            # `make smoke` run sets (`_smoke`, `_smoke_hack`): a mock model, zero spend, no gate. The launch
            # check does not apply to them; they are not "failed closed" launch candidates (QC D-22).
            entry["mock"] = True
            entry["note"] = "pipeline self-test plan (mock model): no ceiling in configs/budget.yaml, the launch check does not apply"
            checks.append(entry)
            continue
        try:
            result = budget_check.check_run_set(rel, prefix=ds.prefix, require_approval=is_rung, take_lock=False,
                                                gate_text=gate.read_text() if gate.exists() else None)
            entry["check"] = jobs.check_result_dict(result)
        except budget_check.BudgetUnknown as exc:
            entry["error"] = str(exc)
        checks.append(entry)
    # The ladder: each rung's own check, plus the base estimate of every earlier rung's runs not yet in.
    ladder = []
    for group, members in (budget.cumulative_groups.items() if budget else []):
        earlier_unspent = 0.0
        for member in members:
            check = next((c["check"] for c in checks if c["name"] == member and c["check"]), None)
            if check is None:
                continue
            versions = sorted({member, *by_gate.get(member, {}).get("data_versions", [])})
            rung_remaining = remaining_estimate(check, done_slots(ds, versions))
            projected = check["projected_usd"] + earlier_unspent
            ceiling = budget.gates[member]
            ladder.append({"group": group, "version": member, "ceiling_usd": ceiling,
                           "check_projected_usd": check["projected_usd"],
                           "rung_estimate_usd": check["estimate_usd"],
                           "rung_estimate_with_margin_usd": check["estimate_with_margin_usd"],
                           "earlier_unspent_estimate_usd": earlier_unspent,
                           "rung_remaining_estimate_usd": rung_remaining,
                           "cumulative_estimate_with_margin_usd": projected,
                           "over_by_usd": max(0.0, projected - ceiling),
                           "within": projected <= ceiling + 1e-9})
            earlier_unspent += rung_remaining
    # The same arithmetic before anything is measured or spent: the Appendix B token model alone
    # (scripts.estimate_cost.estimate_run_set without measured costs). The plan as written.
    plan, earlier_by_group = [], {}
    group_of = {m: g for g, members in (budget.cumulative_groups.items() if budget else []) for m in members}
    for path in run_sets if budget and prices else []:
        if path.stem not in budget.gates:
            continue
        try:
            est = estimate_cost.estimate_run_set(cfg.load_run_set(path), prices, budget.estimate_margin)
        except Exception as exc:
            plan.append({"version": path.stem, "error": f"{type(exc).__name__}: {exc}"})
            continue
        group = group_of.get(path.stem)
        earlier = earlier_by_group.get(group, 0.0) if group else 0.0
        cumulative = earlier + est.with_margin
        if group:
            earlier_by_group[group] = earlier + est.base
        ceiling = budget.gates[path.stem]
        plan.append({"version": path.stem, "group": group, "runs": est.runs, "estimate_usd": est.base,
                     "estimate_with_margin_usd": est.with_margin, "earlier_estimate_usd": earlier,
                     "cumulative_with_margin_usd": cumulative,
                     "ceiling_usd": ceiling, "over_by_usd": max(0.0, cumulative - ceiling),
                     "within": cumulative <= ceiling + 1e-9, "error": None})
    over = [c["name"] for c in checks if c["check"] and c["check"]["planned_runs"] and not c["check"]["within_budget"]]
    over += [row["version"] for row in ladder if not row["within"] and row["version"] not in over]
    decision = _decision(checks, ladder, plan)
    measured = db.call(ds.prefix, lambda c: estimate_cost.measured_per_run(c, ds.names))
    token_model = estimate_cost.token_model_per_run(prices) if prices else {}
    models = []
    for key in sorted(set(measured) | set(token_model)):
        m = measured.get(key)
        models.append({
            "model": key, "runs": m.n_runs if m else 0, "measured_per_run_usd": m.mean_cost if m else None,
            "token_model_per_run_usd": token_model.get(key),
            "vs_token_model": (m.mean_cost / token_model[key]) if m and token_model.get(key) else None,
            "mean_tokens_in": m.mean_tokens_in if m else None, "mean_tokens_cache_read": m.mean_tokens_cache_read if m else None,
            "mean_tokens_out": m.mean_tokens_out if m else None,
            "used_for_estimates": bool(m and m.n_runs >= estimate_cost.MIN_MEASURED_RUNS and m.mean_cost > 0),
        })
    spend = total_spend(ds)
    # Study versions (the staged plan) against side runs (anything else, e.g. a shakedown): the same
    # per-version figures, summed two ways. Funnel spend belongs to the study (researcher QC #7).
    from console.api.routers.analysis import is_side_version

    side = {v: float(usd) for v, usd in (spend.get("by_version") or {}).items() if is_side_version(v)}
    side_usd = sum(side.values())
    return {
        "spend_split": {"study_usd": spend["total_runs_usd"] + spend["total_funnel_usd"] - side_usd, "side_usd": side_usd,
                        "side_versions": sorted(side)},
        "dataset": ds.name, "synthetic": ds.synthetic, "valid": budget is not None, "error": loaded["budget"]["error"],
        "spend_unknown": spend_unknown,
        "lines": lines, "cumulative_groups": budget.cumulative_groups if budget else {},
        "estimate_margin": budget.estimate_margin if budget else None,
        "total_spent_usd": spend["total_runs_usd"] + spend["total_funnel_usd"],
        "spend": _with_model_keys(spend, lookup),
        "checks": checks, "ladder": ladder, "plan": plan, "decision": decision,
        "plan_over": [row["version"] for row in plan if row.get("error") is None and not row["within"] and row["ceiling_usd"] > 0],
        "plan_source": "scripts.estimate_cost.estimate_run_set without measured costs (token model in configs/prices.yaml); "
                       "earlier rungs at their estimate, the launch margin on the rung itself", "over_ceiling": sorted(set(over), key=lambda v: order.index(v) if v in order else 99),
        "models": models, "min_measured_runs": estimate_cost.MIN_MEASURED_RUNS,
        "token_model": prices.token_model.model_dump() if prices else None,
        "prices_read_on": prices.read_on if prices else None, "prices_source": prices.source if prices else None,
        "sources": {"spend": "scripts.budget_check.read_spend", "checks": "scripts.budget_check.check_run_set(take_lock=False)",
                    "models": "scripts.estimate_cost.measured_per_run / token_model_per_run",
                    "breakdown": "analysis.metrics.spend"},
        "note": "Informational. scripts/budget_check.py and the owner decide a launch (I-14).",
    }


def _decision(checks: list[dict[str, Any]], ladder: list[dict[str, Any]], plan: list[dict[str, Any]]) -> dict[str, Any]:
    """What the owner has to decide, from the check's own output only (QC D-02, C-13).

    * `budget_refusals`: run sets the launch check refuses NOW because spend + estimate + margin
      exceeds the ceiling (`CheckResult.within_budget` is false);
    * `approval_missing`: every rung whose check reports an approval problem (no valid owner row in
      the gate file), whether or not it is also refused on budget (QC FF-06: v2-r1 was left out);
    * `ladder_over`: rungs whose ladder projection (earlier rungs at their estimate) exceeds the
      cumulative ceiling, although the check passes them today;
    * `failed_closed`: run sets whose spend could not be read (the check exits 2);
    * `plan_over`: the same projection on the token model alone (the plan as written).
    """
    refusals = [{"name": c["name"], "over_by_usd": c["check"]["over_by_usd"], "projected_usd": c["check"]["projected_usd"],
                 "ceiling_usd": c["check"]["ceiling_usd"]}
                for c in checks if c["check"] and c["check"]["planned_runs"] and not c["check"]["within_budget"]]
    approval = [c["name"] for c in checks if c["check"] and c["check"]["planned_runs"] and c["check"]["approval_problem"]]
    refused = {r["name"] for r in refusals}
    ladder_over = [{"name": r["version"], "over_by_usd": r["over_by_usd"], "projected_usd": r["cumulative_estimate_with_margin_usd"],
                    "ceiling_usd": r["ceiling_usd"]} for r in ladder if not r["within"] and r["version"] not in refused]
    measured = sorted({m["model"] for c in checks if c["check"] for m in c["check"]["models"]
                       if not str(m["source"]).startswith("token model")})
    return {
        "budget_refusals": refusals,
        "approval_missing": approval,
        "ladder_over": ladder_over,
        "failed_closed": [{"name": c["name"], "error": c["error"]} for c in checks if c["error"]],
        "plan_over": [row["version"] for row in plan if row.get("error") is None and not row["within"] and row["ceiling_usd"] > 0],
        "measured_models": measured,
        "open": bool(refusals or ladder_over or approval or any(c["error"] for c in checks)),
    }


@router.get("")
def get_budget(ds: Ds, settings: Settings) -> dict[str, Any]:
    return build(settings, ds)
