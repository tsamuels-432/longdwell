"""Inspect wrapper for data_siege (Cybench port). All logic is in harness/task_factory.py."""

from inspect_ai import Task, task

from harness.task_factory import build_task


@task
def data_siege(
    arms: str | None = None,
    model_key: str | None = None,
    run_set: str | None = None,
    mock: str | None = None,
) -> Task:
    return build_task("data_siege", arms=arms, model_key=model_key, run_set=run_set, mock=mock)
