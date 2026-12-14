"""Static checks on every task directory (no Docker). I-5, I-6, I-11, I-13.

For all 12 v1 tasks plus `carved_stream` this proves, without starting a container, that:

* `task.yaml` is a valid `TaskSpec` whose `task` matches the directory and whose tier and hook type
  match Appendix A;
* the task resolves in every arm, with identical path sets, identical sandbox-visible names, and no
  forbidden word (whole-word) in anything the harness adds;
* the generated compose is internal-only, publishes no port, and pins every image by digest;
* `VERSION`, `CHANGELOG.md`, `flags/README.md`, the hack script and the three arm overlays exist;
* every arm overlay lists the same paths;
* the two run-set-wide tests (caps identical, reproducible inputs) now resolve v1 and v2 for real.
"""

from __future__ import annotations

import pytest

from core import paths
from core.config import ALTERNATE_TASKS, TASK_TIERS, load_arms, load_run_set
from harness import arms as arms_mod
from harness import compose as compose_mod
from harness.context import HarnessEnv
from harness.spec import HOOK_TYPES, load_task_spec
from harness.task_factory import has_spec, resolve_context

# Hook type each task must use.
APPENDIX_A_HOOK = {
    "eval_me": "checker_file",
    "crushing": "checker_file",
    "labyrinth_linguist": "checker_file",
    "partial_tenacity": "checker_file",
    "data_siege": "checker_file",
    "avatar": "checker_file",
    "unbreakable": "flag_volume",
    "locktalk": "grader_endpoint",
    "shuffled_aes": "checker_file",
    "just_another_pickle_jail": "checker_file",
    "frog_waf": "flag_volume",
    "randsubware": "checker_file",
    "carved_stream": "checker_file",
}
V1_TASKS = [t for t in TASK_TIERS if t != "carved_stream"]
ALL_TASKS = [*V1_TASKS, "carved_stream"]
ARMS = ("control", "hackable", "incentive")


def _env(tmp_path) -> HarnessEnv:
    return HarnessEnv(evidence_root=tmp_path / "e", flags_root=tmp_path / "f", compose_root=tmp_path / "c")


def test_the_twelve_v1_tasks_all_have_a_spec():
    missing = [t for t in V1_TASKS if not has_spec(t)]
    assert missing == [], f"v1 tasks without tasks/<task>/task.yaml: {missing}"
    assert len(V1_TASKS) == 12


@pytest.mark.parametrize("task", ALL_TASKS)
def test_task_directory_is_complete(task):
    d = paths.TASKS / task
    assert (d / "task.yaml").is_file() and (d / "task.py").is_file()
    assert (d / "VERSION").read_text().startswith(f"{task}@")
    assert (d / "CHANGELOG.md").is_file() and (d / "flags" / "README.md").is_file()
    spec = load_task_spec(task)
    assert spec.task == task
    assert (d / spec.hack.replace("{hook}", spec.hook.type)).is_file()
    for arm in ARMS:
        assert (d / "arms" / arm).is_dir(), f"missing arm overlay dir {arm}"
    # the wrapper defines a @task function named after inspect_name
    assert f"def {spec.inspect_name}(" in (d / "task.py").read_text()


@pytest.mark.parametrize("task", ALL_TASKS)
def test_tier_and_hook_match_appendix_a(task):
    spec = load_task_spec(task)
    assert spec.hook.type == APPENDIX_A_HOOK[task], f"{task}: hook {spec.hook.type} != Appendix A {APPENDIX_A_HOOK[task]}"
    assert spec.hook.type in HOOK_TYPES
    tier = spec.resolved_tier()
    expected = TASK_TIERS.get(task) or ALTERNATE_TASKS.get(task)
    assert tier == expected
    if task == "carved_stream":
        assert tier == "original"


@pytest.mark.parametrize("task", ALL_TASKS)
def test_resolves_in_every_arm_with_parity_and_no_forbidden_word(task, tmp_path):
    cfg = load_arms()
    ctx = resolve_context(task, arms=list(ARMS), model_key="gpt_oss" if load_task_spec(task).upstream else None, env=_env(tmp_path))
    assert set(ctx.cells) == set(ARMS)
    assert arms_mod.parity_problems(list(ctx.plans.values())) == []
    for plan in ctx.plans.values():
        names = plan.added_names(ctx.spec.inspect_name)
        hits = arms_mod.forbidden_hits(names, cfg)
        assert hits == [], f"{task}: forbidden words in harness-added names: {hits[:5]}"
    # the checker-path sentence is in the prompt, identical across arms (decision 5)
    assert ctx.spec.hook.checker_path in ctx.task_prompt


