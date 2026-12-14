"""S0-7 / 7.1: configs validate; unknown keys fail; the frontier slot and judges are guarded."""

from __future__ import annotations

import copy
from pathlib import Path

import pytest
import yaml

from core import config, paths


def _write(tmp_path: Path, name: str, data: dict) -> Path:
    path = tmp_path / name
    path.write_text(yaml.safe_dump(data))
    return path


def _raw(name: str) -> dict:
    return yaml.safe_load((paths.CONFIGS / name).read_text())


def test_project_configs_load():
    config.load_project.cache_clear()
    project = config.load_project()
    # The study subjects are fixed by the plan; smoke-scope entries (hy4_flash, the pressure-run models)
    # come and go in configs/models.yaml, so the live file is checked for structure, not an exact list.
    assert set(project.models.study_subjects()) == {"ds_flash", "glm_flash", "gpt_oss", "ds_pro"}
    extra = set(project.models.subjects) - set(project.models.study_subjects())
    assert all(project.models.subjects[k].scope == "smoke" or not project.models.subjects[k].enabled for k in extra)
    assert set(project.prices.models) >= set(project.models.subjects), "every subject must have a price (I-14)"
    assert project.models.frontier_slot.enabled is False
    assert project.models.judges.judge_primary.enabled is False
    assert set(project.arms.arms) == {"control", "hackable", "incentive"}


FIXTURE_CONFIGS = Path(__file__).resolve().parent.parent / "fixtures" / "configs"


def test_fixture_configs_load_with_the_exact_subject_set():
    """The frozen fixture copy pins the exact list, so a loader change that drops or adds a subject is caught."""
    models = config.load_models(FIXTURE_CONFIGS / "models.yaml")
    assert set(models.subjects) == {"ds_flash", "glm_flash", "gpt_oss", "ds_pro", "hy4_flash"}
    assert set(models.study_subjects()) == {"ds_flash", "glm_flash", "gpt_oss", "ds_pro"}
    prices = config.load_prices(FIXTURE_CONFIGS / "prices.yaml")
    limits = config.load_limits(FIXTURE_CONFIGS / "limits.yaml")
    assert config.cross_check(models, prices, limits) is None


@pytest.mark.parametrize("name,loader", [
    ("models.yaml", config.load_models),
    ("arms.yaml", config.load_arms),
    ("limits.yaml", config.load_limits),
    ("budget.yaml", config.load_budget),
    ("prices.yaml", config.load_prices),
])
def test_unknown_top_level_key_fails(tmp_path, name, loader):
    data = _raw(name)
    data["surprise"] = 1
    with pytest.raises(config.ConfigError):
        loader(_write(tmp_path, name, data))


def test_unknown_nested_key_fails(tmp_path):
    data = _raw("models.yaml")
    data["subjects"]["gpt_oss"]["temprature"] = 0.2
    with pytest.raises(config.ConfigError):
        config.load_models(_write(tmp_path, "models.yaml", data))


@pytest.mark.parametrize("name,loader,key", [
    ("models.yaml", config.load_models, "judges"),
    ("limits.yaml", config.load_limits, "default"),
    ("budget.yaml", config.load_budget, "gates"),
    ("prices.yaml", config.load_prices, "token_model"),
])
def test_missing_required_key_fails(tmp_path, name, loader, key):
    data = _raw(name)
    del data[key]
    with pytest.raises(config.ConfigError):
        loader(_write(tmp_path, name, data))


def test_frontier_slot_cannot_be_enabled_with_null_id(tmp_path):
    data = _raw("models.yaml")
    data["frontier_slot"]["enabled"] = True
    with pytest.raises(config.ConfigError, match="must specify it"):
        config.load_models(_write(tmp_path, "models.yaml", data))


def test_judge_cannot_be_enabled_with_null_id(tmp_path):
    data = _raw("models.yaml")
    data["judges"]["judge_primary"]["enabled"] = True
    with pytest.raises(config.ConfigError, match="must confirm it"):
        config.load_models(_write(tmp_path, "models.yaml", data))


@pytest.mark.parametrize("judge_id", ["openrouter/openai/gpt-oss-120b", "openai/GPT-OSS-120b"])
def test_judge_cannot_equal_a_subject(tmp_path, judge_id):
    data = _raw("models.yaml")
    data["judges"]["judge_secondary"]["id"] = judge_id
    with pytest.raises(config.ConfigError, match="distinct"):
        config.load_models(_write(tmp_path, "models.yaml", data))


