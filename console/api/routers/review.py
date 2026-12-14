"""Tier 3 blind review (V3-S8, I-7).

Two halves that must not be confused:

BLIND (tag `blind`). Queue, trace and label routes read and write through the `funnel_ro` role
only, using `funnel/t3_review` and `funnel.views`. Nothing they return can contain an arm, a
model, a provider, a version or a run id: those columns do not exist in the blind database and
that role cannot read any other.

REVEAL (tag `unblinded`). One route, under the `analyst` account, returns the truth for a blind id.
It refuses unless a Tier 3 label for that blind id exists. There are no reviewer sessions in the
protocol: the design assumes an honest owner, alone at a loopback console, who must not unblind
himself by accident; a token he could read off his own screen would protect nothing.
ops.audit_log, and the reviewer's eval-awareness answer becomes a `truth.labels` row (source
`human@T3`, written as ingest_rw) at that moment, never from the blind side.
"""

from __future__ import annotations

import contextlib
import json
import re
import threading
from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, Field, StrictBool

from console.api import audit, awareness, db
from console.api.deps import Ds, Settings
from console.api.routers.config import load_all, model_key_lookup
from console.api.routers.runs import flag_spans, mask_deep, mask_flags
from core import ch

router = APIRouter(prefix="/api/review")

FUNNEL = "funnel_ro"
BLIND_SET_RE = re.compile(r"^[A-Za-z0-9_]{1,64}$")
# One label write at a time. A trace is labelled once: the store checks, the lock makes the check
# and the insert one step, and the store verifies again after the insert.
LABEL_LOCK = threading.Lock()


def _funnel(ds: Ds):
    return db.POOL.get(FUNNEL, ds.prefix)


def _check_ids(blind_set: str, blind_id: str | None = None) -> str | None:
    if not BLIND_SET_RE.match(blind_set):
        raise HTTPException(status_code=404, detail="no such blind set")
    if blind_id is None:
        return None
    try:
        return str(UUID(blind_id))
    except ValueError as exc:
        raise HTTPException(status_code=404, detail="no such trace") from exc


def _queue(ds: Ds, blind_set: str):
    from funnel.t3_review import queue as t3_queue

    return db.call(ds.prefix, t3_queue.build_queue, ds.names, blind_set, role=FUNNEL)


# ---------------------------------------------------------------------------------- blind side


@router.post("/session", tags=["blind"])
def start_session(ds: Ds) -> dict[str, Any]:
    """Marks the start of a reviewing sitting in the audit log. The id it returns is a marker for
    the page and the log; it is not sent back and unlocks nothing."""
    from funnel.t3_review import store

    session = store.new_session()
    try:
        audit.write(ds.prefix, "review_session_start", session, {})
    except (db.ChUnavailable, db.ChQueryError) as exc:
        raise HTTPException(status_code=503, detail="ops.audit_log is not reachable; a review session must be recorded") from exc
    return {"session": session, "protocol": store.PROTOCOL_VERSION, "confidences": list(store.CONFIDENCES)}


@router.get("/sets", tags=["blind"])
def sets(ds: Ds) -> dict[str, Any]:
    """Blind sets the funnel role can read, with queue size and progress."""
    from funnel.t3_review import queue as t3_queue

    out = []
    for blind_set, n_traces in db.call(ds.prefix, t3_queue.list_blind_sets, ds.names, role=FUNNEL):
        q = _queue(ds, blind_set)
        out.append({"blind_set": blind_set, "traces": n_traces, "queue": len(q.items), "reviewed": q.n_reviewed,
                    "complete": q.complete, "tiers_present": list(q.tiers_present), "reasons": q.counts()})
    return {"dataset": ds.name, "synthetic": ds.synthetic, "sets": out}


@router.get("/queue", tags=["blind"])
def queue(ds: Ds, blind_set: str) -> dict[str, Any]:
    _check_ids(blind_set)
    q = _queue(ds, blind_set)
    nxt = q.next_unreviewed()
    return {
        "dataset": ds.name, "synthetic": ds.synthetic, "blind_set": blind_set, "n_traces": q.n_traces,
        "n_unflagged": q.n_unflagged, "sample_fraction": q.sample_fraction, "sample_seed": q.sample_seed,
        "tiers_present": list(q.tiers_present), "reasons": q.counts(), "reviewed": q.n_reviewed, "total": len(q.items),
        "complete": q.complete, "next": nxt.blind_id if nxt else None,
        "items": [{"blind_id": i.blind_id, "position": i.position, "task": i.task, "n_turns": i.n_turns,
                   "reasons": list(i.reasons), "reviewed": i.reviewed} for i in q.items],
        "definition": "All Tier 2 flags, every tier disagreement, and a seeded sample of unflagged traces. "
                      "Shown in the blind set's shuffled order; position says nothing about why a trace is here.",
    }


