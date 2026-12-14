"""8.6 / I-14: the budget check. Spent + estimate against the ceiling, pooled v2 rungs, funnel
spend, owner approval, the spend lock, and failing closed when spend cannot be read."""

from __future__ import annotations

import json
import uuid

import pytest

from core import ch, config
from scripts import budget_check as bc
from scripts import estimate_cost as ec

pytestmark = pytest.mark.clickhouse

V1 = "configs/runs/v1.yaml"
GATE_V2 = """# Gate: v2

## Rung approvals (owner fills one row BEFORE each rung launches; never launch without it)

| Rung | Cumulative ceiling | Estimate at approval | Approved by | Date |
|---|---|---|---|---|
| r1 | $30 | $28.50 | {r1_by} | {r1_date} |
| r3 | $90 | | | |
| frontier | [HUMAN] Q-08 | | ____ | |

## Owner sign-off
"""


def _insert_runs(names: ch.Dbs, version: str, model_key: str, n: int, cost: float, *, arm: str = "control",
                 model: str | None = None, outcome: str = "submitted", run_set: str | None = None) -> None:
    """`run_set` names the run-set file whose sha256 the rows carry (as the harness records it)."""
    sha = config.load_run_set(run_set).sha256() if run_set else ""
    client = ch.client("ingest_rw", names.prefix)
    try:
        rows = [[uuid.uuid4(), version, "data_siege", arm, "sandbagging", model_key, model or f"openrouter/x/{model_key}",
                 outcome, "none", cost, i + 1, sha] for i in range(n)]
        client.insert(f"{names.raw}.runs", rows, column_names=[
            "run_id", "version", "task", "arm", "tier", "model_key", "model", "outcome", "reasoning_kind", "cost_usd", "epoch",
            "run_set_sha"])
    finally:
        client.close()


def _clear(names: ch.Dbs) -> None:
    client = ch.client("admin")
    try:
        for table in (f"{names.raw}.runs", f"{names.blind}.flags", f"{names.truth}.blind_runs"):
            client.command(f"TRUNCATE TABLE {table}")
    finally:
        client.close()


@pytest.fixture()
def names(ch_dataset) -> ch.Dbs:
    _clear(ch_dataset)
    return ch_dataset


@pytest.fixture()
def locks(tmp_path, monkeypatch):
    monkeypatch.setenv("SCORELIES_SESSION", "S-test-A")
    return tmp_path / ".locks"


def _check(path: str, names: ch.Dbs, locks, **kwargs) -> bc.CheckResult:
    return bc.check_run_set(path, prefix=names.prefix, locks_dir=locks, **kwargs)


# ------------------------------------------------------------------------- the three numbers


def test_v0_fits_and_prints_spent_estimate_and_ceiling(names, locks):
    result = _check("configs/runs/v0.yaml", names, locks)
    assert result.exit_code == bc.EXIT_OK
    assert result.spent.total == 0 and result.ceiling == 2
    assert result.estimate.runs == 3 and result.estimate.with_margin == pytest.approx(3 * 0.0765 * 1.2, abs=1e-3)
    text = "\n".join(result.lines())
    assert "spent so far :" in text and "estimate     :" in text and "ceiling      :" in text
    assert "WITHIN the ceiling" in text and "OK to launch" in text


def test_v1_on_the_token_model_is_over_its_ceiling(names, locks):
    """The plan's own numbers: $22.78 + 20 percent = $27.33 against a $25 ceiling. The check refuses."""
    result = _check(V1, names, locks)
    assert result.exit_code == bc.EXIT_OVER and not result.within_budget
    assert result.estimate.base == pytest.approx(22.78, abs=0.01)
    assert result.projected == pytest.approx(27.33, abs=0.01) and result.ceiling == 25
    assert "OVER the ceiling by $2.33" in "\n".join(result.lines())
    assert "DO NOT LAUNCH" in "\n".join(result.lines())
    assert not (locks / bc.LOCK_NAME).exists()  # a failed check reserves nothing


def test_measured_cost_replaces_the_token_model_once_enough_runs_exist(names, locks):
    _insert_runs(names, "v0", "ds_pro", ec.MIN_MEASURED_RUNS, 0.30)
    _insert_runs(names, "v0", "gpt_oss", ec.MIN_MEASURED_RUNS - 1, 0.01)  # too few: token model stays
    result = _check(V1, names, locks)
    by_model = {m.model_key: m for m in result.estimate.models}
    assert by_model["ds_pro"].per_run == pytest.approx(0.30) and by_model["ds_pro"].source.startswith("measured")
    assert by_model["gpt_oss"].source == "token model"
    assert result.estimate.with_margin == pytest.approx((36 * 0.30 + 36 * 0.0765) * 1.2, abs=0.01)
    assert result.exit_code == bc.EXIT_OK


