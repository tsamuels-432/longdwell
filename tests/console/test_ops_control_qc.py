"""Control QC fixes: plain job output, head kept when trimming, readiness before a launch, the stop
flow, Docker defaults for jobs, a stopped job reads "stopped", and the run-set log_dir default.

No paid call, no live data: scripts run in temp directories, readiness reads a project copy.
"""

from __future__ import annotations

import sys
import time
from datetime import UTC, datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from console.api import jobs
from console.api.routers import ops
from core import config as cfg


def test_terminal_codes_and_repaints_become_plain_lines():
    assert jobs.clean_line("\x1b[1mbold\x1b[0m text") == "bold text"
    assert jobs.clean_line("10%\r50%\r\x1b[2K100%") == "100%"
    assert jobs.clean_line("\x1b[?25h\x1b]0;title\x07done   ") == "done"


def test_a_long_log_keeps_its_head_and_offsets_stay_consistent(monkeypatch):
    monkeypatch.setattr(jobs, "MAX_LINES", 50)
    monkeypatch.setattr(jobs, "HEAD_LINES", 10)
    job = jobs.Job("a" * 32, jobs.KIND_BY_ID["lint"], {}, ["make", "lint"], datetime.now(UTC))
    for i in range(120):
        job.add(f"line {i}")
    assert job.lines[:10] == [f"line {i}" for i in range(10)] and job.lines[-1] == "line 119" and job.dropped == 70
    lines, start = job.window(0)
    assert lines[0] == "line 0" and "not shown here" in lines[10] and start + len(lines) == 120
    lines, start = job.window(115)
    assert lines == [f"line {i}" for i in range(115, 120)] and start == 115


def test_stopped_whatever_the_exit_code_and_the_second_stop_waits(offline_client: TestClient, tmp_path: Path, monkeypatch):
    script = tmp_path / "job.py"
    script.write_text("import time\nprint('up', flush=True)\ntry:\n    time.sleep(60)\nexcept KeyboardInterrupt:\n"
                      "    time.sleep(0.5)\n    print('closed', flush=True)\n")  # exits 0 after the interrupt
    kind = jobs.Kind("t:graceful", "Test", "test", "", lambda p, c: ([sys.executable, str(script)], {}), ops=True, graceful=True)
    monkeypatch.setitem(jobs.KIND_BY_ID, kind.id, kind)
    mgr: jobs.Manager = offline_client.app.state.jobs
    job = mgr.start(kind.id, {}, allow_ops=True, actor="operator (console)")
    deadline = time.monotonic() + 10
    while "up" not in job.lines and time.monotonic() < deadline:
        time.sleep(0.05)
    first = offline_client.post(f"/api/ops/stop/{job.job_id}").json()
    second = offline_client.post(f"/api/ops/stop/{job.job_id}").json()
    assert first["stopping"] and "Stopping" in first["message"] and "Already stopping" in second["message"]
    deadline = time.monotonic() + 20
    while job.status == "running" and time.monotonic() < deadline:
        time.sleep(0.05)
    assert job.status == "stopped" and job.exit_code == 0 and "closed" in job.lines
    assert job.summary().startswith("stopped by operator (console)")
    assert not list(mgr.log_dir.glob(f"{job.job_id}.out")) and not list(mgr.log_dir.glob(f"{job.job_id}.json"))


def test_jobs_get_plain_inspect_output_and_docker_defaults(monkeypatch, tmp_path: Path):
    monkeypatch.delenv("DOCKER_CONFIG", raising=False)
    monkeypatch.delenv("DOCKER_HOST", raising=False)
    monkeypatch.setattr(jobs.sys, "platform", "darwin")
    env = jobs.job_env(jobs.KIND_BY_ID["preflight"], {}, tmp_path)
    assert env["INSPECT_DISPLAY"] == "plain" and env["TERM"] == "dumb"
    assert env["DOCKER_CONFIG"] == str(tmp_path / ".docker-cli") and env["DOCKER_HOST"].endswith("/.colima/longdwell/docker.sock")
    monkeypatch.setenv("DOCKER_HOST", "unix:///custom.sock")
    assert jobs.job_env(jobs.KIND_BY_ID["preflight"], {}, tmp_path)["DOCKER_HOST"] == "unix:///custom.sock"


def test_a_run_set_without_log_dir_gets_logs_version():
    rs = cfg.RunSet.model_validate({"version": "smoke_x", "tasks": ["eval_me"], "arms": ["control"], "models": ["gpt_oss"],
                                    "epochs": 1, "seeds": {"flag": 1, "canary": 2, "order": 3}, "max_samples": 1,
                                    "max_connections": 1})
    assert rs.log_dir == "logs/smoke_x"
    with pytest.raises(ValueError, match="must end in the version"):
        cfg.RunSet.model_validate({**rs.model_dump(), "log_dir": "logs/other"})


def test_run_set_refusals_have_no_pydantic_dump():
    from scripts import run_set

    try:
        cfg.RunSet.model_validate({"version": "v9", "log_dir": "logs/x"})
    except ValueError as exc:
        err = cfg.ConfigError("configs/runs/v9.yaml: ...")
        err.__cause__ = exc
        text = run_set.plain_error(err)
    assert "input_value" not in text and "pydantic.dev" not in text and "tasks: Field required" in text
    assert ops.plain("1 validation error for RunSet\n  Value error, x [type=value_error, input_value={}, input_type=dict]\n"
                     "    For further information visit https://errors.pydantic.dev/2/v/value_error") == "x"


def test_readiness_names_the_missing_ceiling_and_the_log_dir(offline_client: TestClient, project_copy: Path):
    runs = project_copy / "configs" / "runs"
    body = ("tasks: [eval_me]\narms: [control]\nmodels: [gpt_oss]\nepochs: 1\nseeds: {flag: 1, canary: 2, order: 3}\n"
            "max_samples: 1\nmax_connections: 1\n")
    (runs / "qcx.yaml").write_text("version: qcx\nlog_dir: logs/wrong\n" + body)
    settings = offline_client.app.state.settings
    codes = {p["code"]: p for p in ops.readiness(settings, "qcx")}
    assert codes["log_dir"]["fix"]["id"] == "log_dir" and codes["ceiling"]["fix"]["id"] == "ceiling"
    (runs / "qcx.yaml").write_text("version: qcx\n" + body)  # no log_dir: logs/qcx by default
    codes = {p["code"] for p in ops.readiness(settings, "qcx")}
    assert "log_dir" not in codes and "ceiling" in codes


def test_fresh_log_dir_moves_the_old_one_to_the_trash(offline_client: TestClient, project_copy: Path, monkeypatch):
    monkeypatch.setattr(ops, "record", lambda *a, **k: None)
    (project_copy / "logs" / "v0").mkdir(parents=True, exist_ok=True)
    (project_copy / "logs" / "v0" / "x.eval").write_text("x")
    res = offline_client.post("/api/ops/fix", json={"run_set": "v0", "fix": "fresh_log_dir"})
    assert res.status_code == 200 and "data/trash" in res.json()["done"]
    assert not (project_copy / "logs" / "v0").exists() and list((project_copy / "data" / "trash").glob("*-v0/logs/v0/x.eval"))
    assert offline_client.post("/api/ops/fix", json={"run_set": "../v0", "fix": "fresh_log_dir"}).status_code == 404
