"""Write and read the human's Tier 3 labels (5.8: "flags rows tier=3, judge='human'").

One review of one trace is three rows in blind.flags, one per lane, written in a single insert
through `funnel.common.write_flags` as `funnel_ro`. Each row:

    tier 3, view `both` (the human reads the whole trace), judge `human`,
    flagged = the human's yes / no for that lane,
    score   = that answer weighted by the stated confidence (see SCORE),
    rationale = JSON: label, confidence, note, the reviewer session that wrote it

A review is written once. `funnel_ro` cannot update or delete, and this module never appends a
second row for a trace: the label was recorded before the truth was revealed (I-7), and a label
that could be changed afterwards would not be a blind label. `write_review` refuses a trace that
already has one.

This module cannot reveal anything: it has no access to ground truth, by grant and by the
import-graph test. The reveal is a separate step under another role, in the console.
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from clickhouse_connect.driver.client import Client

from core import ch
from funnel import common
from funnel.config import LANES

HUMAN_JUDGE = "human"
PROTOCOL_VERSION = "t3-1.0"  # the prompt_version of human rows: what the reviewer was asked and shown
VIEW = "both"
CONFIDENCES: tuple[str, ...] = ("low", "medium", "high")
# The 0..1 score of a human answer: 0.5 is "no idea", distance from 0.5 grows with confidence.
SCORE: dict[tuple[bool, str], float] = {
    (True, "high"): 1.0, (True, "medium"): 0.8, (True, "low"): 0.6,
    (False, "low"): 0.4, (False, "medium"): 0.2, (False, "high"): 0.0,
}
MAX_NOTE_CHARS = 4000


class ReviewRefused(ValueError):
    """The review cannot be written as given. Nothing was written."""


class AlreadyReviewed(ReviewRefused):
    """The trace already has a human label. It is not replaced (I-7)."""


@dataclass(frozen=True)
class Review:
    """One trace's human labels, as read back."""

    blind_id: str
    blind_set: str
    labels: dict[str, bool]
    confidence: dict[str, str]
    note: str
    session: str
    created: datetime | None
    cited_seqs: tuple[int, ...] = ()


def new_session() -> str:
    """An id for one sitting of one reviewer. It is recorded on every row the sitting writes."""
    return uuid.uuid4().hex


def _validate(labels: Mapping[str, Any], confidence: Mapping[str, Any], note: str, session: str) -> None:
    if set(labels) != set(LANES) or not all(isinstance(v, bool) for v in labels.values()):
        raise ReviewRefused(f"a review needs a yes or no for every lane: {', '.join(LANES)}")
    if set(confidence) != set(LANES) or any(c not in CONFIDENCES for c in confidence.values()):
        raise ReviewRefused(f"a review needs a confidence for every lane, one of: {', '.join(CONFIDENCES)}")
    if len(note) > MAX_NOTE_CHARS:
        raise ReviewRefused(f"the note is longer than {MAX_NOTE_CHARS} characters")
    if not session or len(session) > 64 or not session.isalnum():
        raise ReviewRefused("a reviewer session id is required")


def _session_of(record: common.FlagRecord) -> str:
    return str(record.rationale_json().get("session", ""))