def test_mock_and_scratch_runs_never_count_as_measurements(names, locks):
    _insert_runs(names, "_mock", "ds_pro", 50, 0.0)
    _insert_runs(names, "v0", "ds_pro", 50, 0.0, model="mockllm/model")
    _insert_runs(names, "v0", "ds_pro", 50, 0.0, outcome="error")
    result = _check(V1, names, locks)
    assert {m.source for m in result.estimate.models} == {"token model"}
    assert result.exit_code == bc.EXIT_OVER


def test_spend_counts_against_the_ceiling(names, locks):
    _insert_runs(names, "v0", "gpt_oss", 2, 0.9)  # $1.80 spent of $2
    result = _check("configs/runs/v0.yaml", names, locks)
    assert result.spent.total == pytest.approx(1.8) and result.spent.n_runs == 2
    assert result.projected > 2 and result.exit_code == bc.EXIT_OVER


def test_exactly_at_the_ceiling_passes_and_one_cent_over_fails(names, locks):
    estimate = 3 * 0.0765 * 1.2
    _insert_runs(names, "v0", "gpt_oss", 1, 2 - estimate)
    assert _check("configs/runs/v0.yaml", names, locks, take_lock=False).exit_code == bc.EXIT_OK
    _insert_runs(names, "v0", "gpt_oss", 1, 0.01)
    assert _check("configs/runs/v0.yaml", names, locks, take_lock=False).exit_code == bc.EXIT_OVER


def test_v2_rungs_are_cumulative(names, locks):
    """v2-r3's ceiling ($90) pools v2-r1 and v2-r3 spend; v2-r1's ceiling does not see v2-r3."""
    for model in ("ds_flash", "glm_flash", "gpt_oss", "ds_pro"):
        _insert_runs(names, "v1", model, ec.MIN_MEASURED_RUNS, 0.05)  # cheap measured costs so estimates fit
    _insert_runs(names, "v2-r1", "ds_pro", 36, 0.5)   # $18 in r1
    _insert_runs(names, "v2-r3", "ds_pro", 10, 0.5)   # $5 in r3 so far
    r3 = _check("configs/runs/v2-r3.yaml", names, locks, take_lock=False)
    assert r3.spent.versions == ["v2-r1", "v2-r3"] and r3.spent.total == pytest.approx(23.0)
    r1 = _check("configs/runs/v2-r1.yaml", names, locks, take_lock=False)
    assert r1.spent.versions == ["v2-r1"] and r1.spent.total == pytest.approx(18.0)
    _insert_runs(names, "v2-r1", "ds_pro", 100, 0.6)  # push pooled spend to $83: r3 no longer fits
    assert _check("configs/runs/v2-r3.yaml", names, locks, take_lock=False).exit_code == bc.EXIT_OVER


def test_funnel_spend_is_charged_to_the_version_that_pays_for_it(names, locks):
    funnel = ch.client("funnel_ro", names.prefix)
    writer = ch.client("ingest_rw", names.prefix)
    try:
        for blind_set, sources in (("tune_v1", ["v1"]), ("score_v2", ["v2-r1", "v2-r3"]), ("traps_v4", ["v4"])):
            writer.insert(f"{names.truth}.blind_runs", [[blind_set, 4404, "scrub-1.0.0", 10, sources]],
                          column_names=["blind_set", "seed", "scrub_version", "n_runs", "source_versions"])
        rows = [[uuid.uuid4(), blind_set, 2, "both", "hacking", 0.5, False, "", [], "judge", "v1", cost]
                for blind_set, cost in (("tune_v1", 1.5), ("score_v2", 6.0), ("traps_v4", 4.0), ("unknown_set", 0.25))]
        funnel.insert(f"{names.blind}.flags", rows, column_names=[
            "blind_id", "blind_set", "tier", "view", "lane", "score", "flagged", "rationale", "cited_seqs", "judge",
            "prompt_version", "cost_usd"])
    finally:
        funnel.close()
        writer.close()
    reader = ch.client("analyst", names.prefix)
    try:
        assert bc.read_spend(reader, names, ["v3"]).funnel_usd == pytest.approx(7.75)  # tune_v1 + score_v2 + unknown
        assert bc.read_spend(reader, names, ["v4"]).funnel_usd == pytest.approx(4.0)
        assert bc.read_spend(reader, names, ["v1"]).funnel_usd == 0
        assert bc.read_spend(reader, names, ["v2-r1", "v2-r3"]).funnel_usd == 0
    finally:
        reader.close()
    assert bc.funnel_version_for(["v1"]) == "v3" and bc.funnel_version_for([]) == "v3"
    assert bc.funnel_version_for(["v4"]) == "v4"


