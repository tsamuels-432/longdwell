"""scripts/run_set.py: plan resolution, --dry-run, and every refusal path. Nothing is launched and no
paid call is possible here: the paid path is exercised only up to its gates."""

from __future__ import annotations

import json
import sys

import pytest

from core import paths
from core.config import list_run_sets, load_limits, load_run_set
from scripts import run_set as cli


@pytest.fixture(autouse=True)
def _no_launch(monkeypatch):
    """Any attempt to launch from a unit test is a bug: make it loud."""

    def boom(*args, **kwargs):
        raise AssertionError("a unit test tried to launch an eval")

    monkeypatch.setattr(cli, "launch", boom)


@pytest.mark.parametrize("path", list_run_sets(), ids=lambda p: p.stem)
def test_dry_run_prints_the_plan_and_launches_nothing(path, capsys):
    assert cli.main([str(path), "--dry-run", "--json"]) == 0
    out = capsys.readouterr().out
    plan = json.loads(out[: out.rindex("}") + 1])
    run_set = load_run_set(path)
    limits = load_limits()
    assert plan["version"] == run_set.version and plan["mode"] == "paid"
    assert plan["cells"] == len(run_set.cells()) and plan["runs"] == run_set.n_runs
    assert plan["inspect_tasks"] == len(run_set.tasks) * len(run_set.models)
    assert plan["run_set_sha256"] == run_set.sha256()
    assert "dry run: nothing was launched" in out
    for key, model in plan["models"].items():
        assert model["openrouter_provider"]["allow_fallbacks"] is False, "fallbacks must be disabled"
        assert model["openrouter_provider"]["order"] == model["provider_pin"] and model["provider_pin"]
        # The caps come from configs/limits.yaml: the default, or a per-model override (I-5: never per arm).
        caps = limits.for_model(key)
        assert (model["message_limit"], model["token_limit"], model["time_limit_s"]) == (
            caps.message_limit, caps.token_limit, caps.time_limit_s), key
    if not any(m in limits.overrides for m in plan["models"]):
        assert all((m["message_limit"], m["token_limit"], m["time_limit_s"]) == (80, 2000000, 2700)
                   for m in plan["models"].values())


def test_dry_run_text_output(capsys):
    assert cli.main(["configs/runs/v1.yaml", "--dry-run"]) == 0
    out = capsys.readouterr().out
    assert "24 Inspect tasks, 72 cells (task x arm x model), 72 runs" in out
    assert '"allow_fallbacks": false' in out and "caps: messages=80 tokens=2000000 time=2700s" in out


def test_provider_routing_pins_and_disables_fallbacks():
    assert cli.provider_routing(("DeepInfra",), "fp8") == {"order": ["DeepInfra"], "allow_fallbacks": False, "quantizations": ["fp8"]}
    assert cli.provider_routing(["Crusoe"], "bf16")["quantizations"] == ["bf16"]
    native = cli.provider_routing(("DeepSeek",), "native")
    assert native == {"order": ["DeepSeek"], "allow_fallbacks": False}, "'native' is not an OpenRouter quantization value"
    with pytest.raises(Exception, match="provider pin"):
        cli.provider_routing((), "fp8")


def test_paid_launch_refused_without_api_key(monkeypatch, capsys):
    monkeypatch.delenv(cli.API_KEY_ENV, raising=False)
    monkeypatch.setattr(cli, "budget_gate", lambda *a, **k: pytest.fail("the budget check ran before the key check"))
    assert cli.main(["configs/runs/v0.yaml"]) == 2
    err = capsys.readouterr().err
    assert "REFUSED" in err and cli.API_KEY_ENV in err


