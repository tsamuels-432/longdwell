"""Spend: real provider spend from OpenRouter's own figures, beside the run ledger (owner request 2026-12-01).

    GET  /api/spend           the snapshot series, the latest figures, the ledger, the ceilings, the
                              unattributed spend and one note per gap; starts a snapshot in the
                              background when the newest is older than 10 minutes (throttled; a
                              failure is a row) and does not wait for a slow provider
    POST /api/spend/refresh   take a snapshot now (at most one per 30 seconds)

The figures are the OpenRouter account's, not a dataset's: the snapshots always live in the live
ops database (`settings.audit_prefix`, as the audit log does) and the ledger is always
`analysis.metrics.spend` on the live dataset, whatever dataset the console shows. No run-level
data is returned, so there is no review guard; the app's loopback, Host, proxy and same-origin
checks apply to both routes like every other (the POST is a write: Origin and Sec-Fetch-Site are
checked by the app middleware). Nothing here returns, logs or stores the key (I-12): see
`console/api/spend.py`.

The console computes no published number here. Ledger spend is `analysis.metrics.spend`; ceilings
are `core.config.load_budget` (the loader `scripts.budget_check` uses); provider figures are
OpenRouter's. Display arithmetic only: unattributed = key usage - ledger total, and the account's
usage since the first snapshot. Spend per ceiling is the Budget page's own figure (`spend_by_gate`,
i.e. `scripts.budget_check.read_spend`), so funnel spend is charged to v3 here exactly as there.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter

from console.api import db
from console.api import spend as provider
from console.api.deps import Dataset, Settings
from console.api.settings import ConsoleSettings
from core import config as cfg

router = APIRouter(prefix="/api/spend", tags=["spend"])

LEDGER_DATASET = "live"


def ledger(settings: ConsoleSettings) -> dict[str, Any]:
    """`analysis.metrics.spend` on the live dataset; `error` instead of figures when unreadable."""
    from analysis import metrics

    names = settings.names(LEDGER_DATASET)
    out: dict[str, Any] = {"dataset": LEDGER_DATASET, "source": "analysis.metrics.spend", "error": None,
                           "total_usd": None, "runs_usd": None, "funnel_usd": None, "n_runs": None, "by_version": {}}
    try:
        s = db.call(names.prefix, metrics.spend, names).to_dict()  # two queries; not worth a watermark round-trip
    except (db.ChUnavailable, db.ChQueryError) as exc:
        out["error"] = f"the run ledger could not be read: {exc}"
        return out
    out.update(runs_usd=float(s["total_runs_usd"]), funnel_usd=float(s["total_funnel_usd"]), n_runs=int(s["n_runs"]),
               total_usd=float(s["total_runs_usd"]) + float(s["total_funnel_usd"]),
               by_version={str(k): float(v) for k, v in (s.get("by_version") or {}).items()})
    return out


def gate_spend(settings: ConsoleSettings, budget: cfg.BudgetConfig) -> tuple[dict[str, dict[str, Any]], str | None]:
    """Spend per gate on the live dataset, counted exactly as the Budget page and the launch check
    count it (QC FF-04): `console.api.routers.budget.spend_by_gate`, i.e.
    `scripts.budget_check.read_spend` per gate, which charges funnel judge spend to the version that
    pays for it (v3 for sets built from v1 / v2 traces; v4 / v5 for sets built from those).
    Returns ({}, reason) when ClickHouse cannot be read."""
    from console.api.routers.budget import spend_by_gate

    try:
        return spend_by_gate(Dataset(LEDGER_DATASET, settings.names(LEDGER_DATASET)), budget), None
    except (db.ChUnavailable, db.ChQueryError) as exc:
        return {}, provider.db_error(exc)


def ceilings(settings: ConsoleSettings) -> tuple[list[dict[str, Any]], str | None]:
    """Each gate in configs/budget.yaml with the spend counted against it (the Budget page's figure
    for the version itself, funnel included; not pooled). `relevant` marks the lines the chart
    draws: every gate with spend, plus the first gate in file order with a non-zero ceiling and no
    spend yet (the next one to be spent against). `unknown` says why a gate's spend is unknown."""
    try:
        budget = cfg.load_budget(settings.configs / "budget.yaml")
    except (cfg.ConfigError, ValueError, OSError) as exc:
        return [], f"configs/budget.yaml could not be loaded: {exc}"
    by_gate, read_error = gate_spend(settings, budget)
    rows: list[dict[str, Any]] = []
    next_marked = False
    for key, ceiling in budget.gates.items():
        g = by_gate.get(key)
        unknown = read_error or (g.get("unknown") if g else "spend could not be read")
        spent = None if unknown or g is None else g.get("spent_usd")
        has = bool(g and not unknown and ((spent or 0.0) > 0 or int(g.get("runs") or 0) > 0))
        relevant = has
        if not has and not unknown and not next_marked and ceiling > 0:
            relevant, next_marked = True, True
        funnel = float(g.get("funnel_usd") or 0.0) if has and g else 0.0
        pooled = budget.pooled_versions(key)
        why = ""
        if has:
            why = "spend under this version" + (", funnel judge spend charged to it included" if funnel > 0 else "")
        elif relevant:
            why = "the next ceiling to be spent against"
        rows.append({"key": key, "ceiling_usd": float(ceiling), "ledger_spent_usd": float(spent) if has and spent is not None else None,
                     "funnel_usd": funnel if has else None, "unknown": unknown,
                     "pooled_with": pooled if len(pooled) > 1 else [], "relevant": relevant, "why": why})
    return rows, None


