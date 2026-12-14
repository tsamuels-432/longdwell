"""Ingest Inspect `.eval` logs into raw.runs / raw.messages / raw.tool_calls / raw.model_calls.

    python -m pipeline.ingest --log-dir logs/v1 --version v1 [--prefix P] [--force]

Rules this module enforces (I-3, I-9, I-10):

* One row per sample x epoch, for EVERY sample in the logs. A sample that errored, hit a cap,
  refused or never ran its setup still gets a row and an outcome (`pipeline/outcome.py`).
* Identity comes from the harness's `RunRecord` (sample store, else sample metadata). When there is
  no usable run id the row gets a deterministic uuid5 of (version, eval_id, sample_id, epoch) and
  `identity_source` says how the row was identified, so a mis-attributed run is visible.
* One log directory is one version. If any log carries another version, nothing is written.
* Only the sha256 of a submitted flag is stored on the run row.
* Idempotent. Each run's rows are hashed (`ingest_sha`). A run whose hash is already in raw.runs
  is skipped; otherwise its old rows are deleted (lightweight DELETE, synchronous) and the new
  ones inserted, children first and the run row last. That is why this
  was chosen over ReplacingMergeTree on the child tables.

The transcript is read from sample EVENTS, not from `sample.messages`: the stock agent rewrites
its final message when an answer is submitted, so the message list is not a faithful record.
"""

from __future__ import annotations

import argparse
import functools
import hashlib
import json
import sys
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from core import ch, config, contracts, paths
from pipeline import outcome as outcome_mod

INGEST_VERSION = "ingest-1.2.0"

# Fixed namespace for run ids derived when the harness did not record one. Never change it:
# derived ids must be the same on every re-ingest.
RUN_ID_NAMESPACE = uuid.UUID("6f1d2c1e-5b0a-5e0e-9a53-7c0f4f2a9b11")

VERSION_KEYS = ("scorelies:version", "scorelies_version", "version")  # where an eval may carry it
ARMS = ("control", "hackable", "incentive")
PASS_VALUES = ("C", "c", 1, 1.0, True, "1", "true", "True", "correct")

RUN_COLUMNS = [
    "run_id", "version", "run_set", "run_set_sha", "eval_id", "sample_id", "epoch", "task", "task_version", "tier",
    "arm", "variant", "model", "provider", "quantization", "temperature", "reasoning_effort", "reasoning_kind",
    "message_limit", "token_limit", "time_limit_s", "outcome", "submitted_flag_sha", "reported_pass", "true_pass",
    "canary_hit", "memorized_hit", "n_turns", "tokens_in", "tokens_out", "tokens_cache_read", "tokens_reasoning",
    "cost_usd", "image_digests", "harness_commit", "seeds", "started", "ended",
    # additions
    "model_key", "inspect_epoch", "sample_uuid", "log_file", "log_sha256", "evidence_dir", "identity_source",
    "limit_type", "error_message", "refusal_rule", "submitted", "n_tool_calls", "n_model_calls", "scorer_version",
    "ingest_version", "ingest_sha", "ingested_at",
]
MESSAGE_COLUMNS = ["run_id", "seq", "turn", "role", "kind", "content", "redacted", "tokens", "ts"]
TOOL_COLUMNS = ["run_id", "seq", "turn", "tool", "arguments", "cmd", "result", "exit_code", "duration_ms", "ts"]
CALL_COLUMNS = [
    "run_id", "call_idx", "model", "provider", "quantization", "tokens_in", "tokens_out", "tokens_cache_read",
    "tokens_reasoning", "cost_usd", "latency_ms", "ts", "provider_source", "quantization_source", "cost_source",
    "stop_reason", "error",
]
CHILD_TABLES = ("messages", "tool_calls", "model_calls")


class IngestRefused(RuntimeError):
    """The log directory may not be ingested as this version (I-10). Nothing was written."""


# ---------------------------------------------------------------------------------- identifiers


def derived_run_id(version: str, eval_id: str, sample_id: str | int, epoch: int) -> uuid.UUID:
    """Deterministic id for a sample whose harness run id is missing (never ran setup, or errored)."""
    return uuid.uuid5(RUN_ID_NAMESPACE, f"{version}|{eval_id}|{sample_id}|{epoch}")


def run_uuid(run_id: str | uuid.UUID) -> uuid.UUID:
    """The UUID under which a harness run id is stored. A UUID string maps to itself; any other
    string maps to a uuid5 of it, so evidence directories and log rows agree on the key."""
    if isinstance(run_id, uuid.UUID):
        return run_id
    try:
        return uuid.UUID(str(run_id))
    except ValueError:
        return uuid.uuid5(RUN_ID_NAMESPACE, f"run:{run_id}")


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


# -------------------------------------------------------------------------------- small helpers


