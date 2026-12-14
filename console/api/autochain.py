"""Every launch that ends with results to read starts the after-run pipeline for its run set, once.

The Run page has done this for its quick runs from the start (console/api/quickrun.py). This module does
it for every other `launch` job (Control's "Launch", POST /api/ops/run): when the launch ends passed, or
incomplete (exit 1) with .eval logs to read, the ordinary `after_run` job starts for the same run set
(ingest, evidence, labeler, data checks, spend lock release), recorded in the audit log like any start.

Exactly once:

* a claim file `data/console/autochain/<launch job id>.chain`, created with O_EXCL before the job starts,
  so two consoles on this repository, or a console that restarted and picked the launch up again, never
  both chain it (a refused start removes the claim, so a later pass may try again);
* no chain when an after-run of that run set is running, or one started after the launch ended, whatever
  its outcome (someone processed it already, or tried to: a failed one is for a person to look at, not to
  repeat); one that could not start (`error`) does not count;
* no chain while another paid job runs here or a run_set.py runs from a terminal: the after-run pipeline
  releases the spend lock, which would then belong to that other run. A later pass picks it up.

When: a `Manager` listener as soon as a launch ends (also for a launch that ended while the console was
down: `reattach()` follows it again and finishes it); a pass over the launches of the last
`CATCH_UP_HOURS` in ops.jobs when the console starts and whenever an after-run job ends.

Quick-run launches are left to quickrun.py (its own claim file). Preference `auto_after_run` (Settings,
default on) switches all of this off.
"""

from __future__ import annotations

import contextlib
import json
import os
import threading
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from console.api import db, jobs, prefs
from console.api.settings import ConsoleSettings
from core import ch

CATCH_UP_HOURS = 24
SCOPE_NOTE = " (started automatically after its launch)"

_lock = threading.Lock()


def claim_dir(settings: ConsoleSettings) -> Path:
    return settings.repo_root / "data" / "console" / "autochain"


def enabled(settings: ConsoleSettings) -> bool:
    return bool(prefs.read(settings).get("auto_after_run", True))


def _version(settings: ConsoleSettings, run_set: str) -> str:
    from console.api.routers import ops

    return ops._run_set_version(settings, run_set)


def eligible(settings: ConsoleSettings, run_set: str, status: str, exit_code: int | None) -> bool:
    """quickrun's rule: completed, or incomplete (exit 1) with logs to read. Not a refusal (exit 2), a
    stop, an interrupted or crashed wrapper."""
    if status == "passed":
        return True
    if status != "failed" or exit_code != 1:
        return False
    folder = settings.repo_root / "logs" / _version(settings, run_set)
    return folder.is_dir() and any(folder.glob("*.eval"))


def _quick_run_owns(settings: ConsoleSettings, run_set: str, launch_job_id: str) -> bool:
    from console.api import quickrun

    if not quickrun.VERSION_RE.match(run_set):
        return False
    state = quickrun.read_state(settings, run_set)
    return bool(state and state.get("launch_job_id") == launch_job_id)


def _after_runs(settings: ConsoleSettings, mgr: jobs.Manager, run_set: str) -> list[tuple[str, datetime | None]]:
    """(status, started) of the after-run jobs of this run set: this console's, then ops.jobs."""
    seen: dict[str, tuple[str, datetime | None]] = {}
    for job in list(mgr.jobs.values()):
        if job.kind.id == "after_run" and job.params.get("run_set") == run_set:
            seen[job.job_id] = (job.status, job.started)
    with contextlib.suppress(db.ChUnavailable, db.ChQueryError):
        rows = db.query(settings.audit_prefix, f"""SELECT toString(job_id) AS job_id, status, toString(started) AS started
            FROM {ch.Dbs(settings.audit_prefix).ops}.jobs FINAL WHERE kind = 'after_run'
            AND JSONExtractString(params, 'run_set') = {{r:String}}""", {"r": run_set})
        for row in rows:
            seen.setdefault(str(row["job_id"]).replace("-", ""), (str(row["status"]), jobs._iso(str(row["started"]))))
    return list(seen.values())


def already_processed(settings: ConsoleSettings, mgr: jobs.Manager, run_set: str, ended: datetime | None) -> bool:
    """An after-run of this run set is running here, or one (any outcome but `error`, which never started)
    started after the launch ended, here or in another console."""
    if any(j.status == "running" and j.kind.id == "after_run" and j.params.get("run_set") == run_set for j in list(mgr.jobs.values())):
        return True
    return any(status != "error" and started is not None and ended is not None and started >= ended
               for status, started in _after_runs(settings, mgr, run_set))


def _busy(mgr: jobs.Manager) -> bool:
    from console.api.routers import ops

    return any(j.status == "running" and j.kind.paid for j in mgr.jobs.values()) or bool(ops._ps_runs())


