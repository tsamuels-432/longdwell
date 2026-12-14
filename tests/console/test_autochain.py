"""Every launch that ends with results to read starts the after-run pipeline once (console/api/autochain.py).

The launch and after-run jobs are fakes (no process starts, nothing is paid); ops.jobs, where a test needs
it, is a fake answering the two queries the module asks.
"""

from __future__ import annotations

import time
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from console.api import autochain, db, jobs, quickrun
from console.api.app import create_app
from console.api.routers import ops

RUN_SET = "v1"


@pytest.fixture()
def env(offline_client: TestClient, project_copy: Path, monkeypatch: pytest.MonkeyPatch):
    """The offline app; Manager.start and the audit record intercepted; no run from a terminal."""
    starts: list[tuple[str, dict, str]] = []
    audits: list[tuple[str, str, dict]] = []

    def fake_start(self, kind_id, raw_params, before_start=None, *, allow_ops=False, actor=""):
        assert allow_ops
        if any(j.status == "running" and j.kind.id == kind_id for j in self.jobs.values()):
            raise jobs.JobRefused("one at a time per kind", status=409)
        job = jobs.Job(uuid.uuid4().hex, jobs.KIND_BY_ID[kind_id], dict(raw_params), ["x"], datetime.now(UTC), actor=actor,
                       scope=jobs.KIND_BY_ID[kind_id].scope(dict(raw_params)))
        if before_start is not None:
            before_start(job)
        self.jobs[job.job_id] = job
        starts.append((kind_id, dict(raw_params), job.scope))
        return job

    monkeypatch.setattr(jobs.Manager, "start", fake_start)
    monkeypatch.setattr(ops, "record", lambda settings, action, target, detail: audits.append((action, target, detail)))
    monkeypatch.setattr(ops, "_ps_runs", lambda: [])
    mgr: jobs.Manager = offline_client.app.state.jobs
    return offline_client, project_copy, mgr, starts, audits


def _launch(mgr: jobs.Manager, status: str, exit_code: int | None = 0, *, run_set: str = RUN_SET, cancelled: bool = False,
            ended_ago_s: float = 1.0) -> jobs.Job:
    job = jobs.Job(uuid.uuid4().hex, jobs.KIND_BY_ID["launch"], {"run_set": run_set}, ["x"],
                   datetime.now(UTC) - timedelta(minutes=30), status=status, exit_code=exit_code, actor="operator (console)")
    job.cancelled = cancelled
    if status != "running":
        job.ended = datetime.now(UTC) - timedelta(seconds=ended_ago_s)
    mgr.jobs[job.job_id] = job
    return job


def _finish(mgr: jobs.Manager, job: jobs.Job) -> None:
    """What Manager._finish does once the outcome is recorded."""
    for listener in list(mgr.listeners):
        listener(job)


def _logs(root: Path, version: str = RUN_SET) -> None:
    (root / "logs" / version).mkdir(parents=True, exist_ok=True)
    (root / "logs" / version / "x.eval").write_bytes(b"")


def _fake_ops_jobs(monkeypatch: pytest.MonkeyPatch, launches: list[dict], after_runs: list[dict]) -> None:
    def query(prefix, sql, parameters=None, **kwargs):
        if "kind = 'launch'" in sql:
            return launches
        if "kind = 'after_run'" in sql:
            return [r for r in after_runs if r["run_set"] == (parameters or {}).get("r")]
        raise db.ChUnavailable("ClickHouse is not reachable")

    monkeypatch.setattr(db, "query", query)


def _row(job: jobs.Job) -> dict:
    return {"job_id": str(uuid.UUID(job.job_id)), "params": f'{{"run_set": "{job.params["run_set"]}"}}', "status": job.status,
            "exit_code": job.exit_code, "ended": job.ended.strftime("%Y-%m-%d %H:%M:%S.%f")[:-3], "actor": job.actor}


# ------------------------------------------------------------------------------------------- tests


def test_a_control_launch_that_passed_starts_the_after_run_pipeline_once(env):
    _, _root, mgr, starts, audits = env
    autochain.attach(mgr, mgr.settings)  # the app attached it already: a second call adds nothing
    assert sum(1 for f in mgr.listeners if f.__module__ == autochain.__name__) == 1
    launch = _launch(mgr, "passed")
    _finish(mgr, launch)
    _finish(mgr, launch)
    assert [(k, p) for k, p, _ in starts] == [("after_run", {"run_set": RUN_SET})]
    assert starts[0][2].endswith(autochain.SCOPE_NOTE)  # how the history shows it was chained
    (action, target, detail), = audits
    assert (action, target, detail["chained"], detail["after_launch"]) == ("ops_start", "after_run", True, launch.job_id)
    assert (autochain.claim_dir(mgr.settings) / f"{launch.job_id}.chain").is_file()
    assert autochain.catch_up(mgr.settings, mgr) == [] and len(starts) == 1