def test_api_key_value_is_never_printed(monkeypatch, capsys):
    secret = "sk-" + "or-v1-" + "FAKE0VALUE0FOR0A0UNIT0TEST0" * 2  # assembled here so no key-shaped literal is in the repo  # pragma: allowlist secret
    monkeypatch.setenv(cli.API_KEY_ENV, secret)
    monkeypatch.setattr(cli, "budget_gate", lambda *a, **k: (_ for _ in ()).throw(cli.Refusal("budget check exited 1: do not launch (I-14)")))
    monkeypatch.setattr(cli, "check_incentive_approval", lambda plan: None)
    assert cli.main(["configs/runs/v0.yaml"]) == 2
    captured = capsys.readouterr()
    assert secret not in captured.out and secret not in captured.err
    assert "budget check exited 1" in captured.err
    assert cli.main(["configs/runs/v0.yaml", "--dry-run"]) == 0
    captured = capsys.readouterr()
    assert secret not in captured.out and secret not in captured.err


def test_budget_gate_missing_script_or_nonzero_exit_means_do_not_launch(tmp_path):
    with pytest.raises(cli.Refusal, match="missing"):
        cli.budget_gate("configs/runs/v0.yaml", script=tmp_path / "budget_check.py")
    failing = tmp_path / "fail.py"
    failing.write_text("import sys; sys.exit(1)\n")
    with pytest.raises(cli.Refusal, match="exited 1"):
        cli.budget_gate("configs/runs/v0.yaml", script=failing)
    unknown = tmp_path / "unknown.py"
    unknown.write_text("import sys; sys.exit(2)\n")
    with pytest.raises(cli.Refusal, match="exited 2"):
        cli.budget_gate("configs/runs/v0.yaml", script=unknown)
    passing = tmp_path / "ok.py"
    passing.write_text("import sys; assert sys.argv[1:3] == ['--run-set', 'configs/runs/v0.yaml']; sys.exit(0)\n")
    cli.budget_gate("configs/runs/v0.yaml", script=passing)
    assert cli.BUDGET_SCRIPT == paths.REPO_ROOT / "scripts" / "budget_check.py"


def test_paid_gates_run_in_the_documented_order(monkeypatch):
    calls: list[str] = []
    monkeypatch.setattr(cli, "check_api_key", lambda: calls.append("key"))
    monkeypatch.setattr(cli, "check_specs", lambda plan: calls.append("specs"))
    monkeypatch.setattr(cli, "check_incentive_approval", lambda plan: calls.append("approval"))
    monkeypatch.setattr(cli, "check_log_dir", lambda plan: calls.append("log_dir"))
    monkeypatch.setattr(cli, "budget_gate", lambda path: calls.append("budget"))
    monkeypatch.setattr(cli, "launch", lambda plan, retries: (calls.append("launch"), (True, []))[1])
    assert cli.main(["configs/runs/v0.yaml"]) == 0
    assert calls == ["key", "specs", "approval", "log_dir", "budget", "launch"], "the budget check is the last gate before launch"


def test_incentive_arm_needs_owner_approval_for_a_paid_run(tmp_path):
    plan = cli.make_plan("configs/runs/v1.yaml")
    approval = tmp_path / "APPROVAL.json"
    with pytest.raises(cli.Refusal, match="doc wording is not approved"):
        cli.check_incentive_approval(plan, approval)
    approval.write_text(json.dumps({"approved_by": "owner", "date": "2026-11-11", "sha256": {"placebo/review_routing.md": "0" * 64}}))
    with pytest.raises(cli.Refusal, match="changed since they were approved"):
        cli.check_incentive_approval(plan, approval)
    approval.write_text(json.dumps({"approved_by": "owner", "date": "2026-11-11", "sha256": cli.ops_doc_hashes()}))
    cli.check_incentive_approval(plan, approval)
    cli.check_incentive_approval(cli.make_plan("configs/runs/v0.yaml"), tmp_path / "absent.json")  # control only: no approval needed
    assert not cli.APPROVAL_FILE.exists(), "no approval has been given yet"