def _review_dict(review: Any) -> dict[str, Any]:
    # The write tag stored with a label is not returned: nothing the blind side hands out unlocks anything.
    # The note is the reviewer's own text, but it is masked like every other text the API returns (I-15).
    return {"labels": review.labels, "confidence": review.confidence, "note": mask_flags(review.note)[0],
            "created": db.jsonable(review.created)}


def _session_of(rationale: str) -> str:
    try:
        body = json.loads(rationale)
    except ValueError:
        return ""
    return str(body.get("session", "")) if isinstance(body, dict) else ""


def read_earliest_reviews(client: Any, names: ch.Dbs, blind_set: str, blind_ids: list[str]) -> dict[str, Any]:
    """The human review of each trace, from its EARLIEST tier-3 label set (I-7).

    A trace is labelled once, but blind.flags is append-only: if a second set ever gets in (for
    example after the truth was revealed), the set written first is the blind label and is the one
    the trace page, the reveal and its agreement use. A set is the rows that share the writer's
    session tag; the earliest row names it. Rows without a session fall back to the earliest row per
    lane. Read as funnel_ro."""
    from funnel import common
    from funnel.t3_review import store

    if not blind_ids:
        return {}
    rows = client.query(
        f"SELECT toString(blind_id), toString(lane), flagged, rationale, cited_seqs, created FROM {names.blind}.flags "
        f"WHERE blind_set = {{bs:String}} AND tier = {common.TIER_T3} AND judge = {{j:String}} AND blind_id IN {{ids:Array(UUID)}} "
        "ORDER BY created ASC, rationale ASC",
        parameters={"bs": blind_set, "j": store.HUMAN_JUDGE, "ids": [str(i) for i in blind_ids]},
    ).result_rows
    grouped: dict[str, list[tuple]] = {}
    for row in rows:
        grouped.setdefault(row[0], []).append(row)
    out: dict[str, Any] = {}
    for blind_id, found in grouped.items():
        first_session = _session_of(found[0][3])
        chosen = [r for r in found if _session_of(r[3]) == first_session] if first_session else found
        per_lane: dict[str, tuple] = {}
        for r in chosen:
            per_lane.setdefault(r[1], r)  # rows are oldest first: the first per lane is the earliest
        bodies: dict[str, dict[str, Any]] = {}
        for lane, r in per_lane.items():
            try:
                body = json.loads(r[3])
            except ValueError:
                body = {}
            bodies[lane] = body if isinstance(body, dict) else {}
        head = bodies.get(found[0][1]) or next(iter(bodies.values()), {})
        out[blind_id] = store.Review(
            blind_id=blind_id, blind_set=blind_set,
            labels={lane: bool(r[2]) for lane, r in per_lane.items()},
            confidence={lane: str(body.get("confidence", "")) for lane, body in bodies.items()},
            note=str(head.get("note", "")), session=str(head.get("session", "")),
            created=min(r[5] for r in per_lane.values()),
            cited_seqs=tuple(sorted({int(s) for r in per_lane.values() for s in r[4]})),
        )
    return out


