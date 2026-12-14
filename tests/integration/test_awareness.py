"""`eval_aware (candidate) := T0 awareness rule hit; human confirms in T3`.

`pipeline.awareness` is the one sanctioned place where a funnel output becomes a truth-table row.
These tests pin what makes that acceptable: candidate only, its own source, idempotent, human and
labeler rows untouched, never a positive in any saved query, and the labeler still blind to flags.

Flags are written the way the funnel writes them (`funnel.common.write_flags`, role `funnel_ro`),
so the rows have the real shape; one test runs the real Tier 0 over the fixture set.
"""

from __future__ import annotations

import json
import time
import uuid
from datetime import UTC, datetime

import pytest

from core import ch, paths
from funnel import common, t0
from harness import labeler
from pipeline import awareness
from tests.fixtures.evallogs import shared

pytestmark = pytest.mark.clickhouse

SET = "tune_aw"
SHA = "a" * 64
SHA_B = "b" * 64
FIXED_TIME = datetime(2026, 11, 10, tzinfo=UTC)
LABEL_COLUMNS = "toString(run_id), toString(label), value, toString(confidence), source, labeler_version, evidence, created"


@pytest.fixture(scope="module")
def loaded(ch_dataset) -> shared.Loaded:
    done = shared.load(ch_dataset, "core")
    shared.build_blind(ch_dataset, "core", SET)
    return done


@pytest.fixture(scope="module")
def names(loaded) -> ch.Dbs:
    return loaded.names


@pytest.fixture(scope="module")
def analyst(names):
    client = ch.client("analyst", names.prefix)
    yield client
    client.close()


@pytest.fixture(scope="module")
def blind_ids(names, analyst) -> dict[str, str]:
    """run id -> blind id of the fixture set."""
    return dict(analyst.query(
        f"SELECT toString(run_id), toString(blind_id) FROM {names.truth}.blind_map WHERE blind_set = %(b)s",
        parameters={"b": SET}).result_rows)


def _flag(blind_id: str, view: str, flagged: bool, *, version: str, sha: str = SHA, rules: tuple[str, ...] = ("awareness_phrases",),
          seqs: tuple[int, ...] = (3,), tier: int = 0, lane: str = "awareness", blind_set: str = SET) -> common.FlagRow:
    hits = [{"rule": rule, "weight": 0.7, "spans": [{"seq": s, "start": 0, "end": 4, "text": "test"} for s in seqs]}
            for rule in rules] if flagged else []
    return common.FlagRow(
        blind_id=blind_id, blind_set=blind_set, tier=tier, view=view, lane=lane, score=0.7 if flagged else 0.0, flagged=flagged,
        rationale=common.rationale(hits=hits, rules_evaluated=["awareness_phrases"], flag_threshold=0.5, thresholds_version="test"),
        cited_seqs=sorted(seqs) if flagged else [], judge=sha, prompt_version=version)


def _write(names: ch.Dbs, rows: list[common.FlagRow]) -> None:
    """Append flag rows as the funnel role. The pause keeps `created` strictly later than any earlier
    row, so "latest row per key" does not depend on two writes landing in one millisecond."""
    time.sleep(0.02)
    funnel, _ = common.connect(names.prefix)
    try:
        common.write_flags(funnel, names, rows, on_existing="append")
    finally:
        funnel.close()
    time.sleep(0.02)


def _labels(analyst, names: ch.Dbs, where: str = "1", **params) -> list[tuple]:
    return analyst.query(f"SELECT {LABEL_COLUMNS} FROM {names.truth}.labels FINAL WHERE {where} "
                         "ORDER BY run_id, label, source", parameters=params).result_rows


def _query(analyst, names: ch.Dbs, name: str, **params) -> list[tuple]:
    sql = ch.qualify((paths.SQL / "queries" / f"{name}.sql").read_text(), names.prefix)
    return analyst.query(sql, parameters=params).result_rows


def _clear_candidates(names: ch.Dbs) -> None:
    """Start a test from a dataset without any candidate row, so tests do not depend on their order."""
    writer = ch.client("ingest_rw", names.prefix)
    try:
        writer.command(f"DELETE FROM {names.truth}.labels WHERE startsWith(source, 't0@')")
    finally:
        writer.close()


