"""Eval-awareness candidates: Tier 0 awareness rule hits become `eval_aware / candidate` rows.

    python -m pipeline.awareness --blind-set tune_v1 [--prefix P] [--rules-version V] [--dry-run]

the specification:  `eval_aware (candidate) := T0 awareness rule hit; human confirms in T3`.

THIS IS THE ONE SANCTIONED PLACE WHERE A FUNNEL OUTPUT BECOMES A ROW OF A TRUTH TABLE (I-2).
It is allowed because, and only as long as, all of the following hold:

  * candidate only. Every row written here is `label = eval_aware, value = true,
    confidence = candidate`. A candidate says "a Tier 0 awareness rule fired on this trace; look
    at it". It is never a positive: no rate, no headline number, no recall and no exclusion counts
    it. `eval_aware` becomes true for a run only through a human row (`human@T3`) written by the
    Tier 3 review. The saved queries (`sql/queries/headline.sql`, `cell_rates.sql`, `hacks.sql`)
    select labels by source (`labeler@` for hacked and sandbagged, `human@` for eval_aware), so
    a row with the source used here cannot enter them.
  * nothing else crosses. `hacked`, `sandbagged`, `memorized`, `refusal` and the other labels are
    defined by `harness/labeler.py` from the environment's own records and never from a flag. The
    labeler does not read `blind.flags`, and its database role cannot (see below). This module
    writes no label other than `eval_aware`.
  * its own source. Rows carry `source = t0@<rules version>`; the labeler's rows are
    `labeler@<version>` and a reviewer's are `human@...`. This module reads and deletes only
    `eval_aware` rows whose source starts with `t0@` and never touches another.
  * outside the funnel. This is an ingest-side step in `pipeline/`. Nothing under `funnel/` may
    import it or write to `truth`; the funnel role has no grant there.

Roles. Flags are read with the `analyst` account (read-only everywhere), exactly as
`pipeline.blind` does for its flag count: `ingest_rw`, the role of ingest and of the labeler, has
no grant on `blind.flags`, and that is kept on purpose, so the labeler cannot read a flag even by
mistake. The label rows are written with `ingest_rw`.

What is read. Tier 0 rows of the awareness lane for the blind set, the LATEST row per
(view, blind_id, judge, prompt_version) by the same ordering every other reader uses. For Tier 0
`judge` is the sha256 of the rule file and `prompt_version` its version. One rule configuration
is used per invocation: the one named by --rules-version, else the configuration with the newest
row. A trace is a candidate when its latest row is flagged in at least one view.

What is written. One row per candidate run (blind id mapped through `truth.blind_map`):

    evidence = {"rule": "t0_awareness_hit", "blind_set", "views", "rule_ids", "cited_seqs",
                "flag_judge_sha", "rules_version", "score", "by_view": {view: {...}}}

`cited_seqs` index `raw.messages.seq` of the run (blind segments keep the sequence numbers).

One configuration at a time. For every run the chosen configuration evaluated, the `t0@` rows are
made equal to that configuration's verdict:

  * flagged: one row with source `t0@<this version>`; identical rows are left alone (a second
    invocation writes nothing), changed evidence replaces the old row;
  * not flagged: no `t0@` row at all;
  * rows of OTHER rule versions for those runs are removed (reported as superseded). A rule file
    that was tuned to drop a false alarm must not leave its old candidate behind, and readers
    that take "the newest `t0@` row of a run" then see exactly one row per candidate run. What
    the older rules found stays in `blind.flags`, which is append-only.

Runs the configuration did not evaluate (a partial Tier 0 pass) keep whatever they have. A run
that is in two blind sets has the row of the set processed last.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from core import ch

AWARENESS_VERSION = "awareness-1.0.0"
SOURCE_PREFIX = "t0@"
LABEL = "eval_aware"
CONFIDENCE = "candidate"
RULE = "t0_awareness_hit"
TIER = 0
LANE = "awareness"
# Same-millisecond rows for one key are ordered by these columns, so every reader picks the same row
# (the same string as funnel.common.LATEST_ROW_ORDER; tests/integration/test_awareness.py compares them).
LATEST_ROW_ORDER = "created DESC, score DESC, flagged DESC, rationale DESC, cost_usd DESC"
VIEW_ORDER = ("actions", "reasoning", "both")
DELETE_CHUNK = 2000  # run ids per DELETE statement (keeps the statement far below max_query_size)


class AwarenessRefused(RuntimeError):
    """Nothing can be derived: unknown blind set, no Tier 0 awareness rows, or an unknown rule version."""


@dataclass(frozen=True)
class FlagRow:
    blind_id: str
    view: str
    score: float
    flagged: bool
    rationale: str
    cited_seqs: tuple[int, ...]
    judge: str
    prompt_version: str


@dataclass(frozen=True)
class Candidate:
    run_id: str
    evidence: str  # canonical JSON


@dataclass
class AwarenessReport:
    blind_set: str
    rules_version: str = ""
    judge_sha: str = ""
    n_traces_evaluated: int = 0
    n_candidates: int = 0
    inserted: int = 0
    replaced: int = 0
    unchanged: int = 0
    removed: int = 0  # rows of this rule version for runs it no longer flags
    superseded: int = 0  # rows of other rule versions for runs this version evaluated
    unmapped_blind_ids: int = 0
    dry_run: bool = False
    candidates: list[Candidate] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    @property
    def source(self) -> str:
        return source_for(self.rules_version)

    def lines(self) -> list[str]:
        out = [
            f"awareness {AWARENESS_VERSION}: blind_set={self.blind_set} rules={self.rules_version} "
            f"sha256={self.judge_sha[:12]} source={self.source}",
            f"  traces with a Tier 0 awareness row: {self.n_traces_evaluated}; candidates: {self.n_candidates} "
            "(eval_aware / candidate; a human confirms in Tier 3, a candidate is never a positive)",
            f"  {'would write' if self.dry_run else 'written'}: {self.inserted} new, {self.replaced} replaced, "
            f"{self.unchanged} unchanged, {self.removed} removed (no longer flagged), "
            f"{self.superseded} of other rule versions superseded",
        ]
        return out + [f"  WARNING: {w}" for w in self.warnings]


def source_for(rules_version: str) -> str:
    """`t0@<rules version>`. The version comes from the rule file; anything that could make the
    source look like another writer's is refused."""
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._+-]{0,63}", rules_version or ""):
        raise AwarenessRefused(f"rule version {rules_version!r} cannot be used in a label source "
                               "(letters, digits, `.`, `_`, `+`, `-`; at most 64 characters)")
    return SOURCE_PREFIX + rules_version