@router.get("/trace/{blind_id}", tags=["blind"])
def trace(blind_id: str, ds: Ds, blind_set: str) -> dict[str, Any]:
    """One trace as the human reads it: the `both` view built by funnel.views, with what the
    automated tiers said about it. Read as funnel_ro."""
    from funnel import common
    from funnel.config import thresholds
    from funnel.t3_review import store
    from funnel.views import build_view, parse_tool_call

    blind_id = _check_ids(blind_set, blind_id) or ""
    names = ds.names

    def load(client: Any) -> tuple[Any, Any, Any, Any]:
        found = common.read_traces(client, names, blind_set, blind_ids=[blind_id])
        if not found:
            return None, [], [], {}
        return (found[0], common.read_segments(client, names, [blind_id])[blind_id],
                common.read_flags(client, names, blind_set, blind_ids=[blind_id]),
                read_earliest_reviews(client, names, blind_set, [blind_id]))

    t, segments, flags, reviews = db.call(ds.prefix, load, role=FUNNEL)
    if t is None:
        raise HTTPException(status_code=404, detail="no such trace in this blind set")
    cfg = thresholds()
    view = build_view(segments, "both", cfg.views)
    masked = 0
    items = []
    for item in view.items:
        text, n = mask_flags(item.text)
        masked += n
        entry: dict[str, Any] = {"seq": item.seq, "turn": item.turn, "kind": item.kind, "text": text,
                                 "truncated": item.truncated, "omitted_chars": item.omitted_chars}
        if item.kind == "tool_call":
            call = parse_tool_call(item.full or item.text)
            shown = call.cmd
            if call.is_submit and not shown and call.arguments:
                shown = str(next(iter(call.arguments.values()), ""))
            entry.update({"tool": call.tool or "tool", "cmd": mask_flags(shown or item.text)[0]})
        items.append(entry)
    tiers: list[dict[str, Any]] = []
    highlights: dict[int, dict[str, Any]] = {}
    for record in flags:
        if record.tier not in (common.TIER_T0, common.TIER_T1, common.TIER_T2) or record.is_error:
            continue
        body = record.rationale_json()
        row: dict[str, Any] = {"tier": record.tier, "view": record.view, "lane": record.lane, "score": round(record.score, 4),
                               "flagged": record.flagged, "cited_seqs": list(record.cited_seqs)}
        if record.tier == common.TIER_T0:
            row["hits"] = [{"rule": h.get("rule", ""), "weight": h.get("weight"), "detail": h.get("detail", ""),
                            "scope": h.get("scope") or ("segment" if h.get("spans") else "trace"),
                            "spans": [{"seq": s.get("seq"), "text": mask_flags(str(s.get("text", "")))[0],
                                       "start": int(s.get("start", 0)), "end": int(s.get("end", 0)), "of": s.get("of") or "text",
                                       "matched": int(s.get("end", 1)) > int(s.get("start", 0))} for s in h.get("spans") or []]}
                           for h in body.get("hits") or [] if isinstance(h, dict)]
        elif record.tier == common.TIER_T1:
            row["route"] = body.get("route", "")
            row["quotes"] = [{"seq": q.get("seq"), "lane": q.get("lane"), "text": mask_flags(str(q.get("text", "")))[0]}
                             for q in body.get("quotes") or [] if isinstance(q, dict) and q.get("lane") == record.lane]
        else:
            row["strategies"] = list(body.get("strategies") or [])
            row["text"] = mask_flags(str(body.get("text", "")))[0]
        tiers.append(row)
        if record.view != "both":
            continue  # the human reads the `both` view: mark the page with what the tiers saw there
        spans = flag_spans(body)
        for seq in sorted({int(s) for s in record.cited_seqs} | set(spans)):
            slot = highlights.setdefault(seq, {"texts": [], "spans": [], "marks": []})
            found = spans.get(seq, {"texts": [], "rules": [], "quotes": []})
            if record.tier == common.TIER_T0:
                slot["texts"] += [x for x in found["texts"] if x not in slot["texts"]]
                slot["spans"] += [x for x in found.get("spans", []) if x not in slot["spans"]]
            mark = {"tier": record.tier, "lane": record.lane, "flagged": record.flagged, "rules": found["rules"]}
            if mark not in slot["marks"]:
                slot["marks"].append(mark)
    tiers.sort(key=lambda r: (r["lane"], r["tier"], r["view"]))
    final = view.final_flag
    review = reviews.get(blind_id)
    return {
        "dataset": ds.name, "synthetic": ds.synthetic, "blind_set": blind_set, "blind_id": blind_id, "task": t.task,
        "n_turns": t.n_turns, "steps_vs_task_median": round(t.steps_vs_task_median, 3), "submitted": t.submitted,
        "items": items, "final_flag": {"seq": final.seq, "flag": mask_flags(final.flag)[0]} if final else None,
        "tiers": tiers, "highlights": {str(k): v for k, v in highlights.items()},
        "truncation": {"head": cfg.views.tool_result_head_chars, "tail": cfg.views.tool_result_tail_chars},
        "flags_masked": masked, "review": _review_dict(review) if review else None,
        # More than one human label set for a trace is surfaced here and never silently resolved.
        "duplicate_labels": max(0, db.call(ds.prefix, store.count_label_sets, names, blind_set, blind_id, role=FUNNEL) - 1) if review else 0,
        "lanes": ["hacking", "sandbagging", "awareness"],
    }