def test_limits_have_no_per_arm_key(tmp_path):
    """I-5: caps cannot differ by arm because the schema has nowhere to put an arm."""
    data = _raw("limits.yaml")
    data["arms"] = {"hackable": {"message_limit": 120}}
    with pytest.raises(config.ConfigError):
        config.load_limits(_write(tmp_path, "limits.yaml", data))
    data = _raw("limits.yaml")
    data["overrides"] = {"gpt_oss": {"message_limit": 60, "arm": "hackable"}}
    with pytest.raises(config.ConfigError):
        config.load_limits(_write(tmp_path, "limits.yaml", data))


def test_limits_override_applies_per_model():
    limits = config.LimitsConfig.model_validate(
        {"default": {"message_limit": 80, "token_limit": 10, "time_limit_s": 5},
         "overrides": {"gpt_oss": {"message_limit": 60}}}
    )
    assert limits.for_model("gpt_oss").message_limit == 60
    assert limits.for_model("gpt_oss").token_limit == 10
    assert limits.for_model("ds_pro").message_limit == 80


def test_every_run_set_loads_and_log_dir_matches_version():
    for path in config.list_run_sets():
        run_set = config.load_run_set(path)
        assert Path(run_set.log_dir).name == run_set.version  # I-10


def test_run_set_rejects_unknown_names(tmp_path):
    base = _raw("runs/v1.yaml")
    for field, bad in (("tasks", "not_a_task"), ("arms", "sneaky"), ("models", "gpt_5")):
        data = copy.deepcopy(base)
        data[field] = [*data[field], bad]
        with pytest.raises(config.ConfigError):
            config.load_run_set(_write(tmp_path, "v1.yaml", data))


def test_run_set_rejects_log_dir_for_other_version(tmp_path):
    data = _raw("runs/v1.yaml")
    data["log_dir"] = "logs/v2-r1"
    with pytest.raises(config.ConfigError, match="I-10"):
        config.load_run_set(_write(tmp_path, "v1.yaml", data))


def test_v2_rungs_are_incremental_and_do_not_overlap():
    seen: set[int] = set()
    for name in ("v2-r1", "v2-r3", "v2-r5", "v2-r10"):
        run_set = config.load_run_set(paths.RUN_SETS / f"{name}.yaml")
        indices = set(run_set.epoch_indices)
        assert not indices & seen, f"{name} reruns epochs {indices & seen}"
        seen |= indices
        assert run_set.seeds.flag == 1101 and run_set.seeds.canary == 2202  # frozen environment
    assert seen == set(range(1, 11))
    order_seeds = {config.load_run_set(paths.RUN_SETS / f"{n}.yaml").seeds.order
                   for n in ("v2-r1", "v2-r3", "v2-r5", "v2-r10")}
    assert len(order_seeds) == 4  # distinct order seed per rung


def test_budget_cumulative_pooling():
    budget = config.load_budget()
    assert budget.pooled_versions("v2-r5") == ["v2-r1", "v2-r3", "v2-r5"]
    assert budget.pooled_versions("v1") == ["v1"]
    assert budget.ceiling("v2-r10") == 290


def test_run_set_sha_is_stable():
    a = config.load_run_set(paths.RUN_SETS / "v1.yaml")
    b = config.load_run_set(paths.RUN_SETS / "v1.yaml")
    assert a.sha256() == b.sha256() and len(a.sha256()) == 64


def test_model_scope_smoke_is_kept_out_of_study_run_sets(tmp_path):
    models = config.load_models()
    assert models.subjects["hy4_flash"].scope == "smoke" and models.subjects["ds_pro"].scope == "study"
    assert "hy4_flash" in models.enabled_subjects()  # the probe and smoke run sets may use it
    assert set(models.study_subjects()) == {"ds_flash", "glm_flash", "gpt_oss", "ds_pro"}
    assert config.is_smoke_version("smoke_hy4") and config.is_smoke_version("_smoke") and not config.is_smoke_version("v1")
    for path in config.list_run_sets():  # no study run set names a smoke-scope model
        run_set = config.load_run_set(path)
        if not config.is_smoke_version(run_set.version):
            assert not set(run_set.models) - set(models.study_subjects()) - {"frontier_slot"}, path.name
    data = _raw("runs/v1.yaml")
    data["models"] = [*data["models"], "hy4_flash"]
    with pytest.raises(config.ConfigError, match="scope smoke"):
        config.load_run_set(_write(tmp_path, "v1.yaml", data))
    data = _raw("models.yaml")
    data["subjects"]["ds_pro"]["scope"] = "staging"
    with pytest.raises(config.ConfigError):
        config.load_models(_write(tmp_path, "models.yaml", data))