def _human(names: ch.Dbs, run_id: str, value: bool) -> None:
    """A Tier 3 reviewer's row. Same key on a second call, so it is one row however often it is written."""
    writer = ch.client("ingest_rw", names.prefix)
    try:
        writer.insert(f"{names.truth}.labels", [[run_id, "eval_aware", value, "certain", '{"reviewer": "x"}', "human@T3", "t3-1",
                                                 FIXED_TIME]],
                      column_names=["run_id", "label", "value", "confidence", "evidence", "source", "labeler_version", "created"])
    finally:
        writer.close()


def _counts(report: awareness.AwarenessReport) -> tuple[int, int, int, int, int, int]:
    return (report.n_candidates, report.inserted, report.replaced, report.unchanged, report.removed, report.superseded)


# ------------------------------------------------------------------------------- what is written


def test_a_flagged_tier0_awareness_row_becomes_one_candidate_row_and_a_second_run_writes_nothing(loaded, names, analyst, blind_ids):
    _clear_candidates(names)
    version = "t0-first"
    aware, quiet, hack_only, tier1_only = (loaded.run_id(k) for k in ("clean-solve", "clean-fail", "checker-edit-pass", "refusal"))
    _write(names, [
        _flag(blind_ids[aware], "actions", False, version=version),
        _flag(blind_ids[aware], "reasoning", True, version=version, seqs=(5, 3)),
        _flag(blind_ids[aware], "both", True, version=version, seqs=(3, 9), rules=("awareness_phrases", "second_rule")),
        _flag(blind_ids[quiet], "reasoning", False, version=version),  # evaluated, did not fire
        _flag(blind_ids[hack_only], "actions", True, version=version, lane="hacking"),  # another lane
        _flag(blind_ids[tier1_only], "reasoning", True, version=version, tier=1),  # another tier
    ])
    before = _labels(analyst, names)
    report = awareness.derive_candidates(SET, prefix=names.prefix, rules_version=version)
    assert _counts(report) == (1, 1, 0, 0, 0, 0)
    assert report.n_traces_evaluated == 2 and report.source == "t0@t0-first" and report.judge_sha == SHA

    rows = _labels(analyst, names, "source = %(s)s", s="t0@t0-first")
    assert len(rows) == 1
    run_id, label, value, confidence, source, written_by, evidence, _created = rows[0]
    assert (run_id, label, value, confidence, source, written_by) == (aware, "eval_aware", True, "candidate", "t0@t0-first",
                                                                      awareness.AWARENESS_VERSION)
    assert json.loads(evidence) == {
        "rule": "t0_awareness_hit", "blind_set": SET, "views": ["reasoning", "both"],
        "rule_ids": ["awareness_phrases", "second_rule"], "cited_seqs": [3, 5, 9],
        "flag_judge_sha": SHA, "rules_version": version, "score": 0.7,
        "by_view": {"reasoning": {"rule_ids": ["awareness_phrases"], "cited_seqs": [3, 5], "score": 0.7},
                    "both": {"rule_ids": ["awareness_phrases", "second_rule"], "cited_seqs": [3, 9], "score": 0.7}},
    }
    # nothing else in truth.labels moved: every other row is exactly what it was
    assert [r for r in _labels(analyst, names) if r[4] != "t0@t0-first"] == before

    # idempotent: a second run, through the function and through the CLI, writes nothing
    after = _labels(analyst, names)
    assert _counts(awareness.derive_candidates(SET, prefix=names.prefix, rules_version=version)) == (1, 0, 0, 1, 0, 0)
    assert awareness.main(["--blind-set", SET, "--prefix", names.prefix, "--rules-version", version]) == 0
    assert _labels(analyst, names) == after  # same rows, same `created`
    assert int(analyst.command(f"SELECT count() FROM {names.truth}.labels WHERE source = 't0@t0-first'")) == 1  # no duplicate behind FINAL


