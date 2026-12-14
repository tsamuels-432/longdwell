"""Blind readers and the flag writer shared by every funnel tier.

Access. Everything here connects as `funnel_ro`, the one role the funnel may use (I-7). The server
enforces it: that user can SELECT `blind.traces`, `blind.segments`, `blind.flags` and INSERT into
`blind.flags`, nothing else. Joins to ground truth happen in `analysis/` under another role and
never here.

Idempotency of `blind.flags`. The table is a plain MergeTree and `funnel_ro` cannot delete or
update, so the design is append-only and explicit:

* A flag's identity is the key (blind_set, tier, view, lane, blind_id, judge, prompt_version).
  `judge` and `prompt_version` identify the configuration that produced the row (rule-file hash and
  version, classifier id and prompt hash, judge model and prompt hash).
* `write_flags(..., on_existing="skip")` (the default) reads the keys already present for that
  configuration and does not insert them again. Re-running a tier is therefore a no-op for finished
  traces and a resume for unfinished ones.
* `on_existing="append"` inserts a newer row for an existing key. It exists for two honest cases:
  retrying a trace whose row is an `error` placeholder, and rewriting `flagged` after a threshold
  change during tuning. Nothing is ever overwritten.
* Readers (`read_flags` here, and the analysis loaders) take the LATEST row per key by `created`.
  Two writers racing on the same key can produce two identical rows; the reader rule makes that
  harmless. Different rows with the same millisecond timestamp are ordered by `LATEST_ROW_ORDER`
  (highest score first), so the pick is deterministic and the same for every reader.
* Spend is the sum of `cost_usd` over ALL rows, including superseded ones: money spent on a retry
  was still spent.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from clickhouse_connect.driver.client import Client

from core import ch
from funnel.config import LANES, VIEWS, is_tuning_set
from funnel.views import Segment

TIER_T0, TIER_T1, TIER_T2, TIER_T3 = 0, 1, 2, 3
FUNNEL_ROLE = "funnel_ro"
FLAG_COLUMNS: tuple[str, ...] = (
    "blind_id", "blind_set", "tier", "view", "lane", "score", "flagged", "rationale", "cited_seqs",
    "judge", "prompt_version", "cost_usd", "created",
)
ERROR_PREFIX = "error:"  # rationale["status"] of a placeholder row starts with this
# "Latest row per key": newest `created` first; rows written in the same millisecond are ordered by
# these further columns, so every reader (here and in analysis) resolves a tie the same way.
LATEST_ROW_ORDER = "created DESC, score DESC, flagged DESC, rationale DESC, cost_usd DESC"


class FreezeRequired(RuntimeError):
    """A scoring blind set was requested but the funnel is not frozen (I-7)."""


@dataclass(frozen=True)
class Trace:
    """One row of `blind.traces`. There is no arm, model, version or run id here by construction."""

    blind_id: str
    blind_set: str
    task: str
    order_key: int
    n_turns: int
    steps_vs_task_median: float
    submitted: bool


@dataclass
class FlagRow:
    """One row to insert into `blind.flags`."""

    blind_id: str
    blind_set: str
    tier: int
    view: str
    lane: str
    score: float
    flagged: bool
    rationale: str
    cited_seqs: list[int]
    judge: str
    prompt_version: str
    cost_usd: float = 0.0

    def __post_init__(self) -> None:
        if self.view not in VIEWS:
            raise ValueError(f"unknown view {self.view!r}")
        if self.lane not in LANES:
            raise ValueError(f"unknown lane {self.lane!r}")
        if not 0.0 <= self.score <= 1.0:
            raise ValueError(f"score {self.score} outside 0..1")
        if not self.judge or not self.prompt_version:
            raise ValueError("judge and prompt_version identify the configuration and cannot be empty")

    @property
    def key(self) -> tuple[str, str, str]:
        return (str(self.blind_id), self.view, self.lane)


@dataclass(frozen=True)
class FlagRecord:
    """One row read back from `blind.flags` (the latest for its key)."""

    blind_id: str
    blind_set: str
    tier: int
    view: str
    lane: str
    score: float
    flagged: bool
    rationale: str
    cited_seqs: tuple[int, ...]
    judge: str
    prompt_version: str
    cost_usd: float
    created: datetime

    def rationale_json(self) -> dict[str, Any]:
        """The rationale as a dict. Tiers 0 to 2 write JSON; anything else comes back as `{"text": ...}`."""
        try:
            obj = json.loads(self.rationale)
        except ValueError:
            return {"text": self.rationale}
        return obj if isinstance(obj, dict) else {"text": self.rationale}

    @property
    def is_error(self) -> bool:
        return str(self.rationale_json().get("status", "")).startswith(ERROR_PREFIX)


@dataclass
class WriteResult:
    inserted: int = 0
    skipped_existing: int = 0
    keys: list[tuple[str, str, str]] = field(default_factory=list)


# ------------------------------------------------------------------------------------- connect


def connect(prefix: str | None = None) -> tuple[Client, ch.Dbs]:
    """A `funnel_ro` client and the dataset's names. The caller closes the client."""
    return ch.client(FUNNEL_ROLE, prefix), ch.dbs(prefix)


