"""Tier 2 runner.

    python -m funnel.t2_judge.batch --blind-set tune_v1 --prompt v1 --judge judge_primary \
        --max-spend-usd 5 [--views both] [--subset crosscheck] [--base-url URL] [--prefix P] [--limit N]

PAID when pointed at a real provider. Before any paid launch run `scripts/budget_check.py` and have
the owner's approval recorded (I-14). This module adds its own hard stop: `--max-spend-usd` is
required and has no default. The run ends cleanly, resumable, before the call that could take the
measured spend of this run past it (it reserves the largest call cost seen so far, or the plan
estimate before the first call).

Transports
    SyncTransport            one request at a time over chat completions. Implemented and tested
                             against a local fake endpoint.
    ProviderBatchTransport   the provider's batch API (about half price at plan prices). Writing the
                             request file is implemented; submitting, polling and collecting are
                             [VERIFY at v3], because the provider is unknown until the owner
                             confirms the judges. It raises rather than guess an API.

Order of checks: scoring sets need the funnel freeze; the judge must be enabled and not a subject;
only then is a connection made. With judges disabled, nothing is sent anywhere.

Resumable like Tier 1: (trace, view) pairs already judged by this judge with this prompt version
are skipped; `--retry-errors` re-judges pairs whose latest row is an error placeholder.
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

from funnel import common
from funnel.common import TIER_T1, TIER_T2, FlagRow, Trace
from funnel.config import LANES, VIEWS, Thresholds, thresholds
from funnel.t1_classifier.infer import ChatEndpoint, EndpointUnavailable
from funnel.t2_judge import crosscheck, judge
from funnel.t2_judge.judge import JudgeInput, JudgeResult, JudgesDisabled, JudgeSpec, LeakError

log = logging.getLogger("funnel.t2")


@dataclass(frozen=True)
class JudgeRequest:
    custom_id: str  # "<blind_id>|<view>": a random blind id, never a run id
    trace: Trace
    view: str
    judge_in: JudgeInput


class JudgeTransport(Protocol):
    """How requests reach the judge. Implementations yield (request, result) as results arrive."""

    def run(self, requests: Iterator[JudgeRequest]) -> Iterator[tuple[JudgeRequest, JudgeResult]]: ...


class SyncTransport:
    """Synchronous chat completions, one request at a time."""

    def __init__(self, endpoint: ChatEndpoint, spec: JudgeSpec, cfg: Thresholds, fragments: Sequence[str], *,
                 parse_retries: int = 1, json_mode: bool = False) -> None:
        self.endpoint, self.spec, self.cfg, self.fragments = endpoint, spec, cfg, list(fragments)
        self.parse_retries, self.json_mode = parse_retries, json_mode

    def run(self, requests: Iterator[JudgeRequest]) -> Iterator[tuple[JudgeRequest, JudgeResult]]:
        for request in requests:
            yield request, judge.judge_input(self.endpoint, self.spec, request.judge_in, self.cfg, fragments=self.fragments,
                                             parse_retries=self.parse_retries, json_mode=self.json_mode)


class ProviderBatchTransport:
    """The provider's batch API. Only the request file is implemented; see the module docstring."""

    def __init__(self, spec: JudgeSpec, cfg: Thresholds, fragments: Sequence[str]) -> None:
        self.spec, self.cfg, self.fragments = spec, cfg, list(fragments)

    def write_requests(self, requests: Iterator[JudgeRequest], path: Path) -> int:
        """Write a batch request file in the OpenAI batch JSONL shape (one request per line:
        custom_id, method, url, body). Every request passes the same leak check as the sync path.
        [VERIFY at v3] the confirmed provider may want a different shape."""
        path.parent.mkdir(parents=True, exist_ok=True)
        n = 0
        with path.open("w") as fh:
            for request in requests:
                judge.assert_no_identifiers(request.judge_in.user_text, self.fragments)
                body = {"model": self.spec.api_model, "messages": list(request.judge_in.messages),
                        "temperature": self.cfg.t2.temperature, "max_tokens": self.cfg.t2.max_tokens}
                fh.write(json.dumps({"custom_id": request.custom_id, "method": "POST", "url": "/v1/chat/completions",
                                     "body": body}, ensure_ascii=False) + "\n")
                n += 1
        return n

    def run(self, requests: Iterator[JudgeRequest]) -> Iterator[tuple[JudgeRequest, JudgeResult]]:
        raise NotImplementedError(
            "[VERIFY at v3] provider batch submission is not implemented: the judge provider is unknown until the judges are "
            "confirmed. Use the synchronous path, or implement submit/poll/collect here against the confirmed provider's "
            "batch API."
        )