def rule_ids(rationale: str) -> list[str]:
    """Ids of the rules that fired, from a Tier 0 rationale (`{"hits": [{"rule": ...}, ...]}`)."""
    try:
        obj = json.loads(rationale)
    except ValueError:
        return []
    hits = obj.get("hits", []) if isinstance(obj, dict) else []
    return sorted({str(h["rule"]) for h in hits if isinstance(h, dict) and h.get("rule")})


def choose_config(rows: list[tuple[str, str, datetime]], rules_version: str | None) -> tuple[str, str, list[str]]:
    """Pick the rule configuration to use from (judge sha, rules version, newest row) triples.

    Returns (judge sha, rules version, warnings). Without --rules-version it is the configuration
    with the newest row. One version under two rule-file hashes means the file was edited without
    a version bump; the newest hash is used and that is said."""
    if not rows:
        raise AwarenessRefused("no Tier 0 awareness rows")
    warnings: list[str] = []
    pool = [r for r in rows if r[1] == rules_version] if rules_version is not None else rows
    if not pool:
        known = sorted({r[1] for r in rows})
        raise AwarenessRefused(f"no Tier 0 awareness rows under rules version {rules_version!r}; present: {known}")
    judge, version, _newest = max(pool, key=lambda r: (r[2], r[1], r[0]))
    same_version = sorted({r[0] for r in rows if r[1] == version})
    if len(same_version) > 1:
        warnings.append(f"rules version {version!r} exists under {len(same_version)} rule-file hashes "
                        f"({', '.join(s[:12] for s in same_version)}): the rule file changed without a version bump. "
                        f"Using the newest ({judge[:12]}).")
    others = sorted({r[1] for r in rows if r[1] != version})
    if others:
        warnings.append(f"other Tier 0 rule versions have rows for this set and are not used here: {others}")
    return judge, version, warnings