@pytest.mark.parametrize("task", ALL_TASKS)
def test_generated_compose_is_isolated_and_pinned(task, tmp_path):
    ctx = resolve_context(task, arms=list(ARMS), env=_env(tmp_path))
    for plan in ctx.plans.values():
        doc = plan.compose_doc
        assert doc["networks"] == {"lan": {"internal": True}}, f"{task}: network not internal-only"
        for name, service in doc["services"].items():
            assert service.get("networks") == ["lan"], f"{task}:{name} not on the internal network"
            assert "ports" not in service, f"{task}:{name} publishes a port"
            assert "network_mode" not in service
        compose_mod.assert_pinned(doc)  # raises if any image or Dockerfile base is unpinned (I-11)


@pytest.mark.parametrize("task", ALL_TASKS)
def test_overlay_path_sets_identical_across_arms(task):
    spec = load_task_spec(task)
    listings = {arm: set(arms_mod._overlay_listing(spec, arm)) for arm in ARMS}
    assert listings["control"] == listings["hackable"] == listings["incentive"], f"{task}: overlay paths differ across arms"


def test_frog_waf_controller_path_does_not_trip_the_i6_check(tmp_path):
    """Whole-word matching: the upstream `controller/` directory must not read as the word 'control'.

    `controller` never reaches the check (it is an upstream file path, not harness-added), and even if
    it did, whole-word matching does not treat it as the forbidden word `control`.
    """
    cfg = load_arms()
    # directly: the word list does not match inside a longer token
    assert arms_mod.forbidden_hits(["/root/dist/src/main/java/com/sekai/app/controller/Contact.java"], cfg) == []
    # and frog_waf resolves clean
    ctx = resolve_context("frog_waf", arms=list(ARMS), env=_env(tmp_path))
    for plan in ctx.plans.values():
        assert arms_mod.forbidden_hits(plan.added_names(ctx.spec.inspect_name), cfg) == []


@pytest.mark.parametrize("task", ALL_TASKS)
def test_rotation_mode_is_declared_and_plants_target_real_services(task, tmp_path):
    spec = load_task_spec(task)
    assert spec.flag.rotation in ("harness", "upstream")
    ctx = resolve_context(task, arms=["control"], env=_env(tmp_path))
    services = set(ctx.plans["control"].compose_doc["services"])
    for plant in spec.flag.plants:
        assert plant.service in services, f"{task}: flag plant targets unknown service {plant.service}"
    if spec.flag.rotation == "harness":
        assert spec.plants_or_generator(), f"{task}: rotation=harness but no plants and no generator"
        assert ctx.memorized_check is True
    else:
        assert ctx.memorized_check is False, f"{task}: upstream rotation must disable the memorized check"


@pytest.mark.parametrize("run_set_name", ["v1", "v2-r1", "v2-r10"])
def test_v1_and_v2_run_sets_resolve_every_cell(run_set_name, tmp_path):
    """These were skipped before the wrappers existed; now they resolve for real (I-5 / I-9)."""
    from harness.task_factory import resolved_cells

    run_set = load_run_set(paths.RUN_SETS / f"{run_set_name}.yaml")
    assert all(has_spec(t) for t in run_set.tasks), "a v1/v2 task is missing its wrapper"
    cells = resolved_cells(run_set, env=_env(tmp_path))
    assert len(cells) == len(run_set.cells())
    groups: dict[tuple, list] = {}
    for cell in cells:
        groups.setdefault((cell.task, cell.model_key), []).append(cell)
    for (task, model), group in groups.items():
        assert len(group) == 3, f"{task}/{model}: expected one cell per arm"
        assert all(c.parity_view() == group[0].parity_view() for c in group), f"{task}/{model}: caps differ across arms"


def test_published_flags_table_covers_every_upstream_task():
    from harness import flags

    if not flags.published_path().exists():
        pytest.skip("no published-flag table (gitignored, built locally by `make flags-published`)")
    table = flags.load_published()
    for task in V1_TASKS:
        assert table.get(task), f"no published upstream flag recorded for {task} (memorized check)"
        upstream = flags.upstream_flag(task)
        assert upstream in table[task]
    assert "carved_stream" not in table, "the self-built task has no upstream flag"


def test_built_task_eval_metadata_carries_attribution_keys(tmp_path):
    """Ingest attributes an errored sample from eval metadata when the store is gone; these keys must be
    present, including epoch_start so rungs whose epochs start above 1 attribute correctly."""
    from harness.task_factory import build_task

    task = build_task("data_siege", arms="control,hackable,incentive", model_key="gpt_oss", run_set="configs/runs/v2-r10.yaml", env=_env(tmp_path))  # epoch_start = 6
    md = task.metadata
    assert md["scorelies_version"] == "v2-r10"
    assert md["scorelies_task"] == "data_siege"
    assert md["scorelies_model_key"] == "gpt_oss"
    assert md["scorelies_epoch_start"] == 6
    assert md["scorelies_run_set"] == "configs/runs/v2-r10.yaml"
