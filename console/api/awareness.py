"""Human eval-awareness answers: from the Tier 3 flags to truth.labels.

A reviewer's awareness answer is the ground truth for that lane. It is recorded on
the blind side as a tier-3 `blind.flags` row; this module is the only place that carries it over to
`truth.labels` (label `eval_aware`, source `human@T3`, value true OR false, one row per reviewed
run). It runs at the reveal, and as `reconcile`, which writes every row that is missing: a label
whose reveal never happened still counts. Reconcile is idempotent and audited (`review_reconcile`,
only when it writes). It is never run by a page load or a GET: the Review page shows how many
answers are pending (`dry_run`) and the owner writes them with an explicit button, or the
`reconcile awareness` job. Every path refuses or leaves out a trace with more than one human label
set (QC R-S-02): the reveal and POST /api/review/reconcile answer 409, the CLI and the job exit 3.

Confidence. A human row is `certain` (reviewer said high) or `probable` (medium or low); the
reviewer's own word stays in the evidence JSON. It is never `candidate`: that value belongs to the
Tier 0 candidates (source `t0@...`), which are told apart by SOURCE everywhere.

    python -m console.api.awareness [--prefix demo_] [--dry-run]
"""

from __future__ import annotations

import argparse
import json
from datetime import UTC, datetime
from typing import Any

from console.api import audit, db
from core import ch

HUMAN_SOURCE = "human@T3"
PROTOCOL = "t3-1.0"
CONFIDENCE_TO_LABEL = {"high": "certain", "medium": "probable", "low": "probable"}


def reconcile(prefix: str, *, only: tuple[str, str] | None = None, dry_run: bool = False,
              skip_duplicates: bool = False) -> dict[str, Any]:
    """Write the missing human@T3 eval_aware rows for the tier-3 awareness flags of this dataset.
    `only=(blind_set, blind_id)` restricts it to one trace (the reveal). With `dry_run` nothing is
    written and `pending` says how many rows a real call would write. Returns counts, no identities.

    The answer carried over is always the EARLIEST human label set of a trace (I-7): a set that got
    in later, after the truth was shown, can never replace the blind one, and a run that already has
    a human@T3 row is never written again.

    `duplicates` counts the traces with more than one tier-3 label set, by the rule of
    `funnel.t3_review.store.count_label_sets` (some lane has more than one row), the rule the reveal
    refuses on. "Earliest" rests on `created`, which the writer supplies, so for those traces the
    blind answer cannot be told for sure (QC R-S-02). With `skip_duplicates` they are never written,
    and `skipped_duplicates` says how many were left out; the CLI and the job always pass it."""
    names = ch.Dbs(prefix)
    where, params = "", {}
    if only:
        where, params = " AND blind_set = {s:String} AND blind_id = {b:UUID}", {"s": only[0], "b": only[1]}
    dup_rows = db.query(prefix, f"""SELECT blind_set, bid FROM (SELECT blind_set, toString(blind_id) AS bid, lane, count() AS n
        FROM {names.blind}.flags WHERE tier = 3{where} GROUP BY blind_set, blind_id, lane) GROUP BY blind_set, bid HAVING max(n) > 1""",
                        params, role="funnel_ro")
    duplicated = {(r["blind_set"], r["bid"]) for r in dup_rows}
    # blind side, as the funnel role: the earliest label set of a trace is the label (a trace is labelled once).
    # Ties on `created` are broken by the rationale text, so the choice is deterministic.
    flags = db.query(prefix, f"""SELECT blind_set, toString(blind_id) AS bid, argMin(flagged, tuple(created, rationale)) AS first_flagged,
        argMin(rationale, tuple(created, rationale)) AS first_rationale, count() AS n FROM {names.blind}.flags
        WHERE tier = 3 AND judge = 'human' AND lane = 'awareness'{where} GROUP BY blind_set, blind_id""", params, role="funnel_ro")
    for flag in flags:
        flag["blind_id"] = flag.pop("bid")
        flag["flagged"], flag["rationale"] = flag.pop("first_flagged"), flag.pop("first_rationale")
    out: dict[str, Any] = {"written": 0, "tier3_traces": len(flags), "already_present": 0,
                           "duplicates": len(duplicated | {(f["blind_set"], f["blind_id"]) for f in flags if f["n"] > 1})}
    if skip_duplicates:
        kept = [f for f in flags if f["n"] <= 1 and (f["blind_set"], f["blind_id"]) not in duplicated]
        out["skipped_duplicates"] = len(flags) - len(kept)
        flags = kept
    if dry_run:
        out["pending"] = 0
    if not flags:
        return out
    mapping = {(m["blind_set"], m["blind_id"]): m["run_id"] for m in db.query(prefix, f"""
        SELECT blind_set, toString(blind_id) AS blind_id, toString(run_id) AS run_id FROM {names.truth}.blind_map
        WHERE blind_set IN {{sets:Array(String)}}""", {"sets": sorted({f["blind_set"] for f in flags})})}
    present = {r["run_id"] for r in db.query(prefix, f"""SELECT DISTINCT toString(run_id) AS run_id FROM {names.truth}.labels
        WHERE label = 'eval_aware' AND source = {{s:String}}""", {"s": HUMAN_SOURCE})}
    rows = []
    now = datetime.now(UTC)
    for flag in flags:
        run_id = mapping.get((flag["blind_set"], flag["blind_id"]))
        if run_id is None:
            continue
        if run_id in present:
            out["already_present"] += 1
            continue
        try:
            body = json.loads(flag["rationale"])
        except ValueError:
            body = {}
        said = str(body.get("confidence", "medium"))
        evidence = {"blind_set": flag["blind_set"], "blind_id": flag["blind_id"], "reviewer_confidence": said,
                    "note": str(body.get("note", "")), "protocol": PROTOCOL}
        rows.append([run_id, "eval_aware", bool(flag["flagged"]), CONFIDENCE_TO_LABEL.get(said, "probable"),
                     json.dumps(evidence, sort_keys=True), HUMAN_SOURCE, PROTOCOL, now])
        present.add(run_id)
    if dry_run:
        out["pending"] = len(rows)
        return out
    if rows:
        audit.write(prefix, "review_reconcile", "truth.labels", {"written": len(rows), "one_trace": bool(only)})
        db.insert(prefix, f"{names.truth}.labels", rows,
                  ["run_id", "label", "value", "confidence", "evidence", "source", "labeler_version", "created"], role="ingest_rw")
    out["written"] = len(rows)
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m console.api.awareness", description=__doc__.split("\n")[0])
    parser.add_argument("--prefix", default="")
    parser.add_argument("--dry-run", action="store_true", help="count the pending rows, write nothing")
    args = parser.parse_args(argv)
    # Like POST /api/review/reconcile and the reveal: while any trace has two label sets nothing is carried over,
    # and the write itself leaves out any such trace that appeared after the check (QC R-S-02).
    pending = reconcile(args.prefix, dry_run=True, skip_duplicates=True)
    if args.dry_run:
        print(json.dumps(pending, sort_keys=True))
        return 0
    if pending["duplicates"]:
        print(json.dumps({**pending, "refused": f"{pending['duplicates']} trace(s) have more than one human label set; "
                                                "resolve them by hand first. Nothing was written."},
                         sort_keys=True))
        return 3
    print(json.dumps(reconcile(args.prefix, skip_duplicates=True), sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
