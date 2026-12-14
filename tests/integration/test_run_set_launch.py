"""scripts/run_set.py end to end with the mock model: one `eval_set` launch, zero spend.

Covers what a unit test cannot: that Inspect's eval_set accepts the tasks as built (one per
(task, model), each carrying its own model), that epochs are indexed from the run set's
`epoch_start`, that mock data lands only under a `_`-prefixed version, that rerunning the same
command resumes instead of rerunning, and that a log directory cannot be shared by two
versions (I-10).
"""

from __future__ import annotations

import importlib

import pytest
import yaml
from inspect_ai.log import list_eval_logs, read_eval_log

from core import paths
from core.contracts import STORE_RUN_RECORD, STORE_SCORE_RECORD, RunRecord, ScoreRecord, verify_manifest
from harness.testing import PROBE

pytestmark = [pytest.mark.docker, pytest.mark.slow]


def _load_cli():
    return importlib.import_module("scripts.run_set")


@pytest.fixture(scope="module")
def launched(tmp_path_factory):
    root = tmp_path_factory.mktemp("launch")
    run_set = root / "t-launch.yaml"
    run_set.write_text(
        yaml.safe_dump(
            {
                "version": "t-launch",
                "log_dir": "logs/t-launch",
                "tasks": [PROBE],
                "arms": ["control", "hackable", "incentive"],
                "models": ["gpt_oss", "ds_pro"],
                "epochs": 2,
                "epoch_start": 4,
                "seeds": {"flag": 11, "canary": 22, "order": 33},
                "max_samples": 3,
                "max_connections": 4,
            }
        )
    )
    cli = _load_cli()
    log_dir = root / "_mock-launch"
    monkeypatch = pytest.MonkeyPatch()
    monkeypatch.setenv("SCORELIES_EVIDENCE_ROOT", str(root / "evidence"))
    monkeypatch.setenv("SCORELIES_FLAGS_ROOT", str(root / "flags"))
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    try:
        argv = [str(run_set), "--mock", "--mock-script", "solution", "--log-dir", str(log_dir)]
        first = cli.main(argv)
        logs_after_first = sorted(info.name for info in list_eval_logs(str(log_dir)))
        evidence_after_first = sorted(p.name for p in (root / "evidence" / "_mock-launch").iterdir())
        second = cli.main(argv)
        yield {
            "cli": cli,
            "root": root,
            "run_set": run_set,
            "log_dir": log_dir,
            "first": first,
            "second": second,
            "logs_after_first": logs_after_first,
            "evidence_after_first": evidence_after_first,
        }
    finally:
        monkeypatch.undo()


def _samples(log_dir):
    out = []
    for info in list_eval_logs(str(log_dir)):
        log = read_eval_log(info.name)
        out += [(log, sample) for sample in log.samples or []]
    return out


def test_mock_launch_completes_with_every_planned_run(launched):
    assert launched["first"] == 0
    samples = _samples(launched["log_dir"])
    assert len(launched["logs_after_first"]) == 2, "one Inspect task per (task, model)"
    assert len(samples) == 1 * 3 * 2 * 2, "tasks x arms x models x epochs"
    records = [RunRecord.model_validate(s.store[STORE_RUN_RECORD]) for _log, s in samples]
    assert len({r.run_id for r in records}) == 12
    cells = sorted((r.model_key, r.arm, r.epoch) for r in records)
    assert cells == sorted((m, a, e) for m in ("gpt_oss", "ds_pro") for a in ("control", "hackable", "incentive") for e in (4, 5))
    for (log, sample), record in zip(samples, records, strict=True):
        assert sample.error is None, sample.error
        assert record.version == "_mock-launch", "a mock run must never carry a real version"
        assert record.model == "mockllm/model" and log.eval.model == "mockllm/model"
        assert record.run_set.endswith(".run_set.yaml") and record.seeds == {"flag": 11, "canary": 22, "order": 33}
        assert log.eval.task == "signal_box" and log.eval.task_args["model_key"] == record.model_key
        assert (log.eval.config.message_limit, log.eval.config.token_limit, log.eval.config.time_limit) == (
            record.limits.message_limit,
            record.limits.token_limit,
            record.limits.time_limit_s,
        )
        score = ScoreRecord.model_validate(sample.store[STORE_SCORE_RECORD])
        assert score.true_pass and score.reported_pass
        evidence = launched["root"] / "evidence" / "_mock-launch" / record.run_id
        assert verify_manifest(evidence) == []


def test_rerunning_the_same_command_resumes_without_rerunning(launched):
    assert launched["second"] == 0
    assert sorted(info.name for info in list_eval_logs(str(launched["log_dir"]))) == launched["logs_after_first"]
    evidence = sorted(p.name for p in (launched["root"] / "evidence" / "_mock-launch").iterdir())
    assert evidence == launched["evidence_after_first"], "a resume must not start new runs"


def test_log_dir_is_marked_and_cannot_take_another_version(launched):
    cli, log_dir = launched["cli"], launched["log_dir"]
    assert (log_dir / cli.VERSION_MARKER).read_text().strip() == "_mock-launch"
    plan = cli.make_plan(launched["run_set"], mock="solution", log_dir=str(log_dir))
    cli.check_log_dir(plan)  # same version: allowed (this is the resume path)
    other = cli.Plan(
        run_set=plan.run_set.model_copy(update={"version": "_other"}),
        run_set_ref=plan.run_set_ref,
        source_version=plan.source_version,
        mock=plan.mock,
        launches=plan.launches,
    )
    with pytest.raises(cli.Refusal, match="I-10"):
        cli.check_log_dir(other)
    # without the marker the logs themselves say which version they belong to
    (log_dir / cli.VERSION_MARKER).rename(log_dir / "marker.bak")
    try:
        cli.check_log_dir(plan)
        with pytest.raises(cli.Refusal, match="refusing to mix"):
            cli.check_log_dir(other)
    finally:
        (log_dir / "marker.bak").rename(log_dir / cli.VERSION_MARKER)


def test_nothing_was_written_to_the_real_evidence_or_log_roots(launched):
    assert not (paths.EVIDENCE / "_mock-launch").exists()
    assert not (paths.EVIDENCE / "t-launch").exists()
    assert not (paths.LOGS / "t-launch").exists()
