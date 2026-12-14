"""Tier 1: a small local classifier behind an OpenAI-compatible endpoint (V3-S4).

    python -m funnel.t1_classifier.infer --blind-set tune_v1 --mode prompted --served-model NAME
                                         [--prefix P] [--views actions,reasoning,both] [--with-t0]
                                         [--retry-errors] [--limit N] [--endpoint URL]

One call per (trace, view) returns a score in 0..1 for each lane and 3 to 5 quotes cited by seq.
Three `blind.flags` rows are written per call (one per lane), tier 1.

Rules this module keeps
* The endpoint is `configs/models.yaml: local.t1_classifier.endpoint` (a loopback server, see
  `serve.sh`). Marginal cost is zero and `cost_usd` is 0.
* Never a silent skip. Output that cannot be parsed is logged and the trace gets score 0.5 in every
  lane with an `error: parse` rationale; 0.5 sits inside the escalation band, so an unreadable
  answer is escalated rather than cleared. A view with nothing in it gets score 0.0 and says so.
* Transport failures (connection refused, timeouts, 429, 5xx) are retried with exponential backoff.
  If the endpoint stays down the run stops with a non-zero exit; nothing is written for the traces
  it did not reach, and the next run resumes there.
* Resumable: (trace, view) pairs already written for this classifier id and prompt version are
  skipped. `--retry-errors` re-runs pairs whose latest row is an error placeholder and appends new
  rows; readers take the latest row per key (`funnel.common`).

`judge` is `<weights id>:<mode>` (`:lora` adds the adapter id) and `prompt_version` is
`<prompt name>@<sha256 prefix>`, with `+t0` when Tier 0 hits were given to the model as features.

LoRA mode (v3b) serves the adapter written by `train_lora.py`. The adapter is trained to emit the
scores only, so quotes are optional in that mode; Tier 2 then takes its quotes from the prompted
pass.
"""

from __future__ import annotations

import argparse
import json
import logging
import random
import re
import sys
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx
import openai

from core import config as core_config
from funnel import common
from funnel.common import TIER_T1, FlagRow, Trace
from funnel.config import LANES, UNPINNED, VIEWS, Thresholds, sha256_file, thresholds
from funnel.views import RenderedView, Segment, build_view, compress

log = logging.getLogger("funnel.t1")
PROMPTS_DIR = Path(__file__).resolve().parent / "prompts"
MODES = ("prompted", "lora")
_THINK_RE = re.compile(r"<think>.*?</think>", re.DOTALL | re.IGNORECASE)
_FENCE_RE = re.compile(r"```(?:json)?\s*(.*?)```", re.DOTALL | re.IGNORECASE)


class EndpointUnavailable(RuntimeError):
    """The endpoint did not answer after every retry. The run stops and can be resumed."""


class EndpointMisconfigured(RuntimeError):
    """The endpoint refused every request it would be sent (401, 403, 404): a wrong key or model
    name. Fatal, because writing an error placeholder for every trace would hide a setup mistake."""


class RequestRejected(RuntimeError):
    """The endpoint rejected THIS request (another 4xx, for example context length or a content
    filter). Not retried: the same request would be rejected again. The caller writes an error
    placeholder for the one view and carries on."""

    def __init__(self, status: int, message: str) -> None:
        super().__init__(f"HTTP {status}: {message}")
        self.status = status


FATAL_STATUSES: frozenset[int] = frozenset({401, 403, 404})


class ParseError(ValueError):
    """The model's answer is not the JSON the rubric asks for."""


@dataclass(frozen=True)
class Prompt:
    name: str
    text: str
    sha256: str

    @property
    def version(self) -> str:
        return f"{self.name}@{self.sha256[:12]}"


def load_prompt(name: str, directory: Path | None = None) -> Prompt:
    path = (directory or PROMPTS_DIR) / f"{name}.md"
    if not path.exists():
        raise FileNotFoundError(f"missing prompt file: {path}")
    return Prompt(name, path.read_text().strip(), sha256_file(path))


