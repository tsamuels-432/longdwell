"""Control: the kinds it can start, the confirmations its router asks for, stopping a job, the
multi-step commands (console/api/opsrun.py) and the read-only state the page draws from.

Nothing here launches a paid run or touches the live dataset: starts are intercepted, the stop test
runs a throwaway script, and the wipe runs against a throwaway ClickHouse prefix and a temp directory.
"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from console.api import jobs, opsrun
from console.api.routers import ops
from console.api.settings import ConsoleSettings
from core import ch, paths


def _ctx() -> jobs.Context:
    return jobs.build_context(ConsoleSettings(repo_root=paths.REPO_ROOT, datasets={"live": "toffline_", "demo": "tdemo_", "smoke": "tsmoke_"}))


def test_control_kinds_build_fixed_commands():
    ctx = _ctx()
    build = lambda kind, params: jobs.KIND_BY_ID[kind].build(jobs.validate(jobs.KIND_BY_ID[kind], params, ctx), ctx)[0]  # noqa: E731
    assert build("launch", {"run_set": "v1"}) == [sys.executable, "scripts/run_set.py", "configs/runs/v1.yaml"]  # no --mock: the real launch
    assert build("probe", {})[1:] == ["scripts/reasoning_probe.py"]
    assert build("probe", {"models": "gpt_oss,ds_pro"})[1:] == ["scripts/reasoning_probe.py", "--models", "gpt_oss,ds_pro"]
    assert build("after_run", {"run_set": "v1"})[1:] == ["-m", "console.api.opsrun", "after-run", "--run-set", "v1"]
    assert build("wipe", {"dataset": "demo", "files": "yes"})[3:] == ["wipe", "--dataset", "demo", "--prefix", "tdemo_", "--files"]
    assert build("wipe", {"dataset": "smoke"})[3:] == ["wipe", "--dataset", "smoke", "--prefix", "tsmoke_"]
    assert build("reingest", {"dataset": "live"})[3:] == ["reingest", "--dataset", "live", "--prefix", "toffline_"]
    assert build("containers:cleanup", {})[1:] == ["-m", "console.api.opsrun", "cleanup-containers"]
    assert build("containers:cleanup", {"before": "2026-12-01T20:00:00Z"})[3:] == ["cleanup-containers", "--before", "2026-12-01T20:00:00Z"]
    assert build("colima:restart", {})[1:] == ["-m", "console.api.opsrun", "colima-restart"]
    for kind, params in (("launch", {"run_set": "_smoke"}), ("launch", {"run_set": "../v1"}), ("launch", {}),
                         ("probe", {"models": "a b"}), ("probe", {"models": "a;id"}), ("wipe", {"dataset": "prod"}),
                         ("wipe", {"dataset": "demo", "files": "maybe"}), ("reingest", {"dataset": "demo", "x": "y"}),
                         ("containers:cleanup", {"before": "yesterday; rm"})):
        with pytest.raises(jobs.JobRefused):
            jobs.validate(jobs.KIND_BY_ID[kind], params, ctx)
    # the zero-spend list is untouched, and the two lists do not overlap
    assert not {k.id for k in jobs.KINDS} & {k.id for k in jobs.OPS_KINDS}
    assert all(k.ops for k in jobs.OPS_KINDS) and not any(k.ops or k.paid for k in jobs.KINDS)
    assert {"ch:up", "ch:down", "colima:restart", "containers:cleanup", "wipe", "probe"} <= jobs.TRUTH_FREE_KINDS
    assert not {"launch", "after_run", "reingest"} & jobs.TRUTH_FREE_KINDS  # their output can show arm and model


class _Started(Exception):
    pass


@pytest.fixture()
def starts(offline_client: TestClient, monkeypatch):
    """Intercept Manager.start: record what would be started, start nothing."""
    calls: list[tuple[str, dict, bool, str]] = []

    def fake(self, kind_id, raw_params, before_start=None, *, allow_ops=False, actor=""):
        calls.append((kind_id, dict(raw_params), allow_ops, actor))
        raise jobs.JobRefused("intercepted by the test", status=418)

    monkeypatch.setattr(jobs.Manager, "start", fake)
    return calls


def test_run_maps_actions_to_kinds_and_a_wipe_needs_the_name_typed(offline_client: TestClient, starts):
    post = lambda body: offline_client.post("/api/ops/run", json=body)  # noqa: E731
    assert post({"action": "rm -rf", "params": {}}).status_code == 404
    assert post({"action": "launch", "params": {"run_set": "v1"}, "shell": "id"}).status_code == 422 and not starts
    for confirm in ("", "live", "Demo", "yes"):
        res = post({"action": "wipe", "params": {"dataset": "demo"}, "confirm": confirm})
        assert res.status_code == 422 and "type its name" in res.json()["detail"]
    assert not starts
    assert post({"action": "wipe", "params": {"dataset": "demo", "files": "yes"}, "confirm": "demo"}).status_code == 418
    assert post({"action": "launch", "params": {"run_set": "v1"}}).status_code == 418  # one button, no confirmation
    assert post({"action": "reseed_demo"}).status_code == 418 and post({"action": "ch_up"}).status_code == 418
    assert starts == [("wipe", {"dataset": "demo", "files": "yes"}, True, "operator (console)"), ("launch", {"run_set": "v1"}, True, "operator (console)"),
                      ("demo:seed", {}, True, "operator (console)"), ("ch:up", {}, True, "operator (console)")]


def test_control_kinds_do_not_start_from_the_jobs_route(offline_client: TestClient):
    for kind in ("launch", "wipe", "probe", "ch:down", "colima:restart"):
        res = offline_client.post("/api/jobs", json={"kind": kind, "params": {"run_set": "v1", "dataset": "demo"}})
        assert res.status_code == 404, kind
    assert not offline_client.app.state.jobs.jobs


def _script_kind(tmp_path: Path, body: str, **flags) -> jobs.Kind:
    script = tmp_path / "job.py"
    script.write_text(body)
    return jobs.Kind("t:script", "Test", "test script", "", lambda p, c: ([sys.executable, str(script)], {}), **flags)


def _wait(job: jobs.Job, seconds: float = 20.0) -> None:
    deadline = time.monotonic() + seconds
    while job.status == "running" and time.monotonic() < deadline:
        time.sleep(0.05)


def _until(job: jobs.Job, text: str) -> None:
    deadline = time.monotonic() + 10
    while text not in "\n".join(job.lines) and time.monotonic() < deadline:
        time.sleep(0.05)
    assert text in "\n".join(job.lines)


def test_stop_interrupts_a_graceful_job_so_it_can_clean_up(offline_client: TestClient, tmp_path: Path, monkeypatch):
    kind = _script_kind(tmp_path, "import time\nprint('up', flush=True)\ntry:\n    time.sleep(60)\nexcept KeyboardInterrupt:\n"
                                  "    print('cleaned up', flush=True)\n    raise SystemExit(130)\n", ops=True, graceful=True)
    monkeypatch.setitem(jobs.KIND_BY_ID, kind.id, kind)
    mgr: jobs.Manager = offline_client.app.state.jobs
    job = mgr.start(kind.id, {}, allow_ops=True, actor="operator (console)")
    _until(job, "up")
    res = offline_client.post(f"/api/ops/stop/{job.job_id}")
    assert res.status_code == 200
    _wait(job)
    assert job.status == "stopped" and "cleaned up" in job.lines and job.exit_code == 130
    assert offline_client.post("/api/ops/stop/" + "0" * 32).status_code == 404


def test_stop_escalates_when_a_job_ignores_the_request(offline_client: TestClient, tmp_path: Path, monkeypatch):
    kind = _script_kind(tmp_path, "import signal, time\nsignal.signal(signal.SIGINT, signal.SIG_IGN)\n"
                                  "signal.signal(signal.SIGTERM, signal.SIG_IGN)\nprint('up', flush=True)\ntime.sleep(60)\n",
                        ops=True, graceful=True)
    monkeypatch.setitem(jobs.KIND_BY_ID, kind.id, kind)
    monkeypatch.setattr(jobs, "GRACE_INT_S", 0.3)
    monkeypatch.setattr(jobs, "GRACE_TERM_S", 0.3)
    mgr: jobs.Manager = offline_client.app.state.jobs
    job = mgr.start(kind.id, {}, allow_ops=True)
    _until(job, "up")
    mgr.cancel(job.job_id)
    _wait(job)
    assert job.status == "stopped" and job.exit_code == -9  # killed, after the interrupt and the terminate were ignored


def test_a_stopped_paid_job_has_the_spend_lock_released(offline_client: TestClient, tmp_path: Path, monkeypatch):
    kind = _script_kind(tmp_path, "import time\nprint('up', flush=True)\ntime.sleep(60)\n", ops=True, paid=True)
    monkeypatch.setitem(jobs.KIND_BY_ID, kind.id, kind)
    released: list[bool] = []
    monkeypatch.setattr(jobs.Manager, "_release_lock", lambda self: released.append(True) or "[console] spend lock: released")
    mgr: jobs.Manager = offline_client.app.state.jobs
    job = mgr.start(kind.id, {}, allow_ops=True)
    _until(job, "up")
    # one paid job at a time, and no container clean-up under a run
    with pytest.raises(jobs.JobRefused, match="paid job is already running"):
        mgr.start("launch", {"run_set": "v1"}, allow_ops=True)
    res = offline_client.post("/api/ops/run", json={"action": "cleanup_containers"})
    assert res.status_code == 409 and "Stop it first" in res.json()["detail"]
    mgr.cancel(job.job_id)
    _wait(job)
    assert job.status == "stopped" and released == [True] and "[console] spend lock: released" in job.lines


def test_dataset_dirs_and_the_state_the_page_draws_from(offline_client: TestClient, project_copy: Path):
    for rel in ("logs/v0", "logs/_smoke", "logs/_bench_1", "evidence/v0", "evidence/_smoke_hack", "data/demo/evidence"):
        (project_copy / rel).mkdir(parents=True)
    (project_copy / "logs" / "results.json").write_text("{}")
    rel = lambda d: [str(p.relative_to(project_copy)) for p in opsrun.dataset_dirs(d, project_copy)]  # noqa: E731
    assert rel("live") == ["logs/v0", "evidence/v0"]
    assert rel("smoke") == ["logs/_smoke", "evidence/_smoke_hack"]  # never the benchmark directories
    assert rel("demo") == ["data/demo/evidence"]
    state = offline_client.get("/api/ops/state").json()  # ClickHouse is unreachable here: the page still loads
    names = [r["name"] for r in state["run_sets"]]
    assert "v1" in names and "v2-r1" in names and not [n for n in names if n.startswith("_")]
    assert next(r for r in state["run_sets"] if r["name"] == "v0")["has_logs"] is True
    assert state["you"] == "operator" and state["running"] == [] and [d["name"] for d in state["datasets"]] == ["live", "demo"]
    assert offline_client.get("/api/ops/launch-info", params={"run_set": "_smoke"}).status_code == 404
    assert offline_client.get("/api/ops/progress/" + "0" * 32).status_code == 404
    assert ops.count_done(project_copy / "logs" / "v0", 0.0) == 0 and ops.count_done(project_copy / "nope", 0.0) == 0


def test_after_run_stops_at_the_first_failing_step(tmp_path: Path, monkeypatch, capsys):
    (tmp_path / "configs" / "runs").mkdir(parents=True)
    (tmp_path / "configs" / "runs" / "vx.yaml").write_text("version: vx-1\n")
    assert opsrun.after_run("vx", tmp_path) == 1 and "nothing to ingest" in capsys.readouterr().out
    (tmp_path / "logs" / "vx-1").mkdir(parents=True)
    (tmp_path / "evidence" / "vx-1").mkdir(parents=True)
    ran: list[list[str]] = []
    codes = {"pipeline.evidence": 3}
    monkeypatch.setattr(opsrun, "step", lambda argv, root: ran.append(argv) or next((c for k, c in codes.items() if k in argv), 0))
    assert opsrun.after_run("vx", tmp_path) == 3
    assert [a[2] if a[1] == "-m" else a[1] for a in ran] == ["pipeline.ingest", "pipeline.evidence"]
    ran.clear()
    codes.clear()
    codes["scripts/check_run_set.py"] = 1
    assert opsrun.after_run("vx", tmp_path) == 1
    order = [a[2] if a[1] == "-m" else a[1] for a in ran]
    # the checks failed, but the runs are ingested, so the spend lock is still released
    assert order == ["pipeline.ingest", "pipeline.evidence", "harness.labeler", "scripts/check_run_set.py", "scripts/budget_check.py"]
    assert ran[0][3:] == ["--log-dir", "logs/vx-1", "--version", "vx-1"] and ran[-1][-1] == "--release"


@pytest.mark.clickhouse
def test_wipe_drops_the_rows_reapplies_the_schema_and_moves_the_files(ch_dataset, tmp_path: Path, capsys):
    names: ch.Dbs = ch_dataset
    admin = ch.client("admin")
    try:
        admin.command(f"INSERT INTO {names.ops}.audit_log (actor, action, target, detail) VALUES ('t', 'before_wipe', 'x', '{{}}')")
        assert admin.query(f"SELECT count() FROM {names.ops}.audit_log").result_rows[0][0] == 1
        (tmp_path / "data" / "demo" / "evidence" / "run1").mkdir(parents=True)
        (tmp_path / "data" / "demo" / "evidence" / "run1" / "manifest.json").write_text(json.dumps({"k": 1}))
        assert opsrun.wipe("demo", names.prefix, True, tmp_path) == 0
        # a prefixed dataset is dropped whole and recreated empty
        assert admin.query(f"SELECT count() FROM {names.ops}.audit_log").result_rows[0][0] == 0
        assert admin.query(f"SELECT count() FROM {names.raw}.runs").result_rows[0][0] == 0
    finally:
        admin.close()
    assert not (tmp_path / "data" / "demo" / "evidence").exists()
    moved = list((tmp_path / "data" / "trash").glob("*-demo/data/demo/evidence/run1/manifest.json"))
    assert len(moved) == 1 and json.loads(moved[0].read_text()) == {"k": 1}  # moved, not erased
    assert "wipe of demo: ok" in capsys.readouterr().out
