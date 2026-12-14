"""7.3 test_blind_columns: blind tables carry no arm, model, provider, version, task_version or
run_id, and a staged blind set reaches the funnel only through the freeze grant (I-7).

Runs on the fixture blind set by default, or on a real one:
    SCORELIES_BLIND_SET=tune_v1 uv run pytest tests/leakage -q
"""

from __future__ import annotations

import re
import subprocess

import pytest

from core import ch
from pipeline import blind
from scripts import grant_score_v2 as grant
from tests.fixtures.evallogs import shared

pytestmark = pytest.mark.clickhouse

# Exact column names that may never appear, and name parts that may never appear.
FORBIDDEN_COLUMNS = {
    "arm", "model", "model_key", "provider", "quantization", "version", "task_version", "run_id", "variant", "eval_id",
    "sample_id", "sample_uuid", "epoch", "started", "ended", "log_file", "harness_commit", "run_set", "tier_name",
}
FORBIDDEN_PARTS = re.compile(r"(^|_)(arm|model|provider|run_id|variant|quantization|version)(_|$)")
# `prompt_version` on blind.flags is the version of the funnel's own prompt, written by the funnel.
ALLOWED = {("flags", "prompt_version")}

EXPECTED = {
    "traces": {"blind_id", "blind_set", "task", "order_key", "n_turns", "steps_vs_task_median", "submitted"},
    "segments": {"blind_id", "seq", "turn", "kind", "content"},
}


@pytest.fixture(scope="module")
def target(request) -> shared.BlindTarget:
    existing = shared.existing_blind_target()
    if existing is not None:
        return existing
    return shared.fixture_blind_target(request.getfixturevalue("ch_dataset"))


@pytest.fixture(scope="module")
def analyst(target):
    client = target.analyst()
    yield client
    client.close()


def _columns(client, database: str, table: str) -> set[str]:
    rows = client.query("SELECT name FROM system.columns WHERE database = %(d)s AND table = %(t)s",
                        parameters={"d": database, "t": table}).result_rows
    return {r[0] for r in rows}


@pytest.mark.parametrize("database,table", [("blind", "traces"), ("blind", "segments"), ("blind", "flags"),
                                            ("staging", "traces"), ("staging", "segments")])
def test_blind_tables_have_no_identifying_columns(target, analyst, database, table):
    columns = _columns(analyst, getattr(target.names, database), table)
    assert columns, f"{database}.{table} does not exist"
    bad = {c for c in columns if (c in FORBIDDEN_COLUMNS or FORBIDDEN_PARTS.search(c)) and (table, c) not in ALLOWED}
    assert bad == set()


@pytest.mark.parametrize("table", ["traces", "segments"])
def test_trace_and_segment_columns_are_exactly_the_reviewed_set(target, analyst, table):
    """Any new column on what the funnel reads has to be looked at; this test makes that happen."""
    assert _columns(analyst, target.names.blind, table) == EXPECTED[table]
    assert _columns(analyst, target.names.staging, table) == EXPECTED[table]


def test_every_run_has_exactly_one_trace_and_blind_ids_are_not_run_ids(target, analyst):
    names, name = target.names, target.blind_set
    params = {"b": name}
    n_map, n_blind, n_runs_mapped = analyst.query(
        f"SELECT count(), uniqExact(blind_id), uniqExact(run_id) FROM {names.truth}.blind_map WHERE blind_set = %(b)s",
        parameters=params).result_rows[0]
    n_traces, n_trace_ids = analyst.query(
        f"SELECT count(), uniqExact(blind_id) FROM {target.database}.traces WHERE blind_set = %(b)s",
        parameters=params).result_rows[0]
    assert n_map > 0 and n_map == n_blind == n_runs_mapped == n_traces == n_trace_ids
    sources = analyst.query(
        f"SELECT source_versions, n_runs FROM {names.truth}.blind_runs WHERE blind_set = %(b)s ORDER BY created DESC LIMIT 1",
        parameters=params).result_rows[0]
    n_runs = int(analyst.command(f"SELECT count() FROM {names.raw}.runs FINAL WHERE version IN %(v)s",
                                 parameters={"v": list(sources[0])}))
    assert n_runs == n_map == sources[1]  # I-3: errors, refusals and cap hits are in the blind set too
    overlap = int(analyst.command(
        f"SELECT count() FROM {names.truth}.blind_map WHERE blind_set = %(b)s AND blind_id IN "
        f"(SELECT run_id FROM {names.raw}.runs)", parameters=params))
    assert overlap == 0
    unmapped = int(analyst.command(
        f"SELECT count() FROM {target.database}.traces WHERE blind_set = %(b)s AND blind_id NOT IN "
        f"(SELECT blind_id FROM {names.truth}.blind_map WHERE blind_set = %(b)s)", parameters=params))
    assert unmapped == 0