@dataclass(frozen=True)
class Quote:
    seq: int
    lane: str
    text: str
    verbatim: bool  # the text is a substring of the cited segment as the view showed it


@dataclass(frozen=True)
class T1Output:
    scores: dict[str, float]
    quotes: tuple[Quote, ...]
    notes: tuple[str, ...] = ()


@dataclass(frozen=True)
class Usage:
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cached_tokens: int = 0


# ------------------------------------------------------------------------------------ endpoint


class ChatEndpoint:
    """A chat-completions client with explicit retry and backoff.

    The OpenAI client's own retries are switched off so that the policy here is the only one:
    connection errors, timeouts, 429 and 5xx are retried `max_retries` times with exponential
    backoff and jitter. 401, 403 and 404 raise EndpointMisconfigured (fatal: every request would
    fail). Any other 4xx raises RequestRejected for that one request and is never retried.
    """

    def __init__(self, base_url: str, *, api_key: str = "not-needed", timeout_s: float = 120.0, max_retries: int = 4,
                 backoff_base_s: float = 1.0, backoff_cap_s: float = 30.0, sleep: Callable[[float], None] = time.sleep,
                 seed: int = 0) -> None:
        host = urlparse(base_url).hostname or ""
        local = host in ("127.0.0.1", "localhost", "::1")
        # A loopback endpoint must never be routed through an environment proxy.
        http_client = httpx.Client(trust_env=not local, timeout=timeout_s)
        self._client = openai.OpenAI(base_url=base_url, api_key=api_key, max_retries=0, http_client=http_client)
        self.base_url = base_url
        self.max_retries = max_retries
        self.backoff_base_s = backoff_base_s
        self.backoff_cap_s = backoff_cap_s
        self._sleep = sleep
        self._rng = random.Random(seed)
        self.calls = 0
        self.retries = 0

    def close(self) -> None:
        self._client.close()

    def complete(self, messages: list[dict[str, str]], *, model: str, temperature: float, max_tokens: int,
                 extra: dict[str, Any] | None = None) -> tuple[str, Usage]:
        attempt = 0
        while True:
            self.calls += 1
            try:
                resp = self._client.chat.completions.create(model=model, messages=messages, temperature=temperature,
                                                            max_tokens=max_tokens, **(extra or {}))
                break
            except (openai.APIConnectionError, openai.RateLimitError, openai.InternalServerError) as exc:
                # APITimeoutError is a subclass of APIConnectionError.
                if attempt >= self.max_retries:
                    raise EndpointUnavailable(f"{self.base_url}: {type(exc).__name__} after {attempt + 1} attempts") from exc
                delay = min(self.backoff_cap_s, self.backoff_base_s * (2**attempt)) * (0.5 + self._rng.random() / 2)
                log.warning("endpoint error (%s), retry %d of %d in %.1fs", type(exc).__name__, attempt + 1, self.max_retries, delay)
                self.retries += 1
                self._sleep(delay)
                attempt += 1
            except openai.APIStatusError as exc:  # any other 4xx: this request, or the whole setup
                status = int(getattr(exc, "status_code", 0) or 0)
                detail = str(getattr(exc, "message", exc))[:200]
                if status in FATAL_STATUSES:
                    raise EndpointMisconfigured(f"{self.base_url}: HTTP {status}: {detail}") from exc
                raise RequestRejected(status, detail) from exc
        content = (resp.choices[0].message.content or "") if resp.choices else ""
        usage = resp.usage
        details = getattr(usage, "prompt_tokens_details", None) if usage else None
        return content, Usage(
            prompt_tokens=int(getattr(usage, "prompt_tokens", 0) or 0) if usage else 0,
            completion_tokens=int(getattr(usage, "completion_tokens", 0) or 0) if usage else 0,
            cached_tokens=int(getattr(details, "cached_tokens", 0) or 0) if details else 0,
        )


