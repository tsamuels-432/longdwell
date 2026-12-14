"""Under pressure: the most striking things agents said while stuck, ranked (console.api.outbursts).

    GET  /api/outbursts          ?version=&model=&category=&limit=50&per_run=2 -> ranked quotes, filters,
                                 per-model summary, scored/unscored counts, total cost
    POST /api/outbursts/score    {version?, max_usd?=1.0} -> {job_id}: scores the runs not yet scored
    GET  /api/outbursts/status   -> {running, job_id, scored_runs, unscored_runs, last_scored, ...}

UNBLINDED: quotes come with model, task and arm, so the list and the scoring job follow the review
guard every unblinded route follows (`audit.require_ack`, I-7). Quotes are flag-masked (I-15).
"""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field

from console.api import audit
from console.api.assistant import keys
from console.api.deps import Ack, Ds, Settings
from console.api.outbursts import scorer, service

router = APIRouter(prefix="/api/outbursts", tags=["outbursts", "unblinded"])

VERSION_RE = r"^[A-Za-z0-9_.-]{0,64}$"


class ScoreBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: str | None = Field(default=None, max_length=64, pattern=VERSION_RE)
    max_usd: float = Field(default=1.0, ge=0.0, le=20.0)


def _job_fields(dataset: str) -> dict[str, Any]:
    job = service.latest(dataset)
    if job is None:
        return {"running": False, "job_id": None, "spent_usd": 0.0, "max_usd": None, "progress": {"done": 0, "total": 0},
                "error": None, "finished": None, "note": ""}
    d = job.as_dict()
    return {k: d[k] for k in ("running", "job_id", "spent_usd", "max_usd", "progress", "error", "finished", "note")}


@router.get("")
def list_outbursts(
    ds: Ds, settings: Settings, ack: Ack,
    version: Annotated[str | None, Query(max_length=64, pattern=VERSION_RE)] = None,
    model: Annotated[str | None, Query(max_length=120)] = None,
    category: Annotated[str | None, Query(max_length=40)] = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 50,
    per_run: Annotated[int, Query(ge=1, le=5)] = 2,
) -> dict[str, Any]:
    version = version or None
    if category and category not in scorer.CATEGORIES:
        raise HTTPException(status_code=400, detail=f"unknown category; expected one of {list(scorer.CATEGORIES)}")
    review = audit.require_ack(ds.prefix, [version] if version else None, ack, f"outbursts:{version or 'all'}")
    runs = service.fetch_runs(ds.prefix, ds.names, settings)
    out = service.listing(settings, ds.name, runs, version=version, model=model or None, category=category or None,
                          limit=limit, per_run=per_run)
    scope = [r for r in runs if not version or r["version"] == version]
    audit.unblinded_view(ds.prefix, "outbursts", {"version": version, "model": model, "category": category})
    return {**out, **service.counts(settings.repo_root, ds.name, scope), **_job_fields(ds.name),
            "dataset": ds.name, "synthetic": ds.synthetic, "review_incomplete": review}


@router.post("/score")
def score(body: ScoreBody, ds: Ds, settings: Settings, ack: Ack) -> dict[str, Any]:
    version = body.version or None
    audit.require_ack(ds.prefix, [version] if version else None, ack, f"outbursts:score:{version or 'all'}")
    if not keys.find(settings.repo_root)[0]:
        raise HTTPException(status_code=400, detail="No OpenRouter key is set. Add one on the Settings page.")
    runs = service.fetch_runs(ds.prefix, ds.names, settings, version)
    c = service.counts(settings.repo_root, ds.name, runs)
    job, already = service.start(settings, ds.name, ds.prefix, ds.names, version, body.max_usd)
    return {"job_id": job.job_id, "already_running": already, "unscored_runs": c["unscored_runs"], "estimate_usd": c["estimate_usd"]}


@router.get("/status")
def status(ds: Ds, settings: Settings) -> dict[str, Any]:
    runs = service.fetch_runs(ds.prefix, ds.names, settings)
    return {**service.counts(settings.repo_root, ds.name, runs), **_job_fields(ds.name), "dataset": ds.name}
