"""The job runner: a whitelist, validated parameters, no shell, no paid run, one job per kind."""

from __future__ import annotations

import inspect
import sys
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from console.api import jobs
from console.api.app import create_app
from console.api.settings import ConsoleSettings
from core import ch, paths

PAID = ("scripts/run_set.py", "shake", "rung", "inspect", "eval")


def _context(**enums: list[str]) -> jobs.Context:
    ctx = jobs.Context(ConsoleSettings(repo_root=paths.REPO_ROOT, datasets={"live": "", "demo": "demo_"}))
    ctx.enums.update({"dataset": ["demo", "live"], "prefixed_dataset": ["demo"], "run_set": ["v1", "v2-r1"],
                      "log_dir": ["v1"], "evidence_dir": ["v1"], "version": ["v1", "v1"], "blind_set": ["tune_v1"]})
    ctx.enums.update(enums)
    return ctx


def _valid_params(kind: jobs.Kind, ctx: jobs.Context) -> dict[str, str]:
    out = {}
    for p in kind.params:
        if p.choices:
            out[p.name] = ctx.enums[p.choices][0]
        elif p.default:
            out[p.name] = p.default
        else:
            out[p.name] = {"blind_set_name": "tune_x", "seed": "7"}[p.name]
    return out


def test_the_whitelist_cannot_start_a_paid_run_or_a_shell():
    ctx = _context()
    assert {k.id for k in jobs.KINDS} >= {"test:all", "test:fast", "lint", "test:leakage", "test:import_graph", "ingest", "evidence",
                                          "labeler", "blind", "funnel:t0", "report", "check_run_set", "budget_check", "preflight",
                                          "demo:seed", "ch:apply", "awareness", "smoke", "reconcile"}
    for kind in jobs.KINDS:
        argv, env = kind.build(jobs.validate(kind, _valid_params(kind, ctx), ctx), ctx)
        assert argv[0] in (sys.executable, "make", "bash"), kind.id
        assert all(isinstance(a, str) for a in argv)
        joined = " ".join(argv)
        assert not any(word in argv for word in PAID) and "scripts/run_set.py" not in joined, kind.id
        if argv[0] == "make":
            assert argv[1] in ("test", "test-fast", "lint", "smoke"), kind.id  # never shake, rung or a launch target
        if argv[0] == "bash":
            assert argv[1:] == ["scripts/preflight.sh"]
        assert "OPENROUTER" not in " ".join(env) and all(isinstance(v, str) for v in env.values())
    budget = jobs.KIND_BY_ID["budget_check"]
    argv, _ = budget.build(jobs.validate(budget, {"dataset": "live", "run_set": "v2-r1"}, ctx), ctx)
    assert "--no-lock" in argv  # a report, never a launch clearance
    # the process is started without a shell, in its own session
    source = inspect.getsource(jobs.Manager.start)
    assert "shell=False" in source and "shell=True" not in inspect.getsource(jobs)


@pytest.mark.parametrize(("kind", "params"), [
    ("test:leakage", {"dataset": "live", "blind_set": "tune_v1; rm -rf /"}),
    ("test:leakage", {"dataset": "live", "blind_set": "$(id)"}),
    ("test:leakage", {"dataset": "live"}),
    ("ingest", {"log_dir": "../../etc"}),
    ("ingest", {"log_dir": "v1 --prefix prod_"}),
    ("check_run_set", {"dataset": "live", "run_set": "../../../etc/passwd"}),
    ("check_run_set", {"dataset": "nope", "run_set": "v1"}),
    ("blind", {"dataset": "demo", "version": "v1", "blind_set_name": "tune x", "seed": "1"}),
    ("blind", {"dataset": "demo", "version": "v1", "blind_set_name": "tune_x", "seed": "1; id"}),
    ("lint", {"extra": "--fix"}),
    ("test:fast", {"dataset": ["live"]}),
])
def test_parameters_are_validated_against_enumerations(kind: str, params: dict):
    with pytest.raises(jobs.JobRefused):
        jobs.validate(jobs.KIND_BY_ID[kind], params, _context())


def test_unknown_kinds_and_arbitrary_commands_are_refused(offline_client: TestClient):
    # Control's kinds (launch, wipe, ...) are refused here too: they start from /api/ops/run, which asks
    # for a wipe's confirmation.
    for kind in ("bash", "sh -c id", "make shake", "run_set", "scripts/run_set.py", "test:all; id", "", "launch", "wipe",
                 "colima:restart"):
        res = offline_client.post("/api/jobs", json={"kind": kind, "params": {}})
        assert res.status_code == 404, kind
    assert offline_client.post("/api/jobs", json={"kind": "lint", "params": {"x": "y"}}).status_code == 422
    kinds = offline_client.get("/api/jobs/kinds").json()
    assert "launch run set" in kinds["on_control"] and all(k["id"] in jobs.KIND_BY_ID for k in kinds["kinds"])
    assert not {k["id"] for k in kinds["kinds"]} & {k.id for k in jobs.OPS_KINDS}
    assert not any("run_set.py" in k["title"] or "shake" in k["title"] for k in kinds["kinds"])


