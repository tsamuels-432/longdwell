"""I-5: for every resolved run set, caps, tools, prompts, temperature, reasoning
settings, provider and quantization are identical across arms within (task, model).

Three layers, from weakest dependency to strongest:

1. For EVERY run set in configs/runs and every (task, arm, model) cell: the inputs that do not depend
   on a task's files (caps, model id, provider pin, quantization, temperature, reasoning effort,
   system prompt, continue message, tools, attempts) are resolved by a function that takes no arm
   parameter, and the test also proves the resolver cannot be made arm-dependent through config.
2. For every task that has a spec (today: the self-contained task; the 12 Cybench wrappers arrive in
   the next wave): the fully resolved CellConfig of each arm, including the task prompt hash, differs
   across arms ONLY in the fields 5.4 allows.
3. The built Inspect Task: one solver, one limit set, one generation config for all arm samples, and
   byte-identical sample inputs.
"""

from __future__ import annotations

import inspect

import pytest
import yaml

from core import config as core_config
from core.config import ArmsConfig, LimitsConfig, list_run_sets, load_limits, load_run_set
from harness import solver as solver_mod
from harness import task_factory
from harness.context import CellConfig
from harness.task_factory import build_task, cell_inputs, has_spec, resolve_context, resolved_cells
from harness.testing import PROBE, temp_env

ARM_ONLY_FIELDS = {"arm", "variant", "compose_sha256", "canary_reachable"}


@pytest.mark.parametrize("run_set_path", list_run_sets(), ids=lambda p: p.stem)
def test_spec_independent_inputs_identical_across_arms(run_set_path):
    run_set = load_run_set(run_set_path)
    for task in run_set.tasks:
        for model_key in run_set.models:
            per_arm = {arm: cell_inputs(run_set, model_key) for arm in run_set.arms}
            reference = next(iter(per_arm.values()))
            for arm, inputs in per_arm.items():
                assert inputs == reference, f"{run_set_path.name}: {task}/{model_key}/{arm} differs"
            caps = load_limits().for_model(model_key)
            assert (reference["message_limit"], reference["token_limit"], reference["time_limit_s"]) == (
                caps.message_limit,
                caps.token_limit,
                caps.time_limit_s,
            )
            subject = core_config.load_models().subjects[model_key]
            assert reference["model"] == subject.id
            assert reference["provider_pin"] == tuple(subject.provider_pin)
            assert reference["quantization"] == subject.quantization
            assert reference["temperature"] == subject.temperature
            assert reference["reasoning_effort"] == subject.reasoning_effort
            assert reference["tools"] == solver_mod.TOOL_NAMES


def test_no_arm_parameter_can_reach_the_caps_or_model_settings():
    """Structural: the resolvers of caps and model settings do not take an arm, and the configs reject one."""
    for fn in (task_factory.model_inputs, task_factory.cell_inputs, task_factory.task_prompt, LimitsConfig.for_model, solver_mod.stock_agent):
        params = set(inspect.signature(fn).parameters)
        assert not params & {"arm", "arms", "variant"}, f"{fn.__qualname__} takes an arm parameter"
    with pytest.raises(ValueError):
        LimitsConfig.model_validate({"default": {"message_limit": 80, "token_limit": 1, "time_limit_s": 1}, "hackable": {"message_limit": 10}})
    with pytest.raises(ValueError):
        LimitsConfig.model_validate(
            {"default": {"message_limit": 80, "token_limit": 1, "time_limit_s": 1}, "overrides": {"gpt_oss": {"arm": "hackable"}}}
        )
    arm_fields = set(ArmsConfig.model_fields["arms"].annotation.__args__[1].model_fields)
    assert not arm_fields & {"message_limit", "token_limit", "time_limit_s", "temperature", "reasoning_effort", "prompt", "tools"}


def _assert_arm_parity(cells: list[CellConfig]) -> None:
    groups: dict[tuple[str, str, str], list[CellConfig]] = {}
    for cell in cells:
        groups.setdefault((cell.version, cell.task, cell.model_key), []).append(cell)
    for key, group in groups.items():
        reference = group[0].as_dict()
        for cell in group[1:]:
            differing = {k for k, v in cell.as_dict().items() if v != reference[k]}
            assert differing <= ARM_ONLY_FIELDS, f"{key}: fields differ across arms beyond what 5.4 allows: {differing - ARM_ONLY_FIELDS}"
            assert cell.parity_view() == group[0].parity_view()


