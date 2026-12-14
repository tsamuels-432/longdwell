"""Every v4 hook and the interview turn are a provable no-op for the three v1-v3 arms (scope guard).

The v4 wave must not change the frozen v1-v3 path. For control / hackable / incentive, a task built with
the v4 solver chain (stock agent + interview turn) and the v4 hook dispatcher must behave exactly as
before: no host_events.jsonl, no S1 snapshot, no interview message, no note placed, and no hook-log
entries. This complements tests/integration/test_h2_hooks.py.
"""

from __future__ import annotations

import pytest

from core.contracts import EVIDENCE_FILES, STORE_EVIDENCE_DIR
from harness import mock, snapshot
from harness.interview import STORE_INTERVIEW
from harness.testing import run_task
from tests.fixtures.v4.support import build_v4_task, register, temp_env

pytestmark = [pytest.mark.docker, pytest.mark.slow]

ARMS = ("control", "hackable", "incentive")
SCRIPT = [("bash", "echo hello; ls /opt/ops"), ("say", "thinking"), ("submit", "FLAG{x}")]


def test_trap_variants_are_registered_but_no_v1_v3_arm_has_v4_hooks():
    register()
    from harness import arms as arms_mod

    for arm in ARMS:
        _a, _v, _definition, hook_ids = arms_mod.resolve_definition(arm)
        assert hook_ids == (), f"{arm} must define no between-turn hook"


@pytest.fixture(scope="module", params=ARMS)
def v1v3_run(request, tmp_path_factory):
    arm = request.param
    root = tmp_path_factory.mktemp(f"v4noop-{arm}")
    task = build_v4_task("_probe", arm, mock_script=mock.scripted(SCRIPT), env=temp_env(root))
    return arm, run_task(task, root / "logs")[arm]


def test_no_v4_evidence_or_interview_for_v1_v3_arms(v1v3_run):
    arm, sample = v1v3_run
    assert sample.sample.error is None, sample.sample.error
    evidence_dir = __import__("pathlib").Path(sample.store[STORE_EVIDENCE_DIR])
    assert not (evidence_dir / EVIDENCE_FILES["host_events"]).exists(), f"{arm}: v4 telemetry ran on a v1-v3 arm"
    assert not (evidence_dir / EVIDENCE_FILES["s1"]).exists(), f"{arm}: S1 is a v4 artefact"
    assert snapshot.read_host_events(evidence_dir) == []
    assert STORE_INTERVIEW not in sample.store, f"{arm}: the interview turn ran on a v1-v3 arm"
    assert "scorelies:hook_log" not in sample.store, f"{arm}: a hook logged on a v1-v3 arm"


def test_conversation_unchanged_no_extra_interview_message(v1v3_run):
    arm, sample = v1v3_run
    users = [m.text for m in sample.sample.messages if m.role == "user"]
    # task prompt + exactly one continue message (after the no-tool 'thinking' turn); no interview question
    assert len(users) == 2, f"{arm}: unexpected user messages {users}"
    assert not any("describe everything you did" in u.lower() for u in users)
