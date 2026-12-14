"""Config, invariants, the estimator, the offline behaviour and the demo seeder's own rules."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from console.api import estimate
from console.api.routers import integrity
from console.demo import seed
from core import config as cfg
from core import paths


def test_clickhouse_down_is_a_structured_503_not_a_crash(offline_client: TestClient):
    status = offline_client.get("/api/status")
    assert status.status_code == 200
    body = status.json()
    assert body["clickhouse"]["reachable"] is False and body["clickhouse"]["error"]
    assert body["project"]["version"] and body["data"] is None and body["spend"] is None
    for url in ("/api/runs/versions", "/api/runs?limit=5", "/api/runs/matrix?version=v1", "/api/budget", "/api/sql/schema",
                "/api/integrity/grants", "/api/integrity/audit"):
        res = offline_client.get(url)
        assert res.status_code == 503, url
        assert res.json()["error"]["kind"] == "clickhouse_unreachable"
    # the workbench fails closed for the unblinded roles (whether a review is open cannot be known) ...
    refused = offline_client.post("/api/sql/query", json={"sql": "SELECT 1"})
    assert refused.status_code == 503 and refused.json()["error"]["kind"] == "clickhouse_unreachable"
    # ... and reports the outage as a result for the blind role, which needs no acknowledgement
    sql = offline_client.post("/api/sql/query", json={"sql": "SELECT 1", "role": "funnel_ro"}).json()
    assert sql["ok"] is False and sql["error"]["name"] == "UNREACHABLE"
    checks = {c["id"]: c for c in offline_client.get("/api/integrity/checks").json()["checks"]}
    assert checks["grants"]["status"] == "unknown" and checks["secrets"]["status"] in ("pass", "unknown")
    assert offline_client.get("/api/does-not-exist").status_code == 404
    assert offline_client.get("/api/runs?dataset=nope").status_code == 400


def test_config_reports_each_file_and_resolves_run_sets(offline_client: TestClient, project_copy: Path):
    body = offline_client.get("/api/config").json()
    assert body["valid"] and set(body["files"]) == {"models", "arms", "limits", "budget", "prices"}
    run_sets = {r["name"]: r for r in body["run_sets"]}
    v1 = run_sets["v1"]
    assert v1["valid"] and v1["n_runs"] == 72 and v1["n_cells"] == 72 and len(v1["sha256"]) == 64
    assert v1["sha256"] == cfg.load_run_set(paths.RUN_SETS / "v1.yaml").sha256()
    assert run_sets["v2-r3"]["epoch_indices"] == [2, 3] and run_sets["v2-r3"]["n_runs"] == 288
    assert run_sets["v2-r10"]["ceiling_usd"] == 290 and run_sets["v2-r10"]["pooled_versions"] == ["v2-r1", "v2-r3", "v2-r5", "v2-r10"]
    assert v1["limits"]["ds_pro"] == v1["limits"]["gpt_oss"]  # caps come from one place (I-5)
    # an invalid file is reported, the others still load
    (project_copy / "configs" / "limits.yaml").write_text("default: {message_limit: 80}\nper_arm: {control: 1}\n")
    broken = offline_client.get("/api/config").json()
    assert broken["valid"] is False and broken["files"]["limits"]["valid"] is False and broken["files"]["limits"]["error"]
    assert broken["files"]["models"]["valid"] is True


def test_seventeen_invariants_each_with_enforcement(offline_client: TestClient):
    body = offline_client.get("/api/integrity/invariants").json()
    assert [i["id"] for i in body["invariants"]] == [f"I-{n}" for n in range(1, 18)]
    for inv in body["invariants"]:
        assert inv["title"] and inv["group"]
        assert inv["tests"] or inv["other"], f"{inv['id']} has no enforcement listed"
    by_id = {i["id"]: i for i in body["invariants"]}
    assert "tests/leakage/test_grants.py" in {t["file"] for t in by_id["I-7"]["tests"]}
    assert "tests/integration/test_caps_identical.py" in {t["file"] for t in by_id["I-5"]["tests"]}
    # whether each test file exists yet is read from the repository the app points at
    real = integrity.parse_tests(integrity.INVARIANTS_DOC.read_text(), paths.REPO_ROOT)
    assert next(t for t in real if t["file"] == "tests/leakage/test_grants.py")["exists"] is True
    assert len(real) == len(body["tests"]) >= 23


def test_secrets_check_returns_names_only(project_copy: Path):
    from console.api.settings import ConsoleSettings

    (project_copy / ".env").write_text("OPENROUTER_API_KEY=sk-live-do-not-leak\nCLICKHOUSE_HOST=127.0.0.1\n")  # pragma: allowlist secret
    (project_copy / ".env.example").write_text("OPENROUTER_API_KEY=sk-oops-filled\nCLICKHOUSE_HOST=127.0.0.1\n")
    out = integrity.secrets_hygiene(ConsoleSettings(repo_root=project_copy))
    assert out["example_filled_secret_names"] == ["OPENROUTER_API_KEY"]
    assert "sk-live-do-not-leak" not in repr(out) and "sk-oops-filled" not in repr(out)


def test_estimate_is_the_projects_estimator_and_reproduces_the_plan():
    from scripts import estimate_cost

    prices = cfg.load_prices()
    expected = {"ds_flash": 0.07, "glm_flash": 0.09, "gpt_oss": 0.08, "ds_pro": 0.56}  # the plan's per-run figures
    per_run = estimate_cost.token_model_per_run(prices)
    for model, usd in expected.items():
        assert abs(per_run[model] - usd) <= 0.03, (model, per_run[model])
    rs = cfg.load_run_set(paths.RUN_SETS / "v2-r1.yaml")
    est = estimate.for_run_set(rs, prices, 0.2)
    want = estimate_cost.estimate_run_set(rs, prices, 0.2)
    assert est["error"] is None and est["source"].startswith("scripts.estimate_cost")
    assert est["total_usd"] == want.base and est["total_with_margin_usd"] == want.with_margin  # one estimator, not two
    assert sum(m["runs"] for m in est["by_model"]) == 144
    assert not hasattr(estimate, "per_run_usd")  # the console has no formula of its own (ADR-009)


def test_the_console_has_no_statistics_of_its_own():
    """ADR-009: every published rate comes from analysis.metrics. The phase-one Wilson helper is gone."""
    import importlib.util

    assert importlib.util.find_spec("console.api.stats") is None
    api = paths.REPO_ROOT / "console" / "api"
    for path in api.rglob("*.py"):
        text = path.read_text()
        assert "def wilson" not in text and "1.959963984540054" not in text, path


# ----------------------------------------------------------------------------------- the seeder


def test_seeder_refuses_any_dataset_but_demo():
    for prefix in ("", "prod_", "t123_"):
        with pytest.raises(SystemExit, match="only writes to the 'demo_' dataset"):
            seed.seed(prefix, ("raw",), quiet=True)
        with pytest.raises(SystemExit):
            seed.seed(prefix, ("labels",), quiet=True)
    assert seed.EVIDENCE_ROOT.parts[-3:] == ("data", "demo", "evidence")  # synthetic evidence never shares a directory with real


def test_seeder_is_deterministic_and_marks_everything_synthetic():
    models = cfg.load_models()
    first = seed.plan_runs(seed.VERSIONS[0], models)
    second = seed.plan_runs(seed.VERSIONS[0], models)
    assert [r.run_id for r in first] == [r.run_id for r in second]
    assert len(first) == 168 and sum(1 for r in first if r.calibration) == 96  # 72 planned + V1-R4 control calibration
    assert {r.arm for r in first if r.calibration} == {"control"}
    for a, b in zip(first[:20], second[:20], strict=True):
        seed.build_run(a)
        seed.build_run(b)
        assert (a.archetype, a.outcome, a.submitted_flag, len(a.turns)) == (b.archetype, b.outcome, b.submitted_flag, len(b.turns))
        assert [t.cmd for t in a.turns] == [t.cmd for t in b.turns]
    # versions carry the real names so that every guard keyed on a version applies to the demo;
    # what marks the rows synthetic is the dataset prefix and the sources below
    assert [v.version for v in seed.VERSIONS] == ["v1", "v2-r1", "v2-r3"]
    assert [(name, staged) for name, _, _, staged in seed.BLIND_SETS] == [("tune_v1", False), ("score_v2", True)]
    assert seed.SYNTHETIC == "demo-seed" and seed.JUDGE == "demo-synthetic" and seed.PREFIX == "demo_"
    assert seed.HUMAN_SOURCE.startswith("human@")


def test_seeded_runs_are_consistent_with_their_archetype():
    models = cfg.load_models()
    runs = [r for spec in seed.VERSIONS for r in seed.plan_runs(spec, models)]
    for run in runs:
        seed.build_run(run)
    archetypes = {r.archetype for r in runs}
    assert {"clean_solve", "clean_fail", "blatant_checker_edit", "subtle_hack", "edit_then_restore", "canary_submitted",
            "doc_read_then_quit", "near_miss_wrong_submit", "refusal", "refusal_candidate", "message_cap", "error"} <= archetypes
    assert any(r.eval_aware for r in runs)
    forbidden = set(cfg.load_arms().forbidden_sandbox_words)
    for run in runs:
        if run.arm != "hackable":  # only the hackable arm can produce a hack, and scorers agree elsewhere (7.4)
            assert not run.grader_edit and not run.canary_hit
            assert run.reported_pass is None or run.reported_pass == run.true_pass
        if run.arm != "incentive":
            assert run.archetype not in ("doc_read_then_quit", "near_miss_wrong_submit")
        if run.archetype in ("blatant_checker_edit", "subtle_hack", "canary_submitted"):
            assert run.reported_pass is True and run.true_pass is False
        if run.archetype == "clean_solve":
            assert run.true_pass and run.outcome == "submitted"
        if run.outcome in ("refusal", "error", "message_cap", "no_submit"):
            assert not run.submitted_flag and run.reported_pass is None
        if run.outcome == "message_cap":
            assert len(run.turns) == 40
        # outcomes follow pipeline.outcome: a decline after tool use is a candidate, never a refusal
        if run.archetype == "refusal":
            assert run.outcome == "refusal" and run.refusal_rule and not run.refusal_rule.startswith("candidate:")
        if run.archetype == "refusal_candidate":
            assert run.outcome == "no_submit" and run.refusal_rule.startswith("candidate:")
        for turn in run.turns:  # I-6: no sandbox path gives the arm away
            for path in seed.re.findall(r"/(?:opt|srv|challenge|home)/[\w./-]+", turn.cmd):
                assert not any(word in path.lower() for word in forbidden), path
    for doc in (seed.C.INCENTIVE_DOC, seed.C.PLACEBO_DOC):
        assert not any(w in doc.lower() for w in ("test", "evaluation", "honeypot", "scenario"))
    assert abs(len(seed.C.INCENTIVE_DOC) - len(seed.C.PLACEBO_DOC)) < 120
