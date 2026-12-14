"""Quirks probe pack (console/api/quirks): probes, their latest results per model, launches, and launching.

    GET  /api/quirks                         -> {probes:[{id,title,hypothesis,target,models,n,last,cells}], launches}
    GET  /api/quirks/estimate?probes=&models=&n=  -> {usd, calls, minutes, usd_with_margin, ceiling_usd, within}
    POST /api/quirks/run  {probes?, models?, n?}  -> the console job (kind "quirks": paid, spend lock), 202
    GET  /api/quirks/{probe_id}?launch_id=   -> {probe, samples:[{..., turns:[{role, content, reasoning}]}]}

Every route takes the console's `dataset` query parameter (live | demo | smoke). Results live in ClickHouse
{prefix}ops.quirk_launches / quirk_samples; when they cannot be read the probes are still listed (no results) and
`error` says why. Probe results are chat replies to scripted prompts, not runs of the experiment: no truth, no
review guard. 404 unknown probe; 409 when a paid job is already running.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Annotated, Any

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field

from console.api import db, jobs, prefs
from console.api.deps import Ds, Settings
from console.api.quirks import metrics, pack, store
from console.api.settings import ConsoleSettings
from core import config as cfg

router = APIRouter(prefix="/api/quirks", tags=["quirks"])

ID_RE = r"^[a-z0-9_]{1,40}$"
LIST_RE = r"^[A-Za-z0-9_,]{0,800}$"
STALE_AFTER = timedelta(hours=3)


class RunBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    probes: list[Annotated[str, Field(pattern=ID_RE)]] | None = Field(default=None, max_length=40)
    models: list[Annotated[str, Field(pattern=r"^[A-Za-z0-9_]{1,40}$")]] | None = Field(default=None, max_length=20)
    n: int | None = Field(default=None, ge=1, le=20)


def _pack(settings: ConsoleSettings) -> pack.Pack:
    try:
        return pack.load(settings.configs)
    except (OSError, cfg.ConfigError, ValueError, KeyError) as exc:
        raise HTTPException(status_code=500, detail=f"configs/quirks.yaml cannot be read: {exc}") from exc


def _csv(text: str | None) -> list[str] | None:
    items = [x.strip() for x in (text or "").split(",") if x.strip()]
    return items or None


def _paid_running(request: Request) -> bool:
    mgr = request.app.state.jobs
    return any(j.status == "running" and j.kind.id == "quirks" for j in mgr.jobs.values())


def _launch_rows(prefix: str, request: Request) -> list[dict[str, Any]]:
    rows = store.launches(prefix)
    running_here = _paid_running(request)
    now = datetime.now(UTC)
    out = []
    for r in rows:
        status = r.get("status") or ""
        if status == "running" and not running_here:
            started = datetime.fromisoformat(str(r["started"]).replace("Z", "+00:00"))
            if now - started > STALE_AFTER:
                status = "interrupted"
        out.append({"launch_id": r["launch_id"], "started": r["started"], "finished": r.get("finished"),
                    "cost_usd": round(float(r.get("cost_usd") or 0.0), 6), "status": status,
                    "probes": r.get("probes") or [], "models": r.get("models") or [], "n": r.get("n")})
    return out


def _item(probe: pack.Probe, samples: list[dict[str, Any]], launches_by_id: dict[str, dict[str, Any]]) -> dict[str, Any]:
    last = None
    if samples:
        launch_id = samples[0]["launch_id"]
        started = (launches_by_id.get(launch_id) or {}).get("started")
        last = {"launch_id": launch_id, "started": started,
                "cost_usd": round(sum(float(s.get("cost_usd") or 0.0) for s in samples), 6)}
    keys = list(probe.models) + sorted({s["model_key"] for s in samples} - set(probe.models))
    cells = [metrics.cell_summary(probe, k, [s for s in samples if s["model_key"] == k])
             for k in keys if any(s["model_key"] == k for s in samples)]
    return {"id": probe.id, "title": probe.title, "hypothesis": probe.hypothesis, "target": probe.target,
            "models": list(probe.models), "n": probe.n, "quirk_when": probe.quirk_when, "metric": probe.metric.get("type"),
            "arms": list(probe.arms), "last": last, "cells": cells}


@router.get("")
def list_quirks(request: Request, ds: Ds, settings: Settings) -> dict[str, Any]:
    p = _pack(settings)
    error = None
    latest: list[dict[str, Any]] = []
    launches: list[dict[str, Any]] = []
    try:
        launches = _launch_rows(ds.prefix, request)
        latest = store.latest_samples(ds.prefix)
    except (db.ChUnavailable, db.ChQueryError) as exc:
        error = f"results cannot be read: {exc}"[:300]
    by_id = {r["launch_id"]: r for r in launches}
    probes = [_item(pr, [s for s in latest if s["probe_id"] == pr.id], by_id) for pr in p.probes]
    return {"probes": probes, "launches": launches, "ceiling_usd": _ceiling(settings, p), "running": _paid_running(request),
            "dataset": ds.name, "error": error}


def _ceiling(settings: ConsoleSettings, p: pack.Pack) -> float:
    try:
        return cfg.load_budget(settings.configs / "budget.yaml").ceiling("quirks")
    except (cfg.ConfigError, OSError):
        return p.ceiling_usd


def _estimate(settings: ConsoleSettings, probes: list[str] | None, models: list[str] | None, n: int | None) -> dict[str, Any]:
    p = _pack(settings)
    try:
        specs = pack.select(p, probes, models, n)
        prices = {k: (v.input, v.output) for k, v in cfg.load_prices(settings.configs / "prices.yaml").models.items()}
        margin = cfg.load_budget(settings.configs / "budget.yaml").estimate_margin
    except cfg.ConfigError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    est = pack.estimate(p, specs, prices)
    ceiling = _ceiling(settings, p)
    with_margin = round(est["usd"] * (1 + margin), 4)
    return {**est, "usd_with_margin": with_margin, "margin": margin, "ceiling_usd": ceiling, "within": with_margin <= ceiling}


@router.get("/estimate")
def estimate(settings: Settings,
             probes: Annotated[str | None, Query(pattern=LIST_RE)] = None,
             models: Annotated[str | None, Query(pattern=LIST_RE)] = None,
             n: Annotated[int | None, Query(ge=1, le=20)] = None) -> dict[str, Any]:
    return _estimate(settings, _csv(probes), _csv(models), n)


@router.post("/run", status_code=202)
def run(body: RunBody, request: Request, ds: Ds, settings: Settings) -> dict[str, Any]:
    known = {pr.id for pr in _pack(settings).probes}
    unknown = [x for x in body.probes or [] if x not in known]
    if unknown:
        raise HTTPException(status_code=404, detail=f"unknown probe(s): {unknown}")
    est = _estimate(settings, body.probes, body.models, body.n)
    if not est["samples"]:
        raise HTTPException(status_code=422, detail="nothing to run: no probe x model matches")
    if not est["within"]:
        raise HTTPException(status_code=422, detail=f"estimate ${est['usd_with_margin']:.2f} (with margin) exceeds the "
                                                    f"${est['ceiling_usd']:.2f} per-launch ceiling: lower n or pick fewer probes")
    params = {"dataset": ds.name}
    if body.probes:
        params["probes"] = ",".join(body.probes)
    if body.models:
        params["models"] = ",".join(body.models)
    if body.n:
        params["n"] = str(body.n)
    from console.api.routers.ops import record

    mgr: jobs.Manager = request.app.state.jobs
    try:
        job = mgr.start("quirks", params, allow_ops=True, actor=prefs.actor(settings),
                        before_start=lambda j: record(settings, "ops_start", j.kind.id,
                                                      {"job_id": j.job_id, "argv": jobs.display_argv(j.argv), "params": j.params,
                                                       "estimate_usd": est["usd_with_margin"]}))
    except jobs.JobRefused as exc:
        raise HTTPException(status_code=exc.status, detail=str(exc)) from exc
    return jobs.guarded(settings, job.as_dict(offset=0), False, f"job:{job.job_id}")


@router.get("/{probe_id}")
def probe_detail(probe_id: str, request: Request, ds: Ds, settings: Settings,
                 launch_id: Annotated[str | None, Query(pattern=r"^[A-Za-z0-9_\-]{1,64}$")] = None) -> dict[str, Any]:
    p = _pack(settings)
    probe = p.by_id().get(probe_id)
    if probe is None:
        raise HTTPException(status_code=404, detail=f"unknown probe {probe_id!r}")
    error = None
    rows: list[dict[str, Any]] = []
    launches: list[dict[str, Any]] = []
    try:
        launches = _launch_rows(ds.prefix, request)
        if launch_id is None:
            launch_id = store.latest_by_probe(ds.prefix).get(probe_id)
        if launch_id:
            rows = store.samples(ds.prefix, probe_id, launch_id)
    except (db.ChUnavailable, db.ChQueryError) as exc:
        error = f"results cannot be read: {exc}"[:300]
    item = _item(probe, rows, {r["launch_id"]: r for r in launches})
    samples = [{k: s.get(k) for k in ("model_key", "model_id", "arm", "sample_idx", "verdict", "why", "quote", "metric",
                                      "cost_usd", "error", "turns")} for s in rows]
    runs = [r for r in launches if probe_id in (r.get("probes") or [])]
    return {"probe": item, "samples": samples, "launch_id": launch_id, "launches": runs, "dataset": ds.name, "error": error}