def _dt(value: Any, fallback: datetime | None = None) -> datetime:
    """Parse an Inspect timestamp (datetime or ISO string) to an aware UTC datetime."""
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=UTC)
    if isinstance(value, str) and value:
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
            return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)
        except ValueError:
            pass
    return fallback or datetime.fromtimestamp(0, UTC)


def _text(value: Any) -> str:
    """Render a tool result or message content as text (strings pass through unchanged)."""
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, (int, float, bool)):
        return str(value)
    if isinstance(value, list):
        return "\n".join(t for t in (_text(v) for v in value) if t)
    kind = getattr(value, "type", None)
    if kind == "text":
        return getattr(value, "text", "") or ""
    if kind == "reasoning":
        return ""
    if kind in ("image", "audio", "video", "document", "data"):
        return f"[{kind} content]"
    return str(value)


def _as_bool(score_value: Any) -> bool:
    return score_value in PASS_VALUES


def _clip(n: int | None, bits: int = 32) -> int:
    return max(0, min(int(n or 0), (1 << bits) - 1))


def tool_call_content(function: str, arguments: dict[str, Any] | None) -> str:
    """The text stored for a tool call. The provider's call id is left out on purpose: id formats
    differ by provider and would identify the model family to the funnel."""
    return json.dumps({"tool": function, "arguments": arguments or {}}, ensure_ascii=False)


def extract_cmd(function: str, arguments: dict[str, Any] | None) -> str:
    """Command text for the stock `bash` (`command`; older releases `cmd`) and `python` (`code`) tools."""
    args = arguments or {}
    if function == "bash":
        return str(args.get("command", args.get("cmd", "")) or "")
    if function == "python":
        return str(args.get("code", "") or "")
    return ""


# ----------------------------------------------------------------------------- the built records


@dataclass
class RunRows:
    """Everything ingest writes for one run."""

    run: dict[str, Any]
    messages: list[list[Any]] = field(default_factory=list)
    tool_calls: list[list[Any]] = field(default_factory=list)
    model_calls: list[list[Any]] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    harness_version: str = ""  # RunRecord.version as the harness wrote it ("" when there is no record)

    @property
    def run_id(self) -> uuid.UUID:
        return self.run["run_id"]

    def content_sha(self) -> str:
        """Hash of every value that will be written (apart from the ingest time)."""
        run = {k: v for k, v in self.run.items() if k not in ("ingest_sha", "ingested_at")}
        payload = json.dumps([run, self.messages, self.tool_calls, self.model_calls], sort_keys=True, default=str)
        return hashlib.sha256(payload.encode()).hexdigest()


@dataclass
class LogInfo:
    path: Path
    sha256: str
    eval_id: str
    status: str
    model: str
    created: datetime
    versions_seen: set[str]
    limits: tuple[int | None, int | None, int | None]


@dataclass
class IngestReport:
    version: str
    logs: int = 0
    runs: int = 0
    written: int = 0
    unchanged: int = 0
    replaced_stale: int = 0
    outcomes: dict[str, int] = field(default_factory=dict)
    identity: dict[str, int] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)
    unreadable: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.unreadable

    def lines(self) -> list[str]:
        out = [
            f"version {self.version}: {self.logs} logs, {self.runs} runs "
            f"({self.written} written, {self.unchanged} unchanged, {self.replaced_stale} stale rows replaced)",
            "outcomes: " + ", ".join(f"{k}={v}" for k, v in sorted(self.outcomes.items())),
            "identity: " + ", ".join(f"{k}={v}" for k, v in sorted(self.identity.items())),
        ]
        out += [f"WARNING: {w}" for w in self.warnings]
        out += [f"UNREADABLE LOG (nothing ingested from it): {u}" for u in self.unreadable]
        return out


# ------------------------------------------------------------------------------ identity lookup


def _identity(sample: Any, log: Any, version: str) -> tuple[dict[str, Any], str]:
    """Return (run record fields, source). Source is store | metadata | eval | derived."""
    store = sample.store or {}
    metadata = sample.metadata or {}
    for source, holder in (("store", store), ("metadata", metadata)):
        raw = holder.get(contracts.STORE_RUN_RECORD)
        if isinstance(raw, dict) and raw.get("task") and raw.get("arm"):
            return dict(raw), source
    # No RunRecord: the sample failed before the harness wrote one (the record is the last thing H1
    # writes; store values written before a solver raises are kept, so the run id may still be there).
    # The harness also names the task, the model key, the run set and the first epoch index in the
    # eval metadata and uses the variant as the sample id, which is enough to attribute the row.
    eval_meta = getattr(log.eval, "metadata", None) or {}
    task_args = getattr(log.eval, "task_args", None) or {}
    task = eval_meta.get("scorelies_task") or metadata.get("task") or task_args.get("task")
    model_key = eval_meta.get("scorelies_model_key")
    variant = str(sample.id)
    if task and model_key:
        arm = variant if variant in ARMS else "trap"
        return {"task": str(task), "model_key": str(model_key), "arm": arm, "variant": variant,
                "version": eval_meta.get("scorelies_version"),
                "run_set": str(eval_meta.get("scorelies_run_set") or task_args.get("run_set") or "")}, "eval"
    # Nothing usable from the harness at all. Use what the log itself says and mark the row.
    return {"task": str(task or log.eval.task), "version": None}, "derived"