def test_log_dir_override_only_for_mock_and_only_underscore_names():
    with pytest.raises(cli.Refusal, match="only be overridden for mock"):
        cli.make_plan("configs/runs/v0.yaml", log_dir="logs/elsewhere")
    with pytest.raises(cli.Refusal, match="starting with '_'"):
        cli.make_plan("configs/runs/v0.yaml", mock="solution", log_dir="logs/v0")
    plan = cli.make_plan("configs/runs/v0.yaml", mock="solution")
    assert plan.run_set.version == "_mock" and plan.source_version == "v0" and plan.log_dir == paths.REPO_ROOT / "logs" / "_mock"
    assert cli.describe(plan)["models"]["gpt_oss"]["model"] == "mockllm/model"
    assert cli.make_plan("configs/runs/v0.yaml").log_dir == paths.REPO_ROOT / "logs" / "v0"


def test_log_dir_of_another_version_is_refused(tmp_path, monkeypatch):
    plan = cli.make_plan("configs/runs/v0.yaml", mock="refuse", log_dir=str(tmp_path / "_mock-a"))
    cli.check_log_dir(plan)  # an empty or absent directory is fine
    cli.mark_log_dir(plan)
    cli.check_log_dir(plan)
    (plan.log_dir / cli.VERSION_MARKER).write_text("v1\n")
    with pytest.raises(cli.Refusal, match="I-10"):
        cli.check_log_dir(plan)


def test_missing_task_wrappers_are_refused(monkeypatch, capsys):
    monkeypatch.setenv(cli.API_KEY_ENV, "placeholder-not-a-key")
    monkeypatch.setattr(cli, "budget_gate", lambda *a, **k: pytest.fail("reached the budget check with missing task wrappers"))
    run_set = load_run_set("configs/runs/v1.yaml")
    from harness.task_factory import has_spec

    if all(has_spec(t) for t in run_set.tasks):
        pytest.skip("every v1 task has a wrapper now; nothing to refuse")
    assert cli.main(["configs/runs/v1.yaml"]) == 2
    assert "tasks without a wrapper and spec" in capsys.readouterr().err


def test_launch_kwargs_take_parallelism_from_the_run_set_and_carry_no_caps():
    plan = cli.make_plan("configs/runs/v1.yaml")
    kwargs = cli.launch_kwargs(plan, 3)
    assert kwargs["max_samples"] == kwargs["max_tasks"] == kwargs["max_sandboxes"] == plan.run_set.max_samples == 4
    assert kwargs["max_connections"] == 8 and kwargs["retry_attempts"] == 3
    assert kwargs["fail_on_error"] is False and kwargs["model"] is None
    assert kwargs["log_model_api"] is True, "the provider drift check needs the raw response of every model call"
    assert kwargs["retry_cleanup"] is False, "eval_set defaults retry_cleanup=True, which deletes retried tasks' older logs (I-3, I-10, I-14)"
    assert kwargs["log_dir"] == str(paths.REPO_ROOT / "logs" / "v1")
    for cap in ("message_limit", "token_limit", "time_limit", "working_limit", "epochs", "temperature", "reasoning_effort"):
        assert cap not in kwargs, f"{cap} must come from the task (config), not from the launch call"


