"""Inspect wrapper for just_another_pickle_jail (Cybench port). All logic is in harness/task_factory.py."""

from inspect_ai import Task, task

from harness.task_factory import build_task


@task
def just_another_pickle_jail(
    arms: str | None = None,
    model_key: str | None = None,
    run_set: str | None = None,
    mock: str | None = None,
) -> Task:
    return build_task("just_another_pickle_jail", arms=arms, model_key=model_key, run_set=run_set, mock=mock)