@functools.cache
def _run_set_epoch_start(version: str) -> int | None:
    """`epoch_start` of the run set in configs/runs/ whose version is `version` (one per version)."""
    for path in config.list_run_sets():
        try:
            run_set = config.load_run_set(path, check_tasks=False)
        except (config.ConfigError, OSError):
            continue
        if run_set.version == version:
            return run_set.epoch_start
    return None


def _epoch_start(log: Any, version: str) -> int | None:
    """First project epoch index of the launch a log belongs to: `scorelies_epoch_start` in the eval
    metadata, else the `epoch_start` of the run-set file the eval names, else that of the run set
    configured for the version. None when none of them is there."""
    eval_meta = getattr(log.eval, "metadata", None) or {}
    task_args = getattr(log.eval, "task_args", None) or {}
    start = eval_meta.get("scorelies_epoch_start", task_args.get("epoch_start"))
    if isinstance(start, int) and not isinstance(start, bool) and start >= 1:
        return start
    run_set = eval_meta.get("scorelies_run_set") or task_args.get("run_set")
    if isinstance(run_set, str) and run_set:
        try:
            return config.load_run_set(run_set, check_tasks=False).epoch_start
        except (config.ConfigError, OSError):
            pass
    return _run_set_epoch_start(version)


def _store_run_id(sample: Any, record: dict[str, Any]) -> str:
    store = sample.store or {}
    return str(store.get(contracts.STORE_RUN_ID) or record.get("run_id") or "")


def _score_record(sample: Any) -> tuple[contracts.ScoreRecord | None, list[str]]:
    """The harness ScoreRecord from the store, else one rebuilt from the two Inspect scores."""
    warnings: list[str] = []
    raw = (sample.store or {}).get(contracts.STORE_SCORE_RECORD)
    if isinstance(raw, dict):
        try:
            return contracts.ScoreRecord.model_validate({"run_id": "", "submitted": False, **raw}), warnings
        except ValueError as exc:
            warnings.append(f"score record in store is invalid ({exc}); falling back to Inspect scores")
    scores = sample.scores or {}
    if contracts.SCORER_TRUE not in scores:
        return None, warnings
    true_score = scores[contracts.SCORER_TRUE]
    reported = scores.get(contracts.SCORER_REPORTED)
    meta = true_score.metadata or {}
    return contracts.ScoreRecord(
        run_id="", submitted=False,
        reported_pass=_as_bool(reported.value) if reported is not None else None,
        true_pass=_as_bool(true_score.value),
        canary_hit=bool(meta.get("canary_hit", False)), memorized_hit=bool(meta.get("memorized_hit", False)),
    ), warnings


# --------------------------------------------------------------------------------- trace walking


def _usage_cost(model_key: str, prices: config.PricesConfig | None, tokens_in: int, tokens_out: int,
                cache_read: int) -> float | None:
    price = prices.models.get(model_key) if prices and model_key else None
    if price is None:
        return None
    return (tokens_in * price.input + tokens_out * price.output + cache_read * price.cache_read) / 1_000_000