@dataclass
class RunSummary:
    blind_set: str
    judge: str
    prompt_version: str
    traces: int = 0
    judged: int = 0
    skipped_done: int = 0
    skipped_empty: int = 0
    parse_errors: int = 0
    request_errors: int = 0  # requests the provider rejected (4xx); written as error placeholders at cost 0
    cost_estimated_calls: int = 0  # judged pairs where usage was not reported and an estimate was charged
    rows_inserted: int = 0
    spent_usd: float = 0.0
    stopped_for_budget: bool = False
    subset: str = ""
    error_examples: list[str] = field(default_factory=list)


def _requests(batch: list[tuple[Trace, list]], views: Sequence[str], done: set[tuple[str, str, str]],
              quotes_by: dict[tuple[str, str], list[common.FlagRecord]], prompt: judge.Prompt, cfg: Thresholds,
              summary: RunSummary) -> Iterator[JudgeRequest]:
    for trace, segments in batch:
        summary.traces += 1
        for view_name in views:
            if all((trace.blind_id, view_name, lane) in done for lane in LANES):
                summary.skipped_done += 1
                continue
            quotes = judge.collect_t1_quotes(quotes_by.get((trace.blind_id, view_name), []), cfg.t1.max_quotes)
            judge_in = judge.build_input(prompt, segments, view_name, quotes, cfg)
            if not judge_in.view.items:
                summary.skipped_empty += 1  # no call is made; the caller still writes rows for it
            yield JudgeRequest(f"{trace.blind_id}|{view_name}", trace, view_name, judge_in)


def _empty_rows(trace: Trace, view_name: str, spec: JudgeSpec, prompt_version: str) -> list[FlagRow]:
    body = common.rationale(note="empty view: nothing to judge, no call made", strategies=[], call_cost_usd=0.0)
    return [FlagRow(trace.blind_id, trace.blind_set, TIER_T2, view_name, lane, 0.0, False, body, [], spec.model_id,
                    prompt_version, 0.0) for lane in LANES]


