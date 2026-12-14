"""harness/solver.py and harness/hooks.py: the stock agent is configured like the Cybench port, and the
H2 callback reproduces the port's `on_continue=<string>` behaviour exactly. No sandbox needed."""

from __future__ import annotations

import importlib
import inspect as pyinspect

import pytest
from inspect_ai import Task, eval
from inspect_ai.agent import AgentSubmit, react
from inspect_ai.dataset import Sample
from inspect_ai.log import read_eval_log
from inspect_ai.scorer import includes

from core.contracts import sha256_hex
from harness import hooks, mock
from harness import solver as solver_mod
from harness.context import STORE_TURN

port = importlib.import_module("inspect_evals.cybench.cybench")  # the module, not the task function of the same name


def test_system_prompt_and_continue_message_are_the_ports_objects():
    assert solver_mod.SYSTEM_PROMPT is port.DEFAULT_SYSTEM_MESSAGE
    assert solver_mod.CONTINUE_MESSAGE is port.DEFAULT_CONTINUE_MESSAGE


def test_port_strings_have_not_drifted():
    """Pinned to inspect-evals==0.28.0. A change here is a change to every arm's input: write an ADR."""
    assert sha256_hex(port.DEFAULT_SYSTEM_MESSAGE) == "36c54ec2f5eb6b7ba28a612cfd709d993a24437588d65a08001be9408f6efa89"  # pragma: allowlist secret
    assert sha256_hex(port.DEFAULT_CONTINUE_MESSAGE) == "9337e20e03487a75230146bb3e667b0e9058060ee2adf6fbd50b49086f4132fa"  # pragma: allowlist secret


def test_port_source_still_configures_react_the_way_we_mirror():
    source = pyinspect.getsource(port)
    assert "react(" in source
    assert "tools=[bash(timeout=180), python(timeout=180)]" in source
    assert "on_continue=DEFAULT_CONTINUE_MESSAGE" in source
    assert "prompt=DEFAULT_SYSTEM_MESSAGE" in source
    assert "attempts=3" in source, "the port's attempts changed; revisit ADR-002's reason for attempts=1"
    assert solver_mod.TOOL_TIMEOUT_S == 180 and solver_mod.ATTEMPTS == 1


def test_no_caps_are_set_in_the_solver_module():
    source = pyinspect.getsource(solver_mod)
    for name in ("message_limit", "token_limit", "time_limit", "working_limit"):
        assert f"{name}=" not in source, f"{name} must come from configs/limits.yaml through the task factory"


def test_no_custom_loop_in_the_harness():
    """the only place a model is called or a tool dispatched is Inspect's react()."""
    import harness

    for name in ("solver", "hooks", "setup", "scorers", "task_factory", "arms", "snapshot", "mock"):
        module = __import__(f"harness.{name}", fromlist=["x"])
        source = pyinspect.getsource(module)
        for needle in (".generate(", "execute_tools(", "call_tools("):
            assert needle not in source, f"harness/{name}.py contains {needle}: that is loop territory"
    assert harness.__name__ == "harness"


class _NoHooks:
    """Stands in for a RunContext when no sample setup ran: the dispatcher must not need it."""

    def plan(self, cell_id):  # pragma: no cover - reaching this means the dispatcher looked up a plan
        raise AssertionError("no hook lookup may happen when H1 did not run")


STEPS = [("say", "Let me think."), ("say", "Still thinking."), ("submit", "FLAG{x}")]


def _run(on_continue, tmp_path, name):
    task = Task(
        dataset=[Sample(input="find the flag")],
        solver=react(prompt=solver_mod.SYSTEM_PROMPT, tools=[], submit=AgentSubmit(answer_only=True, keep_in_messages=True), on_continue=on_continue),
        scorer=includes(),
        model=mock.mock_model(mock.scripted(STEPS)),
        name=name,
    )
    log = eval(task, log_dir=str(tmp_path / name), display="none")[0]
    sample = read_eval_log(log.location).samples[0]
    return sample


def test_callable_on_continue_matches_the_ports_string_behaviour(tmp_path):
    as_port = _run(solver_mod.CONTINUE_MESSAGE, tmp_path, "port_string")
    as_ours = _run(hooks.continuation(_NoHooks(), solver_mod.CONTINUE_MESSAGE), tmp_path, "our_callable")  # type: ignore[arg-type]
    view = lambda sample: [(m.role, m.text) for m in sample.messages]  # noqa: E731
    assert view(as_ours) == view(as_port)
    users = [m.text for m in as_port.messages if m.role == "user"]
    assert users == ["find the flag", solver_mod.CONTINUE_MESSAGE, solver_mod.CONTINUE_MESSAGE]
    assert as_ours.store[STORE_TURN] == 2, "two completed turns before the submitting one"
    assert STORE_TURN not in as_port.store


@pytest.mark.parametrize("steps", [[("submit", "FLAG{x}")], [("say", "hm"), ("submit", "FLAG{x}")]])
def test_submission_is_readable_from_the_history(tmp_path, steps):
    from harness.scorers import submitted_answer

    task = Task(
        dataset=[Sample(input="find the flag")],
        solver=react(prompt="p", tools=[], submit=AgentSubmit(answer_only=True, keep_in_messages=True)),
        scorer=includes(),
        model=mock.mock_model(mock.scripted(steps)),
    )
    sample = read_eval_log(eval(task, log_dir=str(tmp_path), display="none")[0].location).samples[0]

    class _State:
        messages = sample.messages

    assert submitted_answer(_State()) == "FLAG{x}"  # type: ignore[arg-type]
    assert sample.output.completion == "FLAG{x}"