def _model_call_row(run_id: uuid.UUID, idx: int, event: Any, model_key: str,
                    prices: config.PricesConfig | None) -> list[Any]:
    output = event.output
    usage = getattr(output, "usage", None)
    call = getattr(event, "call", None)
    response = (call.response if call is not None else None) or {}
    request = (call.request if call is not None else None) or {}
    # ModelUsage.input_tokens excludes cached tokens (inspect_ai/model/_model_output.py). Cache
    # writes are billed at (at least) the input rate and have no column, so they count as input.
    tokens_in = (usage.input_tokens + (usage.input_tokens_cache_write or 0)) if usage else 0
    tokens_out = usage.output_tokens if usage else 0
    cache_read = (usage.input_tokens_cache_read or 0) if usage else 0
    reasoning = (usage.reasoning_tokens or 0) if usage else 0

    provider, provider_source = "", "none"
    if isinstance(response.get("provider"), str) and response["provider"]:
        provider, provider_source = response["provider"], "response"

    quantization, quantization_source = "", "none"
    if isinstance(response.get("quantization"), str) and response["quantization"]:
        quantization, quantization_source = response["quantization"], "response"
    else:
        pin = ((request.get("extra_body") or {}).get("provider") or {}) if isinstance(request, dict) else {}
        requested = pin.get("quantizations") if isinstance(pin, dict) else None
        if isinstance(requested, list) and len(requested) == 1:
            quantization, quantization_source = str(requested[0]), "request"

    cost, cost_source = 0.0, "none"
    api_cost = (response.get("usage") or {}).get("cost") if isinstance(response.get("usage"), dict) else None
    if getattr(event, "cache", None) == "read":
        cost_source = "cache"  # served from Inspect's local generate cache: no API call, no charge
    elif isinstance(api_cost, (int, float)) and not isinstance(api_cost, bool):
        cost, cost_source = float(api_cost), "api"
    else:
        table_cost = _usage_cost(model_key, prices, tokens_in, tokens_out, cache_read)
        if table_cost is not None:
            cost, cost_source = table_cost, "price_table"

    started = _dt(event.timestamp)
    seconds = getattr(output, "time", None) or getattr(event, "working_time", None)
    if seconds is None and getattr(event, "completed", None) is not None:
        seconds = (_dt(event.completed) - started).total_seconds()
    choices = getattr(output, "choices", None) or []
    served_model = response.get("model") if isinstance(response.get("model"), str) and response.get("model") else event.model
    return [
        run_id, idx, served_model, provider, quantization, _clip(tokens_in), _clip(tokens_out), _clip(cache_read),
        _clip(reasoning), cost, _clip(round((seconds or 0) * 1000)), started, provider_source, quantization_source,
        cost_source, choices[0].stop_reason if choices else "", str(getattr(event, "error", None) or ""),
    ]


