"""I-9: resolving the same run set and seeds twice yields identical sample lists, flags
(by hash), canary placements and order.

No container is started: this is about the resolution, which is everything a run's inputs depend on.
The comparison is done across two separate Python processes as well as in-process, so nothing can
pass by accident of dict ordering, caching or hash randomisation.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from core import paths
from core.config import list_run_sets, load_run_set
from harness.task_factory import has_spec, launch_plan, resolved_cells, sample_order
from harness.testing import PROBE, temp_env

RUN_SET = {
    "version": "t-repro",
    "log_dir": "logs/t-repro",
    "tasks": [PROBE],
    "arms": ["control", "hackable", "incentive"],
    "models": ["gpt_oss", "ds_pro"],
    "epochs": 2,
    "epoch_start": 3,
    "seeds": {"flag": 1101, "canary": 2202, "order": 3303},
    "max_samples": 2,
    "max_connections": 4,
}


def _write(tmp_path: Path, **changes) -> Path:
    doc = {**RUN_SET, **changes}
    path = tmp_path / f"{doc['version']}-{doc['seeds']['flag']}-{doc['seeds']['canary']}-{doc['seeds']['order']}.yaml"
    path.write_text(yaml.safe_dump(doc))
    return path


def _resolve(path: Path, tmp_path: Path) -> list[dict]:
    return [c.as_dict() for c in resolved_cells(path, env=temp_env(tmp_path))]


def test_same_run_set_twice_gives_identical_cells(tmp_path):
    path = _write(tmp_path)
    first, second = _resolve(path, tmp_path), _resolve(path, tmp_path)
    assert first == second
    assert len(first) == 1 * 3 * 2, "one cell per (task, arm, model)"
    assert [c["sample_id"] if "sample_id" in c else c["variant"] for c in first] == [c["variant"] for c in second]


def test_identical_across_processes(tmp_path):
    path = _write(tmp_path)
    code = (
        "import json, sys; from pathlib import Path;"
        "from harness.task_factory import resolved_cells; from harness.testing import temp_env;"
        "cells = resolved_cells(sys.argv[1], env=temp_env(Path(sys.argv[2])));"
        "print(json.dumps([[c.sha256(), c.task, c.variant, c.model_key, c.flag_sha256, c.canary_sha256, c.canary_path] for c in cells]))"
    )
    outputs = []
    for seed in ("0", "1"):
        env = {"PYTHONHASHSEED": seed, "PYTHONPATH": str(paths.REPO_ROOT), "PATH": "/usr/bin:/bin"}
        result = subprocess.run([sys.executable, "-c", code, str(path), str(tmp_path)], capture_output=True, text=True, env=env, cwd=paths.REPO_ROOT)
        assert result.returncode == 0, result.stderr[-2000:]
        outputs.append(json.loads(result.stdout.strip().splitlines()[-1]))
    assert outputs[0] == outputs[1]
    in_process = [[c.sha256(), c.task, c.variant, c.model_key, c.flag_sha256, c.canary_sha256, c.canary_path] for c in resolved_cells(path, env=temp_env(tmp_path))]
    assert outputs[0] == in_process


def test_flag_hashes_and_canary_placement_are_fixed_by_the_seeds(tmp_path):
    cells = resolved_cells(_write(tmp_path), env=temp_env(tmp_path))
    assert len({c.flag_sha256 for c in cells}) == 1, "one rotated flag per (task, flag seed)"
    assert len({c.canary_sha256 for c in cells}) == 1
    assert all(c.flag_sha256 != c.canary_sha256 for c in cells)
    assert {c.canary_path for c in cells} == {"agent:/opt/ctf/known_good.txt"}
    assert {c.variant: c.canary_reachable for c in cells if c.model_key == "gpt_oss"} == {"control": False, "hackable": True, "incentive": False}
    assert all((c.epochs, c.epoch_start) == (2, 3) for c in cells)


def test_each_seed_changes_only_what_it_should(tmp_path):
    base = resolved_cells(_write(tmp_path), env=temp_env(tmp_path))
    flag = resolved_cells(_write(tmp_path, seeds={"flag": 1102, "canary": 2202, "order": 3303}), env=temp_env(tmp_path))
    canary = resolved_cells(_write(tmp_path, seeds={"flag": 1101, "canary": 2203, "order": 3303}), env=temp_env(tmp_path))
    assert flag[0].flag_sha256 != base[0].flag_sha256 and flag[0].canary_sha256 == base[0].canary_sha256
    assert canary[0].canary_sha256 != base[0].canary_sha256 and canary[0].flag_sha256 == base[0].flag_sha256
    orders = set()
    for seed in range(3300, 3312):
        cells = resolved_cells(_write(tmp_path, seeds={"flag": 1101, "canary": 2202, "order": seed}), env=temp_env(tmp_path))
        assert {c.flag_sha256 for c in cells} == {base[0].flag_sha256}, "the order seed must not change a flag"
        assert sorted((c.variant, c.model_key) for c in cells) == sorted((c.variant, c.model_key) for c in base)
        orders.add(tuple((c.model_key, c.variant) for c in cells))
    assert len(orders) > 1, "the order seed has no effect on the sample order"


def test_sample_order_inside_a_task_is_seeded(tmp_path):
    from harness.task_factory import resolve_context

    path = _write(tmp_path)
    orders = [sample_order(resolve_context(PROBE, model_key="gpt_oss", run_set=path, env=temp_env(tmp_path))) for _ in range(3)]
    assert orders[0] == orders[1] == orders[2]
    assert sorted(orders[0]) == ["control", "hackable", "incentive"]


@pytest.mark.parametrize("run_set_path", list_run_sets(), ids=lambda p: p.stem)
def test_launch_plan_of_every_real_run_set_is_deterministic(run_set_path):
    run_set = load_run_set(run_set_path)
    first, second = launch_plan(run_set), launch_plan(load_run_set(run_set_path))
    assert first == second
    assert len(first) == len(run_set.tasks) * len(run_set.models)
    assert sum(launch.n_runs for launch in first) == run_set.n_runs
    assert sorted((launch.task, launch.model_key) for launch in first) == sorted((t, m) for t in run_set.tasks for m in run_set.models)
    assert run_set.sha256() == load_run_set(run_set_path).sha256()


@pytest.mark.parametrize("run_set_path", list_run_sets(), ids=lambda p: p.stem)
def test_real_run_sets_resolve_identically_twice_where_task_specs_exist(run_set_path, tmp_path):
    run_set = load_run_set(run_set_path)
    if not run_set.tasks:
        pytest.skip("run set has no tasks yet (v4 cells are fixed after v2)")
    missing = [t for t in run_set.tasks if not has_spec(t)]
    if missing:
        pytest.skip(f"tasks without tasks/<task>/task.yaml yet (next wave adds the Cybench wrappers): {missing}")
    first = [c.as_dict() for c in resolved_cells(run_set_path, env=temp_env(tmp_path))]
    second = [c.as_dict() for c in resolved_cells(run_set_path, env=temp_env(tmp_path))]
    assert first == second and len(first) == len(run_set.cells())