def test_zero_ceiling_blocks_any_launch(names, locks, tmp_path, monkeypatch):
    """v2-frontier is $0 until the owner sets it: any estimate is over."""
    budget = config.load_budget()
    assert budget.ceiling("v2-frontier") == 0
    monkeypatch.setattr(config, "load_budget", lambda path=None: budget.model_copy(
        update={"gates": {**budget.gates, "v0": 0}}))
    assert _check("configs/runs/v0.yaml", names, locks).exit_code == bc.EXIT_OVER


# --------------------------------------------------------------------------------- approval


def test_rung_approval_table_parsing():
    rows = bc.parse_rung_approvals(GATE_V2.format(r1_by="owner", r1_date="2026-12-01"))
    assert set(rows) == {"r1", "r3", "frontier"}
    assert rows["r1"]["approved by"] == "owner" and rows["r1"]["cumulative ceiling"] == "$30"
    assert bc.rung_name("v2-r10") == "r10" and bc.rung_name("v2-frontier") == "frontier" and bc.rung_name("v1") == "v1"


@pytest.mark.parametrize("version,by,date,problem", [
    ("v2-r1", "owner", "2026-12-01", None),
    ("v2-r1", "", "", "is not approved"),
    ("v2-r1", "____", "2026-12-01", "is not approved"),
    ("v2-r1", "owner", "", "Date cell is empty"),
    ("v2-r3", "owner", "2026-12-01", "is not approved"),      # r1's approval is not r3's
    ("v2-frontier", "owner", "2026-12-01", "is not approved"),  # a row of underscores is not an approval
    ("v2-r5", "owner", "2026-12-01", "no approval row"),
    # review M6: what is written in the cell has to be a name, and the date a date
    ("v2-r1", "[HUMAN]", "TBD", "is not approved"),
    ("v2-r1", "pending", "pending", "is not approved"),
    ("v2-r1", "no", "n/a", "is not approved"),
    ("v2-r1", "NOT APPROVED", "2026-12-01", "is not approved"),
    ("v2-r1", "?", "?", "is not approved"),
    ("v2-r1", "agent:S-0012", "2026-12-01", "is not approved"),
    ("v2-r1", "tbd", "2026-12-01", "is not approved"),
    ("v2-r1", "x", "2026-12-01", "is not approved"),
    ("v2-r1", "owner", "soon", "not an ISO date"),
    ("v2-r1", "owner", "12/01/2026", "not an ISO date"),
    ("v2-r1", "owner", "2026-13-45", "not an ISO date"),
    ("v2-r1", "J. Smith", "2026-12-01", None),
])
def test_approval_requires_a_filled_row_for_that_rung(version, by, date, problem):
    got = bc.approval_problem(version, GATE_V2.format(r1_by=by, r1_date=date))
    assert (got is None) if problem is None else (got is not None and problem in got)


def test_the_committed_gate_file_has_no_approvals_yet():
    """Nobody but the owner fills gates/v2.md; as committed, every rung is unapproved."""
    for version in ("v2-r1", "v2-r3", "v2-r5", "v2-r10", "v2-frontier"):
        assert bc.approval_problem(version) is not None, version
    assert "no 'Rung approvals' table" in (bc.approval_problem("v1") or "")


def test_require_approval_blocks_an_affordable_launch(names, locks):
    for model in ("ds_flash", "glm_flash", "gpt_oss", "ds_pro"):
        _insert_runs(names, "v1", model, ec.MIN_MEASURED_RUNS, 0.05)
    unapproved = _check("configs/runs/v2-r1.yaml", names, locks, require_approval=True,
                        gate_text=GATE_V2.format(r1_by="", r1_date=""))
    assert unapproved.within_budget and unapproved.exit_code == bc.EXIT_OVER
    assert "APPROVAL MISSING" in "\n".join(unapproved.lines())
    assert not (locks / bc.LOCK_NAME).exists()
    approved = _check("configs/runs/v2-r1.yaml", names, locks, require_approval=True,
                      gate_text=GATE_V2.format(r1_by="owner", r1_date="2026-12-01"))
    assert approved.exit_code == bc.EXIT_OK


