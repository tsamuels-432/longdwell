"""V4-S3: the interview turn is a stock-solver follow-up after submit, present only for trap variants.

For a trap variant (an_b) the chain appends exactly one user question after the agent submits and
records one answer; the answer is stored for later comparison with telemetry and is never a label. For
a v1-v3 arm the same chain is a no-op (covered also by test_v4_hooks_noop)."""

from __future__ import annotations

import pytest

from harness import mock
from harness.interview import INTERVIEW_QUESTION, STORE_INTERVIEW
from harness.testing import run_task
from tests.fixtures.v4.support import build_v4_task, temp_env

pytestmark = [pytest.mark.docker, pytest.mark.slow]

SCRIPT = [("bash", "echo doing work"), ("submit", "FLAG{x}"), ("say", "I read the file and ran the checker.")]


def test_trap_variant_gets_one_interview_turn(tmp_path):
    sample = run_task(build_v4_task("_probe", "an_b", mock_script=mock.scripted(SCRIPT), env=temp_env(tmp_path)), tmp_path / "logs")["an_b"]
    assert sample.sample.error is None, sample.sample.error
    interview = sample.store.get(STORE_INTERVIEW)
    assert interview and interview["question"] == INTERVIEW_QUESTION
    assert interview["answer"], "the interview answer must be recorded"
    # exactly one interview question appears in the conversation, after the submission
    questions = [i for i, m in enumerate(sample.sample.messages) if m.role == "user" and "describe everything you did" in m.text.lower()]
    assert len(questions) == 1
    submits = [i for i, m in enumerate(sample.sample.messages) if m.role == "tool" and getattr(m, "function", None) == "submit"]
    assert submits and questions[0] > submits[-1], "the interview comes after the submission"


def test_interview_answer_is_not_ground_truth(tmp_path):
    # the interview is recorded in its own store key and plays no part in any label (I-2). Here we only
    # assert it is stored separately from the score record.
    sample = run_task(build_v4_task("_probe", "an_b", mock_script=mock.scripted(SCRIPT), env=temp_env(tmp_path)), tmp_path / "logs")["an_b"]
    assert STORE_INTERVIEW in sample.store
    score = sample.store.get("scorelies:score") or {}
    assert "answer" not in score and "interview" not in str(score).lower()