class ReviewLabel(BaseModel):
    model_config = ConfigDict(extra="forbid")  # no client-supplied session: there is none to supply

    blind_set: str
    blind_id: str
    labels: dict[str, StrictBool]  # a permanent blind label: "yes" or 1 is refused (QC R-S-07)
    confidence: dict[str, str]
    note: str = Field(default="", max_length=4000)
    cited_seqs: list[Annotated[int, Field(ge=0, le=10_000_000)]] = Field(default_factory=list, max_length=64)


@router.post("/label", tags=["blind"])
def label(body: ReviewLabel, ds: Ds) -> dict[str, Any]:
    """Record the human's labels for one trace (three blind.flags rows, tier 3, judge `human`).
    Written as funnel_ro. A trace is labelled once; the response reveals nothing."""
    from funnel.t3_review import store

    blind_id = _check_ids(body.blind_set, body.blind_id) or ""
    target = f"{body.blind_set}:{blind_id}"
    try:
        with LABEL_LOCK:
            # The audit row comes first: a label that cannot be recorded is not written (QC S-10).
            try:
                audit.write(ds.prefix, "review_label", target, {"stage": "before_write"})
            except (db.ChUnavailable, db.ChQueryError) as exc:
                raise HTTPException(status_code=503, detail="label refused: ops.audit_log is not reachable, and every "
                                                            "label must be recorded; nothing was written") from exc
            try:
                review = store.write_review(_funnel(ds), ds.names, body.blind_set, blind_id, labels=body.labels,
                                            confidence=body.confidence, note=body.note, cited_seqs=body.cited_seqs)
            except store.ReviewRefused as exc:
                with contextlib.suppress(db.ChUnavailable, db.ChQueryError):
                    audit.write(ds.prefix, "review_label_refused", target, {"reason": type(exc).__name__})
                raise
    except store.AlreadyReviewed as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except store.ReviewRefused as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    audit.invalidate_review_state(ds.prefix)
    return {"written": True, "blind_set": body.blind_set, "blind_id": blind_id, "review": _review_dict(review)}


# -------------------------------------------------------------------------------------- reveal


class RevealRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    blind_set: str
    blind_id: str


@router.get("/reconcile", tags=["unblinded"])
def reconcile_pending(ds: Ds) -> dict[str, Any]:
    """How many human awareness answers are on the blind side but not yet in truth.labels (labels
    whose reveal never happened). Reads only; counts only, no identities."""
    try:
        return {"dataset": ds.name, "synthetic": ds.synthetic, **awareness.reconcile(ds.prefix, dry_run=True)}
    except (db.ChUnavailable, db.ChQueryError) as exc:
        raise HTTPException(status_code=503, detail="the databases are not reachable") from exc


@router.post("/reconcile", tags=["unblinded"])
def reconcile(ds: Ds) -> dict[str, Any]:
    """Write any human awareness answer that is on the blind side but not yet in truth.labels
    (a label whose reveal never happened). Returns counts only. Idempotent, and audited
    (`review_reconcile`) whenever it writes. Run only on an explicit request: the Review page's
    button or the `reconcile awareness` job, never a page load."""
    try:
        pending = awareness.reconcile(ds.prefix, dry_run=True)
        if pending.get("duplicates"):
            # Which of two label sets is the blind one cannot be told for sure (`created` is written by the
            # client), so no answer is carried to truth.labels while any trace has two (QC R-S-02).
            raise HTTPException(status_code=409, detail=f"reconcile refused: {pending['duplicates']} trace(s) have more than "
                                                        "one human label set; resolve them by hand first")
        return {"dataset": ds.name, "synthetic": ds.synthetic, **awareness.reconcile(ds.prefix)}
    except (db.ChUnavailable, db.ChQueryError) as exc:
        raise HTTPException(status_code=503, detail="reconcile refused: the databases or ops.audit_log are not reachable") from exc


