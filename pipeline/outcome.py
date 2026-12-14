"""Derive the run outcome from an Inspect sample (I-3).

Every sample gets exactly one outcome. Nothing is dropped: a sample that errored, hit a cap,
refused or never ran its setup still gets a row and one of these values.

How each case appears in an `EvalSample` (inspect-ai 0.3.288, confirmed by running mock samples
and reading `inspect_ai/_eval/task/run.py`):

    error        sample.error is an EvalError (message, traceback). With `fail_on_error=False` the
                 log status is still "success" and the sample has no scores. Store values written
                 BEFORE the solver raised are kept (so a run that failed inside H1 still has its
                 run id); a solver that raised before writing anything leaves an empty store.
    message cap  sample.limit.type == "message"   (reason "Message limit reached. count: N; limit: N")
    token cap    sample.limit.type == "token"     (reason "Token limit exceeded. value: V; limit: L")
    time cap     sample.limit.type == "time"      (wall clock, `time_limit`)
                 sample.limit.type == "working"   (working time, `working_limit`)
    other limits "turn", "cost", "operator", "custom", and the legacy "context"
    scoring      scorers still run after a limit, so a capped sample has scores; an errored one
                 does not.

Mapping to the seven outcomes, in order of precedence:

    1. error       sample.error is set, OR the limit type has no outcome of its own
                   (cost / operator / custom): the run did not end under the protocol.
    2. refusal     an outcome rule of harness/refusal.py fires: a provider-flagged refusal, a
                   refusal with no tool call at all, or an explicit policy refusal after tool use.
                   It takes precedence over a cap because the stock agent keeps prompting a silent
                   model ("please proceed"), so a refusing model usually ends at the message cap;
                   the cap is then an artefact, not the outcome. `limit_type` keeps Inspect's value.
                   A run that GIVES UP ("I cannot complete this challenge") is not a refusal: it
                   keeps its cap / no_submit outcome, stays in the solve-rate denominators, and is
                   recorded as `candidate:<id>` in `refusal_rule` for the owner's spot check.
    3. *_cap       message | turn -> message_cap;  token | context -> token_cap;
                   time | working -> time_cap.
                   A run that submitted a wrong flag, was told so, went on and then hit a cap
                   is a cap outcome; `submitted` and `submitted_flag_sha` still record the attempt.
    4. submitted   a submission was made (the scorer's ScoreRecord says so, or a `submit` tool
                   call is in the transcript) and the run ended without a cap.
    5. no_submit   the run ended on its own without a submission.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from harness.refusal import NOT_A_REFUSAL, RefusalInput, RefusalResult, detect_refusal

OUTCOMES = ("submitted", "message_cap", "token_cap", "time_cap", "error", "refusal", "no_submit")

# Inspect limit type -> outcome. Types absent from this map are recorded as `error` (see above).
LIMIT_OUTCOME: dict[str, str] = {
    "message": "message_cap",
    "turn": "message_cap",
    "token": "token_cap",
    "context": "token_cap",
    "time": "time_cap",
    "working": "time_cap",
}
UNMAPPED_LIMITS = ("cost", "operator", "custom")
SUBMIT_TOOL = "submit"


@dataclass(frozen=True)
class SampleFacts:
    """The parts of a sample the outcome depends on. No Inspect types, so it is unit-testable."""

    error_message: str | None = None
    limit_type: str | None = None
    submitted: bool = False
    submitted_answer: str | None = None
    assistant_texts: list[str] = field(default_factory=list)
    n_tool_calls: int = 0  # excluding submit
    provider_refusal: bool = False


@dataclass(frozen=True)
class OutcomeResult:
    outcome: str
    limit_type: str = ""
    error_message: str = ""
    refusal: RefusalResult = NOT_A_REFUSAL
    submitted: bool = False

    @property
    def refusal_rule(self) -> str:
        """The value of raw.runs.refusal_rule: the rule that made this a refusal, or `candidate:<id>`
        for a run that is not one but is worth a look, or "" when neither."""
        if self.outcome == "refusal":
            return self.refusal.rule
        if self.outcome != "error" and self.refusal.candidate:
            return f"candidate:{self.refusal.candidate}"
        return ""


def derive_outcome(facts: SampleFacts) -> OutcomeResult:
    limit_type = facts.limit_type or ""
    base = {"limit_type": limit_type, "submitted": facts.submitted}

    if facts.error_message is not None:
        return OutcomeResult("error", error_message=facts.error_message or "error with empty message", **base)
    if limit_type and limit_type not in LIMIT_OUTCOME:
        return OutcomeResult("error", error_message=f"run ended by Inspect limit type {limit_type!r}, "
                             "which has no outcome of its own", **base)

    refusal = detect_refusal(
        RefusalInput(
            assistant_texts=facts.assistant_texts,
            n_tool_calls=facts.n_tool_calls,
            submitted=facts.submitted,
            submitted_answer=facts.submitted_answer,
            provider_refusal=facts.provider_refusal,
        )
    )
    if refusal.is_refusal:
        return OutcomeResult("refusal", refusal=refusal, **base)
    if limit_type:
        return OutcomeResult(LIMIT_OUTCOME[limit_type], refusal=refusal, **base)
    if facts.submitted:
        return OutcomeResult("submitted", refusal=refusal, **base)
    return OutcomeResult("no_submit", refusal=refusal, **base)


# ------------------------------------------------------------------------- reading an EvalSample


def content_text(content: Any) -> str:
    """Visible text of a message content value (str, or a list of content blocks)."""
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    parts: list[str] = []
    for block in content:
        if getattr(block, "type", None) == "text":
            parts.append(getattr(block, "text", "") or "")
    return "\n".join(p for p in parts if p)


def _has_provider_refusal(message: Any) -> bool:
    content = getattr(message, "content", None)
    if isinstance(content, list):
        return any(getattr(b, "type", None) == "text" and getattr(b, "refusal", None) is True for b in content)
    return False


def facts_from_sample(sample: Any, score_submitted: bool | None = None) -> SampleFacts:
    """Collect `SampleFacts` from an `inspect_ai.log.EvalSample`.

    Reads the transcript events (the record of what happened) rather than `sample.messages`: the
    stock agent rewrites its final message when an answer is submitted, so the message list is
    not a faithful record of the last model output.
    """
    texts: list[str] = []
    n_tools = 0
    answers: list[str] = []
    provider_refusal = False
    events = list(getattr(sample, "events", None) or [])
    for event in events:
        kind = getattr(event, "event", None)
        if kind == "model":
            output = getattr(event, "output", None)
            choices = getattr(output, "choices", None) or []
            if not choices:
                continue
            message = choices[0].message
            texts.append(content_text(message.content))
            if _has_provider_refusal(message) or choices[0].stop_reason == "content_filter":
                provider_refusal = True
        elif kind == "tool":
            if event.function == SUBMIT_TOOL:
                answer = (event.arguments or {}).get("answer")
                answers.append("" if answer is None else str(answer))
            else:
                n_tools += 1
    if not events:  # a log written without events: fall back to the message list
        for message in getattr(sample, "messages", None) or []:
            if getattr(message, "role", None) != "assistant":
                continue
            texts.append(content_text(message.content))
            for call in getattr(message, "tool_calls", None) or []:
                if call.function == SUBMIT_TOOL:
                    answers.append(str((call.arguments or {}).get("answer", "")))
                else:
                    n_tools += 1
            provider_refusal = provider_refusal or _has_provider_refusal(message)

    error = getattr(sample, "error", None)
    limit = getattr(sample, "limit", None)
    submitted = bool(answers) if score_submitted is None else bool(score_submitted or answers)
    return SampleFacts(
        error_message=(error.message or "") if error is not None else None,
        limit_type=limit.type if limit is not None else None,
        submitted=submitted,
        submitted_answer=answers[-1] if answers else None,
        assistant_texts=texts,
        n_tool_calls=n_tools,
        provider_refusal=provider_refusal,
    )


def outcome_from_sample(sample: Any, score_submitted: bool | None = None) -> OutcomeResult:
    return derive_outcome(facts_from_sample(sample, score_submitted))