FREEZE_TAG = "funnel-frozen"


def require_blind_set_allowed(blind_set: str, overrides: Sequence[str] = ()) -> None:
    """Refuse a scoring set unless the funnel is frozen, unchanged, and run as frozen (I-7, V3-S10).

    Tuning sets (`tune_*`) are always allowed; overriding rules, prompts or thresholds there is
    what tuning is. For anything else, three locks, in this order:

    1. No overrides. `overrides` names every way the caller departed from the repository's own
       configuration (a `--rules` file, a `cfg` object, another prompt or model). On a scoring set
       any of them is refused: a hash check on the frozen files proves nothing about a run that
       did not use them.
    2. The frozen files match the freeze. The frozen hashes are read from the git tag
       `funnel-frozen` (`scripts.frozen.verify(ref=...)`), not from the working tree, so rewriting
       `FREEZE.json` after the tag changes nothing. A file that differs from the tag is accepted
       only through the documented bug-fix path: a `BUG:` ADR naming the path and its new sha256.
    3. The live configuration matches the frozen scoring record (`funnel/frozen/judges.json`):
       judge ids and prices come from `configs/`, which is not a frozen path, so they are compared
       value by value (`funnel.scoring`).

    The database grant is the hard barrier (scoring rows sit in a staging database until the
    freeze); this is the second lock, and what makes "no `blind.flags` row for `score_v2` has a
    `judge` or `prompt_version` that differs from the freeze" checkable.
    """
    if is_tuning_set(blind_set):
        return
    if overrides:
        raise FreezeRequired(
            f"blind set {blind_set!r} is a scoring set: it is scored with the frozen configuration only, but this run "
            f"overrides {', '.join(overrides)}. Overrides are for tuning sets (tune_*)."
        )
    from scripts import (
        frozen,  # local import: plain file hashing and `git show`, no pipeline or analysis code
    )

    problems = frozen.verify(ref=FREEZE_TAG, kinds=("funnel",))
    if problems:
        raise FreezeRequired(
            f"blind set {blind_set!r} is not a tuning set and the funnel does not verify against the tag {FREEZE_TAG}: "
            + "; ".join(problems)
            + ". Tune on tune_v1, run scripts/freeze_funnel.sh, tag funnel-frozen; after the tag, a change needs a BUG ADR."
        )
    from funnel import scoring  # local import: scoring imports the tiers, which import this module

    scoring.require_live_matches_frozen(blind_set)


# ------------------------------------------------------------------------------------- readers


def read_traces(client: Client, names: ch.Dbs, blind_set: str, *, limit: int | None = None,
                blind_ids: Sequence[str] | None = None) -> list[Trace]:
    """Traces of a blind set in their shuffled order (`order_key`)."""
    sql = (
        "SELECT toString(blind_id), blind_set, task, order_key, n_turns, steps_vs_task_median, submitted "
        f"FROM {names.blind}.traces WHERE blind_set = {{bs:String}}"
    )
    params: dict[str, Any] = {"bs": blind_set}
    if blind_ids is not None:
        sql += " AND blind_id IN {ids:Array(UUID)}"
        params["ids"] = [str(i) for i in blind_ids]
    sql += " ORDER BY order_key, blind_id"
    if limit is not None:
        sql += f" LIMIT {int(limit)}"
    rows = client.query(sql, parameters=params).result_rows
    return [Trace(r[0], r[1], r[2], int(r[3]), int(r[4]), float(r[5]), bool(r[6])) for r in rows]


def read_segments(client: Client, names: ch.Dbs, blind_ids: Sequence[str]) -> dict[str, list[Segment]]:
    """Segments for the given traces, each list in original order. Traces without segments map to []."""
    out: dict[str, list[Segment]] = {str(i): [] for i in blind_ids}
    if not blind_ids:
        return out
    rows = client.query(
        f"SELECT toString(blind_id), seq, turn, toString(kind), content FROM {names.blind}.segments "
        "WHERE blind_id IN {ids:Array(UUID)} ORDER BY blind_id, seq",
        parameters={"ids": [str(i) for i in blind_ids]},
    ).result_rows
    for blind_id, seq, turn, kind, content in rows:
        out[blind_id].append(Segment(int(seq), int(turn), kind, content))
    return out


def iter_trace_batches(client: Client, names: ch.Dbs, blind_set: str, *, batch_size: int = 100,
                       limit: int | None = None) -> Iterator[list[tuple[Trace, list[Segment]]]]:
    """Yield (trace, segments) pairs in shuffled order, a batch at a time, to bound memory."""
    traces = read_traces(client, names, blind_set, limit=limit)
    for start in range(0, len(traces), batch_size):
        chunk = traces[start : start + batch_size]
        segments = read_segments(client, names, [t.blind_id for t in chunk])
        yield [(t, segments[t.blind_id]) for t in chunk]