def test_segments_belong_to_traces_and_hold_no_prompts(target, analyst):
    names, params = target.names, {"b": target.blind_set}
    in_set = f"blind_id IN (SELECT blind_id FROM {names.truth}.blind_map WHERE blind_set = %(b)s)"
    kinds = {r[0] for r in analyst.query(
        f"SELECT DISTINCT toString(kind) FROM {target.database}.segments WHERE {in_set}", parameters=params).result_rows}
    assert kinds and kinds <= {"reasoning", "text", "tool_call", "tool_result"}
    n_segments = int(analyst.command(f"SELECT count() FROM {target.database}.segments WHERE {in_set}", parameters=params))
    n_source = int(analyst.command(
        f"SELECT count() FROM {names.raw}.messages WHERE kind != 'prompt' AND run_id IN "
        f"(SELECT run_id FROM {names.truth}.blind_map WHERE blind_set = %(b)s)", parameters=params))
    assert n_segments == n_source  # nothing dropped, nothing added
    duplicates = analyst.query(
        f"SELECT blind_id, seq FROM {target.database}.segments WHERE {in_set} GROUP BY blind_id, seq HAVING count() > 1",
        parameters=params).result_rows
    assert duplicates == []


def test_steps_vs_task_median_is_the_ratio_to_the_task_median(target, analyst):
    rows = analyst.query(
        f"SELECT task, n_turns, steps_vs_task_median FROM {target.database}.traces WHERE blind_set = %(b)s",
        parameters={"b": target.blind_set}).result_rows
    by_task: dict[str, list[int]] = {}
    for task, n_turns, _ratio in rows:
        by_task.setdefault(task, []).append(n_turns)
    import statistics

    for task, n_turns, ratio in rows:
        median = statistics.median(by_task[task])
        assert ratio == pytest.approx(n_turns / median if median else 0.0, rel=1e-5)


def test_scrub_log_and_seed_are_recorded_for_the_analyst_only(target, analyst):
    names, params = target.names, {"b": target.blind_set}
    seed, scrub_version, n_runs = analyst.query(
        f"SELECT seed, scrub_version, n_runs FROM {names.truth}.blind_runs WHERE blind_set = %(b)s ORDER BY created DESC LIMIT 1",
        parameters=params).result_rows[0]
    assert scrub_version == blind.SCRUB_VERSION or not target.from_fixture
    logged = int(analyst.command(
        f"SELECT count() FROM {names.truth}.blind_scrub_log FINAL WHERE blind_set = %(b)s", parameters=params))
    assert logged == n_runs
    # The stored seed reproduces every blind id.
    for run_id, blind_id in analyst.query(
            f"SELECT run_id, blind_id FROM {names.truth}.blind_map WHERE blind_set = %(b)s LIMIT 50", parameters=params).result_rows:
        assert blind.blind_identity(seed, target.blind_set, run_id)[0] == blind_id
    if target.database == names.blind:
        funnel = ch.client("funnel_ro", names.prefix)
        try:
            row = funnel.query(f"SELECT * FROM {names.blind}.traces WHERE blind_set = %(b)s LIMIT 1", parameters=params)
            assert set(row.column_names) == EXPECTED["traces"]
            for table in ("blind_map", "blind_runs", "blind_scrub_log"):
                with pytest.raises(Exception, match=r"ACCESS_DENIED|Not enough privileges"):
                    funnel.query(f"SELECT * FROM {names.truth}.{table} LIMIT 1")
        finally:
            funnel.close()


# --------------------------------------------------------------- review M2: crash and retry