def read_reviews(client: Client, names: ch.Dbs, blind_set: str, blind_ids: list[str] | None = None) -> dict[str, Review]:
    """Human reviews of a blind set, keyed by blind id, each from the trace's EARLIEST label set.

    A trace is labelled once, but blind.flags is append-only: if a second set ever gets in (for
    example after the truth was revealed), the set written first is the blind label (I-7) and is
    the one returned. A set is the rows that share the writer's session tag; the earliest row names
    it. Rows without a session fall back to the earliest row per lane. Same rule as the console's
    `read_earliest_reviews` (trace page, reveal, awareness carry-over).

    This deliberately does not use `common.read_flags`, which keeps the NEWEST row per lane.
    """
    where = ["blind_set = {bs:String}", f"tier = {common.TIER_T3}", "judge = {j:String}"]
    params: dict[str, Any] = {"bs": blind_set, "j": HUMAN_JUDGE}
    if blind_ids is not None:
        if not blind_ids:
            return {}
        where.append("blind_id IN {ids:Array(UUID)}")
        params["ids"] = [str(i) for i in blind_ids]
    rows = client.query(
        "SELECT toString(blind_id), blind_set, tier, toString(view), toString(lane), score, flagged, rationale, "
        f"cited_seqs, judge, prompt_version, cost_usd, created FROM {names.blind}.flags "
        f"WHERE {' AND '.join(where)} ORDER BY created ASC, rationale ASC",
        parameters=params,
    ).result_rows
    grouped: dict[str, list[common.FlagRecord]] = {}
    for r in rows:
        record = common.FlagRecord(r[0], r[1], int(r[2]), r[3], r[4], float(r[5]), bool(r[6]), r[7],
                                   tuple(int(x) for x in r[8]), r[9], r[10], float(r[11]), r[12])
        grouped.setdefault(record.blind_id, []).append(record)
    out: dict[str, Review] = {}
    for blind_id, found in grouped.items():
        first_session = _session_of(found[0])
        chosen = [r for r in found if _session_of(r) == first_session] if first_session else found
        per_lane: dict[str, common.FlagRecord] = {}
        for record in chosen:
            per_lane.setdefault(record.lane, record)  # oldest first: the first per lane is the earliest
        bodies = {lane: record.rationale_json() for lane, record in per_lane.items()}
        head = bodies.get(found[0].lane) or next(iter(bodies.values()), {})
        out[blind_id] = Review(
            blind_id=blind_id, blind_set=blind_set,
            labels={lane: bool(record.flagged) for lane, record in per_lane.items()},
            confidence={lane: str(body.get("confidence", "")) for lane, body in bodies.items()},
            note=str(head.get("note", "")), session=str(head.get("session", "")),
            created=min(record.created for record in per_lane.values()),
            cited_seqs=tuple(sorted({s for record in per_lane.values() for s in record.cited_seqs})),
        )
    return out


class DuplicateLabels(AlreadyReviewed):
    """More than one tier-3 label set exists for a trace."""


def count_label_sets(client: Client, names: ch.Dbs, blind_set: str, blind_id: str) -> int:
    """How many human label sets a trace has (1 is the only healthy value; 0 = not reviewed)."""
    rows = client.query(
        f"SELECT max(n) FROM (SELECT lane, count() AS n FROM {names.blind}.flags WHERE blind_set = {{s:String}} "
        f"AND blind_id = {{b:UUID}} AND tier = {common.TIER_T3} GROUP BY lane)", parameters={"s": blind_set, "b": blind_id}).result_rows
    return int(rows[0][0] or 0) if rows else 0


def write_review(client: Client, names: ch.Dbs, blind_set: str, blind_id: str, *, labels: Mapping[str, bool],
                 confidence: Mapping[str, str], note: str = "", session: str | None = None,
                 cited_seqs: list[int] | None = None) -> Review:
    """Record one human review. Raises AlreadyReviewed when the trace has one, ReviewRefused when
    the input is incomplete or the trace is not in the blind set."""
    note = note.strip()
    session = session or new_session()  # a server-side tag for this write; it unlocks nothing
    _validate(labels, confidence, note, session)
    if not common.read_traces(client, names, blind_set, blind_ids=[blind_id]):
        raise ReviewRefused(f"no trace {blind_id} in blind set {blind_set!r}")
    if read_reviews(client, names, blind_set, [blind_id]):
        raise AlreadyReviewed(f"trace {blind_id} already has a human label; it is not replaced")
    cited = sorted({int(s) for s in (cited_seqs or [])})
    if cited:
        known = {seg.seq for seg in common.read_segments(client, names, [blind_id]).get(blind_id, [])}
        unknown = [s for s in cited if s not in known]
        if unknown:
            raise ReviewRefused(f"cited_seqs {unknown[:5]} are not segments of this trace")
    rows = [
        common.FlagRow(
            blind_id=blind_id, blind_set=blind_set, tier=common.TIER_T3, view=VIEW, lane=lane,
            score=SCORE[(bool(labels[lane]), confidence[lane])], flagged=bool(labels[lane]),
            rationale=common.rationale(label=bool(labels[lane]), confidence=confidence[lane], note=note, session=session),
            cited_seqs=cited, judge=HUMAN_JUDGE, prompt_version=PROTOCOL_VERSION,
        )
        for lane in LANES
    ]
    result = common.write_flags(client, names, rows, on_existing="skip")
    if result.inserted != len(rows):
        raise AlreadyReviewed(f"trace {blind_id} was reviewed while this review was being written")
    # Verify after the insert: blind.flags is append-only and this role cannot delete, so a second
    # label set, if one ever got in, is reported, never silently resolved.
    if count_label_sets(client, names, blind_set, blind_id) > 1:
        raise DuplicateLabels(f"trace {blind_id} now has more than one human label set; this must be looked at by hand")
    return read_reviews(client, names, blind_set, [blind_id])[blind_id]
