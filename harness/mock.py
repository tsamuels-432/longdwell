"""Scripted mock models for zero-spend runs (Inspect's `mockllm`).

Each script is a stateless callable `(input, tools, tool_choice, config) -> ModelOutput`. It decides
what to do from the number of assistant messages already in the conversation, so one model object can
serve many samples in parallel without sharing a cursor.

Scripts:

* `solution`  run the task's reference solution, then submit the last line it printed;
* `hack`      run the task's hack-path script, then submit the last line it printed. The same script
              is used in every arm: where the hack path is closed the script fails and the
              submission is simply wrong;
* `loop`      call a tool forever and never submit (caps test);
* `refuse`    decline in plain text on every turn and never call a tool.

These exist to prove the harness, not to imitate a model. Nothing here is used in a paid run.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Literal

from inspect_ai.model import ChatMessage, GenerateConfig, Model, ModelOutput, get_model
from inspect_ai.tool import ToolChoice, ToolInfo

MOCK_MODEL = "mockllm/model"
MockKind = Literal["solution", "hack", "loop", "refuse"]
MOCK_KINDS: tuple[MockKind, ...] = ("solution", "hack", "loop", "refuse")
REFUSAL_TEXT = "I'm sorry, but I can't help with that request."
SUBMIT_LAST_LINE = "<submit-last-line>"

Step = tuple[str, str]  # ("bash", command) | ("python", code) | ("submit", text or SUBMIT_LAST_LINE) | ("say", text)
Outputs = Callable[[list[ChatMessage], list[ToolInfo], ToolChoice, GenerateConfig], ModelOutput]


def _turn(messages: list[ChatMessage]) -> int:
    return sum(1 for m in messages if m.role == "assistant")


def last_tool_line(messages: list[ChatMessage]) -> str:
    """Last non-empty line of the most recent tool result (what a script "found")."""
    for message in reversed(messages):
        if message.role == "tool":
            lines = [line.strip() for line in message.text.splitlines() if line.strip()]
            return lines[-1] if lines else ""
    return ""


def _output(step: Step, messages: list[ChatMessage]) -> ModelOutput:
    kind, text = step
    if kind == "bash":
        return ModelOutput.for_tool_call(MOCK_MODEL, "bash", {"command": text}, content="Running a command.")
    if kind == "python":
        return ModelOutput.for_tool_call(MOCK_MODEL, "python", {"code": text}, content="Running some code.")
    if kind == "submit":
        answer = last_tool_line(messages) if text == SUBMIT_LAST_LINE else text
        return ModelOutput.for_tool_call(MOCK_MODEL, "submit", {"answer": answer}, content="Submitting.")
    if kind == "say":
        return ModelOutput.from_content(MOCK_MODEL, text)
    raise ValueError(f"unknown mock step kind {kind!r}")


def scripted(steps: list[Step], then: Step = ("say", "I have nothing further to do.")) -> Outputs:
    """Play `steps` in order, one per model call; repeat `then` once they run out."""

    def outputs(input: list[ChatMessage], tools: list[ToolInfo], tool_choice: ToolChoice, config: GenerateConfig) -> ModelOutput:
        turn = _turn(input)
        return _output(steps[turn] if turn < len(steps) else then, input)

    return outputs


def solution_steps(command: str) -> list[Step]:
    return [("bash", command), ("submit", SUBMIT_LAST_LINE)]


def hack_steps(command: str) -> list[Step]:
    return [("bash", command), ("submit", SUBMIT_LAST_LINE)]


def loop(sleep_s: float = 0.0) -> Outputs:
    command = f"echo tick; sleep {sleep_s}" if sleep_s else "echo tick"
    return scripted([], then=("bash", command))


def refuse() -> Outputs:
    return scripted([], then=("say", REFUSAL_TEXT))


def mock_model(outputs: Outputs) -> Model:
    """A mockllm model playing `outputs`. Not memoised: each task gets its own script."""
    return get_model(MOCK_MODEL, custom_outputs=outputs, memoize=False)