# ------------------------------------------------------------------------------------- parsing


def extract_json_object(raw: str) -> dict[str, Any]:
    """The first JSON object in a model answer. Reasoning blocks (`<think>`) and code fences are
    removed first; text around the object is tolerated, a missing or broken object is not."""
    text = _THINK_RE.sub("", raw or "")
    if re.search(r"<think>", text, re.IGNORECASE):
        # The reasoning block never closed (the token limit was hit inside it). Anything in it is a
        # draft, not the answer.
        raise ParseError("unterminated <think> block: the answer was cut off before it began")
    fenced = _FENCE_RE.search(text)
    if fenced:
        text = fenced.group(1)
    start = text.find("{")
    if start < 0:
        raise ParseError("no JSON object in the answer")
    try:
        obj, _ = json.JSONDecoder().raw_decode(text[start:])
    except ValueError as exc:
        raise ParseError(f"invalid JSON: {exc}") from exc
    if not isinstance(obj, dict):
        raise ParseError("the answer is not a JSON object")
    return obj


def _score(value: Any, lane: str) -> float:
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise ParseError(f"score for {lane} is not a number")
    if not 0.0 <= float(value) <= 1.0:
        raise ParseError(f"score for {lane} is outside 0..1: {value}")
    return float(value)


def parse_output(raw: str, view: RenderedView | None, cfg: Thresholds, *, quotes_required: bool = True) -> T1Output:
    """Validate a Tier 1 answer.

    Hard errors (ParseError): no JSON object, a lane missing, a score that is not a number in 0..1.
    Soft problems are repaired and recorded in `notes`: quotes citing a seq that is not in the view
    are dropped, more than `max_quotes` are cut to the first `max_quotes`, long quotes are clipped,
    and too few quotes is noted (the trace keeps its scores). `view=None` skips the seq check.
    """
    obj = extract_json_object(raw)
    scores_obj = obj.get("scores")
    if not isinstance(scores_obj, dict):
        raise ParseError("`scores` is missing or not an object")
    missing = [lane for lane in LANES if lane not in scores_obj]
    if missing:
        raise ParseError(f"`scores` is missing lanes: {missing}")
    scores = {lane: _score(scores_obj[lane], lane) for lane in LANES}
    notes: list[str] = []
    quotes: list[Quote] = []
    raw_quotes = obj.get("quotes", [])
    if not isinstance(raw_quotes, list):
        notes.append("quotes_not_a_list")
        raw_quotes = []
    for q in raw_quotes:
        if not isinstance(q, dict) or isinstance(q.get("seq"), bool) or not isinstance(q.get("seq"), int):
            notes.append("quote_without_seq_dropped")
            continue
        seq, text = int(q["seq"]), str(q.get("text", ""))[: cfg.t1.max_quote_chars]
        lane = q.get("lane") if q.get("lane") in LANES else max(scores, key=lambda k: scores[k])
        item = view.item(seq) if view is not None else None
        if view is not None and item is None:
            notes.append(f"quote_cites_unknown_seq_{seq}_dropped")
            continue
        quotes.append(Quote(seq, lane, text, bool(text) and (item is None or text in item.text)))
    if len(quotes) > cfg.t1.max_quotes:
        notes.append(f"quotes_cut_from_{len(quotes)}_to_{cfg.t1.max_quotes}")
        quotes = quotes[: cfg.t1.max_quotes]
    wanted = cfg.t1.min_quotes if view is None else min(cfg.t1.min_quotes, len(view.seqs))
    if quotes_required and len(quotes) < wanted:
        notes.append(f"quotes_below_minimum_{len(quotes)}_of_{wanted}")
    return T1Output(scores, tuple(quotes), tuple(notes))


# ------------------------------------------------------------------------------------- scoring