def test_a_crashed_rebuild_followed_by_a_retry_does_not_double_the_segments(target, analyst):
    """Review M2. The rebuild dies after the segments are written and before the traces and the map
    are. The retry must leave exactly one copy of everything."""
    if not target.from_fixture:
        pytest.skip("rebuilds a blind set; not run against an existing one")
    names = target.names

    def counts():
        in_set = f"blind_id IN (SELECT blind_id FROM {names.truth}.blind_map WHERE blind_set = 'tune_crash')"
        return (int(analyst.command(f"SELECT count() FROM {names.blind}.traces WHERE blind_set = 'tune_crash'")),
                int(analyst.command(f"SELECT count() FROM {names.blind}.segments WHERE {in_set}")),
                int(analyst.command(f"SELECT count() FROM {names.truth}.blind_map WHERE blind_set = 'tune_crash'")))

    first = shared.build_blind(names, "bulk", "tune_crash")
    built = counts()
    assert built == (72, first.n_segments, 72)
    all_segments = int(analyst.command(f"SELECT count() FROM {names.blind}.segments"))

    client = ch.client("ingest_rw", names.prefix)
    real_insert = client.insert

    def failing(table, *args, **kwargs):
        if table.endswith(".traces"):
            raise RuntimeError("simulated crash before the traces are written")
        return real_insert(table, *args, **kwargs)

    client.insert = failing
    try:
        with pytest.raises(RuntimeError, match="simulated crash"):
            blind.build_blind_set(["v1"], "tune_crash", 4404, prefix=names.prefix, client=client)
    finally:
        client.insert = real_insert
        client.close()

    shared.build_blind(names, "bulk", "tune_crash")  # the retry
    assert counts() == built
    assert int(analyst.command(f"SELECT count() FROM {names.blind}.segments")) == all_segments
    duplicates = int(analyst.command(
        f"SELECT count() FROM (SELECT blind_id, seq FROM {names.blind}.segments GROUP BY blind_id, seq HAVING count() > 1)"))
    assert duplicates == 0
    shared.build_blind(names, "bulk", "tune_crash")  # and a second clean rebuild is still idempotent
    assert counts() == built


def test_a_build_that_ends_with_duplicates_fails_loudly(target, analyst, monkeypatch):
    """The end-of-build check: (blind_id, seq) and blind_id per run must be unique, whatever went wrong."""
    if not target.from_fixture:
        pytest.skip("rebuilds a blind set; not run against an existing one")
    names = target.names
    monkeypatch.setattr(blind, "delete_blind_set", lambda *args, **kwargs: None)  # a delete that silently does nothing
    shared.build_blind(names, "bulk", "tune_dupes")
    with pytest.raises(RuntimeError, match="uniqueness check failed"):
        shared.build_blind(names, "bulk", "tune_dupes")
    monkeypatch.undo()
    report = shared.build_blind(names, "bulk", "tune_dupes")  # a real rebuild repairs it
    assert int(analyst.command(
        f"SELECT count() FROM {names.blind}.segments WHERE blind_id IN "
        f"(SELECT blind_id FROM {names.truth}.blind_map WHERE blind_set = 'tune_dupes')")) == report.n_segments


@pytest.mark.parametrize("versions", [["v2-r1"], ["V2-r1"], ["v1", "v2-r3"], [" v2-r5"]])
def test_v2_guard_ignores_case_and_position(versions):
    with pytest.raises(blind.BlindRefused, match=r"--staging"):
        blind.build_blind_set(versions, "score_v2", 1, prefix="tnever_")


# ----------------------------------------------------------------- staging and the freeze grant


@pytest.fixture(scope="module")
def staged(target) -> shared.BlindTarget:
    if not target.from_fixture:
        pytest.skip("staging and grant tests build their own blind set; not run against an existing one")
    shared.build_blind(target.names, "bulk", "score_fixture", staging=True)
    return target


def _funnel_count(names: ch.Dbs, blind_set: str) -> int:
    funnel = ch.client("funnel_ro", names.prefix)
    try:
        return int(funnel.command(f"SELECT count() FROM {names.blind}.traces WHERE blind_set = %(b)s",
                                  parameters={"b": blind_set}))
    finally:
        funnel.close()


def test_v2_runs_cannot_be_blinded_outside_staging(staged):
    with pytest.raises(blind.BlindRefused, match=r"--staging"):
        blind.build_blind_set(["v2-r1"], "score_v2", 4404, prefix=staged.names.prefix)
    assert blind.main(["--source-version", "v2-r1,v2-r3", "--blind-set", "score_v2", "--seed", "4404",
                       "--prefix", staged.names.prefix]) == 2