def build(settings: ConsoleSettings, refresh: provider.Refresh) -> dict[str, Any]:
    prefix = settings.audit_prefix
    series: list[dict[str, Any]] = []
    snapshots_error = refresh.store_error
    try:
        series = provider.read_series(prefix)
        snapshots_error = None if refresh.stored or not refresh.attempted else snapshots_error
    except (db.ChUnavailable, db.ChQueryError) as exc:
        snapshots_error = provider.db_error(exc)
    # A fetch that could not be stored still shows (not as a stored point): this request's, or else
    # this process's newest unstored fetch when it is newer than anything stored (ClickHouse down).
    unstored_source: str | None = None
    unstored: dict[str, Any] | None = None
    if refresh.snapshot and not refresh.stored:
        unstored, unstored_source = refresh.snapshot.to_dict(), "this request"
    elif not refresh.attempted:
        remembered = provider.last_unstored(prefix)
        newest_stored = str(series[-1]["fetched_at"]) if series else ""
        if remembered is not None and provider.iso(remembered.fetched_at) > newest_stored:
            unstored, unstored_source = remembered.to_dict(), "an earlier fetch by this server"
    attempts = series + ([unstored] if unstored else [])
    good = [r for r in attempts if r.get("ok")]
    latest = good[-1] if good else None
    latest_attempt = attempts[-1] if attempts else None
    first_with_credits = next((r for r in good if r.get("credits_used_usd") is not None), None)
    last_with_credits = next((r for r in reversed(good) if r.get("credits_used_usd") is not None), None)

    led = ledger(settings)
    lines, budget_error = ceilings(settings)
    key_usage = latest.get("usage_usd") if latest else None
    return {
        "source": provider.SOURCE,
        "scope": provider.SCOPE_NOTE,
        "ops_database": f"{prefix}ops",
        "throttle_s": provider.THROTTLE_S,
        "force_min_s": provider.FORCE_MIN_S,
        "gap_s": provider.GAP_S,
        "refresh": refresh.to_dict(),
        "snapshots_error": snapshots_error,
        "unstored_source": unstored_source,
        "latest": latest,
        "latest_attempt": latest_attempt,
        "series": [{k: r.get(k) for k in ("fetched_at", "ok", "error", "usage_usd", "usage_daily_usd", "usage_monthly_usd",
                                          "limit_usd", "limit_reset", "limit_remaining_usd", "credits_total_usd",
                                          "credits_used_usd")} | {"stored": r is not unstored} for r in attempts],
        "gaps": provider.gaps(attempts),
        "provider_limit": {"limit_usd": latest.get("limit_usd") if latest else None,
                           "limit_reset": latest.get("limit_reset") if latest else None,
                           "limit_remaining_usd": latest.get("limit_remaining_usd") if latest else None,
                           "note": provider.LIMIT_NOTE},
        "ledger": led,
        "ceilings": lines,
        "budget_error": budget_error,
        "unattributed": {"usd": provider.unattributed(key_usage, led["total_usd"]), "key_usage_usd": key_usage,
                         "ledger_total_usd": led["total_usd"], "note": provider.UNATTRIBUTED_NOTE},
        "account": {"credits_total_usd": latest.get("credits_total_usd") if latest else None,
                    "credits_used_usd": latest.get("credits_used_usd") if latest else None,
                    "first_snapshot_at": first_with_credits["fetched_at"] if first_with_credits else None,
                    "used_since_first_snapshot_usd": (float(last_with_credits["credits_used_usd"]) - float(first_with_credits["credits_used_usd"]))
                    if first_with_credits and last_with_credits else None,
                    "note": provider.ACCOUNT_NOTE},
        "sources": {"provider": f"GET {provider.KEY_URL}, GET {provider.CREDITS_URL} (free, read-only)",
                    "ledger": "analysis.metrics.spend (live dataset)", "ceilings": "core.config.load_budget (configs/budget.yaml)",
                    "store": "ops.spend_snapshots (sql/schema_spend.sql)"},
    }


@router.get("")
def get_spend(settings: Settings) -> dict[str, Any]:
    """The Spend page. When the newest snapshot is older than THROTTLE_S a new one is taken in the
    background: the page gets the stored series at once (it waits `provider.BACKGROUND_WAIT_S` at
    most, which is enough for a quick answer to be included) and the next load shows the new point."""
    return build(settings, provider.snapshot_soon(settings.audit_prefix))


@router.post("/refresh")
def post_refresh(settings: Settings) -> dict[str, Any]:
    """Take a snapshot now ("Refresh now"); at most one per FORCE_MIN_S. Free and read-only at OpenRouter."""
    return build(settings, provider.maybe_snapshot(settings.audit_prefix, force=True))