@pytest.mark.parametrize(("status", "code", "logs", "cancelled", "chained"), [
    ("failed", 2, True, False, False),       # refused (budget check, plan): nothing ran
    ("stopped", 0, True, True, False),       # stopped from the console
    ("stopped", None, True, True, False),
    ("interrupted", None, True, False, False),
    ("error", None, False, False, False),    # could not start
    ("failed", 1, False, False, False),      # incomplete, but no logs to read
    ("failed", 1, True, False, True),        # incomplete with logs: what finished is processed
    ("running", None, True, False, False),
])
def test_only_a_launch_with_results_to_read_is_chained(env, status, code, logs, cancelled, chained):
    _, root, mgr, starts, _ = env
    if logs:
        _logs(root)
    _finish(mgr, _launch(mgr, status, code, cancelled=cancelled))
    assert bool(starts) == chained


def test_no_chain_when_the_run_set_was_processed_or_is_being_processed(env, monkeypatch):
    _, _, mgr, starts, _ = env
    running = jobs.Job(uuid.uuid4().hex, jobs.KIND_BY_ID["after_run"], {"run_set": RUN_SET}, ["x"], datetime.now(UTC))
    mgr.jobs[running.job_id] = running
    _finish(mgr, _launch(mgr, "passed"))
    assert not starts
    running.status, running.exit_code, running.ended = "passed", 0, datetime.now(UTC)  # after the launch ended
    _finish(mgr, _launch(mgr, "passed", ended_ago_s=5))
    assert not starts
    # one that ran before this launch ended does not count; one that could not start does not either
    running.started = datetime.now(UTC) - timedelta(hours=1)
    failed_to_start = jobs.Job(uuid.uuid4().hex, jobs.KIND_BY_ID["after_run"], {"run_set": RUN_SET}, ["x"], datetime.now(UTC),
                               status="error")
    mgr.jobs[failed_to_start.job_id] = failed_to_start
    _finish(mgr, _launch(mgr, "passed", ended_ago_s=60))
    assert len(starts) == 1


def test_no_chain_while_another_run_holds_the_spend_lock_and_a_later_pass_catches_up(env, monkeypatch):
    _, _, mgr, starts, _ = env
    monkeypatch.setattr(ops, "_ps_runs", lambda: [datetime.now(UTC)])  # a run_set.py from a terminal
    launch = _launch(mgr, "passed")
    _finish(mgr, launch)
    assert not starts and not (autochain.claim_dir(mgr.settings) / f"{launch.job_id}.chain").exists()
    monkeypatch.setattr(ops, "_ps_runs", lambda: [])
    assert len(autochain.catch_up(mgr.settings, mgr)) == 1 and len(starts) == 1


def test_a_refused_start_leaves_no_claim_so_a_later_pass_can_try_again(env, monkeypatch):
    _, _, mgr, starts, _ = env

    def refuse(self, *a, **k):
        raise jobs.JobRefused("3 jobs are already running", status=409)

    real = jobs.Manager.start
    monkeypatch.setattr(jobs.Manager, "start", refuse)
    launch = _launch(mgr, "passed")
    _finish(mgr, launch)
    assert not (autochain.claim_dir(mgr.settings) / f"{launch.job_id}.chain").exists()
    monkeypatch.setattr(jobs.Manager, "start", real)
    # an after-run that ends lets the waiting launch through
    other = jobs.Job(uuid.uuid4().hex, jobs.KIND_BY_ID["after_run"], {"run_set": "v2-r1"}, ["x"],
                     datetime.now(UTC) - timedelta(hours=2), status="passed", exit_code=0, ended=datetime.now(UTC))
    mgr.jobs[other.job_id] = other
    _finish(mgr, other)
    assert [(k, p) for k, p, _ in starts] == [("after_run", {"run_set": RUN_SET})]