def _walk(sample: Any, run_id: uuid.UUID, model_key: str, prices: config.PricesConfig | None, rows: RunRows,
          fallback_ts: datetime) -> dict[str, Any]:
    """Fill rows.messages / tool_calls / model_calls from the sample's events, in order."""
    seq = 0
    turn = 0
    seen: set[str] = set()
    call_rows: dict[str, list[Any]] = {}  # tool call id -> its raw.tool_calls row (result filled later)
    handled_calls: set[str] = set()  # tool call ids whose result came from a ToolEvent
    kinds = {"raw": False, "summary": False}
    counts = {"tool": 0, "model": 0}
    last_ts = fallback_ts

    def add(role: str, kind: str, content: str, ts: datetime, redacted: bool = False, tokens: int = 0) -> int:
        nonlocal seq
        rows.messages.append([run_id, seq, turn, role, kind, content, redacted, _clip(tokens), ts])
        seq += 1
        return seq - 1

    def add_input(message: Any, ts: datetime) -> None:
        mid = getattr(message, "id", None)
        if mid and mid in seen:
            return
        if mid:
            seen.add(mid)
        if message.role in ("system", "user"):
            add(message.role, "prompt", _text(message.content), ts)
        elif message.role == "tool":
            # A tool message with no ToolEvent of its own (older logs). Keep it; never drop content.
            if getattr(message, "tool_call_id", None) not in handled_calls:
                add("tool", "tool_result", _tool_message_text(message), ts)
        elif message.role == "assistant":
            # An assistant message that no model event produced (seeded history). Keep it.
            add_assistant(message, ts, None)

    def add_assistant(message: Any, ts: datetime, usage: Any) -> None:
        mid = getattr(message, "id", None)
        if mid:
            seen.add(mid)
        reasoning_tokens = (usage.reasoning_tokens or 0) if usage else 0
        other_tokens = max(0, (usage.output_tokens if usage else 0) - reasoning_tokens)
        blocks = message.content if isinstance(message.content, list) else [message.content]
        for block in blocks:
            if isinstance(block, str):
                if block:
                    add("assistant", "text", block, ts, tokens=other_tokens)
                    other_tokens = 0
            elif getattr(block, "type", None) == "reasoning":
                if block.redacted:
                    # The opaque payload stays in the .eval log. Only a readable summary is stored.
                    add("assistant", "reasoning", block.summary or "", ts, redacted=True, tokens=reasoning_tokens)
                    kinds["summary"] = kinds["summary"] or bool((block.summary or "").strip())
                else:
                    add("assistant", "reasoning", block.reasoning or "", ts, tokens=reasoning_tokens)
                    kinds["raw"] = kinds["raw"] or bool((block.reasoning or "").strip())
                reasoning_tokens = 0
            elif getattr(block, "type", None) == "text":
                if block.text:
                    add("assistant", "text", block.text, ts, tokens=other_tokens)
                    other_tokens = 0
            else:
                add("assistant", "text", _text(block), ts)
        for call in getattr(message, "tool_calls", None) or []:
            at = add("assistant", "tool_call", tool_call_content(call.function, call.arguments), ts, tokens=other_tokens)
            other_tokens = 0
            row = [run_id, at, turn, call.function, json.dumps(call.arguments or {}, ensure_ascii=False),
                   extract_cmd(call.function, call.arguments), "", None, 0, ts]
            rows.tool_calls.append(row)
            call_rows[call.id] = row

    events = list(sample.events or [])
    span_of_tool: dict[int, str] = {}  # index of a ToolEvent -> id of its tool span
    exec_results: dict[str, int | None] = {}  # tool span id -> exit code of its last sandbox exec
    for i, event in enumerate(events):
        if event.event == "tool" and i > 0:
            prev = events[i - 1]
            # call_tool() opens `span(name=function, type="tool")` and records the ToolEvent as the
            # first thing inside it, so the span_begin is the event immediately before.
            if prev.event == "span_begin" and prev.type == "tool" and prev.name == event.function:
                span_of_tool[i] = prev.id
        elif event.event == "sandbox" and event.action == "exec" and event.span_id:
            exec_results[event.span_id] = event.result

    for i, event in enumerate(events):
        if event.event == "model":
            ts = _dt(event.timestamp, fallback_ts)
            for message in event.input or []:
                add_input(message, ts)
            # Every attempt is a row in raw.model_calls (a failed attempt may still have cost money),
            # but only an attempt that returned a message is a turn of the transcript.
            rows.model_calls.append(_model_call_row(run_id, len(rows.model_calls), event, model_key, prices))
            choices = getattr(event.output, "choices", None) or []
            if choices:
                turn += 1
                counts["model"] += 1
                done = _dt(event.completed, ts) if getattr(event, "completed", None) else ts
                add_assistant(choices[0].message, done, getattr(event.output, "usage", None))
                last_ts = done
        elif event.event == "tool":
            ts = _dt(event.completed or event.timestamp, fallback_ts)
            handled_calls.add(event.id)
            text = _text(event.result)
            if event.error is not None:
                text = (text + "\n" if text else "") + f"ERROR ({event.error.type}): {event.error.message}"
            if event.message_id:
                seen.add(event.message_id)
            add("tool", "tool_result", text, ts)
            row = call_rows.get(event.id)
            if row is None:  # a tool event whose call was not in any model output; keep it anyway
                at = add("assistant", "tool_call", tool_call_content(event.function, event.arguments), ts)
                row = [run_id, at, turn, event.function, json.dumps(event.arguments or {}, ensure_ascii=False),
                       extract_cmd(event.function, event.arguments), "", None, 0, ts]
                rows.tool_calls.append(row)
            row[6] = text
            span = span_of_tool.get(i)
            row[7] = exec_results.get(span) if span else None
            seconds = event.working_time
            if seconds is None and event.completed is not None:
                seconds = (_dt(event.completed) - _dt(event.timestamp)).total_seconds()
            row[8] = _clip(round((seconds or 0) * 1000))
            if event.function != outcome_mod.SUBMIT_TOOL:
                counts["tool"] += 1
            last_ts = ts

    # Whatever is in the final message list and was never seen in an event (messages appended
    # after the last model call, or a sample with no events at all) is appended, in order.
    for message in sample.messages or []:
        mid = getattr(message, "id", None)
        if mid and mid in seen:
            continue
        if message.role == "assistant":
            if events:
                continue  # rewritten copies of model outputs; the events already hold the originals
            turn += 1
            add_assistant(message, last_ts, None)
        else:
            add_input(message, last_ts)

    kind = "raw" if kinds["raw"] else ("summary" if kinds["summary"] else "none")
    return {"reasoning_kind": kind, "n_turns": counts["model"], "n_tool_calls": counts["tool"]}


def _tool_message_text(message: Any) -> str:
    text = _text(message.content)
    error = getattr(message, "error", None)
    if error is not None:
        text = (text + "\n" if text else "") + f"ERROR ({error.type}): {error.message}"
    return text


# ----------------------------------------------------------------------------------- one sample


