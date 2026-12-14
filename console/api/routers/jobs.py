"""Jobs: start a zero-spend command from the fixed list, follow its output, read the history.

See console/api/jobs.py for the list. This router adds no capability of its own: every request
goes through `Manager.start`, which validates against that list. Paid launches, resets and the
local services are started from the Control page (console/api/routers/ops.py), not here.

Every job response goes through `jobs.guarded`: the output of a kind that can read ground truth is
withheld while a Tier 3 review covers what it ran on, unless the request carries the
acknowledgement (`ack=true`, recorded by this client with POST /api/ack for a browser), QC R-S-01.
Status, kind, scope and timing stay visible. The `job_start` audit row is written before the
process starts; if it cannot be written the job is not started (QC S-10).
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from console.api import audit, db, jobs, prefs
from console.api.deps import Ack, Ds, Settings

router = APIRouter(prefix="/api/jobs", tags=["jobs"])


def manager(request: Request) -> jobs.Manager:
    return request.app.state.jobs


class JobRequest(BaseModel):
    kind: str = Field(max_length=64)
    params: dict[str, str] = Field(default_factory=dict)


@router.get("/kinds")
def kinds(settings: Settings) -> dict[str, Any]:
    """The whitelist, with the values each parameter may take right now."""
    ctx = jobs.build_context(settings)
    return {
        "kinds": [{
            "id": k.id, "group": k.group, "title": k.title, "description": k.description, "is_test": k.is_test,
            "params": [{"name": p.name, "label": p.label, "choices": ctx.enums.get(p.choices, []) if p.choices else None,
                        "pattern": p.pattern.pattern if p.pattern else None, "default": p.default, "help": p.help,
                        "required": p.required,
                        # set when the choices could not be read (ClickHouse down): an empty list then means
                        # "unknown", not "none exists"
                        "unreadable": ctx.unreadable.get(p.choices) if p.choices else None} for p in k.params],
        } for k in jobs.KINDS],
        "unreadable": ctx.unreadable,
        # started from the Control page instead (POST /api/ops/run), where a wipe asks for its confirmation
        "on_control": [k.title for k in jobs.OPS_KINDS],
    }


@router.get("")
def list_jobs(request: Request, settings: Settings, ack: Ack) -> dict[str, Any]:
    return {"jobs": [jobs.guarded(settings, j, ack, "jobs") for j in manager(request).history()]}


@router.post("", status_code=202)
def start(body: JobRequest, request: Request, settings: Settings) -> dict[str, Any]:
    def record(job: jobs.Job) -> None:
        # Before the process exists: a job that cannot be recorded is not started (QC S-10).
        try:
            audit.write(settings.audit_prefix, "job_start", job.kind.id,
                        {"job_id": job.job_id, "argv": jobs.display_argv(job.argv), "params": job.params}, actor=prefs.actor(settings))
        except (db.ChUnavailable, db.ChQueryError) as exc:
            raise RuntimeError("ops.audit_log is not reachable, and every job start must be recorded") from exc

    try:
        job = manager(request).start(body.kind, body.params, before_start=record, actor=prefs.actor(settings))
    except jobs.JobRefused as exc:
        raise HTTPException(status_code=exc.status, detail=str(exc)) from exc
    return jobs.guarded(settings, job.as_dict(offset=0), False, f"job:{job.job_id}")


@router.get("/launch-info")
def launch_info(run_set: str, ds: Ds, settings: Settings) -> dict[str, Any]:
    """Budget check (report only) and the terminal command for a run set. The launch is on Control."""
    try:
        return {"dataset": ds.name, "synthetic": ds.synthetic, **jobs.launch_info(settings, run_set, ds.prefix)}
    except jobs.JobRefused as exc:
        raise HTTPException(status_code=exc.status, detail=str(exc)) from exc


@router.get("/{job_id}")
def get_job(job_id: str, request: Request, settings: Settings, ack: Ack, offset: int = 0) -> dict[str, Any]:
    mgr = manager(request)
    job = mgr.jobs.get(job_id)
    if job is not None:
        return jobs.guarded(settings, job.as_dict(offset=max(0, offset)), ack, f"job:{job_id}")
    lines = mgr.stored_log(job_id)
    row = next((j for j in mgr.history(200) if j["job_id"] == job_id), None)
    if row is None:
        raise HTTPException(status_code=404, detail="no such job")
    out = {**row, "lines": (lines or [])[max(0, offset):], "offset": max(0, offset), "n_lines": len(lines or [])}
    return jobs.guarded(settings, out, ack, f"job:{job_id}")


@router.post("/{job_id}/cancel")
def cancel(job_id: str, request: Request, settings: Settings) -> dict[str, Any]:
    try:
        return jobs.guarded(settings, manager(request).cancel(job_id).as_dict(), False, f"job:{job_id}")
    except jobs.JobRefused as exc:
        raise HTTPException(status_code=exc.status, detail=str(exc)) from exc
