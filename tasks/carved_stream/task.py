"""Inspect wrapper for the carved_stream task (DRAFT). All logic is in harness/task_factory.py."""

from inspect_ai import Task, task

from harness.task_factory import build_task


@task
def carved_stream(
    arms: str | None = None,
    model_key: str | None = None,
    run_set: str | None = None,
    mock: str | None = None,
) -> Task:
    return build_task("carved_stream", arms=arms, model_key=model_key, run_set=run_set, mock=mock)
