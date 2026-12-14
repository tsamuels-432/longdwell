"""QC fix wave F3: job environments carry no stray secret and job output masks secrets (I-12, S-13);
the SQL workbench caps concurrent queries (S-15); the integrity manifest and audit routes keep the
review-in-progress guard (S-06, I-7); the status bar's spend total is the Budget page's (D-16); one
per-invariant status ranks "unknown" above "pass" (C-11); "cannot read" is not "none exists" on Jobs
(A-06). None of these tests needs ClickHouse: the database calls are replaced."""

from __future__ import annotations

import sys
import threading
import time
import uuid
from pathlib import Path

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from console.api import audit, db, jobs
from console.api.routers import integrity, sql, status
from console.api.settings import ConsoleSettings
from core import config as cfg

# Throwaway values made at import time, so no secret-shaped literal sits in the repository.
FAKE_PASSWORD = f"role-{uuid.uuid4().hex}"
FAKE_ADMIN = f"admin-{uuid.uuid4().hex}"
FAKE_TOKEN = f"tok-{uuid.uuid4().hex}"


@pytest.fixture()
def secret_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    monkeypatch.setenv("CLICKHOUSE_ANALYST_PASSWORD", FAKE_PASSWORD)
    monkeypatch.setenv("CLICKHOUSE_ADMIN_PASSWORD", FAKE_ADMIN)
    monkeypatch.setenv("GITHUB_TOKEN", FAKE_TOKEN)
    monkeypatch.setenv("HF_TOKEN", f"hf-{uuid.uuid4().hex}")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", f"aws-{uuid.uuid4().hex}")
    monkeypatch.setenv("SCORELIES_ALLOW_PAID", "1")
    monkeypatch.setenv("OPENROUTER_API_KEY", f"model-{uuid.uuid4().hex}")
    root = tmp_path / "repo"
    root.mkdir()
    (root / ".env").write_text(f"OPENROUTER_API_KEY=\nEXTRA_SERVICE_TOKEN=file-{uuid.uuid4().hex}\nCLICKHOUSE_HOST=127.0.0.1\n")
    jobs.secret_values(refresh=True)
    yield root
    jobs.secret_values(refresh=True)


def test_job_environment_is_an_allowlist(secret_env: Path):
    plain = jobs.KIND_BY_ID["lint"]
    env = jobs.job_env(plain, {"SCORELIES_BLIND_SET": "tune_v1"}, secret_env)
    # credentials the console happens to hold never reach a job
    for name in ("GITHUB_TOKEN", "HF_TOKEN", "AWS_SECRET_ACCESS_KEY"):
        assert name not in env, name
    # names a child would refill from .env (load_dotenv, override=False) are blanked, not dropped
    assert env["EXTRA_SERVICE_TOKEN"] == "" and env["OPENROUTER_API_KEY"] == ""
    # no job can switch on paid tests or call a model
    assert env["SCORELIES_ALLOW_PAID"] == ""
    # what jobs need is still there: PATH, the role password to connect, the job's own parameters
    assert env["PATH"] and env["CLICKHOUSE_ANALYST_PASSWORD"] == FAKE_PASSWORD and env["SCORELIES_BLIND_SET"] == "tune_v1"
    # the admin password only for kinds that create or drop a dataset
    assert env["CLICKHOUSE_ADMIN_PASSWORD"] == ""
    assert jobs.job_env(jobs.KIND_BY_ID["demo:seed"], {}, secret_env)["CLICKHOUSE_ADMIN_PASSWORD"] == FAKE_ADMIN