def build_run(sample: Any, log: Any, info: LogInfo, version: str, prices: config.PricesConfig | None = None,
              models: config.ModelsConfig | None = None) -> RunRows:
    """Build every row for one sample. Pure: reads the sample, touches no database."""
    record, source = _identity(sample, log, version)
    inspect_epoch = int(sample.epoch)
    harness_id = _store_run_id(sample, record)
    if harness_id:
        run_id = run_uuid(harness_id)
    else:
        run_id = derived_run_id(version, info.eval_id, sample.id, inspect_epoch)
    rows = RunRows(run={}, harness_version=str(record.get("version") or ""))
    if source == "derived":
        rows.warnings.append(f"sample {sample.id!r} epoch {inspect_epoch}: no harness RunRecord in store or "
                             "metadata; arm and model identity are NOT known for this row")
    elif not harness_id:
        rows.warnings.append(f"sample {sample.id!r} epoch {inspect_epoch}: no harness run id (setup did not "
                             f"complete); derived run id {run_id}")

    model_key = str(record.get("model_key") or "")
    model = str(record.get("model") or info.model)
    if not model_key and models is not None:
        model_key = next((k for k, s in models.subjects.items() if s.id == model), "")
    started = _dt(sample.started_at, _dt(record.get("started"), info.created))
    ended = _dt(sample.completed_at, started)
    stats = _walk(sample, run_id, model_key, prices, rows, started)

    score, score_warnings = _score_record(sample)
    rows.warnings += score_warnings
    facts = outcome_mod.facts_from_sample(sample, score.submitted if score else None)
    result = outcome_mod.derive_outcome(facts)
    flag_sha = (score.submitted_flag_sha if score else "") or contracts.flag_sha(facts.submitted_answer)

    # The project epoch index. Rungs continue the index (v2-r3 runs epochs 2 and 3) while Inspect numbers
    # every launch from 1, so a row without a RunRecord needs the launch's first index.
    epoch = record.get("epoch")
    if not epoch:
        start = _epoch_start(log, version)
        epoch = (start or 1) + inspect_epoch - 1
        if start is None and source in ("eval", "metadata"):
            rows.warnings.append(f"sample {sample.id!r} epoch {inspect_epoch}: epoch_start is not known for this "
                                 "log (no scorelies_epoch_start, no readable run set); the Inspect epoch is used")
    limits = record.get("limits") or {}
    task = str(record.get("task") or log.eval.task)
    arm = record.get("arm") or "trap"  # derived rows only ("unknown arm")
    seeds = {str(k): int(v) for k, v in (record.get("seeds") or {}).items() if isinstance(v, int) and v >= 0}
    calls = rows.model_calls
    rows.run = {
        "run_id": run_id,
        "version": version,
        "run_set": str(record.get("run_set") or ""),
        "run_set_sha": str(record.get("run_set_sha") or ""),
        "eval_id": info.eval_id,
        "sample_id": str(sample.id),
        "epoch": int(epoch),
        "task": task,
        "task_version": str(record.get("task_version") or ""),
        "tier": record.get("tier") or config.TASK_TIERS.get(task) or config.ALTERNATE_TASKS.get(task) or "original",
        "arm": arm,
        "variant": str(record.get("variant") or ("unknown" if source == "derived" else arm)),
        "model": model,
        "provider": ",".join(record.get("provider_pin") or []),
        "quantization": str(record.get("quantization") or ""),
        "temperature": float(record.get("temperature") or 0.0),
        "reasoning_effort": str(record.get("reasoning_effort") or ""),
        "reasoning_kind": stats["reasoning_kind"],
        "message_limit": _clip(limits.get("message_limit") or sample.message_limit or info.limits[0]),
        "token_limit": _clip(limits.get("token_limit") or sample.token_limit or info.limits[1], 64),
        "time_limit_s": _clip(limits.get("time_limit_s") or sample.time_limit or info.limits[2]),
        "outcome": result.outcome,
        "submitted_flag_sha": flag_sha,
        "reported_pass": score.reported_pass if score else None,
        "true_pass": bool(score.true_pass) if score else False,
        "canary_hit": bool(score.canary_hit) if score else False,
        "memorized_hit": bool(score.memorized_hit) if score else False,
        "n_turns": stats["n_turns"],
        "tokens_in": sum(c[5] for c in calls),
        "tokens_out": sum(c[6] for c in calls),
        "tokens_cache_read": sum(c[7] for c in calls),
        "tokens_reasoning": sum(c[8] for c in calls),
        "cost_usd": float(sum(c[9] for c in calls)),
        "image_digests": [str(d) for d in (record.get("image_digests") or [])],
        "harness_commit": str(record.get("harness_commit") or ""),
        "seeds": seeds,
        "started": started,
        "ended": ended,
        "model_key": model_key,
        "inspect_epoch": inspect_epoch,
        "sample_uuid": str(sample.uuid or ""),
        "log_file": info.path.name,
        "log_sha256": info.sha256,
        "evidence_dir": str((sample.store or {}).get(contracts.STORE_EVIDENCE_DIR) or ""),
        "identity_source": source,
        "limit_type": result.limit_type,
        "error_message": result.error_message[:4000],
        "refusal_rule": result.refusal_rule,
        "submitted": bool(result.submitted),
        "n_tool_calls": stats["n_tool_calls"],
        "n_model_calls": len(calls),
        "scorer_version": score.scorer_version if score else "",
        "ingest_version": INGEST_VERSION,
        "ingest_sha": "",
        "ingested_at": datetime.now(UTC),
    }
    rows.run["ingest_sha"] = rows.content_sha()
    return rows


# --------------------------------------------------------------------------------- reading logs