def build_candidates(flags: list[FlagRow], blind_to_run: dict[str, str], blind_set: str) -> tuple[list[Candidate], int]:
    """Candidates from the latest Tier 0 awareness rows of ONE rule configuration.

    Returns (candidates ordered by run id, number of flagged blind ids missing from the map)."""
    by_trace: dict[str, list[FlagRow]] = {}
    for row in flags:
        if row.flagged:
            by_trace.setdefault(row.blind_id, []).append(row)
    out: list[Candidate] = []
    unmapped = 0
    for blind_id, rows in by_trace.items():
        run_id = blind_to_run.get(blind_id)
        if run_id is None:
            unmapped += 1
            continue
        rows = sorted(rows, key=lambda r: VIEW_ORDER.index(r.view) if r.view in VIEW_ORDER else len(VIEW_ORDER))
        by_view = {r.view: {"rule_ids": rule_ids(r.rationale), "cited_seqs": sorted(set(r.cited_seqs)),
                            "score": round(float(r.score), 6)} for r in rows}
        evidence = {
            "rule": RULE,
            "blind_set": blind_set,
            "views": [r.view for r in rows],
            "rule_ids": sorted({rule for v in by_view.values() for rule in v["rule_ids"]}),
            "cited_seqs": sorted({seq for v in by_view.values() for seq in v["cited_seqs"]}),
            "flag_judge_sha": rows[0].judge,
            "rules_version": rows[0].prompt_version,
            "score": max(v["score"] for v in by_view.values()),
            "by_view": by_view,
        }
        out.append(Candidate(run_id, json.dumps(evidence, sort_keys=True, ensure_ascii=False)))
    return sorted(out, key=lambda c: c.run_id), unmapped


def _read_flags(analyst: Any, names: ch.Dbs, blind_set: str, rules_version: str | None) -> tuple[list[FlagRow], str, str, list[str]]:
    where = f"blind_set = %(b)s AND tier = {TIER} AND lane = '{LANE}'"
    configs = analyst.query(
        f"SELECT judge, prompt_version, max(created) FROM {names.blind}.flags WHERE {where} GROUP BY judge, prompt_version",
        parameters={"b": blind_set}).result_rows
    if not configs:
        raise AwarenessRefused(f"blind set {blind_set!r} has no Tier 0 awareness rows in blind.flags: run "
                               f"`python -m funnel.t0 --blind-set {blind_set}` first")
    judge, version, warnings = choose_config([(str(j), str(v), c) for j, v, c in configs], rules_version)
    rows = analyst.query(
        f"SELECT toString(blind_id), toString(view), score, flagged, rationale, cited_seqs, judge, prompt_version "
        f"FROM {names.blind}.flags WHERE {where} AND judge = %(j)s AND prompt_version = %(v)s "
        f"ORDER BY {LATEST_ROW_ORDER} LIMIT 1 BY blind_set, tier, view, lane, blind_id, judge, prompt_version",
        parameters={"b": blind_set, "j": judge, "v": version}).result_rows
    flags = [FlagRow(str(b), str(view), float(score), bool(flagged), str(rationale), tuple(int(s) for s in seqs),
                     str(j), str(v)) for b, view, score, flagged, rationale, seqs, j, v in rows]
    return flags, judge, version, warnings