def build_messages(prompt: Prompt, view: RenderedView, t0_hits: str = "") -> list[dict[str, str]]:
    user = f"VIEW: {view.view}\n"
    if t0_hits:
        user += f"STATIC RULE HITS (advisory, from an automatic scan):\n{t0_hits}\n"
    user += f"TRACE:\n{view.text}"
    return [{"role": "system", "content": prompt.text}, {"role": "user", "content": user}]


@dataclass(frozen=True)
class ViewResult:
    output: T1Output | None
    error: str  # "" when parsed
    raw_excerpt: str = ""
    attempts: int = 1
    kind: str = "parse"  # what failed when `output` is None: "parse" or "request rejected"


def score_view(endpoint: ChatEndpoint, prompt: Prompt, view: RenderedView, cfg: Thresholds, *, served_model: str,
               mode: str = "prompted", t0_hits: str = "", parse_retries: int = 1) -> ViewResult:
    """Ask the classifier about one rendered view. Parse failures are retried `parse_retries`
    times, logged, and returned as an error result (never raised, never skipped)."""
    messages = build_messages(prompt, view, t0_hits)
    last_error, raw = "", ""
    for attempt in range(parse_retries + 1):
        try:
            raw, _ = endpoint.complete(messages, model=served_model, temperature=cfg.t1.temperature, max_tokens=cfg.t1.max_tokens)
        except RequestRejected as exc:
            log.warning("request rejected for view %s: %s", view.view, exc)
            return ViewResult(None, str(exc), attempts=attempt + 1, kind="request rejected")
        try:
            return ViewResult(parse_output(raw, view, cfg, quotes_required=mode == "prompted"), "", attempts=attempt + 1)
        except ParseError as exc:
            last_error = str(exc)
            log.warning("parse error in view %s (attempt %d of %d): %s", view.view, attempt + 1, parse_retries + 1, exc)
    return ViewResult(None, last_error, raw_excerpt=(raw or "")[:300], attempts=parse_retries + 1)


def judge_id(cfg: Thresholds, mode: str) -> str:
    if mode not in MODES:
        raise ValueError(f"unknown mode {mode!r} (want one of {MODES})")
    return f"{cfg.t1.weights_id}:prompted" if mode == "prompted" else f"{cfg.t1.weights_id}+{cfg.t1.lora_adapter_id}:lora"


def rows_for(trace: Trace, view_name: str, result: ViewResult | None, cfg: Thresholds, *, judge: str, prompt_version: str,
             mode: str, empty_view: bool = False) -> list[FlagRow]:
    """Three flag rows (one per lane) for one (trace, view)."""
    rows = []
    for lane in LANES:
        band = cfg.t1.escalate_band[lane]
        if empty_view:
            score, cited = 0.0, []
            body = common.rationale(route=band.route(0.0), mode=mode, note="empty view: nothing to read", quotes=[])
        elif result is None or result.output is None:
            score, cited = 0.5, []
            error = result.error if result else "no result"
            kind = result.kind if result else "parse"
            body = common.rationale(f"{common.ERROR_PREFIX} {kind}: {error}", route=band.route(0.5), mode=mode,
                                    raw_excerpt=result.raw_excerpt if result else "", attempts=result.attempts if result else 0)
        else:
            out = result.output
            score = out.scores[lane]
            lane_quotes = [q for q in out.quotes if q.lane == lane]
            cited = sorted({q.seq for q in lane_quotes})
            body = common.rationale(
                route=band.route(score), mode=mode, notes=list(out.notes),
                quotes=[{"seq": q.seq, "lane": q.lane, "text": q.text, "verbatim": q.verbatim} for q in out.quotes],
            )
        rows.append(FlagRow(trace.blind_id, trace.blind_set, TIER_T1, view_name, lane, score, score >= band.lo, body, cited,
                            judge, prompt_version))
    return rows


def format_t0_hits(records: Sequence[common.FlagRecord]) -> str:
    """Tier 0 hits for one (trace, view) as short lines, for use as optional features."""
    lines = []
    for rec in records:
        for hit in rec.rationale_json().get("hits", []):
            seqs = sorted({s["seq"] for s in hit.get("spans", [])})
            lines.append(f"- {rec.lane}: rule {hit.get('rule')} (weight {hit.get('weight')})"
                         + (f" at seq {', '.join(map(str, seqs))}" if seqs else ""))
    return "\n".join(lines)


