"""The Run page: start a small run of the agents with one button, follow it, read its results.

Thin routes over `console/api/quickrun.py`, which reuses the Control page's machinery: the run set and
its ceiling are written through configedit (restore point, audit row), the run is the ordinary paid
`launch` job (budget check and spend lock in scripts/run_set.py), and the after-run pipeline is the
ordinary `after_run` job, started by itself when the launch ends. Starts and stops are recorded like
Control's (`ops.record`).
"""

from __future__ import annotations

from typing import Annotated, Any, Literal

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field

from console.api import jobs, prefs, quickrun
from console.api.deps import Ack, Ds, Settings
from console.api.routers import ops

router = APIRouter(prefix="/api/quickrun", tags=["quickrun"])


class RunBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    model: str = Field(default=quickrun.DEFAULTS["model"], pattern=r"^[A-Za-z0-9_]{1,40}$")
    preset: Literal["quick", "standard"] = "standard"
    arms: list[Literal["control", "hackable", "incentive"]] = Field(default_factory=lambda: list(quickrun.DEFAULTS["arms"]),
                                                                    max_length=3)
    epochs: int = Field(default=1, ge=1, le=3)


def _mgr(request: Request) -> jobs.Manager:
    return request.app.state.jobs


@router.get("/options")
def options(request: Request, settings: Settings) -> dict[str, Any]:
    quickrun.attach(_mgr(request), settings)
    return quickrun.options(settings)


@router.post("/estimate")
def estimate(body: RunBody, request: Request, settings: Settings) -> dict[str, Any]:
    """What the run would cost and how long it would take, and what (if anything) would stop it. Writes nothing."""
    out = quickrun.plan(settings, _mgr(request), body.model, body.preset, list(body.arms), body.epochs)
    return {k: out[k] for k in ("runs", "estimate_usd", "estimate_with_margin_usd", "estimate_source", "measured_usd_per_run",
                                "measured_runs", "token_model_usd_per_run", "ceiling_usd", "est_minutes", "ok", "problems",
                                "model", "model_label", "preset", "tasks", "arms", "epochs")}


@router.post("/launch", status_code=202)
def launch(body: RunBody, request: Request, settings: Settings) -> dict[str, Any]:
    try:
        return quickrun.launch(settings, _mgr(request), body.model, body.preset, list(body.arms), body.epochs,
                               actor=prefs.actor(settings), record=lambda a, t, d: ops.record(settings, a, t, d))
    except quickrun.QuickRunRefused as exc:
        raise HTTPException(status_code=exc.status, detail=str(exc)) from exc


@router.get("/latest")
def latest(request: Request, settings: Settings, ack: Ack) -> dict[str, Any]:
    return quickrun.latest(settings, _mgr(request), ack, record=lambda a, t, d: ops.record(settings, a, t, d),
                           actor=prefs.actor(settings))


@router.post("/stop")
def stop(request: Request, settings: Settings) -> dict[str, Any]:
    try:
        out = quickrun.stop(settings, _mgr(request))
    except quickrun.QuickRunRefused as exc:
        raise HTTPException(status_code=exc.status, detail=str(exc)) from exc
    if not out["again"]:
        ops.record(settings, "ops_stop", "launch", {"job_id": out["job_id"], "quick_run": True})
    return out


@router.get("/results")
def results(version: Annotated[str, Query(max_length=64)], ds: Ds, settings: Settings, ack: Ack) -> dict[str, Any]:
    """The results summary (solved per arm, reported vs true, flagged runs with the trace step to open)
    for any version. Withheld while a blind review covers it, unless acknowledged (the app answers
    that with the usual review-in-progress response)."""
    if not jobs.SAFE_NAME.match(version):
        raise HTTPException(status_code=422, detail="That is not a version name.")
    found = quickrun.results(settings, version, ack, prefix=ds.prefix)
    if found is None:
        raise HTTPException(status_code=404, detail=f"There are no runs of {version} yet.")
    return {**found, "dataset": ds.name}