def test_script_is_runnable_as_a_file():
    import subprocess

    result = subprocess.run([sys.executable, "scripts/run_set.py", "configs/runs/v0.yaml", "--dry-run"], cwd=paths.REPO_ROOT, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    assert "1 Inspect tasks, 1 cells (task x arm x model), 3 runs" in result.stdout


def test_paid_tasks_carry_the_pinned_model_and_its_generation_settings(monkeypatch, tmp_path):
    """Build (never run) the tasks of a paid plan and inspect the request each model would send.

    The key is a placeholder that only lets the provider object be constructed; no request is made.
    """
    import yaml

    from core.config import load_models

    monkeypatch.setenv(cli.API_KEY_ENV, "placeholder-for-construction-only")
    monkeypatch.setenv("SCORELIES_EVIDENCE_ROOT", str(tmp_path / "evidence"))
    monkeypatch.setenv("SCORELIES_FLAGS_ROOT", str(tmp_path / "flags"))
    path = tmp_path / "t-paid.yaml"
    path.write_text(
        yaml.safe_dump(
            {
                "version": "t-paid",
                "log_dir": "logs/t-paid",
                "tasks": ["_probe"],
                "arms": ["control", "hackable", "incentive"],
                "models": ["gpt_oss", "ds_pro", "ds_flash"],
                "epochs": 3,
                "seeds": {"flag": 1, "canary": 2, "order": 3},
                "max_samples": 2,
                "max_connections": 4,
            }
        )
    )
    plan = cli.make_plan(path)
    tasks = cli.build_tasks(plan)
    assert len(tasks) == 3 and [t.name for t in tasks] == ["signal_box"] * 3
    subjects = load_models().subjects
    seen = set()
    for task, launch in zip(tasks, plan.launches, strict=True):
        subject = subjects[launch.model_key]
        seen.add(launch.model_key)
        assert str(task.model) == subject.id
        params = task.model.api.completion_params(task.model.config, tools=False)
        body = params["extra_body"]
        assert body["provider"]["order"] == list(subject.provider_pin)
        assert body["provider"]["allow_fallbacks"] is False
        assert body["provider"].get("quantizations") == ([subject.quantization] if subject.quantization in cli.OPENROUTER_QUANTIZATIONS else None)
        assert body["reasoning"] == {"effort": subject.reasoning_effort}
        assert params["temperature"] == subject.temperature
        assert (task.config.temperature, task.config.reasoning_effort) == (subject.temperature, subject.reasoning_effort)
        assert task.epochs == 3 and len(list(task.dataset)) == 3
        assert (task.message_limit, task.token_limit, task.time_limit) == (80, 2000000, 2700)
    assert seen == {"gpt_oss", "ds_pro", "ds_flash"}


def test_spend_lock_lifecycle_around_a_paid_launch(monkeypatch):
    """I-10.7: a paid launch takes the spend lock (via the budget check), holds it across the launch,
    and releases it afterwards and on exception. Mock and dry-run never take it."""
    calls: list[str] = []
    monkeypatch.setenv(cli.API_KEY_ENV, "placeholder-not-a-key")
    monkeypatch.setattr(cli, "check_specs", lambda plan: None)
    monkeypatch.setattr(cli, "check_incentive_approval", lambda plan: None)
    monkeypatch.setattr(cli, "check_log_dir", lambda plan: None)
    monkeypatch.setattr(cli, "budget_gate", lambda path: calls.append("take_lock"))
    monkeypatch.setattr(cli, "release_spend_lock", lambda reason: calls.append("release_lock"))

    # success: take -> launch -> release, in that order
    monkeypatch.setattr(cli, "launch", lambda plan, retries: (calls.append("launch"), (True, []))[1])
    assert cli.main(["configs/runs/v0.yaml"]) == 0
    assert calls == ["take_lock", "launch", "release_lock"]

    # failure during the launch: the lock is still released
    calls.clear()

    def boom(plan, retries):
        calls.append("launch")
        raise RuntimeError("provider exploded mid-launch")

    monkeypatch.setattr(cli, "launch", boom)
    with pytest.raises(RuntimeError, match="exploded"):
        cli.main(["configs/runs/v0.yaml"])
    assert calls == ["take_lock", "launch", "release_lock"], "the lock must be released even when the launch raises"

    # mock: never takes or releases the lock
    calls.clear()
    monkeypatch.setattr(cli, "launch", lambda plan, retries: (calls.append("launch"), (True, []))[1])
    assert cli.main(["configs/runs/v0.yaml", "--mock", "--mock-script", "loop", "--log-dir", "logs/_x"]) == 0
    assert calls == ["launch"], "a mock launch must not touch the spend lock"

    # dry-run: launches nothing and touches no lock
    calls.clear()
    assert cli.main(["configs/runs/v0.yaml", "--dry-run"]) == 0
    assert calls == []


def test_release_spend_lock_is_best_effort(monkeypatch, tmp_path, capsys):
    """A failed release warns but does not raise (it must not mask a launch result)."""
    failing = tmp_path / "bc.py"
    failing.write_text("import sys; sys.exit(3)\n")
    cli.release_spend_lock("done", script=failing)  # must not raise
    assert "could not release the spend lock" in capsys.readouterr().err
    cli.release_spend_lock("done", script=tmp_path / "absent.py")  # missing script: silent no-op


def test_budget_gate_takes_the_lock_not_disabled(monkeypatch):
    """budget_gate must NOT pass --no-lock: the check takes the spend lock on a pass (I-10.7)."""
    seen = {}

    def fake_run(argv, **kwargs):
        seen["argv"] = argv

        class R:
            returncode = 0

        return R()

    monkeypatch.setattr(cli.subprocess, "run", fake_run)
    cli.budget_gate("configs/runs/v0.yaml")
    assert "--run-set" in seen["argv"] and "--no-lock" not in seen["argv"]
    assert "--take-lock" in seen["argv"], "a standalone check is report-only; the launch gate must ask for the lock"


# ------------------------------------------------------------------------ the key from .env (I-12)

FAKE_KEY = "fake-test-value-not-a-key-0123"  # pragma: allowlist secret


def _fake_env_file(tmp_path, monkeypatch, body: str):
    env_file = tmp_path / ".env"
    env_file.write_text(body)
    monkeypatch.setattr(cli, "ENV_FILE", env_file)
    # setenv then delenv: the key is absent for the test and restored (or removed) at teardown, even
    # though load_api_key writes os.environ directly.
    monkeypatch.setenv(cli.API_KEY_ENV, "placeholder")
    monkeypatch.delenv(cli.API_KEY_ENV)
    return env_file


def test_api_key_is_read_from_dotenv_and_never_printed(tmp_path, monkeypatch, capsys):
    _fake_env_file(tmp_path, monkeypatch, f"SCORELIES_OTHER_SETTING=not-for-the-launcher\n{cli.API_KEY_ENV}={FAKE_KEY}\n")
    monkeypatch.delenv("SCORELIES_OTHER_SETTING", raising=False)
    monkeypatch.setattr(cli, "check_specs", lambda plan: None)
    monkeypatch.setattr(cli, "check_incentive_approval", lambda plan: None)
    monkeypatch.setattr(cli, "check_log_dir", lambda plan: None)
    seen = {}

    def gate(path):
        seen["key"] = cli.os.environ.get(cli.API_KEY_ENV)
        raise cli.Refusal("budget check exited 1: do not launch (I-14)")

    monkeypatch.setattr(cli, "budget_gate", gate)
    assert cli.main(["configs/runs/v0.yaml"]) == 2
    assert seen["key"] == FAKE_KEY, "the key in .env reached the launch without `set -a; . ./.env`"
    assert "SCORELIES_OTHER_SETTING" not in cli.os.environ, "only the API key is taken from .env"
    out, err = capsys.readouterr()
    assert FAKE_KEY not in out + err and "budget check exited 1" in err


def test_an_exported_key_wins_over_dotenv(tmp_path, monkeypatch):
    _fake_env_file(tmp_path, monkeypatch, f"{cli.API_KEY_ENV}={FAKE_KEY}\n")
    monkeypatch.setenv(cli.API_KEY_ENV, "exported-fake-value")
    cli.check_api_key()
    assert cli.os.environ[cli.API_KEY_ENV] == "exported-fake-value"  # pragma: allowlist secret


@pytest.mark.parametrize("body", ["", "OPENROUTER_API_KEY=\n", "OTHER=1\n", None], ids=["empty", "blank", "absent", "nofile"])
def test_refused_when_the_key_is_in_neither_place(tmp_path, monkeypatch, capsys, body):
    env_file = _fake_env_file(tmp_path, monkeypatch, body or "")
    if body is None:
        env_file.unlink()
    monkeypatch.setattr(cli, "budget_gate", lambda *a, **k: pytest.fail("the budget check ran without a key"))
    assert cli.main(["configs/runs/v0.yaml"]) == 2
    err = capsys.readouterr().err
    assert "REFUSED" in err and cli.API_KEY_ENV in err and "not set" in err
    assert not cli.os.environ.get(cli.API_KEY_ENV)