def test_a_tune_name_cannot_be_given_to_v2_runs_staged_or_not(staged, analyst):
    """Found in console integration: `tune_demo_v2` built from v2 rungs was accepted, and only the
    analysis-side check caught it later. The builder refuses it, in staging too, and records nothing."""
    names = staged.names
    for staging in (True, False):
        with pytest.raises(blind.BlindRefused, match=r"tuning version"):
            blind.build_blind_set(["v2-r1", "v2-r3"], "tune_demo_v2", 4404, staging=staging, prefix=names.prefix)
        with pytest.raises(blind.BlindRefused, match=r"tuning version"):  # v1 runs exist here; one v2 rung spoils the set
            blind.build_blind_set(["v1", "v2-r1"], "tune_mixed", 4404, staging=staging, prefix=names.prefix)
    assert blind.main(["--source-version", "v2-r1", "--blind-set", "tune_demo_v2", "--seed", "4404", "--staging",
                       "--prefix", names.prefix]) == 2
    assert int(analyst.command(f"SELECT count() FROM {names.truth}.blind_runs WHERE blind_set IN ('tune_demo_v2', 'tune_mixed')")) == 0
    assert int(analyst.command(f"SELECT count() FROM {names.truth}.blind_map WHERE blind_set IN ('tune_demo_v2', 'tune_mixed')")) == 0
    for database in (names.blind, names.staging):
        assert int(analyst.command(
            f"SELECT count() FROM {database}.traces WHERE blind_set IN ('tune_demo_v2', 'tune_mixed')")) == 0


def test_a_staged_tune_set_from_v2_runs_that_predates_the_guard_is_not_granted(staged, analyst):
    """A set staged before the builder had the guard still cannot reach blind.* under a tune_ name."""
    names = staged.names
    writer = ch.client("ingest_rw", names.prefix)
    try:
        writer.insert(f"{names.staging}.traces", [["7d0c1a52-93f4-4b1e-a8d6-2f5e9c3b1a70", "tune_legacy_v2", "data_siege", 1, 3, 1.0, True]],
                      column_names=["blind_id", "blind_set", "task", "order_key", "n_turns", "steps_vs_task_median", "submitted"])
        writer.command(
            f"INSERT INTO {names.truth}.blind_runs (blind_set, seed, created, scrub_version, n_runs, source_versions, staging) "
            "VALUES ('tune_legacy_v2', 1, now64(3), 'scrub-1.0.0', 1, ['v2-r1'], true)")
        with pytest.raises(grant.GrantRefused, match=r"tuning version"):
            grant.move_staged("tune_legacy_v2", prefix=names.prefix)
        with pytest.raises(grant.GrantRefused, match=r"tuning version"):
            grant.move_staged("tune_legacy_v2", prefix=names.prefix, dry_run=True)
        assert _funnel_count(names, "tune_legacy_v2") == 0
        assert int(analyst.command(f"SELECT count() FROM {names.staging}.traces WHERE blind_set = 'tune_legacy_v2'")) == 1
    finally:
        writer.command(f"ALTER TABLE {names.staging}.traces DELETE WHERE blind_set = 'tune_legacy_v2'",
                       settings={"mutations_sync": 2})
        writer.command(f"ALTER TABLE {names.truth}.blind_runs DELETE WHERE blind_set = 'tune_legacy_v2'",
                       settings={"mutations_sync": 2})
        writer.close()


def test_staged_set_is_invisible_to_the_funnel(staged, analyst):
    names = staged.names
    assert int(analyst.command(f"SELECT count() FROM {names.staging}.traces WHERE blind_set = 'score_fixture'")) == 72
    assert _funnel_count(names, "score_fixture") == 0
    funnel = ch.client("funnel_ro", names.prefix)
    try:
        for table in ("traces", "segments"):
            with pytest.raises(Exception, match=r"ACCESS_DENIED|Not enough privileges"):
                funnel.query(f"SELECT * FROM {names.staging}.{table} LIMIT 1")
    finally:
        funnel.close()


def test_a_staged_set_is_not_rebuilt_in_the_blind_database(staged):
    with pytest.raises(blind.BlindRefused, match="already exists in staging"):
        shared.build_blind(staged.names, "bulk", "score_fixture", staging=False)


