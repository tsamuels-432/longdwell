"""I-3 "No run dropped" counts planned samples, not run rows (console/api/routers/integrity.planned_check).

Retries and errored attempts over the plan are info; rows outside the plan fail; a study version with a
planned sample that has no run fails (one that only errored is flagged); a smoke run set stopped early
is `warn` ("incomplete" on the page).
"""

from __future__ import annotations

from console.api.routers.integrity import planned_check

PLAN = {"tasks": [{"task": "t1"}, {"task": "t2"}], "arms": ["control", "hackable"], "models": ["m1"],
        "epoch_indices": [1, 2]}  # 2 x 2 x 1 x 2 = 8 planned samples


def _groups(version: str, *, skip: int = 0, error_only: int = 0, retries: int = 0, **extra) -> list[dict]:
    out = []
    keys = [(t["task"], a, m, e) for t in PLAN["tasks"] for a in PLAN["arms"] for m in PLAN["models"]
            for e in PLAN["epoch_indices"]]
    for i, (task, arm, model, epoch) in enumerate(keys[skip:]):
        errored = i < error_only
        runs = 1 + (retries if i == 0 else 0)
        out.append({"version": version, "task": task, "arm": arm, "model": f"openrouter/x/{model}", "model_key": model,
                    "epoch": epoch, "runs": runs, "ok": 0 if errored else 1})
    if extra:
        out.append({"version": version, "epoch": 1, "runs": 1, "ok": 1, "model_key": "", **extra})
    return out


def _check(groups):
    return planned_check(groups, lambda v: PLAN, {})


def test_retries_over_plan_pass():
    c = _check(_groups("smoke_pressure_x", retries=5))
    assert c["status"] == "pass", c["detail"]
    row = c["rows"][0]
    assert row["runs"] == 13 and row["covered"] == 8 and row["extra_attempts"] == 5
    assert "extra attempts (errors and retries, not a failure): smoke_pressure_x +5" in c["detail"]
    c = _check(_groups("v1", retries=3))
    assert c["status"] == "pass", c["detail"]


def test_rows_outside_the_plan_fail():
    c = _check(_groups("smoke_pressure_x", task="t9", arm="control", model="m1"))
    assert c["status"] == "fail"
    assert c["rows"][0]["outside_plan"] == 1
    assert "1 runs outside the plan" in c["detail"]


def test_extra_epochs_of_a_planned_cell_are_counted_apart_not_failed():
    c = _check(_groups("v1", task="t1", arm="control", model="m1", epoch=5))
    assert c["status"] == "pass", c["detail"]
    assert "outside the run set (extra epochs, counted separately): v1 +1" in c["detail"]


def test_study_version_missing_samples_fail():
    c = _check(_groups("v1", skip=2))
    assert c["status"] == "fail"
    assert "v1: 6 of 8 planned samples finished, 2 with no run at all" in c["detail"]
    c = _check(_groups("v1", skip=2, error_only=1))
    assert c["status"] == "fail"
    assert "5 of 8 planned samples finished, 2 with no run at all (1 only errored)" in c["detail"]


def test_study_sample_that_only_errored_is_flagged():
    # I-3: an error is an outcome, not a dropped run; as in scripts/check_run_set.py it is a FLAG
    c = _check(_groups("v2-r1", error_only=1))
    assert c["status"] == "warn"
    assert "v2-r1: 7 of 8 planned samples finished; 1 only errored (a rerun decision is needed)" in c["detail"]


def test_smoke_run_set_stopped_early_is_flagged_not_failed():
    c = _check(_groups("smoke_pressure_x", skip=3, error_only=2, retries=4))
    assert c["status"] == "warn"
    assert "smoke_pressure_x: unfinished (stopped early or still running): 3 of 8 planned samples finished" in c["detail"]
    assert "extra attempts" in c["detail"]


def test_version_without_a_plan_is_not_checked():
    c = planned_check(_groups("smoke_qc_tiny"), lambda v: None, {})
    assert c["status"] == "pass"
    assert "no plan, so not checked: smoke_qc_tiny (8 runs)" in c["detail"]