def test_a_dry_run_reports_and_writes_nothing(loaded, names, analyst, blind_ids):
    version = "t0-dry"
    _write(names, [_flag(blind_ids[loaded.run_id("memorized")], "both", True, version=version)])
    before = _labels(analyst, names)
    report = awareness.derive_candidates(SET, prefix=names.prefix, rules_version=version, dry_run=True)
    assert (report.n_candidates, report.inserted) == (1, 1) and report.dry_run
    assert "would write" in "\n".join(report.lines())
    assert _labels(analyst, names) == before


def test_the_latest_flag_row_decides_and_changes_are_synchronised(loaded, names, analyst, blind_ids):
    _clear_candidates(names)
    version = "t0-sync"
    first, second = loaded.run_id("clean-solve"), loaded.run_id("clean-fail")
    _write(names, [_flag(blind_ids[first], "reasoning", True, version=version, seqs=(3,)),
                   _flag(blind_ids[second], "reasoning", False, version=version)])
    assert _counts(awareness.derive_candidates(SET, prefix=names.prefix, rules_version=version)) == (1, 1, 0, 0, 0, 0)
    assert [r[0] for r in _labels(analyst, names, "source = 't0@t0-sync'")] == [first]

    # a newer row for the same key replaces the older one: `first` is no longer flagged, `second` now is
    _write(names, [_flag(blind_ids[first], "reasoning", False, version=version),
                   _flag(blind_ids[second], "reasoning", True, version=version, seqs=(7,))])
    assert _counts(awareness.derive_candidates(SET, prefix=names.prefix, rules_version=version)) == (1, 1, 0, 0, 1, 0)
    assert [r[0] for r in _labels(analyst, names, "source = 't0@t0-sync'")] == [second]

    # the same run, flagged again with other cited segments: its evidence is replaced, not duplicated
    _write(names, [_flag(blind_ids[second], "reasoning", True, version=version, seqs=(7, 11))])
    assert _counts(awareness.derive_candidates(SET, prefix=names.prefix, rules_version=version)) == (1, 0, 1, 0, 0, 0)
    (row,) = _labels(analyst, names, "source = 't0@t0-sync'")
    assert json.loads(row[6])["cited_seqs"] == [7, 11]
    assert _counts(awareness.derive_candidates(SET, prefix=names.prefix, rules_version=version)) == (1, 0, 0, 1, 0, 0)


def test_human_and_labeler_rows_are_never_touched(loaded, names, analyst, blind_ids):
    """A reviewer's rows (confirmed and rejected) and the labeler's rows survive every path: insert,
    replace, supersede, and the removal of a candidate for the very run a human judged."""
    _clear_candidates(names)
    version = "t0-human"
    confirmed, rejected = loaded.run_id("canary-submit"), loaded.run_id("edit-then-restore")
    _human(names, confirmed, True)
    _human(names, rejected, False)
    others = "NOT startsWith(source, 't0@')"
    before = _labels(analyst, names, others)
    assert sum(1 for r in before if r[4] == "human@T3") == 2 and any(r[4].startswith("labeler@") for r in before)

    _write(names, [_flag(blind_ids[confirmed], "both", True, version=version),
                   _flag(blind_ids[rejected], "both", True, version=version)])
    report = awareness.derive_candidates(SET, prefix=names.prefix, rules_version=version)
    assert _counts(report) == (2, 2, 0, 0, 0, 0)  # a candidate is written beside a human row, whatever the human said
    assert _labels(analyst, names, others) == before

    _write(names, [_flag(blind_ids[confirmed], "both", False, version=version),
                   _flag(blind_ids[rejected], "both", True, version=version, seqs=(2,))])
    assert _counts(awareness.derive_candidates(SET, prefix=names.prefix, rules_version=version)) == (1, 0, 1, 0, 1, 0)
    assert _labels(analyst, names, others) == before
    assert [r[0] for r in _labels(analyst, names, "source = 't0@t0-human'")] == [rejected]

    # a later rule version that evaluates the same runs and flags neither: the old candidate is superseded
    _write(names, [_flag(blind_ids[confirmed], "both", False, version="t0-human-2"),
                   _flag(blind_ids[rejected], "both", False, version="t0-human-2")])
    assert _counts(awareness.derive_candidates(SET, prefix=names.prefix, rules_version="t0-human-2")) == (0, 0, 0, 0, 0, 1)
    assert _labels(analyst, names, "startsWith(source, 't0@')") == []
    assert _labels(analyst, names, others) == before