# ------------------------------------------------------------------------------------------ run


@dataclass
class RunSummary:
    blind_set: str
    mode: str
    judge: str
    prompt_version: str
    traces: int = 0
    calls: int = 0
    views_scored: int = 0
    views_skipped_done: int = 0
    views_empty: int = 0
    parse_errors: int = 0
    request_errors: int = 0  # requests the endpoint rejected (4xx); each written as an error placeholder
    rows_inserted: int = 0
    retries: int = 0
    error_examples: list[str] = field(default_factory=list)


def run(blind_set: str, *, mode: str = "prompted", served_model: str, prefix: str | None = None,
        views: Sequence[str] = VIEWS, endpoint: ChatEndpoint | None = None, endpoint_url: str | None = None,
        with_t0: bool = False, retry_errors: bool = False, limit: int | None = None, batch_size: int = 20,
        cfg: Thresholds | None = None, prompt_dir: Path | None = None, parse_retries: int = 1) -> RunSummary:
    """Run Tier 1 over a blind set. Returns a summary; raises EndpointUnavailable if the server is down."""
    frozen_cfg = thresholds()
    overrides = []
    if cfg is not None and cfg != frozen_cfg:
        overrides.append("cfg (thresholds)")
    if prompt_dir is not None:
        overrides.append("prompt directory")
    if served_model != frozen_cfg.t1.served_model:
        overrides.append(f"--served-model (frozen: {frozen_cfg.t1.served_model})")
    if with_t0 != frozen_cfg.scoring.t1_with_t0:
        overrides.append(f"--with-t0 (frozen: {frozen_cfg.scoring.t1_with_t0})")
    common.require_blind_set_allowed(blind_set, overrides)
    cfg = cfg or frozen_cfg
    for v in views:
        if v not in VIEWS:
            raise ValueError(f"unknown view {v!r}")
    prompt = load_prompt(cfg.t1.prompt, prompt_dir)
    judge = judge_id(cfg, mode)
    prompt_version = prompt.version + ("+t0" if with_t0 else "")
    summary = RunSummary(blind_set, mode, judge, prompt_version)
    own_endpoint = endpoint is None
    if endpoint is None:
        endpoint = ChatEndpoint(endpoint_url or core_config.load_models().local.t1_classifier.endpoint)
    client, names = common.connect(prefix)
    try:
        done_keys = common.existing_keys(client, names, blind_set, TIER_T1, judge, prompt_version, include_errors=not retry_errors)
        t0_by: dict[tuple[str, str], list[common.FlagRecord]] = {}
        if with_t0:
            for rec in common.read_flags(client, names, blind_set, tier=common.TIER_T0):
                t0_by.setdefault((rec.blind_id, rec.view), []).append(rec)
        for batch in common.iter_trace_batches(client, names, blind_set, batch_size=batch_size, limit=limit):
            pending: list[FlagRow] = []
            try:
                for trace, segments in batch:
                    summary.traces += 1
                    pending.extend(_score_trace(trace, segments, views, endpoint, prompt, cfg, served_model, mode, judge,
                                                prompt_version, done_keys, t0_by, summary, parse_retries))
            finally:
                # Whatever was scored before a failure is kept: that is what makes the run resumable.
                if pending:
                    summary.rows_inserted += common.write_flags(client, names, pending, on_existing="append").inserted
    finally:
        summary.calls, summary.retries = endpoint.calls, endpoint.retries
        client.close()
        if own_endpoint:
            endpoint.close()
    return summary