def maybe_chain(settings: ConsoleSettings, mgr: jobs.Manager, launch_job_id: str, run_set: str, status: str,
                exit_code: int | None, ended: datetime | None, *, actor: str = "",
                record: Callable[[str, str, dict[str, Any]], None] | None = None) -> jobs.Job | None:
    """Start the after-run pipeline for one ended launch if it should be (see the module docstring).
    Returns the job started, else None."""
    if not run_set or not enabled(settings):
        return None
    with _lock:
        if not eligible(settings, run_set, status, exit_code) or _quick_run_owns(settings, run_set, launch_job_id):
            return None
        claim = claim_dir(settings) / f"{launch_job_id}.chain"
        if claim.exists() or already_processed(settings, mgr, run_set, ended) or _busy(mgr):
            return None
        claim.parent.mkdir(parents=True, exist_ok=True)
        try:
            fd = os.open(claim, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
        except FileExistsError:
            return None  # another console chained it, or is doing so
        os.close(fd)
        if record is None:
            from console.api.routers import ops

            record = lambda a, t, d: ops.record(settings, a, t, d)  # noqa: E731

        def before(job: jobs.Job) -> None:
            job.scope += SCOPE_NOTE
            record("ops_start", job.kind.id, {"job_id": job.job_id, "argv": jobs.display_argv(job.argv), "params": job.params,
                                              "chained": True, "after_launch": launch_job_id})

        try:
            job = mgr.start("after_run", {"run_set": run_set}, before, allow_ops=True, actor=actor)
        except jobs.JobRefused:
            with contextlib.suppress(OSError):
                claim.unlink()
            return None
        with contextlib.suppress(OSError):
            claim.write_text(json.dumps({"launch_job_id": launch_job_id, "run_set": run_set, "after_job_id": job.job_id,
                                         "at": datetime.now(UTC).isoformat(timespec="seconds")}, sort_keys=True))
        return job


def _recent_launches(settings: ConsoleSettings, mgr: jobs.Manager) -> list[dict[str, Any]]:
    """Ended launches of the last CATCH_UP_HOURS, newest first: this console's, then ops.jobs."""
    since = datetime.now(UTC) - timedelta(hours=CATCH_UP_HOURS)
    out: dict[str, dict[str, Any]] = {}
    for job in list(mgr.jobs.values()):
        if job.kind.id == "launch" and job.status in ("passed", "failed") and job.ended and job.ended >= since:
            out[job.job_id] = {"job_id": job.job_id, "run_set": str(job.params.get("run_set") or ""), "status": job.status,
                               "exit_code": job.exit_code, "ended": job.ended, "actor": job.actor}
    with contextlib.suppress(db.ChUnavailable, db.ChQueryError):
        rows = db.query(settings.audit_prefix, f"""SELECT toString(job_id) AS job_id, params, status, exit_code,
            toString(ended) AS ended, actor FROM {ch.Dbs(settings.audit_prefix).ops}.jobs FINAL
            WHERE kind = 'launch' AND status IN ('passed', 'failed') AND ended IS NOT NULL ORDER BY started DESC LIMIT 50""")
        for row in rows:
            job_id = str(row["job_id"]).replace("-", "")
            ended = jobs._iso(str(row["ended"]))
            if job_id in out or ended is None or ended < since:
                continue
            try:
                params = json.loads(row.get("params") or "{}")
            except ValueError:
                continue
            out[job_id] = {"job_id": job_id, "run_set": str(params.get("run_set") or ""), "status": str(row["status"]),
                           "exit_code": row.get("exit_code"), "ended": ended, "actor": str(row.get("actor") or "")}
    return sorted(out.values(), key=lambda r: r["ended"], reverse=True)


def catch_up(settings: ConsoleSettings, mgr: jobs.Manager) -> list[str]:
    """Chain every recent ended launch nothing processed yet (one after-run at a time: the rest wait for
    the next pass). Returns the after-run job ids started."""
    started: list[str] = []
    if not enabled(settings):
        return started
    for launch in _recent_launches(settings, mgr):
        if mgr.jobs.get(launch["job_id"]) is not None and mgr.jobs[launch["job_id"]].status == "running":
            continue
        job = maybe_chain(settings, mgr, launch["job_id"], launch["run_set"], launch["status"], launch["exit_code"],
                          launch["ended"], actor=launch["actor"])
        if job is not None:
            started.append(job.job_id)
    return started


def attach(mgr: jobs.Manager, settings: ConsoleSettings) -> None:
    """Register (once per Manager) the listener: a launch that ends is chained; an after-run that ends
    lets the next waiting launch through."""
    if getattr(mgr, "_autochain_attached", False):
        return
    mgr._autochain_attached = True  # type: ignore[attr-defined]

    def on_finish(job: jobs.Job) -> None:
        if job.kind.id == "launch":
            maybe_chain(settings, mgr, job.job_id, str(job.params.get("run_set") or ""), job.status, job.exit_code, job.ended,
                        actor=job.actor)
        elif job.kind.id == "after_run":
            catch_up(settings, mgr)

    mgr.listeners.append(on_finish)


def catch_up_in_background(settings: ConsoleSettings, mgr: jobs.Manager) -> None:
    def run() -> None:
        with contextlib.suppress(Exception):
            catch_up(settings, mgr)

    threading.Thread(target=run, daemon=True, name="autochain-catch-up").start()