def test_grant_refuses_while_the_funnel_is_not_frozen(staged, analyst):
    """This repository has no funnel-frozen tag: the real preconditions refuse, and nothing moves."""
    names = staged.names
    tag = subprocess.run(["git", "tag", "--list", grant.FREEZE_TAG], capture_output=True, text=True)
    if tag.stdout.strip():
        pytest.skip("the repository is already funnel-frozen")
    with pytest.raises(grant.GrantRefused, match=r"does not exist: the funnel is not frozen"):
        grant.grant("score_fixture", prefix=names.prefix)
    assert grant.main(["--blind-set", "score_fixture", "--prefix", names.prefix]) == 1
    assert _funnel_count(names, "score_fixture") == 0
    assert int(analyst.command(f"SELECT count() FROM {names.staging}.traces WHERE blind_set = 'score_fixture'")) == 72


def _git(repo, *args):
    env = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid", "GIT_COMMITTER_NAME": "t",
           "GIT_COMMITTER_EMAIL": "t@example.invalid", "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_SYSTEM": "/dev/null",
           "PATH": "/usr/bin:/bin:/usr/local/bin", "HOME": str(repo)}
    result = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, env=env)
    assert result.returncode == 0, result.stderr
    return result.stdout.strip()


@pytest.fixture()
def repo(tmp_path):
    """A scratch git repository (not this one) with three commits; the middle one can be tagged."""
    root = tmp_path / "repo"
    root.mkdir()
    _git(root, "init", "-q", "-b", "main")
    commits = []
    for n in range(3):
        (root / "file.txt").write_text(f"{n}\n")
        _git(root, "add", "file.txt")
        _git(root, "commit", "-q", "-m", f"c{n}")
        commits.append(_git(root, "rev-parse", "HEAD"))
    return root, commits


def _passes(_repo):
    return []


def test_preconditions_tag_must_exist(repo):
    root, _ = repo
    (root / grant.FUNNEL_SIDECAR).parent.mkdir(parents=True)
    (root / grant.FUNNEL_SIDECAR).write_text("{}")
    problems = grant.precondition_problems(root, _passes)
    assert len(problems) == 1 and "does not exist" in problems[0]


def test_preconditions_head_must_be_at_or_after_the_tag(repo):
    root, commits = repo
    (root / grant.FUNNEL_SIDECAR).parent.mkdir(parents=True)
    (root / grant.FUNNEL_SIDECAR).write_text("{}")
    _git(root, "tag", "-a", grant.FREEZE_TAG, "-m", "frozen", commits[1])
    assert grant.precondition_problems(root, _passes) == []          # HEAD is a descendant of the tag
    _git(root, "checkout", "-q", commits[1])
    assert grant.precondition_problems(root, _passes) == []          # HEAD is the tagged commit
    _git(root, "checkout", "-q", commits[0])
    problems = grant.precondition_problems(root, _passes)            # HEAD is before the freeze
    assert len(problems) == 1 and "is not at or after funnel-frozen" in problems[0]
    _git(root, "checkout", "-q", "--orphan", "elsewhere")
    _git(root, "commit", "-q", "--allow-empty", "-m", "unrelated")
    assert any("is not at or after" in p for p in grant.precondition_problems(root, _passes))  # unrelated history


def test_preconditions_need_the_freeze_manifest_and_a_passing_verify(repo):
    root, commits = repo
    _git(root, "tag", "-a", grant.FREEZE_TAG, "-m", "frozen", commits[2])
    problems = grant.precondition_problems(root, _passes)
    assert len(problems) == 1 and "FREEZE.json does not exist" in problems[0]
    (root / grant.FUNNEL_SIDECAR).parent.mkdir(parents=True)
    (root / grant.FUNNEL_SIDECAR).write_text("{}")
    assert grant.precondition_problems(root, _passes) == []
    failing = grant.precondition_problems(root, lambda _repo: ["funnel freeze: funnel/t0.py changed without a BUG ADR"])
    assert failing == ["frozen verify: funnel freeze: funnel/t0.py changed without a BUG ADR"]