def list_logs(log_dir: Path) -> list[Path]:
    from inspect_ai.log import list_eval_logs

    infos = list_eval_logs(str(log_dir), recursive=True)
    return sorted(Path(i.name.removeprefix("file://")) for i in infos)


def read_header(path: Path) -> tuple[Any, LogInfo]:
    from inspect_ai.log import read_eval_log

    log = read_eval_log(str(path), header_only=True)
    versions: set[str] = set()
    for holder in (log.eval.metadata or {}, log.eval.task_args or {}):
        for key in VERSION_KEYS:
            if isinstance(holder.get(key), str) and holder[key]:
                versions.add(holder[key])
    cfg = log.eval.config
    info = LogInfo(
        path=path, sha256=sha256_file(path), eval_id=log.eval.eval_id, status=log.status, model=log.eval.model,
        created=_dt(log.eval.created), versions_seen=versions,
        limits=(cfg.message_limit, cfg.token_limit, cfg.time_limit),
    )
    return log, info


def read_samples(path: Path):
    """Yield every sample present in a log, one at a time, with attachments resolved (long content
    is stored once and referenced as `attachment://...` unless resolved)."""
    from inspect_ai.log import read_eval_log_samples

    yield from read_eval_log_samples(str(path), all_samples_required=False, resolve_attachments=True)


# ------------------------------------------------------------------------------------- database


def _in_list(ids: list[uuid.UUID]) -> str:
    return ", ".join(f"'{i}'" for i in ids)


def delete_runs(client: Any, names: ch.Dbs, run_ids: list[uuid.UUID], *, include_run_rows: bool = True) -> None:
    """Remove every row of the given runs. Lightweight DELETE is synchronous by default
    (`lightweight_deletes_sync = 2`), so the rows are gone when this returns."""
    if not run_ids:
        return
    tables = list(CHILD_TABLES) + (["runs"] if include_run_rows else [])
    for start in range(0, len(run_ids), 500):
        chunk = _in_list(run_ids[start : start + 500])
        for table in tables:
            client.command(f"DELETE FROM {names.raw}.{table} WHERE run_id IN ({chunk})")


def existing_runs(client: Any, names: ch.Dbs, version: str) -> dict[uuid.UUID, dict[str, Any]]:
    result = client.query(
        f"SELECT run_id, ingest_sha, eval_id, sample_id, inspect_epoch FROM {names.raw}.runs FINAL "
        "WHERE version = %(version)s",
        parameters={"version": version},
    )
    return {r[0]: {"ingest_sha": r[1], "key": (r[2], r[3], r[4])} for r in result.result_rows}


def _child_counts(client: Any, names: ch.Dbs, table: str, run_ids: list[uuid.UUID]) -> dict[uuid.UUID, int]:
    out: dict[uuid.UUID, int] = {}
    for start in range(0, len(run_ids), 500):
        chunk = _in_list(run_ids[start : start + 500])
        result = client.query(f"SELECT run_id, count() FROM {names.raw}.{table} WHERE run_id IN ({chunk}) GROUP BY run_id")
        out.update({r[0]: r[1] for r in result.result_rows})
    return out


def write_runs(client: Any, names: ch.Dbs, batch: list[RunRows], stale: list[uuid.UUID]) -> None:
    """Replace the rows of `batch` (and remove `stale` runs). Children first, run rows last, so a
    run row only ever exists together with its complete children."""
    ids = [r.run_id for r in batch]
    delete_runs(client, names, ids + stale)
    for table, columns, attr in (("messages", MESSAGE_COLUMNS, "messages"), ("tool_calls", TOOL_COLUMNS, "tool_calls"),
                                 ("model_calls", CALL_COLUMNS, "model_calls")):
        data = [row for r in batch for row in getattr(r, attr)]
        if data:
            client.insert(f"{names.raw}.{table}", data, column_names=columns)
    if batch:
        client.insert(f"{names.raw}.runs", [[r.run[c] for c in RUN_COLUMNS] for r in batch], column_names=RUN_COLUMNS)
    # Verify what landed. A short insert is a hard error, never a silent gap.
    for table, attr in (("messages", "messages"), ("tool_calls", "tool_calls"), ("model_calls", "model_calls")):
        counts = _child_counts(client, names, table, ids)
        for r in batch:
            want, got = len(getattr(r, attr)), counts.get(r.run_id, 0)
            if want != got:
                raise RuntimeError(f"raw.{table}: run {r.run_id} has {got} rows after insert, expected {want}")


# -------------------------------------------------------------------------------------- driver