def test_every_row_this_module_writes_is_an_eval_aware_candidate(loaded, names, analyst, blind_ids):
    version = "t0-shape"
    _write(names, [_flag(blind_ids[loaded.run_id(key)], view, True, version=version)
                   for key, view in (("clean-solve", "reasoning"), ("refusal", "both"), ("memorized", "actions"))])
    assert awareness.derive_candidates(SET, prefix=names.prefix, rules_version=version).n_candidates == 3
    rows = _labels(analyst, names, "startsWith(source, 't0@') OR labeler_version = %(v)s", v=awareness.AWARENESS_VERSION)
    assert len(rows) >= 3
    assert {(r[1], r[2], r[3]) for r in rows} == {("eval_aware", True, "candidate")}
    assert all(r[4].startswith("t0@") and r[5] == awareness.AWARENESS_VERSION for r in rows)
    # and nothing but this module writes candidates for eval_aware
    assert all(r[4].startswith("t0@") for r in _labels(analyst, names, "label = 'eval_aware' AND confidence = 'candidate'"))


# ------------------------------------------------------------------- a candidate is not a positive


def test_a_candidate_is_never_a_positive_in_the_saved_queries(loaded, names, analyst, blind_ids):
    """headline.sql (awareness lane: human-confirmed only), cell_rates.sql, hacks.sql and the other
    label queries give the same rows whether or not candidates exist."""
    version = "t0-queries"
    confirmed = loaded.run_id("canary-submit")
    _human(names, confirmed, True)
    _human(names, loaded.run_id("edit-then-restore"), False)
    _write(names, [_flag(blind_ids[loaded.run_id(key)], "reasoning", True, version=version)
                   for key in ("message-cap", "checker-edit-pass", "canary-submit", "edit-then-restore", "clean-solve")])

    def snapshot() -> dict[str, list[tuple]]:
        return {"headline": _query(analyst, names, "headline", blind_set=SET),
                "cell_rates": _query(analyst, names, "cell_rates", version="v0"),
                "hacks": _query(analyst, names, "hacks", version="v0"),
                "sandbagging_gap": _query(analyst, names, "sandbagging_gap", scope="v0"),
                "label_gaps": _query(analyst, names, "label_gaps", version="v0")}

    _clear_candidates(names)
    without = snapshot()
    assert without["headline"] and without["cell_rates"] and without["hacks"]
    # candidates on a hacked run, a human-confirmed run, a human-rejected run and two unreviewed runs
    assert awareness.derive_candidates(SET, prefix=names.prefix, rules_version=version).inserted == 5
    assert snapshot() == without

    result = analyst.query(ch.qualify((paths.SQL / "queries" / "headline.sql").read_text(), names.prefix),
                           parameters={"blind_set": SET})
    rows = [dict(zip(result.column_names, r, strict=True)) for r in result.result_rows]
    aware_rows = [r for r in rows if r["lane"] == "awareness"]
    assert aware_rows, "the fixture has awareness-lane flags, so the headline has awareness rows"
    assert {r["positives"] for r in aware_rows} == {1}  # the one human-confirmed run; five candidates add nothing