def test_a_restart_or_a_second_console_never_chains_twice(env, project_copy, monkeypatch):
    client, _root, mgr, starts, _ = env
    launch = _launch(mgr, "passed")
    _finish(mgr, launch)
    assert len(starts) == 1
    after_id = next(j for j in mgr.jobs.values() if j.kind.id == "after_run").job_id
    # A new console process over the same repository (a restart, or another server): its memory is
    # empty, ops.jobs lists the launch; its catch-up pass and its listener find the claim.
    _fake_ops_jobs(monkeypatch, [_row(launch)], [])
    again = create_app(client.app.state.settings).state.jobs
    assert autochain.catch_up(again.settings, again) == []
    again.jobs[launch.job_id] = launch
    _finish(again, launch)
    assert len(starts) == 1
    # Even without the claim file, ops.jobs shows the after-run that started after the launch ended.
    (autochain.claim_dir(mgr.settings) / f"{launch.job_id}.chain").unlink()
    _fake_ops_jobs(monkeypatch, [_row(launch)], [{"job_id": str(uuid.UUID(after_id)), "status": "running", "run_set": RUN_SET,
                                                  "started": datetime.now(UTC).strftime("%Y-%m-%d %H:%M:%S.000")}])
    third = create_app(client.app.state.settings).state.jobs
    assert autochain.catch_up(third.settings, third) == [] and len(starts) == 1


def test_a_launch_that_ended_while_no_console_ran_is_chained_on_start(env, monkeypatch):
    client, _root, _mgr, starts, audits = env
    gone = jobs.Job(uuid.uuid4().hex, jobs.KIND_BY_ID["launch"], {"run_set": RUN_SET}, ["x"],
                    datetime.now(UTC) - timedelta(hours=3), status="passed", exit_code=0, ended=datetime.now(UTC) - timedelta(hours=1),
                    actor="operator (console)")
    old = jobs.Job(uuid.uuid4().hex, jobs.KIND_BY_ID["launch"], {"run_set": "v2-r1"}, ["x"],
                   datetime.now(UTC) - timedelta(days=3), status="passed", exit_code=0, ended=datetime.now(UTC) - timedelta(days=2))
    _fake_ops_jobs(monkeypatch, [_row(gone), _row(old)], [])
    with TestClient(create_app(client.app.state.settings), base_url="http://127.0.0.1") as fresh:  # lifespan: reattach, catch-up
        new_mgr = fresh.app.state.jobs
        for _ in range(100):
            if starts:
                break
            time.sleep(0.02)
    assert [(k, p) for k, p, _ in starts] == [("after_run", {"run_set": RUN_SET})]  # not the one from two days ago
    assert audits[0][2]["after_launch"] == gone.job_id
    assert autochain.catch_up(new_mgr.settings, new_mgr) == [] and len(starts) == 1


def test_switched_off_in_settings_nothing_is_chained(env, monkeypatch):
    client, _root, mgr, starts, _ = env
    res = client.post("/api/ops/prefs", json={"auto_after_run": False})
    assert res.status_code == 200 and res.json()["auto_after_run"] is False
    assert client.get("/api/ops/prefs").json()["auto_after_run"] is False
    assert client.post("/api/ops/prefs", json={"auto_after_run": "no"}).status_code == 422
    launch = _launch(mgr, "passed")
    _finish(mgr, launch)
    _fake_ops_jobs(monkeypatch, [_row(launch)], [])
    assert autochain.catch_up(mgr.settings, mgr) == [] and not starts
    assert client.post("/api/ops/prefs", json={"auto_after_run": True}).json()["auto_after_run"] is True
    assert len(autochain.catch_up(mgr.settings, mgr)) == 1  # back on: the launch it skipped is processed


def test_quick_run_launches_are_left_to_the_run_page(env):
    _, _, mgr, starts, _ = env
    version = "smoke_quick_20261204_0900"
    (mgr.settings.configs / "runs" / f"{version}.yaml").write_text(
        f"version: {version}\nlog_dir: logs/{version}\ntasks: [eval_me]\narms: [control]\nmodels: [hy4_flash]\nepochs: 1\n"
        "seeds: {flag: 1, canary: 2, order: 3}\nmax_samples: 1\nmax_connections: 1\n")
    launch = _launch(mgr, "passed", run_set=version)
    quickrun.save_state(mgr.settings, {"version": version, "run_set": version, "launch_job_id": launch.job_id, "after_job_id": None,
                                       "created": datetime.now(UTC).isoformat()})
    assert autochain.maybe_chain(mgr.settings, mgr, launch.job_id, version, "passed", 0, launch.ended) is None
    quickrun.attach(mgr, mgr.settings)
    _finish(mgr, launch)
    assert len(starts) == 1  # quickrun's own chain, not a second one
    assert not (autochain.claim_dir(mgr.settings) / f"{launch.job_id}.chain").exists()