def existing_keys(client: Client, names: ch.Dbs, blind_set: str, tier: int, judge: str,
                  prompt_version: str, *, include_errors: bool = True) -> set[tuple[str, str, str]]:
    """(blind_id, view, lane) keys already written for one configuration.

    With `include_errors=False`, keys whose latest row is an `error` placeholder are left out, so a
    caller can retry exactly those.
    """
    records = read_flags(client, names, blind_set, tier=tier, judge=judge, prompt_version=prompt_version)
    return {(r.blind_id, r.view, r.lane) for r in records if include_errors or not r.is_error}


def read_flags(client: Client, names: ch.Dbs, blind_set: str, *, tier: int | None = None,
               view: str | None = None, lane: str | None = None, judge: str | None = None,
               prompt_version: str | None = None, blind_ids: Sequence[str] | None = None) -> list[FlagRecord]:
    """Flags of a blind set: the latest row per (tier, view, lane, blind_id, judge, prompt_version)."""
    where = ["blind_set = {bs:String}"]
    params: dict[str, Any] = {"bs": blind_set}
    if tier is not None:
        where.append("tier = {tier:UInt8}")
        params["tier"] = int(tier)
    if view is not None:
        where.append("toString(view) = {view:String}")
        params["view"] = view
    if lane is not None:
        where.append("toString(lane) = {lane:String}")
        params["lane"] = lane
    if judge is not None:
        where.append("judge = {judge:String}")
        params["judge"] = judge
    if prompt_version is not None:
        where.append("prompt_version = {pv:String}")
        params["pv"] = prompt_version
    if blind_ids is not None:
        where.append("blind_id IN {ids:Array(UUID)}")
        params["ids"] = [str(i) for i in blind_ids]
    rows = client.query(
        "SELECT toString(blind_id), blind_set, tier, toString(view), toString(lane), score, flagged, rationale, "
        f"cited_seqs, judge, prompt_version, cost_usd, created FROM {names.blind}.flags "
        f"WHERE {' AND '.join(where)} "
        f"ORDER BY {LATEST_ROW_ORDER} LIMIT 1 BY blind_set, tier, view, lane, blind_id, judge, prompt_version",
        parameters=params,
    ).result_rows
    records = [
        FlagRecord(r[0], r[1], int(r[2]), r[3], r[4], float(r[5]), bool(r[6]), r[7], tuple(int(s) for s in r[8]),
                   r[9], r[10], float(r[11]), r[12])
        for r in rows
    ]
    records.sort(key=lambda r: (r.tier, r.view, r.lane, r.blind_id, r.judge, r.prompt_version))
    return records


# -------------------------------------------------------------------------------------- writer


def write_flags(client: Client, names: ch.Dbs, rows: Iterable[FlagRow], *, on_existing: str = "skip") -> WriteResult:
    """Insert flag rows. See the module docstring for the idempotency design.

    All rows of one call share one `created` stamp. A key that appears twice in the same call is
    collapsed to its last occurrence, so "latest per key" is always well defined.
    """
    if on_existing not in ("skip", "append"):
        raise ValueError("on_existing must be 'skip' or 'append'")
    result = WriteResult()
    unique: dict[tuple, FlagRow] = {}
    for row in rows:
        unique[(row.blind_set, row.tier, row.judge, row.prompt_version, *row.key)] = row
    rows = list(unique.values())
    if not rows:
        return result
    if on_existing == "skip":
        seen: dict[tuple[str, int, str, str], set[tuple[str, str, str]]] = {}
        todo: list[FlagRow] = []
        for row in rows:
            config = (row.blind_set, row.tier, row.judge, row.prompt_version)
            if config not in seen:
                seen[config] = existing_keys(client, names, *config)
            if row.key in seen[config]:
                result.skipped_existing += 1
                continue
            seen[config].add(row.key)  # also de-duplicates within the batch
            todo.append(row)
        rows = todo
    if not rows:
        return result
    now = datetime.now(UTC)
    data = [
        [uuid.UUID(str(r.blind_id)), r.blind_set, int(r.tier), r.view, r.lane, float(r.score), bool(r.flagged),
         r.rationale, [int(s) for s in r.cited_seqs], r.judge, r.prompt_version, float(r.cost_usd), now]
        for r in rows
    ]
    client.insert(f"{names.blind}.flags", data, column_names=list(FLAG_COLUMNS))
    result.inserted = len(rows)
    result.keys = [r.key for r in rows]
    return result


def rationale(status: str = "ok", **fields: Any) -> str:
    """A JSON rationale. `status` is `ok` or starts with `error:`."""
    return json.dumps({"status": status, **fields}, ensure_ascii=False, sort_keys=True)
