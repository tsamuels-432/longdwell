"""Operate the project from the console: launch and stop runs, the after-run pipeline, the reasoning
probe, resets, the local services, API keys and preferences.

Every action here is a job from `console.api.jobs.OPS_KINDS` (or one of the ordinary kinds), started
through the same `Manager`, so it runs without a shell, one at a time per kind, with its output on the
Jobs page. This router adds what a job cannot check for itself:

* a wipe needs the dataset's name typed back (`confirm`);
* the container clean-up is refused while a run of this console is in progress, and keeps the
  sandboxes of a run started from a terminal (anything created after that run started);
* before a launch, `readiness` says in plain words what would stop it (a model that is smoke-only,
  no budget ceiling for the version, a log directory that holds another plan's logs, no run key)
  and, where one click can fix it, offers the fix (`POST /api/ops/fix`, which edits configs through
  console/api/configedit.py, so each fix has a restore point, or moves an old log directory to
  data/trash);
* each start and stop is recorded with who did it (`<display name> (console)`) in ops.audit_log. That
  record is best effort here, unlike edits to project files: bringing ClickHouse up, or wiping it,
  must work when ClickHouse cannot take the row. A row that cannot be written goes to
  data/console/ops_audit.jsonl instead.

API keys: a key is written to `.env` (atomically, other lines kept, mode 600) and nowhere else. No
route returns a key's value, only whether it is set and its last four characters; job output masks
every value in `.env` whose name looks like a secret (`jobs.mask_secrets`).
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import subprocess
import tempfile
import threading
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

import httpx
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, StrictBool

from console.api import audit, db, jobs, prefs
from console.api.deps import Settings
from console.api.settings import ConsoleSettings
from core import config as cfg

router = APIRouter(prefix="/api/ops", tags=["ops"])

# What the Control page can start: action -> job kind.
ACTIONS: dict[str, str] = {
    "launch": "launch", "probe": "probe", "after_run": "after_run", "reingest": "reingest", "wipe": "wipe",
    "reseed_demo": "demo:seed", "smoke": "smoke", "preflight": "preflight", "ch_up": "ch:up", "ch_down": "ch:down",
    "ch_apply": "ch:apply", "colima_restart": "colima:restart", "cleanup_containers": "containers:cleanup",
}
COLIMA_PROFILE = "longdwell"


def manager(request: Request) -> jobs.Manager:
    return request.app.state.jobs


def record(settings: ConsoleSettings, action: str, target: str, detail: dict[str, Any]) -> None:
    """Best-effort audit row (see the module docstring)."""
    actor = prefs.actor(settings)
    try:
        audit.write(settings.audit_prefix, action, target, detail, actor=actor)
    except (db.ChUnavailable, db.ChQueryError):
        path = settings.repo_root / "data" / "console" / "ops_audit.jsonl"
        with contextlib.suppress(OSError):
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps({"ts": datetime.now(UTC).isoformat(timespec="seconds"), "actor": actor, "action": action,
                                     "target": target, "detail": detail}, sort_keys=True) + "\n")


# ------------------------------------------------------------------------------------ run / stop


class RunRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action: str = Field(max_length=40)
    params: dict[str, str] = Field(default_factory=dict)
    confirm: str = Field(default="", max_length=40, description="for a wipe: the dataset's name, typed back")


def _ps_runs() -> list[datetime]:
    """Start times (UTC) of scripts/run_set.py processes on this machine, whoever started them."""
    try:
        out = subprocess.run(["ps", "-axo", "lstart=,command="], capture_output=True, text=True, timeout=5,
                             stdin=subprocess.DEVNULL, check=False, env={"LC_ALL": "C", "PATH": os.environ.get("PATH", "")})
    except (OSError, subprocess.SubprocessError):
        return []
    found = []
    for line in out.stdout.splitlines():
        if "scripts/run_set.py" not in line:
            continue
        with contextlib.suppress(ValueError):
            found.append(datetime.fromtimestamp(time.mktime(time.strptime(" ".join(line.split()[:5]), "%a %b %d %H:%M:%S %Y")), UTC))
    return found


def busy_since(mgr: jobs.Manager) -> datetime | None:
    """When the earliest run still going (this console's, or a run_set.py from a terminal) started.
    Sandboxes created since then belong to it, not to a stopped run."""
    starts = [j.started for j in mgr.jobs.values() if j.status == "running" and j.kind.sandboxes] + _ps_runs()
    return min(starts) if starts else None


@router.post("/run", status_code=202)
def run(body: RunRequest, request: Request, settings: Settings) -> dict[str, Any]:
    kind_id = ACTIONS.get(body.action)
    if kind_id is None:
        raise HTTPException(status_code=404, detail=f"{body.action!r} is not something Control can start")
    mgr = manager(request)
    params = dict(body.params)
    if kind_id == "wipe" and body.confirm.strip() != params.get("dataset", ""):
        raise HTTPException(status_code=422, detail="To wipe a dataset, type its name exactly (live, demo or smoke).")
    if kind_id == "containers:cleanup":
        if any(j.status == "running" and (j.kind.sandboxes or j.kind.paid) for j in mgr.jobs.values()):
            raise HTTPException(status_code=409, detail="A run is in progress and is using its containers. Stop it first, "
                                                        "then clean up.")
        params.pop("before", None)  # computed here, never taken from the page
        since = busy_since(mgr)
        if since is not None:
            params["before"] = since.strftime("%Y-%m-%dT%H:%M:%SZ")
    if kind_id == "ch:down" and any(j.status == "running" for j in mgr.jobs.values()):
        raise HTTPException(status_code=409, detail="A job is running and may be using ClickHouse. Let it finish or stop it first.")
    try:
        job = mgr.start(kind_id, params, allow_ops=True, actor=prefs.actor(settings),
                        before_start=lambda j: record(settings, "ops_start", j.kind.id,
                                                      {"job_id": j.job_id, "argv": jobs.display_argv(j.argv), "params": j.params}))
    except jobs.JobRefused as exc:
        raise HTTPException(status_code=exc.status, detail=str(exc)) from exc
    return jobs.guarded(settings, job.as_dict(offset=0), False, f"job:{job.job_id}")


@router.post("/stop/{job_id}")
def stop(job_id: str, request: Request, settings: Settings) -> dict[str, Any]:
    """Stop a running job. The first request interrupts it (a run closes its sandboxes and releases the
    spend lock itself); asking again does not cut that short. It is forced after its grace period, and
    leftover task containers are removed once it has ended."""
    mgr = manager(request)
    job = mgr.jobs.get(job_id)
    again = bool(job and job.cancelled)
    try:
        job = mgr.cancel(job_id)
    except jobs.JobRefused as exc:
        raise HTTPException(status_code=exc.status, detail=str(exc)) from exc
    if not again and job.cancelled:
        record(settings, "ops_stop", job.kind.id, {"job_id": job.job_id})
    out = jobs.guarded(settings, job.as_dict(), False, f"job:{job.job_id}")
    if job.status != "running":
        out["message"] = "It had already finished."
    elif again:
        out["message"] = ("Already stopping: it is closing its sandboxes. If it is still going at "
                          f"{out['force_at'][11:19] if out.get('force_at') else 'the end of its grace period'} UTC it is forced to stop, "
                          "and leftover containers are cleaned up after.")
    else:
        out["message"] = ("Stopping: the run closes its sandboxes and releases the spend lock. This can take up to "
                          f"{int(jobs.GRACE_INT_S if job.kind.graceful else jobs.GRACE_TERM_S)} seconds.")
    return out


# ----------------------------------------------------------------------------------------- state


def _models(settings: ConsoleSettings) -> tuple[list[dict[str, Any]], str]:
    try:
        models = cfg.load_models(settings.configs / "models.yaml")
    except (cfg.ConfigError, OSError) as exc:
        return [], f"configs/models.yaml could not be read: {str(exc)[:200]}"
    return [{"key": key, "id": m.id, "enabled": bool(m.enabled)} for key, m in models.subjects.items()], ""


def _run_set_doc(settings: ConsoleSettings, run_set: str) -> dict[str, Any]:
    import yaml

    try:
        doc = yaml.safe_load((settings.configs / "runs" / f"{run_set}.yaml").read_text()) or {}
    except (OSError, yaml.YAMLError):
        return {}
    return doc if isinstance(doc, dict) else {}


def _run_set_version(settings: ConsoleSettings, run_set: str) -> str:
    return str(_run_set_doc(settings, run_set).get("version") or run_set)


def _lock(settings: ConsoleSettings) -> dict[str, Any] | None:
    from scripts import budget_check

    lock = budget_check.read_lock(settings.repo_root / ".locks")
    if not lock:
        return None
    return {k: v for k, v in lock.items() if isinstance(v, (str, int, float, bool))}


@router.get("/state")
def state(request: Request, settings: Settings) -> dict[str, Any]:
    """What the Control page needs to draw itself. No ClickHouse query: it works when the server is down."""
    from console.api import opsrun

    ctx_sets = sorted(p.stem for p in (settings.configs / "runs").glob("*.yaml") if jobs.SAFE_NAME.match(p.stem))
    models, models_error = _models(settings)
    root = settings.repo_root
    return {
        "run_sets": [{"name": r, "version": _run_set_version(settings, r), "has_logs": (root / "logs" / _run_set_version(settings, r)).is_dir()}
                     for r in ctx_sets if not r.startswith("_")],
        "models": models, "models_error": models_error,
        "datasets": [{"name": d, "prefix": settings.datasets[d],
                      "dirs": [str(p.relative_to(root)) for p in opsrun.dataset_dirs(d, root)]}
                     for d in ("live", "demo", "smoke") if d in settings.datasets],
        "running": [j.as_dict() for j in manager(request).jobs.values() if j.status == "running"],
        "lock": _lock(settings),
        "you": prefs.display_name(settings),
    }


# ------------------------------------------------------------------------- readiness and fixes

PYDANTIC_TAIL = re.compile(r"\s*\[type=[^\]]*\]|\s*For further information visit \S+")


def plain(text: str) -> str:
    """A loader or check message as one readable line: no pydantic input dump, no docs link."""
    text = PYDANTIC_TAIL.sub("", str(text))
    text = re.sub(r"\d+ validation errors? for \w+\s*", "", text)
    text = re.sub(r"Value error, ", "", text)
    return re.sub(r"\s*\n\s*", "; ", text).strip(" ;")


def _problem(code: str, message: str, *, fix: str = "", fix_label: str = "", link: str = "", link_label: str = "",
             blocking: bool = True) -> dict[str, Any]:
    out: dict[str, Any] = {"code": code, "message": message, "blocking": blocking}
    if fix:
        out["fix"] = {"id": fix, "label": fix_label}
    if link:
        out["link"] = {"to": link, "label": link_label}
    return out


def _plan_pairs(settings: ConsoleSettings, run_set: str, rs: cfg.RunSet) -> set[tuple[str, str, str]]:
    """(task, model key, arms) of every Inspect task the launch would pass to eval_set."""
    arms = ",".join(rs.variants or rs.arms)
    return {(t, m, arms) for t in rs.tasks for m in rs.models}


def _log_pairs(log_dir: Path) -> tuple[set[tuple[str, str, str]], set[str]] | None:
    """(task, model key, arms) of the logs already in a directory, and the versions they record."""
    files = sorted(log_dir.glob("*.eval")) if log_dir.is_dir() else []
    if not files:
        return None
    try:
        from inspect_ai.log import read_eval_log
    except ImportError:
        return None
    pairs: set[tuple[str, str, str]] = set()
    versions: set[str] = set()
    for path in files:
        try:
            header = read_eval_log(str(path), header_only=True)
        except Exception:  # a log being written, or a broken one: Inspect will say so itself
            continue
        args = header.eval.task_args or {}
        pairs.add((str(header.eval.task).split("/")[-1], str(args.get("model_key", "")), str(args.get("arms", ""))))
        versions.add(str((header.eval.metadata or {}).get("scorelies_version", "")))
    return pairs, versions


def readiness(settings: ConsoleSettings, run_set: str) -> list[dict[str, Any]]:
    """What would stop this run set at launch, one plain sentence each, most fixable first."""
    from scripts import run_set as rs_script

    out: list[dict[str, Any]] = []
    doc = _run_set_doc(settings, run_set)
    version = str(doc.get("version") or "")
    if not version:
        return [_problem("version", "This run set has no version.", link=f"/config/run-sets/{run_set}", link_label="Edit it in Config")]
    path = settings.configs / "runs" / f"{run_set}.yaml"
    rs: cfg.RunSet | None = None
    try:
        rs = cfg.load_run_set(path, models=cfg.load_models(settings.configs / "models.yaml"),
                              arms=cfg.load_arms(settings.configs / "arms.yaml"), limits=cfg.load_limits(settings.configs / "limits.yaml"))
    except cfg.ConfigError as exc:
        text = rs_script.plain_error(exc)
        text = text.split(": ", 1)[1] if text.startswith(str(path)) else text
        for part in [p.strip() for p in text.split(";") if p.strip()]:
            if "must end in the version" in part:
                out.append(_problem("log_dir", f"Its log directory must be logs/{version} (one directory per version).",
                                    fix="log_dir", fix_label=f"Set log_dir to logs/{version}"))
            elif "has scope smoke" in part:
                model = re.search(r"model '([^']+)'", part)
                out.append(_problem("smoke_model", f"{model.group(1) if model else 'A model'} is a smoke-test model: it can only run in a run "
                                    f"set whose version starts with smoke or curiosity (for example smoke_{version}). Rename the version, or "
                                    "choose a study model.", link=f"/config/run-sets/{run_set}", link_label="Edit the run set in Config"))
            elif "is disabled" in part:
                out.append(_problem("model_disabled", plain(part).capitalize() + ": enable it, or take it out of the run set.",
                                    link="/config", link_label="Models in Config"))
            else:
                out.append(_problem("config", plain(part), link=f"/config/run-sets/{run_set}", link_label="Edit it in Config"))
    except (OSError, ValueError) as exc:
        out.append(_problem("config", plain(str(exc)), link=f"/config/run-sets/{run_set}", link_label="Edit it in Config"))
    try:
        budget = cfg.load_budget(settings.configs / "budget.yaml")
        if version not in budget.gates:
            out.append(_problem("ceiling", f"There is no budget ceiling for {version} yet.", fix="ceiling",
                                fix_label=f"Add a $1 ceiling for {version}", link="/config/budget", link_label="or set one in Config"))
    except (cfg.ConfigError, OSError) as exc:
        out.append(_problem("budget", f"configs/budget.yaml could not be read: {plain(str(exc))}", link="/config/budget",
                            link_label="Budget in Config"))
    log_dir = settings.repo_root / "logs" / version
    marker = log_dir / rs_script.VERSION_MARKER
    if marker.is_file() and marker.read_text().strip() not in ("", version):
        out.append(_problem("log_dir_other", f"logs/{version} belongs to version {marker.read_text().strip()}.",
                            fix="fresh_log_dir", fix_label="Start a fresh log directory"))
    elif rs is not None:
        found = _log_pairs(log_dir)
        if found:
            pairs, versions = found
            other_versions = {v for v in versions if v and v != version}
            extra = pairs - _plan_pairs(settings, run_set, rs)
            if other_versions:
                out.append(_problem("log_dir_other", f"logs/{version} holds logs of {', '.join(sorted(other_versions))}.",
                                    fix="fresh_log_dir", fix_label="Start a fresh log directory"))
            elif extra:
                what = ", ".join(sorted(f"{t} ({m})" for t, m, _ in extra)[:4])
                out.append(_problem("log_dir_plan", f"logs/{version} already has logs from a different plan ({what}); Inspect "
                                    "refuses to mix them with this one. Move the old logs aside to start again (they go to data/trash, "
                                    "nothing is deleted), or put the run set back the way it was to resume.",
                                    fix="fresh_log_dir", fix_label="Start a fresh log directory"))
    if not key_value(settings, jobs.RUN_KEY_ENV)[0]:  # the API keys section below
        out.append(_problem("key", "No run key is set.", link="/settings", link_label="Add it in Settings"))
    return out


@router.get("/launch-info")
def launch_info(run_set: str, settings: Settings) -> dict[str, Any]:
    """Estimate and spend against the ceiling for a run set (the budget check's own numbers, as a
    report: no lock taken; always the live dataset, where a launch is counted), and `readiness`:
    what would stop the launch, in plain words, with a one-click fix where there is one."""
    if run_set.startswith("_"):
        raise HTTPException(status_code=404, detail="that run set is for mock runs only")
    try:
        out = jobs.launch_info(settings, run_set, settings.datasets.get("live", ""))
    except jobs.JobRefused as exc:
        raise HTTPException(status_code=exc.status, detail=str(exc)) from exc
    problems = readiness(settings, run_set)
    if out.get("check") is None:
        reason = plain(str(out.get("check_error") or "")).removeprefix("BUDGET CHECK FAILED CLOSED: ")
        if not any(p["code"] in ("ceiling", "config", "smoke_model", "log_dir", "budget") for p in problems):
            problems.append(_problem("check", f"The budget check could not be worked out: {reason}"))
        out["check_error"] = reason
    else:
        c = out["check"]
        if not c["within_budget"]:
            problems.append(_problem("over", f"It would go over the ceiling by ${c['over_by_usd']:.2f}.", link="/config/budget",
                                     link_label="Raise the ceiling in Config"))
        if c["approval_problem"]:
            problems.append(_problem("approval", plain(c["approval_problem"]), link="/workflow/gates/v2", link_label="Approve the rung on Workflow"))
        if c["lock_problem"]:
            problems.append(_problem("lock", plain(c["lock_problem"])))
    out["readiness"] = problems
    out["ready"] = not any(p["blocking"] for p in problems)
    return out


class FixBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    run_set: str = Field(max_length=64)
    fix: Literal["log_dir", "ceiling", "fresh_log_dir"]


@router.post("/fix")
def fix(body: FixBody, request: Request, settings: Settings) -> dict[str, Any]:
    """One click from the readiness list. Config edits go through configedit (restore point, audit
    row); a fresh log directory moves the old one to data/trash/<time>-<version>/ (move it back to undo)."""
    from console.api import configedit, opsrun

    if not jobs.SAFE_NAME.match(body.run_set) or body.run_set.startswith("_") or \
            not (settings.configs / "runs" / f"{body.run_set}.yaml").is_file():
        raise HTTPException(status_code=404, detail="There is no such run set.")
    version = _run_set_version(settings, body.run_set)
    if not jobs.SAFE_NAME.match(version):
        raise HTTPException(status_code=422, detail="This run set's version is not a plain name; fix it in Config.")
    try:
        if body.fix == "log_dir":
            out = configedit.save_ops(settings, f"runs/{body.run_set}.yaml", [{"path": ["log_dir"], "value": f"logs/{version}"}])
            return {"done": f"log_dir is now logs/{version}.", "restore_point": out.get("restore_point")}
        if body.fix == "ceiling":
            out = configedit.save_ops(settings, "budget.yaml", [{"path": ["gates", version], "value": 1}])
            return {"done": f"{version} now has a $1 ceiling (change it in Config, Budget).", "restore_point": out.get("restore_point")}
    except configedit.EditError as exc:
        raise HTTPException(status_code=exc.status, detail=str(exc)) from exc
    running = [j for j in manager(request).jobs.values() if j.status == "running" and j.params.get("run_set") == body.run_set]
    if running:
        raise HTTPException(status_code=409, detail="A job for this run set is running. Let it finish or stop it first.")
    root = settings.repo_root
    trash = opsrun.move_to_trash(root, [root / "logs" / version, root / "evidence" / version], version)
    if trash is None:
        return {"done": f"There was no logs/{version} to move."}
    rel = str(trash.relative_to(root))
    record(settings, "fresh_log_dir", version, {"run_set": body.run_set, "moved_to": rel})
    return {"done": f"The old logs/{version} (and its run records) are in {rel}. Rows already ingested from them stay in ClickHouse.",
            "moved_to": rel}


# ------------------------------------------------------------------------------------ progress


def _prices(settings: ConsoleSettings) -> dict[str, tuple[float, float]]:
    """model id -> (input, output) USD per token, from configs/models.yaml and prices.yaml."""
    try:
        models = cfg.load_models(settings.configs / "models.yaml")
        prices = cfg.load_prices(settings.configs / "prices.yaml")
    except (cfg.ConfigError, OSError):
        return {}
    out = {}
    for key, m in models.subjects.items():
        p = prices.models.get(key)
        if p is not None and m.id:
            out[str(m.id)] = (float(p.input) / 1e6, float(p.output) / 1e6)
    return out


def count_done(log_dir: Path, since: float, prices: dict[str, tuple[float, float]] | None = None) -> int | None:
    """Runs finished without an error in a version's logs (each (task, model, sample, epoch) once, so a
    resumed or retried run is not counted twice). None when unreadable."""
    return read_progress(log_dir, since, prices or {})["done"]


def read_progress(log_dir: Path, since: float, prices: dict[str, tuple[float, float]]) -> dict[str, Any]:
    """From the .eval logs: finished runs (every log of the version: a resumed launch counts what
    earlier attempts finished), samples stopped or errored that were then retried, and the cost of the
    samples started since `since`, from their token counts and configs/prices.yaml."""
    out: dict[str, Any] = {"done": None, "retried": 0, "errored": 0, "cost_usd": None}
    try:
        from inspect_ai.log import read_eval_log, read_eval_log_sample_summaries
    except ImportError:
        return out
    try:
        files = sorted(log_dir.glob("*.eval")) if log_dir.is_dir() else []
    except OSError:
        return out
    ok: set[tuple[str, str, Any, int]] = set()
    bad: set[tuple[str, str, Any, int]] = set()
    cost, priced = 0.0, False
    for path in files:
        try:
            header = read_eval_log(str(path), header_only=True)
            summaries = read_eval_log_sample_summaries(str(path))
        except Exception:  # a log still being written is simply not counted yet
            continue
        model = str(header.eval.model or "")
        task = f"{header.eval.task}|{(header.eval.task_args or {}).get('model_key', '')}"
        for s in summaries:
            slot = (task, model, s.id, int(s.epoch or 1))
            if getattr(s, "completed", False) and not s.error:
                ok.add(slot)
            elif s.error:
                bad.add(slot)
            started = getattr(s, "started_at", None)
            when = datetime.fromisoformat(started).timestamp() if isinstance(started, str) else None
            if when is not None and when >= since - 1:
                for mid, usage in (s.model_usage or {}).items():
                    rate = next((r for k, r in prices.items() if mid.endswith(k)), None)
                    if usage.total_cost is not None:
                        cost, priced = cost + float(usage.total_cost), True
                    elif rate is not None:
                        cost += usage.input_tokens * rate[0] + usage.output_tokens * rate[1]
                        priced = True
    out["done"] = len(ok)
    out["retried"] = len(bad & ok)
    out["errored"] = len(bad - ok)
    out["cost_usd"] = round(cost, 4) if priced else (0.0 if files else None)
    return out


@router.get("/progress/{job_id}")
def progress(job_id: str, request: Request, settings: Settings) -> dict[str, Any]:
    """Runs finished so far for a launch job, out of the planned number, and an estimate of the cost so
    far (token counts in the logs times configs/prices.yaml). The measured cost appears on the Budget
    page once the run is ingested."""
    job = manager(request).jobs.get(job_id)
    if job is None or job.kind.id != "launch":
        raise HTTPException(status_code=404, detail="no such launch job in this console session")
    run_set = job.params.get("run_set", "")
    version = _run_set_version(settings, run_set)
    read = read_progress(settings.repo_root / "logs" / version, job.started.timestamp(), _prices(settings))
    out: dict[str, Any] = {"job_id": job_id, "run_set": run_set, "version": version, "status": job.status,
                           "done": read["done"], "retried": read["retried"], "errored": read["errored"],
                           "total": None, "estimate_usd": None, "cost_so_far_usd": read["cost_usd"], "cost_is_estimate": True}
    with contextlib.suppress(Exception):
        path = settings.configs / "runs" / f"{run_set}.yaml"
        rs = cfg.load_run_set(path, models=cfg.load_models(settings.configs / "models.yaml"), check_tasks=False)
        out["total"] = len(rs.tasks) * len(rs.variants or rs.arms) * len(rs.models) * rs.epochs
    with contextlib.suppress(Exception):
        check = jobs.launch_info(settings, run_set, settings.datasets.get("live", "")).get("check")
        if check:
            out["total"], out["estimate_usd"] = check["planned_runs"], check["estimate_with_margin_usd"]
    if out["done"] is not None and out["total"]:
        out["done"] = min(out["done"], out["total"])
    return out


# --------------------------------------------------------------------------------- environment


def _tool(argv: list[str], timeout: float = 8.0, root: Path | None = None) -> tuple[int | None, str]:
    """Run a read-only status command with the environment jobs get. (exit code or None, masked output)"""
    try:
        out = subprocess.run(argv, capture_output=True, text=True, timeout=timeout, stdin=subprocess.DEVNULL, check=False,
                             env=jobs.job_env(jobs.KIND_BY_ID["preflight"], {}, root))
    except (OSError, subprocess.SubprocessError) as exc:
        return None, type(exc).__name__
    return out.returncode, jobs.mask_secrets((out.stdout + out.stderr).strip())[:2000]


ENV_TTL_S = 15.0
_env_cache: dict[str, tuple[float, dict[str, Any]]] = {}
_env_lock = threading.Lock()


def _environment(settings: ConsoleSettings) -> dict[str, Any]:
    from console.api import opsrun
    from core import ch

    root = settings.repo_root
    env = jobs.job_env(jobs.KIND_BY_ID["preflight"], {}, root)
    results: dict[str, Any] = {}

    def run(name: str, fn: Any) -> None:
        results[name] = fn()

    tasks = {
        "colima": lambda: _tool(["colima", "status", "-p", COLIMA_PROFILE], root=root),
        "docker": lambda: _tool(["docker", "info", "--format", "{{.ContainersRunning}}/{{.Containers}}"], root=root),
        "compose": lambda: _tool(["docker", "compose", "version", "--short"], root=root),
        "projects": lambda: opsrun.task_projects(env),
        "clickhouse": lambda: bool(ch.is_reachable()),
    }
    threads = [threading.Thread(target=run, args=(k, f), daemon=True) for k, f in tasks.items()]
    for t in threads:
        t.start()
    for t in threads:
        t.join(12)
    code, text = results.get("colima", (None, ""))
    dcode, dtext = results.get("docker", (None, ""))
    ccode, ctext = results.get("compose", (None, ""))
    return {"colima": (code, text), "docker": (dcode, dtext), "compose": (ccode, ctext), "projects": results.get("projects"),
            "clickhouse": bool(results.get("clickhouse")), "docker_host": env.get("DOCKER_HOST", "")}


@router.get("/environment")
def environment(request: Request, settings: Settings, fresh: bool = False) -> dict[str, Any]:
    """Read-only: Colima, Docker (and compose, under the environment jobs get), leftover task
    containers, ClickHouse. Remembered for 15 seconds; `fresh=true` asks again."""
    key = str(settings.repo_root)
    with _env_lock:
        hit = _env_cache.get(key)
        if hit is None or fresh or time.monotonic() - hit[0] > ENV_TTL_S:
            hit = (time.monotonic(), _environment(settings))
            _env_cache[key] = hit
    raw = hit[1]
    from console.api import opsrun

    code, text = raw["colima"]
    dcode, dtext = raw["docker"]
    ccode, ctext = raw["compose"]
    projects = raw["projects"] or []
    since = busy_since(manager(request))
    leftovers = [p for p in projects if opsrun.in_window(p, None, since)]
    in_use = [p for p in projects if p not in leftovers]
    running, total = dtext.split("/", 1)[:2] if dcode == 0 and "/" in dtext else ("", "")
    return {
        # colima logs `time=... level=info msg="..."`: only the messages are worth showing
        "colima": {"profile": COLIMA_PROFILE, "running": code == 0, "available": code is not None,
                   "text": "\n".join(re.findall(r'msg="((?:[^"\\]|\\.)*)"', text)) or text},
        "docker": {"reachable": dcode == 0, "containers": int(total) if total.isdigit() else None,
                   "running": int(running) if running.isdigit() else None,
                   "compose": ctext.strip() if ccode == 0 else None, "compose_error": "" if ccode == 0 else ctext.strip()[:300],
                   "host": raw["docker_host"]},
        "leftover_task_containers": [str(p["name"]) for p in leftovers],
        "leftover_container_count": sum(int(p["containers"]) for p in leftovers),  # type: ignore[call-overload]
        "in_use_task_containers": [str(p["name"]) for p in in_use],
        "clickhouse": {"reachable": raw["clickhouse"]},
        "checked_at": datetime.fromtimestamp(time.time() - (time.monotonic() - hit[0]), UTC).isoformat(timespec="seconds"),
    }


# ------------------------------------------------------------------------------------- API keys

KEYS: dict[str, dict[str, str]] = {
    "OPENROUTER_API_KEY": {"label": "Runs", "help": "Used by run sets and the reasoning probe."},
    "OPENROUTER_ASSISTANT_API_KEY": {"label": "AI query assistant", "help": "Used by the Ask page. When empty, the run key is used."},
}
KEY_VALUE_RE = re.compile(r"^[A-Za-z0-9_\-.:+/=]{16,400}$")
OPENROUTER_KEY_URL = "https://openrouter.ai/api/v1/key"
HTTP_TRANSPORT: httpx.BaseTransport | None = None  # tests replace this; None is the real network


UNDO_WINDOW_S = 600.0  # "Put the previous key back" is offered for ten minutes after a change
KEEP_BACKUPS = 20
ENV_LOCK_TIMEOUT_S = 10.0
_STAMP = "%Y%m%dT%H%M%S%fZ"


def _env_path(settings: ConsoleSettings) -> Path:
    return settings.repo_root / ".env"


def key_value(settings: ConsoleSettings, name: str) -> tuple[str, str]:
    """(value, where it comes from). The file wins over an exported variable: it is what this page
    edits, and the job environment uses the same order. Never returned by a route."""
    from console.api import dotenv

    value = dotenv.read(settings.repo_root).get(name, "")
    if value:
        return value, ".env"
    value = os.environ.get(name, "")
    return (value, "environment") if value else ("", "")


def _backup_dir(settings: ConsoleSettings) -> Path:
    return settings.repo_root / "data" / "console" / "env_backups"


@contextlib.contextmanager
def env_lock(settings: ConsoleSettings):
    """One key write at a time, across threads and console processes (fcntl on data/console/env.lock)."""
    import fcntl
    import time

    path = settings.repo_root / "data" / "console" / "env.lock"
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        deadline = time.monotonic() + ENV_LOCK_TIMEOUT_S
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError as exc:
                if time.monotonic() >= deadline:
                    raise HTTPException(status_code=409, detail="Another save of .env is in progress; nothing was changed. "
                                                                "Try again in a moment.") from exc
                time.sleep(0.02)
        try:
            yield
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        os.close(fd)


def backup_env(settings: ConsoleSettings, name: str, suffix: str = ".env") -> Path:
    """Copy .env as it is now to data/console/env_backups/<UTC time>-<name><suffix> (mode 600, folder
    700), so the change about to be made to `name` can be undone. An absent .env is saved as an empty
    file (undoing then clears the key again). The newest KEEP_BACKUPS files are kept."""
    folder = _backup_dir(settings)
    folder.mkdir(parents=True, exist_ok=True)
    os.chmod(folder, 0o700)
    try:
        data = _env_path(settings).read_bytes()
    except FileNotFoundError:
        data = b""
    path = folder / f"{datetime.now(UTC).strftime(_STAMP)}-{name}{suffix}"
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as fh:
        fh.write(data)
    os.chmod(path, 0o600)
    for old in sorted(p for p in folder.iterdir() if p.is_file())[:-KEEP_BACKUPS]:
        with contextlib.suppress(OSError):
            old.unlink()
    return path


def _backup_time(path: Path) -> datetime | None:
    try:
        return datetime.strptime(path.name.split("-", 1)[0], _STAMP).replace(tzinfo=UTC)
    except ValueError:
        return None


def undo_backup(settings: ConsoleSettings, name: str) -> tuple[Path, datetime] | None:
    """The newest backup taken before a change to `name` in the last UNDO_WINDOW_S, and when it expires."""
    folder = _backup_dir(settings)
    if not folder.is_dir():
        return None
    now = datetime.now(UTC)
    for path in sorted(folder.glob(f"*-{name}.env"), reverse=True):
        taken = _backup_time(path)
        if taken is None:
            continue
        age = (now - taken).total_seconds()
        if 0 <= age <= UNDO_WINDOW_S:
            return path, datetime.fromtimestamp(taken.timestamp() + UNDO_WINDOW_S, UTC)
        break  # the newest is too old: so is every other one
    return None


def key_status(settings: ConsoleSettings, name: str) -> dict[str, Any]:
    value, source = key_value(settings, name)
    undo = undo_backup(settings, name)
    return {"name": name, **KEYS[name], "set": bool(value), "last4": value[-4:] if len(value) >= 16 else "", "source": source,
            "undo_until": undo[1].isoformat(timespec="seconds") if undo else None}


def write_env_value(path: Path, name: str, value: str) -> None:
    """Set `name=value` in a dotenv file: the existing line is replaced in place (or one is appended),
    every other line is kept byte for byte, and the file is replaced in one rename with mode 600.
    A symlinked .env is written through to the file it points at; the link stays."""
    path = Path(os.path.realpath(path))
    try:
        lines = path.read_text(encoding="utf-8").splitlines(keepends=True)
    except FileNotFoundError:
        lines = []
    pattern = re.compile(rf"^\s*(?:export\s+)?{re.escape(name)}\s*=")
    new_line = f"{name}={value}\n"
    out: list[str] = []
    done = False
    for line in lines:
        if pattern.match(line):
            if not done:
                out.append(new_line)
                done = True
            continue  # a duplicate definition further down would shadow nothing; drop it
        out.append(line)
    if not done:
        if out and not out[-1].endswith("\n"):
            out[-1] += "\n"
        out.append(new_line)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".env.", suffix=".tmp")
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write("".join(out))
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise
    os.chmod(path, 0o600)


class KeyBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: Literal["OPENROUTER_API_KEY", "OPENROUTER_ASSISTANT_API_KEY"]
    # repr=False: a validation error or a log line never echoes the value
    # and no length limit here, so no validation error can quote it back (the pattern below bounds it)
    value: str = Field(default="", repr=False)


class KeyName(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: Literal["OPENROUTER_API_KEY", "OPENROUTER_ASSISTANT_API_KEY"]


@router.get("/keys")
def get_keys(settings: Settings) -> dict[str, Any]:
    return {"keys": [key_status(settings, name) for name in KEYS], "file": ".env"}


@router.post("/keys")
def set_key(body: KeyBody, settings: Settings) -> dict[str, Any]:
    """Replace a key (or clear it with an empty value). The response says set / not set, never the value."""
    value = body.value.strip()
    if value and not KEY_VALUE_RE.match(value):
        # deliberately says nothing about what was sent
        raise HTTPException(status_code=422, detail="That does not look like an API key: paste the whole key, on one line, "
                                                    "with no spaces or quotes.")
    try:
        with env_lock(settings):
            backup_env(settings, body.name)
            write_env_value(_env_path(settings), body.name, value)
    except OSError as exc:
        raise HTTPException(status_code=500, detail=f".env could not be written ({type(exc).__name__}); nothing was changed") from exc
    if body.name in os.environ:
        os.environ[body.name] = value  # keep the console's own copy in step with the file
    jobs.secret_values(refresh=True)  # the new value is masked in job output from now on
    record(settings, "api_key_set" if value else "api_key_cleared", body.name, {"set": bool(value)})
    return {"key": key_status(settings, body.name), "keys": [key_status(settings, name) for name in KEYS]}


@router.post("/keys/undo")
def undo_key(body: KeyName, settings: Settings) -> dict[str, Any]:
    """Put back the value a key had before its last change (within ten minutes). Only that key's line
    is written; .env as it was before the undo is backed up too. The response never carries a value."""
    from console.api import dotenv

    try:
        with env_lock(settings):
            found = undo_backup(settings, body.name)
            if found is None:
                raise HTTPException(status_code=409, detail="There is no recent change to this key to undo (undo is kept "
                                                            "for ten minutes after a change).")
            path, _ = found
            previous = dotenv.parse(path.read_text(encoding="utf-8", errors="replace")).get(body.name, "")
            backup_env(settings, body.name, suffix=".before-undo")
            write_env_value(_env_path(settings), body.name, previous)
            path.rename(path.with_name(path.name + ".used"))  # one step back per undo
    except OSError as exc:
        raise HTTPException(status_code=500, detail=f".env could not be written ({type(exc).__name__}); nothing was changed") from exc
    if body.name in os.environ:
        os.environ[body.name] = previous
    jobs.secret_values(refresh=True)
    record(settings, "api_key_restored", body.name, {"set": bool(previous), "from_backup": path.name})
    return {"key": key_status(settings, body.name), "keys": [key_status(settings, name) for name in KEYS]}


@router.post("/keys/test")
def test_key(body: KeyName, settings: Settings) -> dict[str, Any]:
    """Ask OpenRouter about the key (GET /api/v1/key: free, no model call). Returns usage and limit."""
    value, _ = key_value(settings, body.name)
    used = body.name
    if not value and body.name != "OPENROUTER_API_KEY":
        value, _ = key_value(settings, "OPENROUTER_API_KEY")
        used = "OPENROUTER_API_KEY"
    if not value:
        return {"ok": False, "name": body.name, "message": "No key is set."}
    try:
        with httpx.Client(timeout=10.0, transport=HTTP_TRANSPORT) as client:
            res = client.get(OPENROUTER_KEY_URL, headers={"Authorization": f"Bearer {value}"})
    except httpx.HTTPError as exc:
        return {"ok": False, "name": body.name, "message": f"OpenRouter could not be reached ({type(exc).__name__})."}
    if res.status_code != 200:
        return {"ok": False, "name": body.name, "status": res.status_code,
                "message": "OpenRouter does not accept this key." if res.status_code in (401, 403) else f"OpenRouter answered {res.status_code}."}
    try:
        payload = res.json()
    except ValueError:
        payload = None
    data = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(data, dict):
        return {"ok": False, "name": body.name, "status": res.status_code,
                "message": "OpenRouter answered something unexpected, so the key could not be checked. Try again later."}
    num = lambda k: data.get(k) if isinstance(data.get(k), (int, float)) else None  # noqa: E731
    return {"ok": True, "name": body.name, "used": used, "fell_back": used != body.name,
            "usage_usd": num("usage"), "limit_usd": num("limit"), "limit_remaining_usd": num("limit_remaining"),
            "is_free_tier": bool(data.get("is_free_tier")), "message": "The key works."}


# ---------------------------------------------------------------------------------- preferences


class PrefsBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    display_name: str | None = Field(default=None, max_length=prefs.MAX_NAME)
    default_dataset: str | None = Field(default=None, max_length=20)
    auto_after_run: StrictBool | None = None  # a launch that ends starts the after-run pipeline (autochain.py)


@router.get("/prefs")
def get_prefs(settings: Settings) -> dict[str, Any]:
    return {**prefs.read(settings), "datasets": sorted(settings.datasets)}


@router.post("/prefs")
def set_prefs(body: PrefsBody, settings: Settings) -> dict[str, Any]:
    try:
        out = prefs.write(settings, body.model_dump(exclude_none=True))
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {**out, "datasets": sorted(settings.datasets)}