@pytest.mark.clickhouse
def test_a_job_runs_streams_and_is_recorded(ch_dataset, tmp_path: Path):
    settings = ConsoleSettings(repo_root=paths.REPO_ROOT, datasets={"live": ch_dataset.prefix}, audit_prefix=ch_dataset.prefix,
                               web_dist=tmp_path / "dist")
    app = create_app(settings)
    app.state.jobs.log_dir = tmp_path / "jobs"
    client = TestClient(app, base_url="http://127.0.0.1")
    assert client.get("/api/status").json()["tests"]["known"] is False
    started = client.post("/api/jobs", json={"kind": "test:import_graph", "params": {}})
    assert started.status_code == 202, started.text
    job = started.json()
    assert job["status"] == "running" and job["argv"][:3] == ["python", "-m", "pytest"] and job["scope"] == "tests/unit/test_import_graph.py"
    # one job at a time per kind
    again = client.post("/api/jobs", json={"kind": "test:import_graph", "params": {}})
    assert again.status_code == 409 and "one at a time" in again.json()["detail"]
    deadline = time.time() + 120
    offset, lines = 0, []
    while time.time() < deadline:
        state = client.get(f"/api/jobs/{job['job_id']}", params={"offset": offset}).json()
        lines += state["lines"]
        offset = state["offset"] + len(state["lines"])
        if state["status"] != "running":
            break
        time.sleep(0.3)
    assert state["status"] == "passed" and state["exit_code"] == 0, "\n".join(lines[-20:])
    assert "passed" in state["summary"] and any("passed" in line for line in lines)
    assert (tmp_path / "jobs" / f"{job['job_id']}.log").read_text().startswith("$ python -m pytest tests/unit/test_import_graph.py")
    # history comes from ops.jobs; the status bar and the Integrity page read the same record
    history = client.get("/api/jobs").json()["jobs"]
    assert history[0]["job_id"] == job["job_id"] and history[0]["status"] == "passed"
    c = ch.client("analyst", ch_dataset.prefix)
    try:
        rows = c.query(f"SELECT status, exit_code, kind FROM {ch_dataset.ops}.jobs FINAL").result_rows
        audited = c.command(f"SELECT count() FROM {ch_dataset.ops}.audit_log WHERE action = 'job_start'")
    finally:
        c.close()
    assert rows == [("passed", 0, "test:import_graph")] and int(audited) == 1
    tests = client.get("/api/status").json()["tests"]
    assert tests["known"] and tests["passed"] is True and tests["scope"] == "tests/unit/test_import_graph.py"
    checks = {x["id"]: x for x in client.get("/api/integrity/checks").json()["checks"]}
    assert checks["import_graph"]["status"] == "pass" and checks["leakage"]["status"] == "unknown"
    # a fresh app (a restart) still knows the last result, from the ops database
    fresh = TestClient(create_app(settings), base_url="http://127.0.0.1")
    assert fresh.get("/api/status").json()["tests"]["passed"] is True
    stored = fresh.get(f"/api/jobs/{job['job_id']}").json()
    assert stored["status"] == "passed"


@pytest.mark.clickhouse
def test_launch_info_reports_and_does_not_launch(ch_dataset, tmp_path: Path):
    settings = ConsoleSettings(repo_root=paths.REPO_ROOT, datasets={"live": ch_dataset.prefix}, audit_prefix=ch_dataset.prefix,
                               web_dist=tmp_path / "dist")
    client = TestClient(create_app(settings), base_url="http://127.0.0.1")
    locks_before = sorted(p.name for p in paths.LOCKS.glob("*")) if paths.LOCKS.exists() else []
    info = client.get("/api/jobs/launch-info", params={"run_set": "v2-r1"}).json()
    assert info["command"] == "make rung N=1" and info["paid"] is True and "Control" in info["note"]
    assert "--require-approval" in info["check_command"]
    check = info["check"]
    assert check["planned_runs"] == 144 and check["ceiling_usd"] == 30 and check["within_budget"] is False  # 34.20 > 30
    assert "not approved" in check["approval_problem"] and check["exit_code"] != 0
    v1 = client.get("/api/jobs/launch-info", params={"run_set": "v1"}).json()
    assert v1["command"] == "make shake" and v1["check"]["within_budget"] is False  # 27.33 > 25 with the margin
    assert client.get("/api/jobs/launch-info", params={"run_set": "../v1"}).status_code == 404
    assert (sorted(p.name for p in paths.LOCKS.glob("*")) if paths.LOCKS.exists() else []) == locks_before  # no lock taken
    assert not client.app.state.jobs.jobs  # and nothing was started