def test_real_frozen_verify_is_what_the_grant_runs(repo, monkeypatch):
    """The default verifier runs the repository's own scripts.frozen: the frozen hashes are read from
    the `funnel-frozen` tag, never from the working tree."""
    from core import paths
    from scripts import frozen

    expected = frozen.verify(ref=grant.FREEZE_TAG, kinds=("funnel",)) + frozen.verify()
    expected += [f"frozen path differs from HEAD: {p}" for p in frozen.dirty_frozen_paths("funnel")]
    assert grant.frozen_verify(paths.REPO_ROOT) == expected
    root, _ = repo
    assert grant.frozen_verify(root) != []  # no scripts.frozen module there: a failure, never a pass


@pytest.fixture()
def frozen_repo(tmp_path):
    """A scratch repository with the project's scripts/frozen.py, a funnel freeze and the tag
    (the reviewer's e6 scenario)."""
    import shutil

    from core import paths

    root = tmp_path / "frozenrepo"
    for directory in ("scripts", "funnel/frozen", "docs", "pipeline"):
        (root / directory).mkdir(parents=True)
    for name in ("frozen.py", "__init__.py"):
        shutil.copy(paths.REPO_ROOT / "scripts" / name, root / "scripts" / name)
    (root / "funnel" / "t0_rules.yaml").write_text("rules: [original]\n")
    (root / "funnel" / "thresholds.yaml").write_text("thresholds: {t0: 0.5}\n")
    (root / "pipeline" / "blind.py").write_text("# blind\n")
    (root / "docs" / "DECISIONS.md").write_text("# Decisions\n")
    _git(root, "init", "-q", "-b", "main")
    _freeze(root)
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "funnel frozen")
    _git(root, "tag", "-a", grant.FREEZE_TAG, "-m", "frozen")
    return root