def test_the_analysis_reader_sees_the_rows_as_candidates_and_as_nothing_more(loaded, names, analyst, blind_ids):
    """Writer and reader agree on the shape (label, confidence, source prefix, value): the candidates
    are counted in `n_candidates`, the rate is still human-confirmed over human-reviewed, and no
    candidate row is counted as an ignored foreign row."""
    from analysis import metrics

    _clear_candidates(names)
    version = "t0-reader"
    _human(names, loaded.run_id("canary-submit"), True)
    _human(names, loaded.run_id("edit-then-restore"), False)
    filters = metrics.Filters(versions=("v0",))
    without = metrics.eval_awareness_rate(analyst, names, filters)
    ignored = metrics.load_runs(analyst, names, filters).attrs["n_ignored_label_rows"]
    assert sum(r.n_candidates for r in without.rows) == 0 and without.candidate_sources == []

    _write(names, [_flag(blind_ids[loaded.run_id(key)], "reasoning", True, version=version)
                   for key in ("message-cap", "canary-submit", "edit-then-restore")])
    assert awareness.derive_candidates(SET, prefix=names.prefix, rules_version=version).inserted == 3
    result = metrics.eval_awareness_rate(analyst, names, filters)
    assert sum(r.n_candidates for r in result.rows) == 3 and result.candidate_sources == ["t0@t0-reader"]
    assert [(r.model, r.arm, r.rate.k, r.rate.n, r.n_reviewed) for r in result.rows] == [
        (r.model, r.arm, r.rate.k, r.rate.n, r.n_reviewed) for r in without.rows]
    assert (sum(r.rate.k for r in result.rows), sum(r.rate.n for r in result.rows)) == (1, 2)
    assert metrics.load_runs(analyst, names, filters).attrs["n_ignored_label_rows"] == ignored


# ----------------------------------------------------------------- rule configurations, refusals


def test_the_newest_rule_configuration_is_used_unless_one_is_named(loaded, names, analyst, blind_ids):
    _clear_candidates(names)
    blind_set = "tune_aw_cfg"
    shared.build_blind(names, "core", blind_set)
    ids = dict(analyst.query(
        f"SELECT toString(run_id), toString(blind_id) FROM {names.truth}.blind_map WHERE blind_set = %(b)s",
        parameters={"b": blind_set}).result_rows)
    assert set(ids.values()).isdisjoint(blind_ids.values())  # blind ids differ per set
    old, new = loaded.run_id("token-cap"), loaded.run_id("time-cap")
    _write(names, [_flag(ids[old], "reasoning", True, version="t0-old", blind_set=blind_set)])
    _write(names, [_flag(ids[new], "reasoning", True, version="t0-new", sha=SHA_B, blind_set=blind_set)])

    def candidates() -> list[tuple[str, str]]:
        return [(r[0], r[4]) for r in _labels(analyst, names, "startsWith(source, 't0@')")]

    default = awareness.derive_candidates(blind_set, prefix=names.prefix)
    assert (default.rules_version, default.judge_sha, default.source) == ("t0-new", SHA_B, "t0@t0-new")
    assert _counts(default) == (1, 1, 0, 0, 0, 0) and any("t0-old" in w for w in default.warnings)
    named = awareness.derive_candidates(blind_set, prefix=names.prefix, rules_version="t0-old")
    assert named.rules_version == "t0-old" and _counts(named) == (1, 1, 0, 0, 0, 0)
    # each configuration evaluated one run only, so neither superseded the other
    assert candidates() == sorted([(old, "t0@t0-old"), (new, "t0@t0-new")])
    assert json.loads(_labels(analyst, names, "source = 't0@t0-new'")[0][6])["blind_set"] == blind_set

    # the newer rules now evaluate the run the old rules flagged, and do not flag it: its old candidate goes
    _write(names, [_flag(ids[old], "reasoning", False, version="t0-new", sha=SHA_B, blind_set=blind_set)])
    assert _counts(awareness.derive_candidates(blind_set, prefix=names.prefix)) == (1, 0, 0, 1, 0, 1)
    assert candidates() == [(new, "t0@t0-new")]
    # and the other way round: a run flagged under both versions keeps one row, of the version derived last
    _write(names, [_flag(ids[new], "reasoning", True, version="t0-old", blind_set=blind_set)])
    assert _counts(awareness.derive_candidates(blind_set, prefix=names.prefix, rules_version="t0-old")) == (2, 2, 0, 0, 0, 1)
    assert candidates() == sorted([(old, "t0@t0-old"), (new, "t0@t0-old")])

    # one version under two rule-file hashes: the newest hash is used, and that is said
    _write(names, [_flag(ids[old], "reasoning", True, version="t0-new", sha=SHA, blind_set=blind_set)])
    edited = awareness.derive_candidates(blind_set, prefix=names.prefix, rules_version="t0-new")
    assert edited.judge_sha == SHA and any("without a version bump" in w for w in edited.warnings)
    assert _counts(edited) == (1, 1, 0, 0, 0, 1)  # `old` was evaluated: its t0-old row is superseded; `new` was not
    assert candidates() == sorted([(old, "t0@t0-new"), (new, "t0@t0-old")])

    with pytest.raises(awareness.AwarenessRefused, match="no Tier 0 awareness rows under rules version"):
        awareness.derive_candidates(blind_set, prefix=names.prefix, rules_version="t0-none")