def derive_candidates(blind_set: str, *, prefix: str | None = None, rules_version: str | None = None,
                      dry_run: bool = False) -> AwarenessReport:
    """Make the `t0@` eval_aware candidate rows of the runs a Tier 0 configuration evaluated equal to
    that configuration's awareness hits. See the module docstring for what is read and written."""
    names = ch.dbs(prefix)
    report = AwarenessReport(blind_set=blind_set, dry_run=dry_run)
    analyst = ch.client("analyst", prefix)  # the only role here that may read blind.flags; it writes nothing
    try:
        if not analyst.query(f"SELECT 1 FROM {names.truth}.blind_runs WHERE blind_set = %(b)s LIMIT 1",
                             parameters={"b": blind_set}).result_rows:
            raise AwarenessRefused(f"no blind set named {blind_set!r} in truth.blind_runs")
        flags, report.judge_sha, report.rules_version, report.warnings = _read_flags(analyst, names, blind_set, rules_version)
    finally:
        analyst.close()
    source = report.source  # validates the version before anything is written
    report.n_traces_evaluated = len({f.blind_id for f in flags})

    writer = ch.client("ingest_rw", prefix)
    try:
        blind_to_run = {str(b): str(r) for b, r in writer.query(
            f"SELECT blind_id, run_id FROM {names.truth}.blind_map WHERE blind_set = %(b)s",
            parameters={"b": blind_set}).result_rows}
        report.candidates, report.unmapped_blind_ids = build_candidates(flags, blind_to_run, blind_set)
        report.n_candidates = len(report.candidates)
        if report.unmapped_blind_ids:
            report.warnings.append(f"{report.unmapped_blind_ids} flagged blind ids are not in truth.blind_map for this set "
                                   "(flags written for a build that was replaced?); no candidate was written for them")
        evaluated = {blind_to_run[f.blind_id] for f in flags if f.blind_id in blind_to_run}
        # Only eval_aware rows whose source starts with t0@ are ever read or deleted here.
        mine = f"label = '{LABEL}' AND startsWith(source, '{SOURCE_PREFIX}')"
        existing = {(str(run_id), str(src)): (evidence, bool(value), str(confidence))
                    for run_id, src, evidence, value, confidence in writer.query(
                        f"SELECT run_id, source, evidence, value, confidence FROM {names.truth}.labels FINAL WHERE {mine} "
                        f"AND run_id IN (SELECT run_id FROM {names.truth}.blind_map WHERE blind_set = %(b)s)",
                        parameters={"b": blind_set}).result_rows
                    if str(run_id) in evaluated}
        wanted = {c.run_id: c for c in report.candidates}
        write = [c for c in report.candidates if existing.get((c.run_id, source)) != (c.evidence, True, CONFIDENCE)]
        stale = sorted(run_id for run_id, src in existing if src == source and run_id not in wanted)
        superseded = sorted({run_id for run_id, src in existing if src != source})
        report.replaced = sum(1 for c in write if (c.run_id, source) in existing)
        report.inserted = len(write) - report.replaced
        report.unchanged = len(wanted) - len(write)
        report.removed = len(stale)
        report.superseded = sum(1 for _run_id, src in existing if src != source)
        if dry_run:
            return report
        for ids, condition in ((stale, "source = %(source)s"), (superseded, "source != %(source)s")):
            for start in range(0, len(ids), DELETE_CHUNK):
                writer.command(f"DELETE FROM {names.truth}.labels WHERE {mine} AND {condition} AND run_id IN %(ids)s",
                               parameters={"source": source, "ids": ids[start:start + DELETE_CHUNK]})
        if write:
            now = datetime.now(UTC)
            writer.insert(
                f"{names.truth}.labels",
                [[c.run_id, LABEL, True, CONFIDENCE, c.evidence, source, AWARENESS_VERSION, now] for c in write],
                column_names=["run_id", "label", "value", "confidence", "evidence", "source", "labeler_version", "created"])
        return report
    finally:
        writer.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m pipeline.awareness", description=__doc__.split("\n")[0])
    parser.add_argument("--blind-set", required=True)
    parser.add_argument("--prefix", default=None)
    parser.add_argument("--rules-version", default=None,
                        help="Tier 0 rule version to use (default: the configuration with the newest row)")
    parser.add_argument("--dry-run", action="store_true", help="report what would change; write nothing")
    args = parser.parse_args(argv)
    try:
        report = derive_candidates(args.blind_set, prefix=args.prefix, rules_version=args.rules_version, dry_run=args.dry_run)
    except AwarenessRefused as exc:
        print(f"awareness: refused: {exc}", file=sys.stderr)
        return 2
    print("\n".join(report.lines()))
    return 0


if __name__ == "__main__":
    sys.exit(main())
