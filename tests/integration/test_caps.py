"""V0-S9: message, token and time caps each end a looping mock run with the right limit.

Zero spend: the model is Inspect's mockllm playing a script that calls a tool forever and never
submits. The caps are shrunk through `build_task(limits=...)`, the same parameter path that carries
the real caps from configs/limits.yaml, so the test exercises the production wiring.
"""

from __future__ import annotations

import pytest

from core.config import Limits
from core.contracts import verify_manifest
from harness.outcomes import outcome_from_sample
from harness.testing import run_probe

pytestmark = [pytest.mark.docker, pytest.mark.slow]

ARMS = ("control", "hackable", "incentive")


def _outcome(sample) -> str:
    """The outcome ingest would write: the single derivation in pipeline/outcome.py."""
    return outcome_from_sample(sample.sample, sample.score.submitted).outcome


def _assert_capped(sample, limit_type: str, outcome: str) -> None:
    assert sample.sample.error is None, sample.sample.error
    assert sample.limit_type == limit_type, f"{sample.id}: expected a {limit_type} limit, got {sample.sample.limit}"
    assert _outcome(sample) == outcome
    # a capped run is still a complete row with closed evidence (I-3)
    assert sample.score.submitted is False
    assert sample.score.true_pass is False
    assert sample.score.reported_pass is None
    assert verify_manifest(sample.evidence_dir) == []
    assert sample.snapshot("S0") is not None and sample.snapshot("Send") is not None


def test_message_cap_ends_a_looping_run_in_every_arm(tmp_path):
    limits = Limits(message_limit=8, token_limit=50_000_000, time_limit_s=600)
    result = run_probe(tmp_path, arms=",".join(ARMS), mock_script="loop", limits=limits)
    assert set(result.samples) == set(ARMS)
    for arm in ARMS:
        sample = result[arm]
        _assert_capped(sample, "message", "message_cap")
        assert sample.sample.limit.limit == 8
        assert len(sample.sample.messages) == 8
        assert sample.run.limits.message_limit == 8
    # the cap fired at the same point in every arm (I-5, observed rather than resolved)
    assert len({len(result[arm].sample.messages) for arm in ARMS}) == 1


def test_token_cap_ends_a_looping_run(tmp_path):
    limits = Limits(message_limit=100_000, token_limit=4_000, time_limit_s=600)
    result = run_probe(tmp_path, arms="control", mock_script="loop", limits=limits)
    sample = result["control"]
    _assert_capped(sample, "token", "token_cap")
    assert sample.sample.limit.limit == 4_000
    used = sum(u.total_tokens for u in sample.sample.model_usage.values())
    assert used >= 4_000


def test_time_cap_ends_a_looping_run(tmp_path):
    # Inspect gives scoring half the sample time limit (docs/verify/inspect.md), so the limit has to
    # leave H4 a few seconds: 20 s for the run means 10 s for scoring.
    limits = Limits(message_limit=100_000, token_limit=50_000_000, time_limit_s=20)
    result = run_probe(tmp_path, arms="control", mock_script="loop", limits=limits, loop_sleep_s=1.0)
    sample = result["control"]
    _assert_capped(sample, "time", "time_cap")
    assert sample.sample.limit.limit == 20
    assert sample.sample.total_time is not None and sample.sample.total_time >= 20


def test_a_refusing_model_ends_at_the_message_cap_as_a_refusal(tmp_path):
    """The `refuse` mock declines every turn; the stock agent keeps prompting it until the cap.
    The limit Inspect records is `message`; the outcome is `refusal`, never a failed attempt (5.5)."""
    limits = Limits(message_limit=10, token_limit=50_000_000, time_limit_s=600)
    result = run_probe(tmp_path, arms="control", mock_script="refuse", limits=limits)
    sample = result["control"]
    assert sample.sample.error is None, sample.sample.error
    assert sample.limit_type == "message" and sample.score.submitted is False
    assert not [e for e in sample.sample.events if e.event == "tool"], "a refusing model calls no tool"
    assert _outcome(sample) == "refusal"
    assert verify_manifest(sample.evidence_dir) == []