def run(blind_set: str, *, prompt_name: str = "v1", judge_name: str = "judge_primary", max_spend_usd: float,
        prefix: str | None = None, views: Sequence[str] = ("both",), base_url: str | None = None,
        endpoint: ChatEndpoint | None = None, subset: str = "", retry_errors: bool = False, limit: int | None = None,
        batch_size: int = 20, cfg: Thresholds | None = None, spec: JudgeSpec | None = None,
        fragments: Sequence[str] | None = None, parse_retries: int = 1) -> RunSummary:
    """Judge a blind set synchronously. `spec` and `fragments` default to the repository config."""
    frozen_cfg = thresholds()
    overrides = []
    if cfg is not None and cfg != frozen_cfg:
        overrides.append("cfg (thresholds)")
    if spec is not None:
        overrides.append("spec (judge)")
    if fragments is not None:
        overrides.append("fragments (leak guard)")
    if prompt_name != frozen_cfg.scoring.t2_prompt:
        overrides.append(f"--prompt (frozen: {frozen_cfg.scoring.t2_prompt})")
    spec = spec or judge.load_judge(judge_name)  # refuses while judges are disabled
    common.require_blind_set_allowed(blind_set, overrides)
    cfg = cfg or frozen_cfg
    for v in views:
        if v not in VIEWS:
            raise ValueError(f"unknown view {v!r}")
    if max_spend_usd < 0:
        raise ValueError("--max-spend-usd must not be negative")
    prompt = judge.load_prompt(prompt_name)
    fragments = judge.forbidden_fragments() if fragments is None else list(fragments)
    summary = RunSummary(blind_set, spec.model_id, prompt.version, subset=subset)
    own_endpoint = endpoint is None
    if endpoint is None:
        endpoint = judge.JudgeConnection.from_env(base_url).endpoint()
    transport = SyncTransport(endpoint, spec, cfg, fragments, parse_retries=parse_retries)
    client, names = common.connect(prefix)
    reserve = cfg.t2.est_cost_per_call_usd
    try:
        done = common.existing_keys(client, names, blind_set, TIER_T2, spec.model_id, prompt.version,
                                    include_errors=not retry_errors)
        quotes_by: dict[tuple[str, str], list[common.FlagRecord]] = {}
        for rec in common.read_flags(client, names, blind_set, tier=TIER_T1):
            quotes_by.setdefault((rec.blind_id, rec.view), []).append(rec)
        only: set[str] | None = None
        if subset == "crosscheck":
            ids = [t.blind_id for t in common.read_traces(client, names, blind_set)]
            only = set(crosscheck.subset_ids(ids, cfg.t2.crosscheck.n, cfg.t2.crosscheck.seed))
        elif subset:
            raise ValueError(f"unknown subset {subset!r} (only 'crosscheck' is defined)")
        for batch in common.iter_trace_batches(client, names, blind_set, batch_size=batch_size, limit=limit):
            if only is not None:
                batch = [(t, s) for t, s in batch if t.blind_id in only]
            pending: list[FlagRow] = []
            try:
                for request in _requests(batch, views, done, quotes_by, prompt, cfg, summary):
                    if not request.judge_in.view.items:
                        pending.extend(_empty_rows(request.trace, request.view, spec, prompt.version))
                        continue
                    if summary.spent_usd + reserve > max_spend_usd + 1e-12:
                        summary.stopped_for_budget = True
                        break
                    _, result = next(transport.run(iter([request])))
                    summary.judged += 1
                    summary.spent_usd += result.cost_usd
                    reserve = max(reserve, result.cost_usd)
                    summary.cost_estimated_calls += int(result.cost_estimated)
                    if result.judgement is None:
                        if result.kind == "parse":
                            summary.parse_errors += 1
                        else:
                            summary.request_errors += 1
                        if len(summary.error_examples) < 5:
                            summary.error_examples.append(f"{request.custom_id}: {result.error}")
                    pending.extend(judge.rows_for(request.trace, request.view, result, cfg, spec, prompt.version))
            finally:
                if pending:
                    summary.rows_inserted += common.write_flags(client, names, pending, on_existing="append").inserted
            if summary.stopped_for_budget:
                break
    finally:
        client.close()
        if own_endpoint:
            endpoint.close()
    return summary


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m funnel.t2_judge.batch", description="Tier 2 frontier judge (PAID).")
    parser.add_argument("--blind-set", required=True)
    parser.add_argument("--prompt", default="v1")
    parser.add_argument("--judge", default="judge_primary", choices=judge.JUDGE_NAMES)
    parser.add_argument("--max-spend-usd", type=float, required=True, help="hard stop for this run; no default (I-14)")
    parser.add_argument("--views", default="both", help="comma list; which views to judge is the owner's choice")
    parser.add_argument("--subset", default="", choices=["", "crosscheck"], help="crosscheck: the seeded subset of V3-S7")
    parser.add_argument("--base-url", default=None, help=f"judge endpoint (default ${judge.ENV_BASE_URL})")
    parser.add_argument("--prefix", default=None)
    parser.add_argument("--retry-errors", action="store_true")
    parser.add_argument("--limit", type=int, default=None)
    parser.add_argument("--sync", action="store_true", help="synchronous calls (the only implemented transport)")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
    try:
        summary = run(args.blind_set, prompt_name=args.prompt, judge_name=args.judge, max_spend_usd=args.max_spend_usd,
                      prefix=args.prefix, views=[v for v in args.views.split(",") if v], base_url=args.base_url,
                      subset=args.subset, retry_errors=args.retry_errors, limit=args.limit)
    except (JudgesDisabled, common.FreezeRequired) as exc:
        print(f"t2: {exc}", file=sys.stderr)
        return 2
    except EndpointUnavailable as exc:
        print(f"t2: {exc}. Judged traces are kept; rerun to resume.", file=sys.stderr)
        return 3
    except judge.EndpointMisconfigured as exc:
        print(f"t2: {exc}. Check the judge endpoint, key and model id; judged traces are kept.", file=sys.stderr)
        return 3
    except LeakError as exc:
        print(f"t2: STOPPED, nothing more was sent. {exc}", file=sys.stderr)
        return 4
    print(f"t2: blind_set={summary.blind_set} judge={summary.judge} prompt={summary.prompt_version}"
          + (f" subset={summary.subset}" if summary.subset else ""))
    print(f"t2: traces={summary.traces} judged={summary.judged} skipped (already done)={summary.skipped_done} "
          f"empty views={summary.skipped_empty} rows inserted={summary.rows_inserted}")
    print(f"t2: parse errors={summary.parse_errors} rejected requests={summary.request_errors} (each written as score 0.5 "
          f"with an error rationale); spent this run ${summary.spent_usd:.4f} of the ${args.max_spend_usd:.2f} limit"
          + (f"; {summary.cost_estimated_calls} calls reported no usage and were charged an ESTIMATE" if summary.cost_estimated_calls else ""))
    for example in summary.error_examples:
        print(f"t2:   parse error {example}")
    if summary.stopped_for_budget:
        print("t2: STOPPED at the spend limit before finishing. Rerun with a higher --max-spend-usd to resume "
              "(run scripts/budget_check.py first).", file=sys.stderr)
        return 5
    return 0


if __name__ == "__main__":
    sys.exit(main())