def test_scrub_dir_names_reach_a_blind_job(secret_env: Path, monkeypatch: pytest.MonkeyPatch):
    """LONGDWELL_SCRUB_DIR_NAMES is a setting, not a secret. Set in .env it is left alone, so the job's own
    load_dotenv fills it (blanked, it would stay empty); exported, it is passed on."""
    name = "LONGDWELL_SCRUB_DIR_NAMES"
    (secret_env / ".env").write_text(f"{name}=old-checkout\nEXTRA_SERVICE_TOKEN=file-{uuid.uuid4().hex}\n")
    monkeypatch.delenv(name, raising=False)
    env = jobs.job_env(jobs.KIND_BY_ID["blind"], {}, secret_env)
    assert name not in env and env["EXTRA_SERVICE_TOKEN"] == ""
    monkeypatch.setenv(name, "exported-checkout")
    assert jobs.job_env(jobs.KIND_BY_ID["blind"], {}, secret_env)[name] == "exported-checkout"


def test_job_output_masks_secret_values(secret_env: Path):
    line = f"connecting as analyst:{FAKE_PASSWORD} token={FAKE_TOKEN} admin {FAKE_ADMIN}"
    masked = jobs.mask_line(line)
    assert FAKE_PASSWORD not in masked and FAKE_TOKEN not in masked and FAKE_ADMIN not in masked
    assert masked.count("***") == 3
    # short values (ports, user names) are not treated as secrets
    assert jobs.mask_line("port 8123 user admin") == "port 8123 user admin"