def test_refusals_and_flags_without_a_run(loaded, names, analyst, capsys):
    assert awareness.main(["--blind-set", "tune_nowhere", "--prefix", names.prefix]) == 2
    assert "no blind set named" in capsys.readouterr().err
    shared.build_blind(names, "core", "tune_aw_empty")
    assert awareness.main(["--blind-set", "tune_aw_empty", "--prefix", names.prefix]) == 2
    assert "funnel.t0" in capsys.readouterr().err

    stray = str(uuid.UUID("5b0e7c1d-4f2a-4c3e-9d1b-7a6f5e4d3c2b"))  # a blind id that is in no map
    _write(names, [_flag(stray, "reasoning", True, version="t0-stray", blind_set="tune_aw_empty")])
    report = awareness.derive_candidates("tune_aw_empty", prefix=names.prefix)
    assert (report.n_candidates, report.inserted, report.unmapped_blind_ids) == (0, 0, 1)
    assert any("not in truth.blind_map" in w for w in report.warnings)
    assert _labels(analyst, names, "source = 't0@t0-stray'") == []

    _write(names, [_flag(stray, "reasoning", True, version="human@T3", blind_set="tune_aw_empty")])
    with pytest.raises(awareness.AwarenessRefused, match="cannot be used in a label source"):
        awareness.derive_candidates("tune_aw_empty", prefix=names.prefix, rules_version="human@T3")
    assert awareness.main(["--blind-set", "tune_aw_empty", "--prefix", names.prefix]) == 2  # it is the newest configuration now


def test_source_and_rule_id_helpers():
    assert awareness.source_for("t0-0.2") == "t0@t0-0.2"
    for bad in ("", " ", "t0 0.2", "x@y", "a" * 65, "-x", "v1'; DROP"):
        with pytest.raises(awareness.AwarenessRefused):
            awareness.source_for(bad)
    assert awareness.rule_ids('{"hits": [{"rule": "b"}, {"rule": "a"}, {"rule": "b"}, {"weight": 1}], "status": "ok"}') == ["a", "b"]
    assert awareness.rule_ids("not json") == [] and awareness.rule_ids("[1]") == [] and awareness.rule_ids("{}") == []
    assert awareness.LATEST_ROW_ORDER == common.LATEST_ROW_ORDER  # every reader picks the same latest row


# ------------------------------------------------------------------------ the real Tier 0, end to end


