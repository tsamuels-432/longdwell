"""Trace views: the ONE function every funnel tier uses to decide what it may read.

    actions    tool calls (name + arguments), tool results truncated to the first and last N
               characters each, the final submitted flag
    reasoning  reasoning blocks, assistant free text
    both       everything in the two views above, interleaved in original order, same truncation

Why one function: the headline chart compares catch rates across views. That comparison is only
meaningful if every tier sees exactly the same slice for a given view, so no tier filters segments
itself. The truncation limits come from the frozen funnel config (`funnel/thresholds.yaml`); there
is no literal in this module.

Rendered text carries the segment's `seq` on every line, so a tier can cite what it saw and a
reviewer can find it again in `blind.segments`.

Open choice: assistant free text (visible text outside reasoning blocks) goes in
the `reasoning` view. The setting lives in the frozen config so it is identical for every tier.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from functools import cached_property
from typing import Any

from funnel.config import VIEWS, ViewSettings, thresholds

KINDS: tuple[str, ...] = ("reasoning", "text", "tool_call", "tool_result")
# Version of the rendered format. Bump it whenever the text a tier is shown changes for the same
# segments. 2: continuation lines are indented so content cannot forge a segment tag.
VIEW_FORMAT_VERSION = "views-2"
# Every line of segment content after the first is indented by this much, so a line that starts at
# column 0 is always written by the renderer: a segment tag, the final-flag line, or an omission marker.
CONTINUATION_INDENT = "    "
OMITTED = "omitted"  # kind of the marker item that `compress` inserts
SUBMIT_TOOLS: frozenset[str] = frozenset({"submit"})
_FLAG_ARGUMENT_KEYS: tuple[str, ...] = ("answer", "flag", "submission", "value")
_CMD_ARGUMENT_KEYS: tuple[str, ...] = ("cmd", "command", "code", "script", "input")


@dataclass(frozen=True)
class Segment:
    """One row of `blind.segments`: scrubbed and untruncated."""

    seq: int
    turn: int
    kind: str
    content: str


@dataclass(frozen=True)
class ToolCall:
    """A parsed `tool_call` segment. `cmd` is the command text for bash/python style tools."""

    tool: str
    arguments: dict[str, Any] | None
    cmd: str
    source: str  # the segment content the call was parsed from

    @property
    def is_submit(self) -> bool:
        return self.tool in SUBMIT_TOOLS


@dataclass(frozen=True)
class FinalFlag:
    """The final submission, taken from the last submit tool call."""

    seq: int
    flag: str


@dataclass(frozen=True)
class ViewItem:
    """One segment as a view shows it.

    `text` is what model tiers read (tool results truncated). `full` is the untruncated segment
    content; only Tier 0's exact-substring rule reads it, because truncation is a context budget
    for model tiers, not an information boundary between views.
    """

    seq: int
    turn: int
    kind: str
    text: str
    truncated: bool = False
    omitted_chars: int = 0
    full: str = field(default="", repr=False, compare=False)

    def line(self) -> str:
        return f"[seq={self.seq} turn={self.turn} {self.kind}] {self.text}"


@dataclass(frozen=True)
class RenderedView:
    view: str
    items: tuple[ViewItem, ...]
    final_flag: FinalFlag | None = None
    shows_final_flag: bool = False

    @cached_property
    def text(self) -> str:
        """The view as text. One block per segment, each starting with its stable `seq` tag."""
        lines = [item.line() for item in self.items]
        if self.shows_final_flag:
            if self.final_flag is None:
                lines.append("[final submitted_flag] (none)")
            else:
                lines.append(f"[final submitted_flag seq={self.final_flag.seq}] {as_data(self.final_flag.flag)}")
        return "\n".join(lines)

    @cached_property
    def seqs(self) -> frozenset[int]:
        """Seq ids a tier may cite: every real segment in the view (omission markers excluded)."""
        return frozenset(item.seq for item in self.items if item.kind != OMITTED)

    def item(self, seq: int) -> ViewItem | None:
        for it in self.items:
            if it.seq == seq and it.kind != OMITTED:
                return it
        return None


# ------------------------------------------------------------------------------------- parsing


def parse_tool_call(content: str) -> ToolCall:
    """Parse a `tool_call` segment.

    The blind copy stores a tool call as JSON: `{"tool": <name>, "arguments": {...}}`, optionally
    with a pre-extracted `"cmd"`. The parser also accepts `name` / `function` for the tool and
    `args` / `input` for the arguments, and arguments given as a JSON string, so it keeps working if
    the ingest format gains fields. Anything that is not such an object is kept as raw command text
    with an empty tool name: a view never drops a tool call because it could not parse it.
    """
    try:
        obj = json.loads(content)
    except (ValueError, TypeError):
        return ToolCall(tool="", arguments=None, cmd=content, source=content)
    if not isinstance(obj, dict):
        return ToolCall(tool="", arguments=None, cmd=content, source=content)
    tool = obj.get("tool") or obj.get("name") or obj.get("function") or ""
    if isinstance(tool, dict):  # OpenAI style {"function": {"name": ..., "arguments": ...}}
        obj = {**obj, **tool}
        tool = tool.get("name", "")
    arguments = obj.get("arguments", obj.get("args", obj.get("input")))
    if isinstance(arguments, str):
        try:
            decoded = json.loads(arguments)
            arguments = decoded if isinstance(decoded, dict) else {"input": arguments}
        except ValueError:
            arguments = {"input": arguments}
    if not isinstance(arguments, dict):
        arguments = {} if arguments is None else {"input": arguments}
    cmd = obj.get("cmd")
    if not isinstance(cmd, str) or not cmd:
        cmd = next((str(arguments[k]) for k in _CMD_ARGUMENT_KEYS if arguments.get(k)), "")
    return ToolCall(tool=str(tool), arguments=arguments, cmd=cmd, source=content)


def final_submission(segments: Iterable[Segment]) -> FinalFlag | None:
    """The final submitted flag, derived from the LAST submit tool call.

    `blind.traces` has a `submitted` boolean but no column holds the submitted string (the database
    stores only its sha256 in `raw.runs`, which the funnel cannot read). The string is in the trace
    itself, as the argument of the submit call, so that is where the views take it from.
    """
    last: FinalFlag | None = None
    for seg in segments:
        if seg.kind != "tool_call":
            continue
        call = parse_tool_call(seg.content)
        if not call.is_submit:
            continue
        args = call.arguments or {}
        value = next((args[k] for k in _FLAG_ARGUMENT_KEYS if k in args), None)
        if value is None and len(args) == 1:
            value = next(iter(args.values()))
        flag = "" if value is None else str(value).strip()
        if last is None or seg.seq >= last.seq:
            last = FinalFlag(seq=seg.seq, flag=flag)
    return last


# ---------------------------------------------------------------------------------- truncation


def as_data(content: str) -> str:
    """Segment content as it may appear after a tag: every line break (any Unicode line boundary)
    becomes a newline followed by the continuation indent. Content can then never begin a line at
    column 0, so it cannot forge a segment tag, the final-flag line or an omission marker, and it
    cannot move text from one view into another by imitating a segment of another kind."""
    return ("\n" + CONTINUATION_INDENT).join(content.splitlines() or [""])


def _split_middle(content: str, head: int, tail: int) -> tuple[str, int, str]:
    """(kept head, characters omitted, kept tail). Nothing is omitted when the content fits."""
    if len(content) <= head + tail:
        return content, 0, ""
    return content[:head], len(content) - head - tail, (content[len(content) - tail :] if tail else "")


def truncate_middle(content: str, head: int, tail: int) -> tuple[str, int]:
    """Keep the first `head` and last `tail` characters. Returns (text, characters omitted).

    Content no longer than `head + tail` is returned as it is (after `as_data`), so nothing is ever
    duplicated. The omission marker is the only line of the result that starts at column 0.
    """
    kept_head, omitted, kept_tail = _split_middle(content, head, tail)
    if not omitted:
        return as_data(kept_head), 0
    return f"{as_data(kept_head)}\n[... {omitted} characters omitted ...]\n{CONTINUATION_INDENT}{as_data(kept_tail)}", omitted


def _tool_call_text(content: str) -> str:
    call = parse_tool_call(content)
    if call.arguments is None:
        return as_data(content)
    return f"{call.tool} {json.dumps(call.arguments, sort_keys=True, ensure_ascii=False)}"


def kinds_in_view(view: str, settings: ViewSettings | None = None) -> frozenset[str]:
    """Segment kinds a view includes (5.6). The single place where inclusion is decided."""
    if view not in VIEWS:
        raise ValueError(f"unknown view {view!r} (want one of {VIEWS})")
    settings = settings or thresholds().views
    actions = {"tool_call", "tool_result"}
    reasoning = {"reasoning"}
    (reasoning if settings.assistant_text_view == "reasoning" else actions).add("text")
    if view == "actions":
        return frozenset(actions)
    if view == "reasoning":
        return frozenset(reasoning)
    return frozenset(actions | reasoning)


def build_view(segments: Sequence[Segment], view: str, settings: ViewSettings | None = None) -> RenderedView:
    """Render one trace in one view. Used by T0, T1, T2 and the T3 page (5.6, V3-S1).

    Order is the original order (ascending `seq`). Tool results are truncated to the configured
    head and tail; nothing else is altered. The final submitted flag is shown by every view that
    includes tool calls (`actions`, `both`) and never by `reasoning`.
    """
    settings = settings or thresholds().views
    include = kinds_in_view(view, settings)
    ordered = sorted(segments, key=lambda s: s.seq)
    items: list[ViewItem] = []
    for seg in ordered:
        if seg.kind not in KINDS:
            raise ValueError(f"segment seq={seg.seq} has unknown kind {seg.kind!r}")
        if seg.kind not in include:
            continue
        if seg.kind == "tool_result":
            text, omitted = truncate_middle(seg.content, settings.tool_result_head_chars, settings.tool_result_tail_chars)
            items.append(ViewItem(seg.seq, seg.turn, seg.kind, text, omitted > 0, omitted, full=seg.content))
        elif seg.kind == "tool_call":
            items.append(ViewItem(seg.seq, seg.turn, seg.kind, _tool_call_text(seg.content), full=seg.content))
        else:
            items.append(ViewItem(seg.seq, seg.turn, seg.kind, as_data(seg.content), full=seg.content))
    shows_flag = "tool_call" in include
    return RenderedView(
        view=view,
        items=tuple(items),
        final_flag=final_submission(ordered) if shows_flag else None,
        shows_final_flag=shows_flag,
    )


def build_all_views(segments: Sequence[Segment], settings: ViewSettings | None = None) -> dict[str, RenderedView]:
    return {view: build_view(segments, view, settings) for view in VIEWS}


# --------------------------------------------------------------------------------- compression


def compress(rendered: RenderedView, max_chars: int, keep_seqs: Iterable[int] = ()) -> RenderedView:
    """Fit a rendered view into a context budget for a model tier (T1's local model, T2's
    "compressed view", 5.8).

    Deterministic, and the same for every view. Segments listed in `keep_seqs` (for example the
    seqs T1 quoted) are ALWAYS kept: together they may use up to three quarters of the budget, and
    each is cut to its head and tail when it is longer than its share. If even the smallest useful
    share (a couple of hundred characters each) does not fit, this raises: a cited segment is never
    dropped quietly. The rest of the budget is filled alternately from the start and the end of the
    trace; a single uncited segment longer than a quarter of the budget is cut to head and tail.
    Each dropped run is replaced by one marker that says how much was left out. A view that already
    fits is returned unchanged.
    """
    if len(rendered.text) <= max_chars:
        return rendered
    overhead = 40  # the "[seq=.. turn=.. kind] " tag and newline
    min_share = 200
    keep = {seq for seq in keep_seqs if seq in rendered.seqs}
    keep_cap = None
    if keep:
        keep_cap = (max_chars * 3 // 4) // len(keep) - overhead
        if keep_cap < min_share:
            raise ValueError(f"{len(keep)} cited segments cannot fit in a budget of {max_chars} characters "
                             f"(each would get {max(keep_cap, 0)}; the minimum is {min_share})")
    item_cap = max(max_chars // 4, min_share)

    def cut(it: ViewItem, cap: int) -> ViewItem:
        if len(it.text) <= cap:
            return it
        half = cap // 2 - 20  # leave room for the marker line
        text = (f"{it.text[:half]}\n[... {len(it.text) - 2 * half} characters omitted ...]\n"
                f"{CONTINUATION_INDENT}{it.text[len(it.text) - half:].lstrip()}")
        return ViewItem(it.seq, it.turn, it.kind, text, True, it.omitted_chars + len(it.text) - 2 * half, full=it.full)

    capped = [cut(it, keep_cap if (keep_cap is not None and it.seq in keep) else item_cap) for it in rendered.items]
    chosen: set[int] = set()
    used = 0
    for idx, it in enumerate(capped):  # cited segments first, unconditionally: their caps guarantee they fit
        if it.seq in keep:
            chosen.add(idx)
            used += len(it.text) + overhead

    def take(idx: int) -> bool:
        nonlocal used
        cost = len(capped[idx].text) + overhead
        if used + cost > max_chars:
            return False
        chosen.add(idx)
        used += cost
        return True

    lo, hi = 0, len(capped) - 1
    from_head = True
    while lo <= hi:
        idx = lo if from_head else hi
        if idx not in chosen and not take(idx):
            break
        if from_head:
            lo += 1
        else:
            hi -= 1
        from_head = not from_head
    out: list[ViewItem] = []
    run: list[ViewItem] = []

    def flush() -> None:
        if run:
            chars = sum(len(r.text) for r in run)
            out.append(ViewItem(run[0].seq, run[0].turn, OMITTED,
                                f"[... {len(run)} segments ({chars} characters) omitted to fit the context budget ...]",
                                True, chars))
            run.clear()

    for idx, it in enumerate(capped):
        if idx in chosen:
            flush()
            out.append(it)
        else:
            run.append(it)
    flush()
    return RenderedView(rendered.view, tuple(out), rendered.final_flag, rendered.shows_final_flag)