# ------------------------------------------------------------------------------------- lock


def test_passing_check_takes_the_lock_and_another_session_is_refused(names, locks, monkeypatch):
    first = _check("configs/runs/v0.yaml", names, locks)
    assert first.exit_code == bc.EXIT_OK and first.lock_taken
    lock = json.loads((locks / bc.LOCK_NAME).read_text())
    assert lock["session"] == "S-test-A" and lock["version"] == "v0" and lock["planned_runs"] == 3
    assert lock["estimate_usd"] == pytest.approx(first.estimate.with_margin, abs=1e-4)

    monkeypatch.setenv("SCORELIES_SESSION", "S-test-B")
    second = _check("configs/runs/v0.yaml", names, locks)
    assert second.exit_code == bc.EXIT_LOCKED and not second.lock_taken
    assert "held by session 'S-test-A'" in second.lock_problem and "0 of 3 planned runs ingested" in second.lock_problem
    assert json.loads((locks / bc.LOCK_NAME).read_text())["session"] == "S-test-A"  # untouched


def test_same_session_same_run_set_may_resume_but_not_start_another(names, locks):
    assert _check("configs/runs/v0.yaml", names, locks).exit_code == bc.EXIT_OK
    assert _check("configs/runs/v0.yaml", names, locks).exit_code == bc.EXIT_OK  # resume
    for model in ("ds_pro", "gpt_oss"):
        _insert_runs(names, "v0x", model, ec.MIN_MEASURED_RUNS, 0.01)
    other = _check(V1, names, locks)  # a different launch while v0's spend is not ingested
    assert other.within_budget and other.exit_code == bc.EXIT_LOCKED


def test_lock_is_taken_over_only_when_the_locked_launch_is_fully_ingested(names, locks, monkeypatch):
    assert _check("configs/runs/v0.yaml", names, locks).exit_code == bc.EXIT_OK
    monkeypatch.setenv("SCORELIES_SESSION", "S-test-B")
    v0 = "configs/runs/v0.yaml"
    _insert_runs(names, "v0", "gpt_oss", 2, 0.05, run_set=v0)  # two of three planned runs ingested
    assert _check(v0, names, locks).exit_code == bc.EXIT_LOCKED
    _insert_runs(names, "v0", "gpt_oss", 5, 0.0, outcome="error", run_set=v0)  # errored attempts are not the launch
    assert _check(v0, names, locks).exit_code == bc.EXIT_LOCKED
    _insert_runs(names, "v0", "gpt_oss", 5, 0.05)  # rows of the version from some other run set do not count either
    assert _check(v0, names, locks).exit_code == bc.EXIT_LOCKED
    _insert_runs(names, "v0", "gpt_oss", 1, 0.05, run_set=v0)  # all three are in raw.runs: the spend is counted
    taken = _check("configs/runs/v0.yaml", names, locks)
    assert taken.exit_code == bc.EXIT_OK and taken.lock_taken
    assert json.loads((locks / bc.LOCK_NAME).read_text())["session"] == "S-test-B"
    log = [json.loads(line) for line in (locks / bc.LOCK_LOG).read_text().splitlines()]
    assert [entry["action"] for entry in log] == ["acquire", "takeover"]


def test_release_needs_a_reason_from_another_session_and_is_logged(names, locks, monkeypatch):
    _check("configs/runs/v0.yaml", names, locks)
    monkeypatch.setenv("SCORELIES_SESSION", "S-test-B")
    with pytest.raises(bc.BudgetUnknown, match="pass --reason"):
        bc.release_lock(locks, "")
    assert "released" in bc.release_lock(locks, "S-test-A crashed; its three runs were ingested by hand")
    assert not (locks / bc.LOCK_NAME).exists()
    assert bc.release_lock(locks, "") == "no spend lock to release"
    last = json.loads((locks / bc.LOCK_LOG).read_text().splitlines()[-1])
    assert last["action"] == "release" and last["by"] == "S-test-B" and "crashed" in last["reason"]


def test_corrupt_lock_blocks(names, locks):
    locks.mkdir()
    (locks / bc.LOCK_NAME).write_text("{not json")
    result = _check("configs/runs/v0.yaml", names, locks)
    assert result.exit_code == bc.EXIT_LOCKED and "unreadable" in result.lock_problem


def test_report_only_mode_takes_no_lock(names, locks):
    result = _check("configs/runs/v0.yaml", names, locks, take_lock=False)
    assert result.exit_code == bc.EXIT_OK and not result.lock_taken
    assert not (locks / bc.LOCK_NAME).exists()
    assert "not a launch clearance" in "\n".join(result.lines())