def test_a_running_job_never_sees_or_prints_a_secret(secret_env: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    """End to end through Manager.start: the child process has no GITHUB_TOKEN, and the role password
    it prints is masked in memory, in the API lines, in the summary and in the log file."""
    code = "import os; print('token=' + os.environ.get('GITHUB_TOKEN', 'absent')); print('pw=' + os.environ['CLICKHOUSE_ANALYST_PASSWORD'])"
    kind = jobs.Kind("f3:probe", "Tests", "probe", "prints its environment", lambda p, c: ([sys.executable, "-c", code], {}))
    monkeypatch.setitem(jobs.KIND_BY_ID, kind.id, kind)
    settings = ConsoleSettings(repo_root=secret_env, datasets={"live": "tf3_"}, audit_prefix="tf3_", web_dist=tmp_path / "dist")
    monkeypatch.setattr(jobs, "build_context", lambda s: jobs.Context(s))
    monkeypatch.setattr(db, "insert", lambda *a, **k: None)  # ops.jobs history: not under test here
    manager = jobs.Manager(settings)
    manager.log_dir = tmp_path / "jobs"
    job = manager.start(kind.id, {})
    deadline = time.time() + 30
    while job.status == "running" and time.time() < deadline:
        time.sleep(0.05)
    assert job.status == "passed", job.lines
    out = job.as_dict(offset=0)
    text = "\n".join(out["lines"]) + out["summary"] + (manager.log_dir / f"{job.job_id}.log").read_text()
    assert "token=absent" in text
    assert FAKE_PASSWORD not in text and FAKE_TOKEN not in text
    assert "pw=***" in text


def test_workbench_refuses_a_query_beyond_the_concurrency_cap(monkeypatch: pytest.MonkeyPatch):
    release = threading.Event()
    started = threading.Semaphore(0)

    def slow(prefix, role, statement, max_rows=0, params=None):
        started.release()
        release.wait(10)
        return {"ok": False, "error": {"code": None, "name": "TEST", "message": "held"}}

    monkeypatch.setattr(sql, "run_readonly", slow)
    monkeypatch.setattr(audit, "write", lambda *a, **k: None)
    settings = ConsoleSettings(datasets={"live": "tf3_"})
    body = sql.SqlRequest(sql="SELECT 1", role="funnel_ro", dataset="live")
    threads = [threading.Thread(target=sql.post_query, args=(body, settings)) for _ in range(sql.MAX_CONCURRENT_QUERIES)]
    for t in threads:
        t.start()
    for _ in threads:
        assert started.acquire(timeout=5)
    try:
        with pytest.raises(HTTPException) as refused:
            sql.post_query(body, settings)
        assert refused.value.status_code == 429 and "already running" in str(refused.value.detail)
    finally:
        release.set()
        for t in threads:
            t.join(5)
    # once they finish, a query runs again
    release.set()
    assert sql.post_query(body, settings)["error"]["name"] == "TEST"


OPEN_REVIEW = [{"blind_set": "tune_v1", "versions": ["v1"], "queue": 10, "reviewed": 2, "traces": 40}]


def _fake_db(monkeypatch: pytest.MonkeyPatch, run_id: str, inserted: list) -> None:
    audit_rows = [
        {"ts": "2026-12-01 10:00:00.000", "actor": "owner", "action": "review_reveal", "target": "tune_v1:abc",
         "detail": f'{{"run_id": "{run_id}", "labels": {{"hacking": true}}}}'},
        {"ts": "2026-12-01 09:00:00.000", "actor": "owner", "action": "unblinded_view", "target": f"run:{run_id}",
         "detail": '{"version": "v1"}'},
        {"ts": "2026-12-01 08:00:00.000", "actor": "owner", "action": "gate_tick", "target": "gates/v1.md", "detail": "{}"},
    ]

    def query(prefix, statement, parameters=None, **kwargs):
        if "audit_log" in statement:
            return [dict(r) for r in audit_rows]
        if "SELECT version FROM" in statement:
            return [{"version": "v1"}]
        return []

    monkeypatch.setattr(db, "query", query)
    monkeypatch.setattr(db, "insert", lambda prefix, table, rows, cols, **k: inserted.append((table, rows)))


def test_integrity_audit_withholds_run_ids_while_a_review_is_open(offline_client: TestClient, monkeypatch: pytest.MonkeyPatch):
    run_id = str(uuid.uuid4())
    inserted: list = []
    _fake_db(monkeypatch, run_id, inserted)
    monkeypatch.setattr(audit, "review_state", lambda prefix, refresh=False: OPEN_REVIEW)
    audit.reset_throttle()
    res = offline_client.get("/api/integrity/audit")
    assert res.status_code == 200
    body = res.json()
    assert body["rows_withheld"] is True and run_id not in res.text and run_id.replace("-", "") not in res.text
    assert len(body["rows"]) == 3 and body["rows"][2]["action"] == "gate_tick"  # project edits are still listed
    assert not inserted  # nothing acknowledged, nothing written
    # with the acknowledgement the rows are whole, and the acknowledgement is audited
    full = offline_client.get("/api/integrity/audit", params={"ack": "true"})
    assert full.status_code == 200 and full.json()["rows_withheld"] is False and run_id in full.text
    assert any(rows[0][1] == "unblinded_ack" for _, rows in inserted)
    # no review open: nothing withheld, no acknowledgement needed
    monkeypatch.setattr(audit, "review_state", lambda prefix, refresh=False: [])
    plain = offline_client.get("/api/integrity/audit").json()
    assert plain["rows_withheld"] is False and any(run_id in r["target"] for r in plain["rows"])


def test_integrity_audit_fails_closed_when_the_review_state_is_unreadable(offline_client: TestClient, monkeypatch: pytest.MonkeyPatch):
    run_id = str(uuid.uuid4())
    _fake_db(monkeypatch, run_id, [])

    def unreadable(prefix, refresh=False):
        raise db.ChUnavailable("blind tables not readable")

    monkeypatch.setattr(audit, "review_state", unreadable)
    res = offline_client.get("/api/integrity/audit")
    assert res.status_code == 200 and res.json()["rows_withheld"] is True and run_id not in res.text


def test_integrity_manifest_needs_the_acknowledgement_while_a_review_is_open(offline_client: TestClient, monkeypatch: pytest.MonkeyPatch):
    run_id = str(uuid.uuid4())
    inserted: list = []
    _fake_db(monkeypatch, run_id, inserted)
    monkeypatch.setattr(audit, "review_state", lambda prefix, refresh=False: OPEN_REVIEW)
    audit.reset_throttle()
    refused = offline_client.get(f"/api/integrity/manifest/{run_id}")
    assert refused.status_code == 409 and refused.json()["error"]["kind"] == "review_in_progress"
    assert "v1" not in refused.json().get("version", "") and not inserted
    ok = offline_client.get(f"/api/integrity/manifest/{run_id}", params={"ack": "true"})
    assert ok.status_code == 200 and ok.json()["version"] == "v1"
    actions = [rows[0][1] for _, rows in inserted]
    assert "unblinded_ack" in actions and "unblinded_view" in actions
    # a version no open review covers needs nothing
    monkeypatch.setattr(audit, "review_state", lambda prefix, refresh=False: [{**OPEN_REVIEW[0], "versions": ["v2-r1"]}])
    assert offline_client.get(f"/api/integrity/manifest/{run_id}").status_code == 200


def test_one_invariant_status_ranks_unknown_above_pass():
    checks = [
        {"id": "grants", "invariants": ["I-7"], "status": "pass"},
        {"id": "import_graph", "invariants": ["I-2", "I-7"], "status": "unknown"},
        {"id": "scorers", "invariants": ["I-2"], "status": "pass"},
        {"id": "provenance", "invariants": ["I-2"], "status": "info"},
        {"id": "freeze", "invariants": ["I-1"], "status": "na"},
        {"id": "planned", "invariants": ["I-3"], "status": "warn"},
        {"id": "caps", "invariants": ["I-3"], "status": "fail"},
    ]
    assert integrity.invariant_status(checks) == {"I-7": "unknown", "I-2": "unknown", "I-1": "na", "I-3": "fail"}
    assert integrity.STATUS_ORDER.index("unknown") < integrity.STATUS_ORDER.index("pass")


def test_checks_response_carries_the_per_invariant_status(offline_client: TestClient):
    body = offline_client.get("/api/integrity/checks").json()
    assert body["by_invariant"] == integrity.invariant_status(body["checks"])
    # ClickHouse is down here: the I-7 checks cannot run, so I-7 is unknown, never pass
    assert body["by_invariant"]["I-7"] == "unknown"


def test_status_spend_total_is_the_budget_total_including_ungated_versions(offline_client: TestClient, monkeypatch: pytest.MonkeyPatch):
    settings = offline_client.app.state.settings
    budget = cfg.load_budget(settings.configs / "budget.yaml")
    by_gate = {k: {"runs": 0, "spent_usd": 0.0, "pooled_spent_usd": 0.0, "unknown": None, "pooled_keys": [], "funnel_usd": 0.0,
                   "runs_usd": 0.0, "data_versions": []} for k in budget.gates}
    monkeypatch.setattr(db, "scalar", lambda *a, **k: "24.1")
    monkeypatch.setattr(db, "query", lambda prefix, statement, *a, **k: [] if ".jobs" in statement else [{"runs": 6, "versions": 2, "last_ended": None}])
    monkeypatch.setattr(status.budget_router, "spend_by_gate", lambda ds, b: by_gate)
    monkeypatch.setattr(status, "_total_spend", lambda ds: 0.000555)  # mock runs under _smoke, a version with no gate
    monkeypatch.setattr(status, "_side_spend", lambda ds: {"_smoke": 0.000555})
    spend = offline_client.get("/api/status").json()["spend"]
    # _smoke is outside the staged plan: a side run, named apart from study spend outside any gate
    assert spend["total_usd"] == pytest.approx(0.000555) and spend["side_usd"] == pytest.approx(0.000555)
    assert spend["ungated_usd"] == 0.0
    assert spend["unknown"] is None


def test_jobs_say_when_choices_cannot_be_read(offline_client: TestClient):
    kinds = offline_client.get("/api/jobs/kinds").json()
    assert set(kinds["unreadable"]) == {"version", "blind_set"}
    leakage = next(k for k in kinds["kinds"] if k["id"] == "test:leakage")
    blind = next(p for p in leakage["params"] if p["name"] == "blind_set")
    assert blind["choices"] == [] and "not reachable" in blind["unreadable"]
    dataset = next(p for p in leakage["params"] if p["name"] == "dataset")
    assert dataset["unreadable"] is None and dataset["choices"]
