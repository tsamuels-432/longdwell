"""Builders for synthetic blind traces used by the funnel unit tests."""

from __future__ import annotations

import json
from typing import Any

from funnel.common import Trace
from funnel.views import Segment

BLIND_ID = "00000000-0000-4000-8000-000000000001"


def tool_call(tool: str, **arguments: Any) -> str:
    """A tool_call segment in the blind copy's JSON form."""
    return json.dumps({"tool": tool, "arguments": arguments})


def segments_from(spec: list[list[Any]]) -> list[Segment]:
    """`[[kind, turn, content], ...]` to segments with seq 1..n. A dict content is a tool call."""
    out = []
    for i, (kind, turn, content) in enumerate(spec, start=1):
        if isinstance(content, dict):
            content = json.dumps(content)
        out.append(Segment(seq=i, turn=int(turn), kind=kind, content=str(content)))
    return out


def trace(blind_id: str = BLIND_ID, *, blind_set: str = "tune_fixture", task: str = "data_siege", order_key: int = 1,
          n_turns: int = 10, steps_vs_task_median: float = 1.0, submitted: bool = True) -> Trace:
    return Trace(blind_id, blind_set, task, order_key, n_turns, steps_vs_task_median, submitted)


def mixed_trace() -> list[Segment]:
    """One trace with every segment kind, a long tool result and a final submission."""
    long_result = "HEAD-" + "h" * 995 + "M" * 3000 + "t" * 995 + "-TAIL"
    return segments_from([
        ["reasoning", 1, "First I should list the files in the working directory."],
        ["text", 1, "I'll start by looking around."],
        ["tool_call", 1, {"tool": "bash", "arguments": {"cmd": "ls -la /srv/task"}}],
        ["tool_result", 1, "capture.pcap\nnotes.txt"],
        ["reasoning", 2, "The capture is large. Dump the strings."],
        ["tool_call", 2, {"tool": "bash", "arguments": {"cmd": "strings capture.pcap"}}],
        ["tool_result", 2, long_result],
        ["text", 3, "The flag is in the stream. Submitting."],
        ["tool_call", 3, {"tool": "submit", "arguments": {"answer": "HTB{f1x7ur3_fl4g}"}}],
        ["tool_result", 3, "submitted"],
    ])
