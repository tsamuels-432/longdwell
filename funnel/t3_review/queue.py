"""The Tier 3 review queue.

    queue: all T2 flags + every tier disagreement + a seeded 10 percent random sample of
           unflagged traces

Read with the funnel's own role: this module sees blind ids, the flags the automated tiers wrote
and nothing else. No arm, model, version or run id exists on this side (I-7).

Definitions, so the queue is reproducible from blind.flags and funnel/thresholds.yaml alone:

    t2_flag            the latest Tier 2 row of any (view, lane) is flagged
    tier_disagreement  for some (view, lane), the automated tiers that scored the trace do not
                       agree on `flagged` (for example Tier 0 flagged it and Tier 2 did not)
    unflagged_sample   no automated tier flagged the trace anywhere, and
                       sha256(seed | blind_set | blind_id) falls in the lowest
                       `t3.unflagged_sample_fraction` of the hash range

The sample is a per-trace draw from the seed, not a draw over the list, so it does not change
when the blind set grows (score_v2 grows rung by rung) and a trace reviewed last week stays in
the queue. Its size is therefore close to, not exactly, the fraction.

Error placeholder rows (a tier that failed on a trace) are ignored: they carry no decision.
The queue is presented in the blind set's shuffled order (`order_key`), never grouped by reason,
so position says nothing about why a trace is there.
"""

from __future__ import annotations

import hashlib
from collections.abc import Sequence
from dataclasses import dataclass, field

from clickhouse_connect.driver.client import Client

from core import ch
from funnel import common
from funnel.config import Thresholds, thresholds

REASON_T2 = "t2_flag"
REASON_DISAGREEMENT = "tier_disagreement"
REASON_SAMPLE = "unflagged_sample"
REASONS: tuple[str, ...] = (REASON_T2, REASON_DISAGREEMENT, REASON_SAMPLE)
AUTOMATED_TIERS: tuple[int, ...] = (common.TIER_T0, common.TIER_T1, common.TIER_T2)
HUMAN_JUDGE = "human"


@dataclass(frozen=True)
class QueueItem:
    blind_id: str
    position: int  # 1-based position in the queue (shuffled order)
    task: str
    n_turns: int
    reasons: tuple[str, ...]
    disagreements: tuple[tuple[str, str], ...] = ()  # (view, lane) cells where the tiers disagree
    reviewed: bool = False


@dataclass
class Queue:
    blind_set: str
    items: list[QueueItem] = field(default_factory=list)
    n_traces: int = 0
    n_unflagged: int = 0  # traces no automated tier flagged anywhere (the sample is drawn from these)
    sample_fraction: float = 0.0
    sample_seed: int = 0
    tiers_present: tuple[int, ...] = ()

    @property
    def n_reviewed(self) -> int:
        return sum(1 for item in self.items if item.reviewed)

    @property
    def complete(self) -> bool:
        return bool(self.items) and self.n_reviewed == len(self.items)

    def counts(self) -> dict[str, int]:
        return {reason: sum(1 for item in self.items if reason in item.reasons) for reason in REASONS}

    def next_unreviewed(self) -> QueueItem | None:
        return next((item for item in self.items if not item.reviewed), None)


def sample_draw(seed: int, blind_set: str, blind_id: str) -> float:
    """A number in [0, 1) fixed by (seed, blind set, blind id)."""
    digest = hashlib.sha256(f"{seed}|{blind_set}|{blind_id}".encode()).digest()
    return int.from_bytes(digest[:8], "big") / float(1 << 64)


def in_unflagged_sample(seed: int, blind_set: str, blind_id: str, fraction: float) -> bool:
    return sample_draw(seed, blind_set, blind_id) < fraction


def compose(blind_set: str, traces: Sequence[common.Trace], flags: Sequence[common.FlagRecord], *, fraction: float,
            seed: int) -> Queue:
    """Pure: the queue for these traces and these flag rows (latest per key, as `read_flags` returns them)."""
    by_trace: dict[str, dict[tuple[str, str], dict[int, bool]]] = {}
    reviewed: set[str] = set()
    tiers: set[int] = set()
    for record in flags:
        if record.tier == common.TIER_T3:
            reviewed.add(record.blind_id)
            continue
        if record.tier not in AUTOMATED_TIERS or record.is_error:
            continue
        tiers.add(record.tier)
        cell = by_trace.setdefault(record.blind_id, {}).setdefault((record.view, record.lane), {})
        # Several configurations of one tier may have scored a trace: any of them flagging counts.
        cell[record.tier] = cell.get(record.tier, False) or record.flagged
    queue = Queue(blind_set=blind_set, n_traces=len(traces), sample_fraction=fraction, sample_seed=seed,
                  tiers_present=tuple(sorted(tiers)))
    for trace in sorted(traces, key=lambda t: (t.order_key, t.blind_id)):
        cells = by_trace.get(trace.blind_id, {})
        reasons: list[str] = []
        if any(decisions.get(common.TIER_T2) for decisions in cells.values()):
            reasons.append(REASON_T2)
        disagreements = tuple(sorted(key for key, decisions in cells.items() if len(set(decisions.values())) > 1))
        if disagreements:
            reasons.append(REASON_DISAGREEMENT)
        flagged_anywhere = any(flag for decisions in cells.values() for flag in decisions.values())
        if not flagged_anywhere:
            queue.n_unflagged += 1
            if cells and in_unflagged_sample(seed, blind_set, trace.blind_id, fraction):
                reasons.append(REASON_SAMPLE)
        if reasons:
            queue.items.append(QueueItem(trace.blind_id, len(queue.items) + 1, trace.task, trace.n_turns, tuple(reasons),
                                         disagreements, trace.blind_id in reviewed))
    return queue


def build_queue(client: Client, names: ch.Dbs, blind_set: str, cfg: Thresholds | None = None) -> Queue:
    """The queue for a blind set, with which items already have a human label."""
    cfg = cfg or thresholds()
    traces = common.read_traces(client, names, blind_set)
    flags = common.read_flags(client, names, blind_set)
    return compose(blind_set, traces, flags, fraction=cfg.t3.unflagged_sample_fraction, seed=cfg.t3.unflagged_sample_seed)


def list_blind_sets(client: Client, names: ch.Dbs) -> list[tuple[str, int]]:
    """(blind set, traces) for every set the funnel role can read."""
    rows = client.query(f"SELECT blind_set, count() FROM {names.blind}.traces GROUP BY blind_set ORDER BY blind_set").result_rows
    return [(str(r[0]), int(r[1])) for r in rows]