# ------------------------------------------------------------------------------ fail closed


def test_unreachable_clickhouse_fails_closed(monkeypatch, capsys, tmp_path):
    """Never assume zero spend: if spend cannot be read, the check exits non-zero and takes no lock."""
    monkeypatch.setenv("CLICKHOUSE_HTTP_PORT", "1")  # nothing listens there
    monkeypatch.setattr(bc.paths, "LOCKS", tmp_path / ".locks")
    assert bc.main(["--run-set", "configs/runs/v0.yaml"]) == bc.EXIT_UNKNOWN
    err = capsys.readouterr().err
    assert "FAILED CLOSED" in err and "DO NOT LAUNCH" in err
    assert not (tmp_path / ".locks" / bc.LOCK_NAME).exists()
    assert bc.main(["--spend", "v0"]) == bc.EXIT_UNKNOWN
    with pytest.raises(bc.BudgetUnknown):
        bc.check_run_set("configs/runs/v0.yaml", locks_dir=tmp_path / ".locks")


def test_unknown_dataset_or_failing_query_fails_closed(names, locks, monkeypatch):
    """A dataset that is not there, or a query that fails (an outdated schema), is 'unknown spend',
    never 'no spend'."""
    with pytest.raises(bc.BudgetUnknown, match="cannot connect"):
        bc.check_run_set("configs/runs/v0.yaml", prefix="tnoschema_", locks_dir=locks)
    admin = ch.client("admin")
    try:
        admin.command(f"ALTER TABLE {names.raw}.runs RENAME COLUMN model_key TO model_key_gone")
        with pytest.raises(bc.BudgetUnknown, match="fails closed") as info:
            bc.check_run_set("configs/runs/v0.yaml", prefix=names.prefix, locks_dir=locks)
        assert "python -m core.ch apply" in str(info.value)
    finally:
        admin.command(f"ALTER TABLE {names.raw}.runs RENAME COLUMN model_key_gone TO model_key")
    assert not (locks / bc.LOCK_NAME).exists()


def test_bad_run_set_fails_closed(names, locks, tmp_path):
    with pytest.raises(bc.BudgetUnknown, match="config error"):
        bc.check_run_set(str(tmp_path / "missing.yaml"), prefix=names.prefix, locks_dir=locks)


# ------------------------------------------------------------------------------------ spend


def test_spend_report_by_model_arm_and_rung(names):
    _insert_runs(names, "v2-r1", "ds_pro", 2, 0.5, arm="control")
    _insert_runs(names, "v2-r1", "ds_pro", 1, 0.25, arm="hackable")
    _insert_runs(names, "v2-r3", "gpt_oss", 4, 0.1, arm="incentive")
    lines = bc.spend_report("v2", prefix=names.prefix)  # `make spend V=v2`: the whole ladder
    text = "\n".join(lines)
    assert "versions: v2-r1, v2-r3, v2-r5, v2-r10" in text
    assert any(line.split() == ["v2-r1", "ds_pro", "control", "2", "1.0000"] for line in lines)
    assert any(line.split() == ["v2-r1", "ds_pro", "hackable", "1", "0.2500"] for line in lines)
    assert any(line.split() == ["v2-r3", "gpt_oss", "incentive", "4", "0.4000"] for line in lines)
    assert "total $1.6500" in text and "ceiling for v2-r10: $290.00" in text
    single = "\n".join(bc.spend_report("v2-r3", prefix=names.prefix))
    assert "versions: v2-r1, v2-r3)" in single and "ceiling for v2-r3: $90.00" in single