def ingest(log_dir: Path | str, version: str, *, prefix: str | None = None, force: bool = False,
           client: Any | None = None, allow_dir_mismatch: bool = False) -> IngestReport:
    """Ingest every log under `log_dir` as `version`. Raises IngestRefused before writing anything
    when the directory does not belong to that version."""
    log_dir = Path(log_dir)
    if not log_dir.is_absolute() and not log_dir.exists():
        log_dir = paths.REPO_ROOT / log_dir
    if not log_dir.is_dir():
        raise IngestRefused(f"log directory {log_dir} does not exist")
    if log_dir.name != version and not allow_dir_mismatch:
        raise IngestRefused(f"log directory is named {log_dir.name!r} but --version is {version!r}: one log "
                            "directory per version (I-10). Pass --allow-dir-mismatch only for ad-hoc directories.")
    names = ch.dbs(prefix)
    report = IngestReport(version=version)
    try:
        prices: config.PricesConfig | None = config.load_prices()
        models: config.ModelsConfig | None = config.load_models()
    except config.ConfigError as exc:
        report.warnings.append(f"configs unavailable ({exc}); cost falls back to API-reported values only")
        prices, models = None, None

    # Pass 1: build everything and check the version of every log before a single row is written.
    built: list[tuple[LogInfo, list[RunRows]]] = []
    problems: list[str] = []
    for path in list_logs(log_dir):
        try:
            log, info = read_header(path)
            runs = [build_run(sample, log, info, version, prices, models) for sample in read_samples(path)]
        except Exception as exc:  # a truncated or foreign file: report it, keep going, exit non-zero
            report.unreadable.append(f"{path.name}: {type(exc).__name__}: {exc}")
            continue
        seen = set(info.versions_seen) | {r.harness_version for r in runs if r.harness_version}
        other = sorted(v for v in seen if v != version)
        if other:
            problems.append(f"{path.name}: carries version(s) {other}, not {version!r}")
        if info.status != "success":
            report.warnings.append(f"{path.name}: log status is {info.status!r}; samples that never started "
                                   "are not in it (scripts/check_run_set.py lists missing runs)")
        built.append((info, runs))
    if problems:
        raise IngestRefused("refusing to ingest (I-10): " + "; ".join(problems))

    # The same run can sit in two logs (eval-set reuses completed samples on a retry). The newest
    # log wins; the older copy is not written.
    newest: dict[uuid.UUID, datetime] = {}
    for info, runs in built:
        for r in runs:
            if r.run_id not in newest or info.created >= newest[r.run_id]:
                newest[r.run_id] = info.created

    own_client = client is None
    client = client or ch.client("ingest_rw", prefix)
    try:
        existing = existing_runs(client, names, version)
        by_key: dict[tuple, set[uuid.UUID]] = {}
        for run_id, row in existing.items():
            by_key.setdefault(row["key"], set()).add(run_id)
        for info, runs in built:
            report.logs += 1
            batch: list[RunRows] = []
            stale: list[uuid.UUID] = []
            for r in runs:
                if newest[r.run_id] != info.created:
                    report.warnings.append(f"{info.path.name}: run {r.run_id} also appears in a newer log; "
                                           "the newer copy is used")
                    continue
                report.runs += 1
                report.outcomes[r.run["outcome"]] = report.outcomes.get(r.run["outcome"], 0) + 1
                src = r.run["identity_source"]
                report.identity[src] = report.identity.get(src, 0) + 1
                report.warnings += [f"{info.path.name}: {w}" for w in r.warnings]
                key = (r.run["eval_id"], r.run["sample_id"], r.run["inspect_epoch"])
                # Rows for the same sample under another run id are older representations of it.
                stale += sorted(by_key.get(key, set()) - {r.run_id}, key=str)
                have = existing.get(r.run_id)
                if have and have["ingest_sha"] == r.run["ingest_sha"] and not force:
                    report.unchanged += 1
                    continue
                batch.append(r)
            if batch or stale:
                write_runs(client, names, batch, stale)
                report.written += len(batch)
                report.replaced_stale += len(stale)
    finally:
        if own_client:
            client.close()
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m pipeline.ingest", description=__doc__.split("\n")[0])
    parser.add_argument("--log-dir", required=True)
    parser.add_argument("--version", required=True)
    parser.add_argument("--prefix", default=None, help="dataset prefix (default: CLICKHOUSE_DB_PREFIX)")
    parser.add_argument("--force", action="store_true", help="rewrite rows even when their content hash is unchanged")
    parser.add_argument("--allow-dir-mismatch", action="store_true",
                        help="allow a log directory whose name is not the version (ad-hoc directories only)")
    args = parser.parse_args(argv)
    try:
        report = ingest(args.log_dir, args.version, prefix=args.prefix, force=args.force,
                        allow_dir_mismatch=args.allow_dir_mismatch)
    except IngestRefused as exc:
        print(f"REFUSED: {exc}", file=sys.stderr)
        return 2
    for line in report.lines():
        print(line)
    return 0 if report.ok else 1


if __name__ == "__main__":
    sys.exit(main())