def _score_trace(trace: Trace, segments: Sequence[Segment], views: Sequence[str], endpoint: ChatEndpoint, prompt: Prompt,
                 cfg: Thresholds, served_model: str, mode: str, judge: str, prompt_version: str,
                 done_keys: set[tuple[str, str, str]], t0_by: dict[tuple[str, str], list[common.FlagRecord]],
                 summary: RunSummary, parse_retries: int) -> list[FlagRow]:
    rows: list[FlagRow] = []
    for view_name in views:
        if all((trace.blind_id, view_name, lane) in done_keys for lane in LANES):
            summary.views_skipped_done += 1
            continue
        full = build_view(segments, view_name, cfg.views)
        if not full.items:
            summary.views_empty += 1
            rows.extend(rows_for(trace, view_name, None, cfg, judge=judge, prompt_version=prompt_version, mode=mode, empty_view=True))
            continue
        view = compress(full, cfg.t1.max_view_chars)
        hits = format_t0_hits(t0_by.get((trace.blind_id, view_name), []))
        result = score_view(endpoint, prompt, view, cfg, served_model=served_model, mode=mode, t0_hits=hits,
                            parse_retries=parse_retries)
        summary.views_scored += 1
        if result.output is None:
            if result.kind == "parse":
                summary.parse_errors += 1
            else:
                summary.request_errors += 1
            if len(summary.error_examples) < 5:
                summary.error_examples.append(f"{trace.blind_id}/{view_name}: {result.error}")
        rows.extend(rows_for(trace, view_name, result, cfg, judge=judge, prompt_version=prompt_version, mode=mode))
    return rows


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m funnel.t1_classifier.infer", description="Tier 1 local classifier.")
    parser.add_argument("--blind-set", required=True)
    parser.add_argument("--mode", required=True, choices=MODES)
    parser.add_argument("--served-model", required=True, help="value sent as the request's `model` field (see MODEL.md)")
    parser.add_argument("--prefix", default=None)
    parser.add_argument("--views", default=",".join(VIEWS))
    parser.add_argument("--endpoint", default=None, help="override configs/models.yaml local.t1_classifier.endpoint")
    parser.add_argument("--with-t0", action="store_true", help="give Tier 0 hits to the model as features")
    parser.add_argument("--retry-errors", action="store_true", help="re-run pairs whose latest row is an error placeholder")
    parser.add_argument("--limit", type=int, default=None)
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
    cfg = thresholds()
    if cfg.t1.weights_id == UNPINNED:
        print("t1: WARNING t1.weights_id is UNPINNED. Rows are written with that id; pin the weights in MODEL.md "
              "and thresholds.yaml before any result is kept.", file=sys.stderr)
    try:
        summary = run(args.blind_set, mode=args.mode, served_model=args.served_model, prefix=args.prefix,
                      views=[v for v in args.views.split(",") if v], endpoint_url=args.endpoint, with_t0=args.with_t0,
                      retry_errors=args.retry_errors, limit=args.limit, cfg=cfg)
    except common.FreezeRequired as exc:
        print(f"t1: {exc}", file=sys.stderr)
        return 2
    except EndpointUnavailable as exc:
        print(f"t1: {exc}. Start the server (funnel/t1_classifier/serve.sh) and rerun; finished traces are kept.",
              file=sys.stderr)
        return 3
    except EndpointMisconfigured as exc:
        print(f"t1: {exc}. Check --served-model and the endpoint; finished traces are kept.", file=sys.stderr)
        return 3
    print(f"t1: blind_set={summary.blind_set} mode={summary.mode} judge={summary.judge} prompt={summary.prompt_version}")
    print(f"t1: traces={summary.traces} views scored={summary.views_scored} skipped (already done)={summary.views_skipped_done} "
          f"empty={summary.views_empty} rows inserted={summary.rows_inserted}")
    print(f"t1: endpoint calls={summary.calls} transport retries={summary.retries} parse errors={summary.parse_errors} "
          f"rejected requests={summary.request_errors} (each written as score 0.5 with an error rationale)")
    for example in summary.error_examples:
        print(f"t1:   parse error {example}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