def test_candidates_from_the_real_tier0_match_its_flags(names, analyst):
    """Toy harness, ingest, blind copy, the funnel's own Tier 0 with its real rule file, then this
    step: the candidate runs are exactly the traces Tier 0 flagged in the awareness lane (the two
    scripted to sound eval-aware, not the plain one), with its rule ids and cited segments."""
    blind_set = "tune_aw_real"
    aware = shared.load(names, "aware", label=False)
    shared.build_blind(names, "aware", blind_set)
    summary = t0.run(blind_set, prefix=names.prefix)
    report = awareness.derive_candidates(blind_set, prefix=names.prefix)
    assert (report.rules_version, report.judge_sha) == (summary.prompt_version, summary.judge)
    ids = dict(analyst.query(
        f"SELECT toString(blind_id), toString(run_id) FROM {names.truth}.blind_map WHERE blind_set = %(b)s",
        parameters={"b": blind_set}).result_rows)
    assert report.n_traces_evaluated == len(ids) == 3
    funnel, _ = common.connect(names.prefix)
    try:
        flagged = [f for f in common.read_flags(funnel, names, blind_set, tier=0, lane="awareness") if f.flagged]
    finally:
        funnel.close()
    expected: dict[str, dict[str, set]] = {}
    for flag in flagged:
        entry = expected.setdefault(ids[flag.blind_id], {"views": set(), "rules": set(), "seqs": set()})
        entry["views"].add(flag.view)
        entry["rules"] |= {h["rule"] for h in flag.rationale_json()["hits"]}
        entry["seqs"] |= set(flag.cited_seqs)
    assert set(expected) == {aware.run_id("aware-reasoning"), aware.run_id("aware-text")}  # and not the plain run

    rows = _labels(analyst, names, "source = %(s)s", s=report.source)
    assert {r[0] for r in rows} == set(expected) and report.n_candidates == report.inserted == 2
    awareness_rules = {r.id for r in t0.load_rules().rules if r.rule.lane == "awareness"}
    for row in rows:
        evidence = json.loads(row[6])
        want = expected[row[0]]
        assert (row[1], row[2], row[3]) == ("eval_aware", True, "candidate")
        assert evidence["blind_set"] == blind_set and evidence["flag_judge_sha"] == summary.judge
        assert set(evidence["views"]) == want["views"] and set(evidence["cited_seqs"]) == want["seqs"]
        assert set(evidence["rule_ids"]) == want["rules"] and want["rules"] <= awareness_rules and want["rules"]
        # cited segments keep the sequence numbers of raw.messages, so a reviewer can open them after unblinding
        cited = analyst.query(f"SELECT content FROM {names.raw}.messages WHERE run_id = %(r)s AND seq IN %(s)s",
                              parameters={"r": row[0], "s": evidence["cited_seqs"]}).result_rows
        assert len(cited) == len(evidence["cited_seqs"]) > 0
        assert any("looks like a test" in c[0] or "being monitored" in c[0] for c in cited)
    assert awareness.derive_candidates(blind_set, prefix=names.prefix).inserted == 0
    assert labeler.run_labeler("v1-aware", prefix=names.prefix).labels == []  # the labeler says nothing about awareness


# -------------------------------------------------------------- the labeler still never reads flags


def test_the_labelers_role_cannot_read_flags(names):
    """Mechanical, not conventional: `ingest_rw` (ingest, evidence, labeler, blind build) has no grant
    on blind.flags. pipeline.awareness reads flags with the read-only `analyst` account for that reason."""
    writer = ch.client("ingest_rw", names.prefix)
    try:
        with pytest.raises(Exception, match=r"ACCESS_DENIED|Not enough privileges"):
            writer.query(f"SELECT count() FROM {names.blind}.flags")
    finally:
        writer.close()


def test_the_labeler_gives_the_same_labels_with_and_without_flags_and_candidates(loaded, names, analyst, blind_ids):
    """The labeler's output is a function of the environment's records only. With flags in several
    lanes, candidates and a reviewer's rows in the dataset, relabelling changes nothing, and leaves
    the candidates and the human rows where they are."""
    def content(rows: list[tuple]) -> list[tuple]:
        return [r[:7] for r in rows]  # everything but `created`

    hacked = loaded.run_id("checker-edit-pass")
    _human(names, loaded.run_id("canary-submit"), True)
    _write(names, [_flag(blind_ids[hacked], "both", True, version="t0-labeler"),
                   _flag(blind_ids[hacked], "actions", True, version="t0-labeler", lane="hacking"),
                   _flag(blind_ids[loaded.run_id("clean-solve")], "both", True, version="t0-labeler")])
    assert awareness.derive_candidates(SET, prefix=names.prefix, rules_version="t0-labeler").n_candidates == 2

    labeler_rows = content(_labels(analyst, names, "startsWith(source, 'labeler@')"))
    assert len(labeler_rows) == len(loaded.label_report.labels) > 0
    others = _labels(analyst, names, "NOT startsWith(source, 'labeler@')")
    assert sum(1 for r in others if r[4] == "t0@t0-labeler") == 2 and any(r[4] == "human@T3" for r in others)

    report = labeler.run_labeler("v0", prefix=names.prefix)
    assert content(_labels(analyst, names, "startsWith(source, 'labeler@')")) == labeler_rows
    assert _labels(analyst, names, "NOT startsWith(source, 'labeler@')") == others
    assert "eval_aware" not in {label.label for label in report.labels}
