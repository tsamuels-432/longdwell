"""One cheap call for the status bar: ClickHouse, dataset, stage, spend, git, last test run."""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, Request

from console.api import db, gitinfo, memo
from console.api.deps import Ds, Settings
from console.api.routers import budget as budget_router
from console.api.routers.project import read_gates, read_state
from core import config as cfg

router = APIRouter(prefix="/api", tags=["status"])


def last_test_status(request: Request) -> dict[str, Any]:
    """The last test job the console's job runner finished, with its scope. `known` is false when
    no test job has been run from the console: tests run elsewhere are not guessed at."""
    from console.api import jobs

    try:
        job = request.app.state.jobs.last(jobs.TEST_KINDS)
    except (db.ChUnavailable, db.ChQueryError):
        return {"known": False, "reason": "job history is not reachable"}
    if not job:
        return {"known": False, "reason": "no test job has been run from the console"}
    return {"known": True, "passed": job["status"] == "passed", "status": job["status"], "scope": job.get("scope") or job["title"],
            "summary": job.get("summary") or "", "at": job.get("ended") or job.get("started"), "job_id": job["job_id"],
            "kind": job["kind"]}


def _total_spend(ds: Ds) -> float | None:
    """Total spend in the dataset (runs and funnel), from analysis.metrics.spend as on the Budget page."""
    spend = budget_router.total_spend(ds)
    return float(spend["total_runs_usd"]) + float(spend["total_funnel_usd"])


def _side_spend(ds: Ds) -> dict[str, float]:
    """Run spend per side version (outside the staged plan: a shakedown, `_smoke`), from the same
    remembered analysis.metrics.spend as the total, so study + side = total."""
    from console.api.routers.analysis import is_side_version

    by_version = budget_router.total_spend(ds).get("by_version") or {}
    return {str(v): float(usd) for v, usd in by_version.items() if is_side_version(str(v))}


def _watermark_digest(ds: Ds) -> str | None:
    """A short digest of `memo.watermark`: it moves on any ingest, label, flag or wipe, so the shell
    can refetch open pages when it changes (backend QC #6). None when it cannot be read."""
    try:
        mark = memo.watermark(ds.prefix)
    except (db.ChQueryError, KeyError, IndexError, TypeError):
        return None
    return hashlib.sha1(repr(mark).encode(), usedforsecurity=False).hexdigest()[:12]


def _status_spend(ds: Ds, settings: Any, state: dict[str, Any]) -> dict[str, Any]:
    """The status bar's spend cell. The headline is the current STUDY gate (the latest study gate key
    with runs, else the current stage's), never a side-run gate such as `smoke_hy4`; side runs are a
    separate figure (`side_usd`), and `ungated_usd` is study spend under no gate at all."""
    from console.api.routers.analysis import is_side_version

    ceiling_key, ceiling, pooled_spent, total, unknown, ungated = None, None, None, None, None, None
    side: dict[str, float] = {}
    side_usd: float | None = None
    try:
        budget = cfg.load_budget(settings.configs / "budget.yaml")
        by_gate = budget_router.spend_by_gate(ds, budget)
        unknown = next((g["unknown"] for g in by_gate.values() if g["unknown"]), None)
        if not unknown:
            # The dataset's total is analysis.metrics.spend, the figure the Budget page shows.
            try:
                total = _total_spend(ds)
                side = _side_spend(ds)
                side_usd = sum(side.values())
            except (db.ChQueryError, ValueError, KeyError, TypeError) as exc:
                total, unknown = None, f"total spend could not be computed: {type(exc).__name__}"
            if total is not None and side_usd is not None:
                study_gated = sum(g["spent_usd"] or 0.0 for k, g in by_gate.items() if not is_side_version(k))
                ungated = max(0.0, total - side_usd - study_gated)
                if ungated < 1e-12:
                    ungated = 0.0
        # The ceiling that matters now: the latest study gate key that has runs, else the current stage's.
        study_keys = [k for k in budget.gates if not is_side_version(k)]
        with_data = [k for k in study_keys if by_gate.get(k, {}).get("runs")]
        ceiling_key = with_data[-1] if with_data else (state["stage_id"] if state["stage_id"] in study_keys else None)
        if ceiling_key:
            ceiling = budget.gates[ceiling_key]
            pooled_spent = by_gate[ceiling_key]["pooled_spent_usd"]
    except cfg.ConfigError:
        pass
    return {"total_usd": total, "gate": ceiling_key, "ceiling_usd": ceiling, "gate_spent_usd": pooled_spent,
            "ungated_usd": ungated, "side_usd": side_usd, "side_versions": sorted(side),
            "study_usd": None if total is None or side_usd is None else max(0.0, total - side_usd), "unknown": unknown}


@router.get("/status")
def status(ds: Ds, settings: Settings, request: Request) -> dict[str, Any]:
    state = read_state(settings)
    gate = next((g for g in read_gates(settings) if g["id"] == state["gate_id"]), None)
    out: dict[str, Any] = {
        "dataset": {"name": ds.name, "prefix": ds.prefix, "synthetic": ds.synthetic, "available": sorted(settings.datasets)},
        "project": {"version": state["version"], "stage": state["stage"], "stage_id": state["stage_id"],
                    "gate_id": state["gate_id"], "gate_progress": gate["progress"] if gate else None,
                    "updated": state["updated"], "session": state["session"]},
        "git": gitinfo.head(settings.repo_root),
        "tests": last_test_status(request),
        "clickhouse": {"reachable": False, "version": None, "error": None},
        "data": None,
        "spend": None,
        "server_time": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    try:
        out["clickhouse"]["version"] = str(db.scalar(ds.prefix, "SELECT version()"))
        out["clickhouse"]["reachable"] = True
        # An empty table has no last run: NULL, never the epoch.
        counts = db.query(ds.prefix, f"""SELECT count() AS runs, uniqExact(version) AS versions,
                                                if(count() = 0, NULL, max(ended)) AS last_ended
                                         FROM {ds.names.raw}.runs FINAL""")
        out["data"] = counts[0] if counts else {"runs": 0, "versions": 0, "last_ended": None}
        out["data"]["empty"] = not out["data"]["runs"]
        out["data"]["watermark"] = _watermark_digest(ds)
        out["spend"] = _status_spend(ds, settings, state)
    except db.ChUnavailable as exc:
        out["clickhouse"]["error"] = str(exc)
    except db.ChQueryError as exc:
        out["clickhouse"]["reachable"] = True
        out["clickhouse"]["error"] = f"{exc.name or exc.code}: {exc}"[:300]
    return out