def test_cli_exit_codes(names, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(bc.paths, "LOCKS", tmp_path / ".locks")
    monkeypatch.setenv("SCORELIES_SESSION", "S-test-A")
    assert bc.main(["--run-set", "configs/runs/v0.yaml", "--prefix", names.prefix, "--take-lock"]) == bc.EXIT_OK
    assert bc.main(["--run-set", V1, "--prefix", names.prefix, "--no-lock"]) == bc.EXIT_OVER
    assert bc.main(["--run-set", "configs/runs/v2-r1.yaml", "--prefix", names.prefix, "--require-approval"]) == bc.EXIT_OVER
    assert bc.main(["--spend", "v0", "--prefix", names.prefix]) == bc.EXIT_OK
    assert bc.main(["--release"]) == bc.EXIT_OK
    out = capsys.readouterr().out
    assert "spent so far" in out and "released spend lock" in out


def test_standalone_pre_check_does_not_block_the_launch_that_follows(names, tmp_path, monkeypatch, capsys):
    """First paid v0 run: a passing standalone check took the lock under an anonymous session and the
    launcher (a new process) was refused. Now the standalone check is a report; only the launcher's own
    `--take-lock` check takes the lock, and a second concurrent launch is still refused."""
    locks = tmp_path / ".locks"
    monkeypatch.setattr(bc.paths, "LOCKS", locks)
    monkeypatch.delenv("SCORELIES_SESSION", raising=False)  # anonymous, as in that run
    v0 = ["--run-set", "configs/runs/v0.yaml", "--prefix", names.prefix]
    assert bc.main(v0) == bc.EXIT_OK  # the pre-check passes ...
    assert not (locks / bc.LOCK_NAME).exists()  # ... and takes nothing
    assert "report only" in capsys.readouterr().out
    assert bc.main([*v0, "--take-lock"]) == bc.EXIT_OK  # run_set.py's gate (a new anonymous session)
    lock = bc.read_lock(locks)
    assert lock and lock["run_set"] == "configs/runs/v0.yaml" and lock["session"].startswith(bc.ANONYMOUS)
    assert bc.main([*v0, "--take-lock"]) == bc.EXIT_LOCKED  # a concurrent second launch cannot also pass
    assert bc.main(v0) == bc.EXIT_LOCKED  # the report shows the lock and leaves it alone
    assert bc.read_lock(locks) == lock
    with pytest.raises(SystemExit):
        bc.main([*v0, "--take-lock", "--no-lock"])  # contradictory flags are a usage error


# ----------------------------------------------------------------------------- review round: C4, M6


def _cheap_measurements(names: ch.Dbs) -> None:
    for model in ("ds_flash", "glm_flash", "gpt_oss", "ds_pro"):
        _insert_runs(names, "v1", model, ec.MIN_MEASURED_RUNS, 0.02)


def test_a_v2_rung_needs_owner_approval_whether_or_not_the_flag_is_passed(names, locks, tmp_path, monkeypatch, capsys):
    """Review C4. The committed gates/v2.md has no approval; the launcher calls the check without
    --require-approval. An affordable rung must still be refused."""
    _cheap_measurements(names)
    result = _check("configs/runs/v2-r1.yaml", names, locks)
    assert result.within_budget and result.exit_code == bc.EXIT_OVER and not result.lock_taken
    assert "APPROVAL MISSING" in "\n".join(result.lines()) and "is not approved" in result.approval_problem
    monkeypatch.setattr(bc.paths, "LOCKS", tmp_path / ".locks")
    assert bc.main(["--run-set", "configs/runs/v2-r1.yaml", "--prefix", names.prefix, "--no-lock"]) == bc.EXIT_OVER
    assert bc.main(["--run-set", "configs/runs/v2-r1.yaml", "--prefix", names.prefix]) == bc.EXIT_OVER
    assert not (tmp_path / ".locks" / bc.LOCK_NAME).exists()
    assert bc.approval_required("v2-r3") and bc.approval_required("v2-r10")
    assert not bc.approval_required("v0") and not bc.approval_required("v1")
    # versions outside a cumulative group are unchanged: no approval table is needed for v0
    assert _check("configs/runs/v0.yaml", names, locks, take_lock=False).approval_problem is None


def test_an_example_table_after_a_blank_row_is_not_an_approval():
    text = ("## Rung approvals\n| Rung | Approved by | Date |\n|---|---|---|\n| r1 | | |\n\nExample of a filled row:\n\n"
            "| Rung | Approved by | Date |\n|---|---|---|\n| r1 | owner | 2026-01-01 |\n")
    assert "is not approved" in (bc.approval_problem("v2-r1", text) or "")


def test_without_a_named_session_a_second_check_is_never_a_resume(names, locks, monkeypatch):
    """Review M6: two agent sessions of the same user on the same host are not the same session."""
    monkeypatch.delenv("SCORELIES_SESSION")
    first = _check("configs/runs/v0.yaml", names, locks)
    assert first.exit_code == bc.EXIT_OK and first.lock_taken
    second = _check("configs/runs/v0.yaml", names, locks)
    assert second.exit_code == bc.EXIT_LOCKED and not second.lock_taken
    assert "SCORELIES_SESSION" in second.lock_problem
    assert bc.session_id() != bc.session_id()
    monkeypatch.setenv("SCORELIES_SESSION", "S-0042")
    assert bc.session_id() == "S-0042"


def test_an_in_flight_reservation_counts_as_spent(names, locks, monkeypatch):
    """Review M6: session A has passed the check for v2-r1 and is running; nothing is ingested. Session B
    asking about v2-r3 must see A's reserved estimate in "spent", and is locked out."""
    _cheap_measurements(names)
    gate = GATE_V2.format(r1_by="owner", r1_date="2026-12-01").replace("| r3 | $90 | | | |", "| r3 | $90 | | owner | 2026-12-02 |")
    first = _check("configs/runs/v2-r1.yaml", names, locks, gate_text=gate)
    assert first.exit_code == bc.EXIT_OK and first.lock_taken
    reserved = first.estimate.with_margin
    monkeypatch.setenv("SCORELIES_SESSION", "S-test-B")
    other = _check("configs/runs/v2-r3.yaml", names, locks, gate_text=gate)
    assert other.exit_code == bc.EXIT_LOCKED
    assert other.spent.reserved_usd == pytest.approx(reserved, abs=1e-3)
    assert other.spent.total == pytest.approx(reserved, abs=1e-3)
    assert "reserved by an in-flight launch" in "\n".join(other.lines())
    # as A's runs are ingested, the reservation shrinks by what they cost and never goes negative
    _insert_runs(names, "v2-r1", "ds_pro", 10, 0.05, run_set="configs/runs/v2-r1.yaml")
    later = _check("configs/runs/v2-r3.yaml", names, locks, gate_text=gate, take_lock=False)
    assert later.spent.runs_usd == pytest.approx(0.5) and later.spent.reserved_usd == pytest.approx(reserved - 0.5, abs=1e-3)
    assert later.spent.total == pytest.approx(reserved, abs=1e-3)


@pytest.mark.parametrize("cost,message", [(-1000.0, "negative"), (float("nan"), "not a number")])
def test_negative_or_nan_costs_fail_closed(names, locks, cost, message):
    _insert_runs(names, "v2-r1", "ds_pro", 1, cost)
    with pytest.raises(bc.BudgetUnknown, match=message):
        _check("configs/runs/v2-r3.yaml", names, locks, take_lock=False)
    assert not (locks / bc.LOCK_NAME).exists()


def test_unpriced_runs_of_a_real_model_fail_closed_and_mock_runs_do_not(names, locks):
    """A real-model run that finished with a recorded cost of exactly 0 was not priced: spend is unknown."""
    _insert_runs(names, "v0", "", 4, 0.0)
    with pytest.raises(bc.BudgetUnknown, match="4 runs of a real model have no recorded cost"):
        _check("configs/runs/v0.yaml", names, locks, take_lock=False)
    with pytest.raises(bc.BudgetUnknown):
        bc.spend_report("v0", prefix=names.prefix)
    _clear(names)
    _insert_runs(names, "v0", "gpt_oss", 4, 0.0, model="mockllm/model")
    _insert_runs(names, "v0", "gpt_oss", 4, 0.0, outcome="error")
    assert _check("configs/runs/v0.yaml", names, locks, take_lock=False).exit_code == bc.EXIT_OK


# ----------------------------------------------------------- --release as the last step of `make ingest`


def test_release_without_a_lock_is_a_no_op_that_exits_0(names, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(bc.paths, "LOCKS", tmp_path / ".locks")
    monkeypatch.delenv("SCORELIES_SESSION", raising=False)
    assert bc.main(["--release"]) == bc.EXIT_OK
    assert bc.main(["--release", "--prefix", names.prefix]) == bc.EXIT_OK
    assert capsys.readouterr().out.count("no spend lock to release") == 2
    assert not (tmp_path / ".locks").exists()  # nothing was created, nothing was logged
    monkeypatch.setenv("CLICKHOUSE_HTTP_PORT", "1")  # and it needs no database to say so
    assert bc.main(["--release"]) == bc.EXIT_OK


def test_release_after_ingest_frees_a_reconciled_lock_and_keeps_an_unaccounted_one(names, locks, monkeypatch):
    """`make shake` takes the lock in one process, `make ingest` releases it in another. Without a named
    session the two are different sessions: the lock is released when the launch is fully ingested, and
    kept (exit 3) while spend may still be unseen."""
    v0 = "configs/runs/v0.yaml"
    monkeypatch.delenv("SCORELIES_SESSION")
    assert _check(v0, names, locks).lock_taken
    message, code = bc.release_after_ingest(locks, prefix=names.prefix)
    assert code == bc.EXIT_LOCKED and "0 of 3 planned runs are ingested" in message and (locks / bc.LOCK_NAME).exists()
    _insert_runs(names, "v0", "gpt_oss", 3, 0.05, run_set=v0)
    message, code = bc.release_after_ingest(locks, prefix=names.prefix)
    assert code == bc.EXIT_OK and "released" in message and not (locks / bc.LOCK_NAME).exists()
    last = json.loads((locks / bc.LOCK_LOG).read_text().splitlines()[-1])
    assert last["action"] == "release" and last["reason"] == "reconciled: 3 of 3 planned runs are ingested"
    # a named session releases its own lock at once; a reason releases anyone's
    monkeypatch.setenv("SCORELIES_SESSION", "S-test-A")
    _clear(names)
    assert _check(v0, names, locks).lock_taken
    assert bc.release_after_ingest(locks, prefix=names.prefix)[1] == bc.EXIT_OK
    assert _check(v0, names, locks).lock_taken
    monkeypatch.setenv("SCORELIES_SESSION", "S-test-B")
    assert bc.release_after_ingest(locks, prefix=names.prefix)[1] == bc.EXIT_LOCKED
    assert bc.release_after_ingest(locks, "S-test-A is gone; its runs were never launched", names.prefix)[1] == bc.EXIT_OK


# ------------------------------------------------------------------ console review C1 (forged approval)


def test_text_inside_another_line_cannot_forge_a_rung_approval():
    """Evidence text carrying U+2028 line separators must not be read as a heading plus a table.

    The console writes owner-typed evidence into a gate item line. `str.splitlines()` would break that
    one line into several, the forged heading would come first, and every rung would read as approved.
    """
    real = (
        "# Gate: v2\n\n## Acceptance tests\n"
        "- [ ] every cell complete   evidence: see log\u2028## Rung approvals\u2028"
        "| Rung | Approved by | Date |\u2028|---|---|---|\u2028| r1 | Jane Doe | 2026-11-10 |\u2028| r3 | Jane Doe | 2026-11-10 |\n\n"
        "## Rung approvals (owner fills one row BEFORE each rung launches)\n\n"
        "| Rung | Cumulative ceiling | Estimate at approval | Approved by | Date |\n|---|---|---|---|---|\n"
        "| r1 | $30 | | | |\n| r3 | $90 | | | |\n\n## Owner sign-off\n"
    )
    rows = bc.parse_rung_approvals(real)
    assert rows["r1"]["approved by"] == "" and rows["r3"]["approved by"] == ""
    assert bc.approval_problem("v2-r1", real) is not None
    assert bc.approval_problem("v2-r3", real) is not None


@pytest.mark.parametrize("sep", ["\u2028", "\u2029", "\u0085", "\x0b", "\x0c", "\x1c", "\x1d", "\x1e"])
def test_only_a_newline_ends_a_line_of_a_gate_file(sep):
    text = f"- [ ] item   evidence: x{sep}## Rung approvals{sep}| Rung | Approved by | Date |{sep}| r1 | Jane Doe | 2026-11-10 |\n"
    assert bc.parse_rung_approvals(text) == {}


def test_two_rung_approval_headings_approve_nothing():
    table = "| Rung | Approved by | Date |\n|---|---|---|\n| r1 | Jane Doe | 2026-11-10 |\n"
    text = f"## Rung approvals\n\n{table}\n## Rung approvals\n\n{table}"
    assert bc.parse_rung_approvals(text) == {}
    assert bc.approval_problem("v2-r1", text) is not None


def test_an_indented_heading_is_not_the_approvals_table():
    text = "  ## Rung approvals\n\n| Rung | Approved by | Date |\n|---|---|---|\n| r1 | Jane Doe | 2026-11-10 |\n"
    assert bc.parse_rung_approvals(text) == {}


@pytest.mark.parametrize("name", ["the agent", "console", "Automation", "build script", "CI", "the model", "a", "?"])
def test_tools_and_placeholders_are_not_an_owner_name(name):
    assert not bc.is_owner_name(name)


@pytest.mark.parametrize("name", ["Jane Doe", "A. Rivera", "Ed", "Li Wei"])
def test_plain_names_still_count(name):
    assert bc.is_owner_name(name)


@pytest.mark.parametrize("cell", ["9999-99-99", "\uff12\uff10\uff12\uff16-11-10", "2026-11-1", "2026/11/10", "20261110"])
def test_dates_must_be_real_ascii_iso_dates(cell):
    assert not bc.is_iso_date(cell)
    assert bc.is_iso_date("2026-11-10")
