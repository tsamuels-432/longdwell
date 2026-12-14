"""Edit configs (models, prices, budgets, limits, run sets) and restore points.

Thin routes over `console.api.configedit`: every save is validated with the harness's own loaders,
takes a restore point first and is recorded in ops.audit_log.
"""

from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from console.api import configedit
from console.api.deps import Settings

router = APIRouter(prefix="/api/config-edit", tags=["config_edit"])


class _Body(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Op(_Body):
    path: list[str | int] = Field(min_length=1, max_length=6)
    value: Any = None
    delete: bool = False
    missing_ok: bool = False  # a delete of a key that is already gone is fine


class SetBody(_Body):
    file: str
    ops: list[Op] = Field(min_length=1, max_length=200)
    expected_sha: str | None = None


class BatchBody(_Body):
    edits: list[SetBody] = Field(min_length=1, max_length=8)


class DiffBody(_Body):
    file: str
    before: str = Field(max_length=200_000)
    after: str = Field(max_length=200_000)


class TextBody(_Body):
    file: str
    text: str = Field(max_length=200_000)
    expected_sha: str | None = None


class RunSetBody(_Body):
    name: str
    copy_from: str | None = None
    tasks: list[str] | None = None
    arms: list[str] | None = None
    models: list[str] | None = None
    epochs: int | None = None
    max_samples: int | None = None
    max_connections: int | None = None
    ceiling_usd: float | None = Field(default=None, ge=0)


class PointBody(_Body):
    label: str = Field(default="", max_length=400)  # the length people see (80) is checked with a plain message


class RestoreBody(_Body):
    scope: Literal["configs", "all"] = "configs"


class DeleteRunSetBody(_Body):
    remove_budget: bool = False


def _run(fn, *args: Any, request: Request | None = None, **kwargs: Any) -> Any:
    """Call into configedit. A refusal is answered as `{"detail": sentence, "fields": [paths]}`."""
    try:
        out = fn(*args, **kwargs)
    except configedit.EditError as exc:
        return JSONResponse(status_code=exc.status, content={"detail": str(exc), "fields": exc.fields})
    if request is not None and isinstance(out, dict) and (out.get("saved") or out.get("restored")):
        note = _running_note(request)
        if note:
            out.setdefault("warnings", []).append(note)
    return out


def _running_note(request: Request) -> str | None:
    """A job that is running read its config when it started: a change now applies to the next one."""
    manager = getattr(request.app.state, "jobs", None)
    try:
        running = [j.kind.title for j in list(manager.jobs.values()) if j.status == "running"] if manager else []
    except Exception:  # the note is a courtesy; never let it fail a save that already happened
        return None
    if not running:
        return None
    return (f"{running[0]} is running now and keeps the config it started with. This change applies from the next launch."
            if len(running) == 1 else
            f"{len(running)} jobs are running now and keep the config they started with. This change applies from the next launch.")


def _ops(ops: list[Op]) -> list[dict[str, Any]]:
    return [{"path": op.path, "delete": True, "missing_ok": op.missing_ok} if op.delete else {"path": op.path, "value": op.value}
            for op in ops]


@router.get("/state")
def get_state(settings: Settings) -> dict[str, Any]:
    return configedit.state(settings)


@router.post("/set")
def post_set(body: SetBody, settings: Settings, request: Request) -> Any:
    return _run(configedit.save_ops, settings, body.file, _ops(body.ops), body.expected_sha, request=request)


@router.post("/batch")
def post_batch(body: BatchBody, settings: Settings, request: Request) -> Any:
    """Edits to several files in one save: all of them are written, or none."""
    edits = [{"file": e.file, "ops": _ops(e.ops), "expected_sha": e.expected_sha} for e in body.edits]
    return _run(configedit.save_batch, settings, edits, request=request)


@router.post("/text")
def post_text(body: TextBody, settings: Settings, request: Request) -> Any:
    return _run(configedit.save_text, settings, body.file, body.text, body.expected_sha, request=request)


@router.post("/diff-text")
def post_diff_text(body: DiffBody) -> Any:
    """What differs between two versions of one config's text. Writes nothing."""
    return _run(configedit.text_diff, body.file, body.before, body.after)


@router.post("/run-sets")
def post_run_set(body: RunSetBody, settings: Settings, request: Request) -> Any:
    fields = body.model_dump(exclude={"name", "copy_from", "ceiling_usd"}, exclude_none=True)
    return _run(configedit.create_run_set, settings, body.name, copy_from=body.copy_from, fields=fields,
                ceiling_usd=body.ceiling_usd, request=request)


@router.post("/run-sets/{name}/delete")
def post_run_set_delete(name: str, settings: Settings, request: Request, body: DeleteRunSetBody | None = None) -> Any:
    return _run(configedit.delete_run_set, settings, name, remove_budget=bool(body and body.remove_budget), request=request)


@router.get("/restore-points")
def get_restore_points(settings: Settings) -> dict[str, Any]:
    return configedit.list_points(settings)


@router.post("/restore-points")
def post_restore_point(body: PointBody, settings: Settings) -> Any:
    return _run(configedit.manual_point, settings, body.label.strip())


@router.get("/restore-points/{point_id}/diff")
def get_restore_point_diff(point_id: str, settings: Settings) -> Any:
    return _run(configedit.diff_point, settings, point_id)


@router.post("/restore-points/{point_id}/restore")
def post_restore(point_id: str, body: RestoreBody, settings: Settings, request: Request) -> Any:
    return _run(configedit.restore, settings, point_id, body.scope, request=request)


@router.post("/restore-points/{point_id}/delete")
def post_restore_point_delete(point_id: str, settings: Settings) -> Any:
    return _run(configedit.delete_point, settings, point_id)


@router.get("/git-diff")
def get_git_diff(settings: Settings) -> dict[str, Any]:
    return configedit.git_diff(settings)