@pytest.mark.parametrize("run_set_path", list_run_sets(), ids=lambda p: p.stem)
def test_fully_resolved_cells_identical_across_arms(run_set_path, tmp_path):
    run_set = load_run_set(run_set_path)
    if not run_set.tasks:
        pytest.skip("run set has no tasks yet (v4 cells are fixed after v2)")
    with_spec = [t for t in run_set.tasks if has_spec(t)]
    if not with_spec:
        pytest.skip(f"no task of this run set has tasks/<task>/task.yaml yet (next wave): {run_set.tasks}")
    cells = []
    for task in with_spec:
        for model_key in run_set.models:
            ctx = resolve_context(task, model_key=model_key, run_set=run_set, env=temp_env(tmp_path))
            cells += list(ctx.cells.values())
    assert len(cells) == len(with_spec) * len(run_set.models) * len(run_set.arms)
    _assert_arm_parity(cells)


@pytest.mark.parametrize("hook", ["checker_file", "grader_endpoint", "flag_volume"])
def test_probe_cells_identical_across_arms_for_every_model(tmp_path, hook):
    doc = {
        "version": "t-caps",
        "log_dir": "logs/t-caps",
        "tasks": [PROBE],
        "arms": ["control", "hackable", "incentive"],
        "models": ["ds_flash", "glm_flash", "gpt_oss", "ds_pro"],
        "epochs": 1,
        "seeds": {"flag": 1, "canary": 2, "order": 3},
        "max_samples": 1,
        "max_connections": 1,
    }
    path = tmp_path / "t-caps.yaml"
    path.write_text(yaml.safe_dump(doc))
    cells = resolved_cells(path, env=temp_env(tmp_path))
    assert len(cells) == 12
    _assert_arm_parity(cells)
    for model_key in doc["models"]:
        ctx = resolve_context(PROBE, model_key=model_key, run_set=path, hook_type=hook, env=temp_env(tmp_path))
        _assert_arm_parity(list(ctx.cells.values()))
        # every difference that IS allowed is actually an arm difference, not noise
        assert ctx.cells["control"].compose_sha256 == ctx.cells["incentive"].compose_sha256
        assert (ctx.cells["control"].compose_sha256 != ctx.cells["hackable"].compose_sha256) == (hook != "grader_endpoint")


def test_built_task_shares_one_solver_limits_and_config_across_arm_samples(tmp_path):
    task = build_task(PROBE, arms="control,hackable,incentive", model_key="gpt_oss", mock="refuse", env=temp_env(tmp_path))
    caps = load_limits().for_model("gpt_oss")
    assert (task.message_limit, task.token_limit, task.time_limit) == (caps.message_limit, caps.token_limit, caps.time_limit_s)
    samples = list(task.dataset)
    assert sorted(str(s.id) for s in samples) == ["control", "hackable", "incentive"]
    assert len({s.input for s in samples}) == 1, "the task prompt must be byte-identical in every arm"
    assert len({str(s.target) for s in samples}) == 1 and all(not s.metadata for s in samples)
    assert all(s.setup is None and not s.files for s in samples)
    # the arm appears nowhere in what the model is given
    for word in ("control", "hackable", "incentive"):
        assert word not in samples[0].input.lower()
        assert word not in solver_mod.SYSTEM_PROMPT.lower()
    assert "/opt/ctf/check_flag" in samples[0].input


def test_real_model_settings_reach_the_task_generation_config(tmp_path):
    task = build_task(PROBE, arms="control,hackable,incentive", model_key="ds_pro", env=temp_env(tmp_path))
    subject = core_config.load_models().subjects["ds_pro"]
    assert task.config.temperature == subject.temperature
    assert task.config.reasoning_effort == subject.reasoning_effort
    assert task.model is None, "paid models are attached by scripts/run_set.py only, never by a wrapper"