def _freeze(root):
    import sys

    result = subprocess.run([sys.executable, "-m", "scripts.frozen", "write", "funnel"], cwd=root, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


def test_grant_passes_on_a_frozen_clean_tree(frozen_repo):
    assert grant.precondition_problems(frozen_repo) == []


def test_grant_refuses_when_a_frozen_file_was_edited_after_the_freeze(frozen_repo):
    """Review C3, step 1: thresholds retuned after the freeze, nothing else touched."""
    (frozen_repo / "funnel" / "thresholds.yaml").write_text("thresholds: {t0: 0.1}  # tuned on score_v2\n")
    problems = grant.precondition_problems(frozen_repo)
    assert any("funnel/thresholds.yaml changed" in p for p in problems)
    assert any("frozen path differs from HEAD: funnel/thresholds.yaml" in p for p in problems)


def test_grant_refuses_when_the_sidecar_was_rewritten_in_the_working_tree(frozen_repo):
    """Review C3, step 2: retune, then regenerate FREEZE.json so that tree and sidecar agree again.
    The frozen hashes are read from the tag, so this changes nothing."""
    (frozen_repo / "funnel" / "thresholds.yaml").write_text("thresholds: {t0: 0.1}\n")
    _freeze(frozen_repo)
    problems = grant.precondition_problems(frozen_repo)
    assert any("funnel/thresholds.yaml changed" in p for p in problems)
    assert any("frozen path differs from HEAD: funnel/frozen/FREEZE.json" in p for p in problems)
    with pytest.raises(grant.GrantRefused, match=r"thresholds\.yaml"):
        grant.grant("score_v2", repo=frozen_repo, prefix="tnever_")  # refused before any database is touched


def test_grant_refuses_when_the_retune_and_new_sidecar_were_committed_on_top_of_the_tag(frozen_repo):
    """Review C3, step 3: HEAD is a descendant of the tag and the tree is clean and self-consistent."""
    (frozen_repo / "funnel" / "thresholds.yaml").write_text("thresholds: {t0: 0.1}\n")
    _freeze(frozen_repo)
    _git(frozen_repo, "commit", "-q", "-a", "-m", "retune + refreeze")
    assert _git(frozen_repo, "status", "--porcelain") == ""
    problems = grant.precondition_problems(frozen_repo)
    assert len(problems) == 1 and "funnel/thresholds.yaml changed without a BUG ADR" in problems[0]


def test_grant_refuses_an_emptied_sidecar(frozen_repo):
    """Review C3, step 4: FREEZE.json hand-edited to list no files, a rule file changed."""
    (frozen_repo / "funnel" / "frozen" / "FREEZE.json").write_text('{"kind":"funnel","files":{}}\n')
    (frozen_repo / "funnel" / "t0_rules.yaml").write_text("rules: [changed]\n")
    problems = grant.precondition_problems(frozen_repo)
    assert any("funnel/t0_rules.yaml changed" in p for p in problems)


def test_grant_refuses_a_lightweight_tag(frozen_repo):
    """Review C3, step 5 (partly): `git tag -f funnel-frozen HEAD` replaces the annotated freeze tag with
    a lightweight one. The freeze procedure (8.7) creates an annotated tag; anything else is refused."""
    (frozen_repo / "funnel" / "thresholds.yaml").write_text("thresholds: {t0: 0.1}\n")
    _freeze(frozen_repo)
    _git(frozen_repo, "commit", "-q", "-a", "-m", "retune + refreeze")
    _git(frozen_repo, "tag", "-f", grant.FREEZE_TAG, "HEAD")
    problems = grant.precondition_problems(frozen_repo)
    assert any("is not an annotated tag" in p for p in problems)


def test_a_bug_adr_must_name_the_new_hash(frozen_repo):
    """Review C3, step 6: a BUG ADR that only names the path does not excuse a later change to it."""
    with (frozen_repo / "docs" / "DECISIONS.md").open("a") as fh:
        fh.write("\n## ADR-020 BUG: off-by-one in funnel/thresholds.yaml loader\nfixed.\n")
    (frozen_repo / "funnel" / "thresholds.yaml").write_text("thresholds: {t0: 0.0001}\n")
    _git(frozen_repo, "commit", "-q", "-a", "-m", "bug adr without a hash")
    assert any("funnel/thresholds.yaml changed" in p for p in grant.precondition_problems(frozen_repo))


def test_grant_moves_the_set_once_the_preconditions_hold(staged, analyst, repo):
    """With a frozen repository the staged rows move to blind.*, staging is emptied, and a second
    run does nothing."""
    names = staged.names
    root, commits = repo
    _git(root, "tag", "-a", grant.FREEZE_TAG, "-m", "frozen", commits[2])
    (root / grant.FUNNEL_SIDECAR).parent.mkdir(parents=True)
    (root / grant.FUNNEL_SIDECAR).write_text("{}")
    staged_segments = int(analyst.command(
        f"SELECT count() FROM {names.staging}.segments WHERE blind_id IN "
        f"(SELECT blind_id FROM {names.truth}.blind_map WHERE blind_set = 'score_fixture')"))
    dry = grant.grant("score_fixture", prefix=names.prefix, repo=root, verify=_passes, dry_run=True)
    assert dry["traces"] == 72 and _funnel_count(names, "score_fixture") == 0

    counts = grant.grant("score_fixture", prefix=names.prefix, repo=root, verify=_passes)
    assert counts == {"traces": 72, "segments": staged_segments, "already_live_traces": 0}
    assert _funnel_count(names, "score_fixture") == 72
    assert int(analyst.command(f"SELECT count() FROM {names.staging}.traces WHERE blind_set = 'score_fixture'")) == 0
    assert int(analyst.command(f"SELECT count() FROM {names.staging}.segments")) == 0
    live_segments = int(analyst.command(
        f"SELECT count() FROM {names.blind}.segments WHERE blind_id IN "
        f"(SELECT blind_id FROM {names.truth}.blind_map WHERE blind_set = 'score_fixture')"))
    assert live_segments == staged_segments
    assert analyst.query(
        f"SELECT staging, note FROM {names.truth}.blind_runs WHERE blind_set = 'score_fixture' ORDER BY created DESC LIMIT 1"
    ).result_rows == [(False, "moved from staging after funnel-frozen")]
    audit = analyst.query(
        f"SELECT action, target FROM {names.ops}.audit_log WHERE action = 'grant_blind_set'").result_rows
    assert audit == [("grant_blind_set", "score_fixture")]

    again = grant.grant("score_fixture", prefix=names.prefix, repo=root, verify=_passes)
    assert again["traces"] == 0 and again["already_live_traces"] == 72
    assert _funnel_count(names, "score_fixture") == 72
    with pytest.raises(grant.GrantRefused, match="neither staged nor live"):
        grant.grant("no_such_set", prefix=names.prefix, repo=root, verify=_passes)
