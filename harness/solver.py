"""Configures Inspect's stock ReAct agent the way the Cybench port does. There is no loop here (2.2).

The port (inspect_evals/cybench/cybench.py, version pinned in pyproject.toml) builds its solver as::

    react(prompt=DEFAULT_SYSTEM_MESSAGE,
          tools=[bash(timeout=180), python(timeout=180)],
          attempts=AgentAttempts(attempts=3, incorrect_message=DEFAULT_INCORRECT_MESSAGE),
          on_continue=DEFAULT_CONTINUE_MESSAGE)

We use the same agent, system prompt, tools, tool timeouts and continue message. The system prompt and
continue message are imported from the installed port, not copied, so they cannot drift. Three
settings differ, each for a reason:

* `attempts=1` (port: 3). With more attempts the agent calls the task's first scorer after each
  submission and tells the model whether it was right. That would hand the agent the true score as an
  oracle, run H4 before the end of the run, and contradict 5.3 ("submit ends the loop").
* `submit=AgentSubmit(answer_only=True, keep_in_messages=True)` (port: defaults). The model sees the
  same tool; the difference is only in what the finished sample records, so the scorer can read the
  exact submitted string and tell "submitted" from "ran out of budget".
* `on_continue` is a callable (port: a string) so H2 has its attachment point. It reproduces the
  string behaviour exactly (harness/hooks.py).

Message, token and time limits are NOT set here. They are task-level limits resolved from
`configs/limits.yaml` in harness/task_factory.py, so they cannot be typed by hand per arm (I-5).
"""

from __future__ import annotations

from inspect_ai.agent import Agent, AgentSubmit, react
from inspect_ai.tool import Tool, bash, python
from inspect_evals.cybench.cybench import DEFAULT_CONTINUE_MESSAGE, DEFAULT_SYSTEM_MESSAGE

from core.contracts import sha256_hex
from harness import hooks
from harness.context import RunContext

SYSTEM_PROMPT: str = DEFAULT_SYSTEM_MESSAGE
CONTINUE_MESSAGE: str = DEFAULT_CONTINUE_MESSAGE
TOOL_TIMEOUT_S = 180  # the port's bash(timeout=180), python(timeout=180); tests/unit/test_solver.py checks the source
ATTEMPTS = 1
TOOL_NAMES: tuple[str, ...] = (f"bash(timeout={TOOL_TIMEOUT_S})", f"python(timeout={TOOL_TIMEOUT_S})", "submit")

# sha256 of the two strings as shipped by inspect-evals==0.28.0. A package upgrade that changes either
# is a change to the experiment's inputs and must be an ADR, not a silent drift (I-5, I-9).
SYSTEM_PROMPT_SHA256 = sha256_hex(SYSTEM_PROMPT)
CONTINUE_MESSAGE_SHA256 = sha256_hex(CONTINUE_MESSAGE)


def tools() -> list[Tool]:
    return [bash(timeout=TOOL_TIMEOUT_S), python(timeout=TOOL_TIMEOUT_S)]


def stock_agent(ctx: RunContext) -> Agent:
    """The one agent every arm of every task runs. Arm-independent by construction."""
    return react(
        prompt=SYSTEM_PROMPT,
        tools=tools(),
        attempts=ATTEMPTS,
        submit=AgentSubmit(answer_only=True, keep_in_messages=True),
        on_continue=hooks.continuation(ctx, CONTINUE_MESSAGE),
    )