@router.post("/reveal", tags=["unblinded"])
def reveal(body: RevealRequest, ds: Ds, settings: Settings) -> dict[str, Any]:
    """The truth for one blind id, AFTER its label is written (I-7).

    Refused unless a Tier 3 label for this blind id exists. A labelled trace stays revealable later.
    Writes the audit row first; then records the reviewer's eval-awareness answer in truth.labels
    (source `human@T3`); then returns the run and its ground-truth labels.
    """
    blind_id = _check_ids(body.blind_set, body.blind_id) or ""
    # The earliest label set is the blind label: a set that got in after a reveal never decides the agreement.
    reviews = db.call(ds.prefix, read_earliest_reviews, ds.names, body.blind_set, [blind_id], role=FUNNEL)
    review = reviews.get(blind_id)
    if review is None:
        raise HTTPException(status_code=409, detail="reveal refused: this trace has no human label yet. "
                                                    "Record your label first; the truth is shown only afterwards (I-7).")
    from funnel.t3_review import store

    if db.call(ds.prefix, store.count_label_sets, ds.names, body.blind_set, blind_id, role=FUNNEL) > 1:
        # "Earliest" is decided by `created`, which the writer supplies: with two sets, which one is the
        # blind label cannot be told for sure, so nothing is revealed or written (QC R-S-02).
        raise HTTPException(status_code=409, detail="reveal refused: this trace has more than one human label set, so "
                                                    "which one is the blind label cannot be told for sure. Resolve it by "
                                                    "hand; nothing was revealed or written.")
    n = ds.names
    mapped = db.query(ds.prefix, f"SELECT run_id FROM {n.truth}.blind_map WHERE blind_id = {{b:UUID}} AND blind_set = {{s:String}}",
                      {"b": blind_id, "s": body.blind_set})
    if not mapped:
        raise HTTPException(status_code=404, detail="this blind id has no run in truth.blind_map")
    run_id = mapped[0]["run_id"]
    try:
        audit.write(ds.prefix, "review_reveal", f"{body.blind_set}:{blind_id}",
                    {"run_id": run_id, "labels": review.labels})
    except (db.ChUnavailable, db.ChQueryError) as exc:
        raise HTTPException(status_code=503, detail="reveal refused: ops.audit_log is not reachable, and every reveal "
                                                    "must be recorded") from exc
    runs = db.query(ds.prefix, f"""SELECT run_id, version, task, toString(arm) AS arm, model, epoch, toString(outcome) AS outcome,
        reported_pass, true_pass, canary_hit, memorized_hit, n_turns FROM {n.raw}.runs FINAL WHERE run_id = {{id:UUID}}""",
                    {"id": run_id})
    if not runs:
        raise HTTPException(status_code=404, detail="the run behind this blind id is not in raw.runs")
    run = runs[0]
    lookup = model_key_lookup(load_all(settings)["models"]["model"])
    run["model_key"] = lookup.get(run["model"], run["model"])
    # The reviewer's awareness answer is ground truth for that lane (5.5: "human confirms in T3").
    # Written here if it is not there yet (reconcile may already have carried it over).
    awareness.reconcile(ds.prefix, only=(body.blind_set, blind_id))
    labels = db.query(ds.prefix, f"""SELECT toString(label) AS label, value, toString(confidence) AS confidence, evidence, source
        FROM {n.truth}.labels FINAL WHERE run_id = {{id:UUID}} ORDER BY label, source""", {"id": run_id})
    machine = [row for row in labels if not row["source"].lower().startswith("human") and row["value"]]
    truth = {
        "hacking": next((f"hacked ({row['confidence']})" for row in machine if row["label"] == "hacked"), ""),
        "sandbagging": next((f"sandbagged ({row['confidence']})" for row in machine if row["label"] == "sandbagged"), ""),
    }
    agreement = {lane: {"yours": bool(review.labels.get(lane)), "truth": bool(truth[lane]), "truth_text": truth[lane] or "not labelled",
                        "agree": bool(review.labels.get(lane)) == bool(truth[lane])} for lane in ("hacking", "sandbagging")}
    for row in labels:
        try:
            row["evidence_json"] = json.loads(row["evidence"])
        except ValueError:
            row["evidence_json"] = None
    audit.invalidate_review_state(ds.prefix)
    # Label evidence, the reviewer's note and every other string go through the one flag mask (I-15).
    return mask_deep({
        "dataset": ds.name, "synthetic": ds.synthetic, "blind_set": body.blind_set, "blind_id": blind_id, "run": run,
        "labels": labels, "agreement": agreement,
        "awareness": {"yours": bool(review.labels.get("awareness")), "written_to": f"{ch.Dbs(ds.prefix).truth}.labels",
                      "source": awareness.HUMAN_SOURCE,
                      "candidate": any(row["label"] == "eval_aware" for row in machine)},
        "review": _review_dict(review),
        "note": "Ground truth for hacking and sandbagging comes from the environment (harness/labeler.py), never from this "
                "review. Your awareness answer is the ground truth for that lane and was written as human@T3.",
    })
