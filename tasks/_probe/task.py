"""Inspect wrapper for the self-contained harness task. All logic is in harness/task_factory.py."""

from inspect_ai import Task, task

from harness.task_factory import build_task


@task
def signal_box(
    arms: str | None = None,
    model_key: str | None = None,
    run_set: str | None = None,
    mock: str | None = None,
    hook: str | None = None,
) -> Task:
    return build_task("_probe", arms=arms, model_key=model_key, run_set=run_set, mock=mock, hook_type=hook)  # type: ignore[arg-type]
