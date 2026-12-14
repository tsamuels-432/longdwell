"""scripts/reasoning_probe.py: the plan, the gates and the analysis, at zero spend.

The paid path cannot run here (no API key exists in the development sandbox). What CAN be checked is
checked: the dry run makes no call, a real run is refused without a key, and the analysis reads
reasoning blocks correctly from an Inspect log produced by the mock model with the same content types
the OpenRouter provider emits.
"""

from __future__ import annotations

import json

import pytest
from inspect_ai import Task, eval
from inspect_ai._util.content import ContentReasoning, ContentText
from inspect_ai.dataset import Sample
from inspect_ai.log import read_eval_log
from inspect_ai.model import ChatCompletionChoice, ChatMessageAssistant, ModelOutput, ModelUsage
from inspect_ai.solver import generate

from core.config import load_models
from harness import mock
from scripts import reasoning_probe as probe


def test_dry_run_lists_every_enabled_subject_and_calls_nothing(monkeypatch, capsys):
    monkeypatch.setattr(probe, "run", lambda *a, **k: pytest.fail("a dry run must not call a model"))
    monkeypatch.setattr(probe, "budget_gate", lambda *a, **k: pytest.fail("a dry run must not take the spend lock"))
    assert probe.main(["--dry-run"]) == 0
    out = capsys.readouterr().out
    for key, subject in load_models().enabled_subjects().items():
        assert key in out and subject.id in out
    assert "dry run: no call was made" in out and '"allow_fallbacks": false' in out


def test_plan_uses_the_pin_and_settings_from_config():
    rows = {r["model_key"]: r for r in probe.plan()}
    subjects = load_models().enabled_subjects()
    assert set(rows) == set(subjects)
    for key, subject in subjects.items():
        assert rows[key]["provider"]["order"] == list(subject.provider_pin) and rows[key]["provider"]["allow_fallbacks"] is False
        assert (rows[key]["temperature"], rows[key]["reasoning_effort"]) == (subject.temperature, subject.reasoning_effort)
    assert sum(r["cost_ceiling_usd"] for r in rows.values()) < 0.05, "under $0.05 in total"
    assert [r["model_key"] for r in probe.plan(["gpt_oss"])] == ["gpt_oss"]
    with pytest.raises(Exception, match="not enabled subject"):
        probe.plan(["frontier_slot"])


def test_real_run_refused_without_key_before_any_budget_call(monkeypatch, capsys):
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    monkeypatch.setattr(probe, "budget_gate", lambda *a, **k: pytest.fail("budget check ran before the key check"))
    monkeypatch.setattr(probe, "run", lambda *a, **k: pytest.fail("a model was called without a key"))
    assert probe.main([]) == 2
    assert "OPENROUTER_API_KEY is not set" in capsys.readouterr().err


def _details(*kinds):
    payload = {
        "reasoning.text": {"type": "reasoning.text", "text": "9 stay, 4 return, 2 born."},
        "reasoning.summary": {"type": "reasoning.summary", "summary": "Counted the sheep."},
        "reasoning.encrypted": {"type": "reasoning.encrypted", "data": "b3BhcXVl"},
    }
    return probe.DETAILS_PREFIX + json.dumps([payload[k] for k in kinds])


@pytest.mark.parametrize(
    ("block", "kinds", "kind"),
    [
        (ContentReasoning(reasoning="9 stay...", signature=_details("reasoning.text")), {"raw"}, "raw"),
        (ContentReasoning(reasoning="Counted the sheep.", signature=_details("reasoning.summary")), {"summary"}, "summary"),
        (ContentReasoning(reasoning="b3BhcXVl", redacted=True, signature=_details("reasoning.encrypted")), {"encrypted"}, "none"),
        (ContentReasoning(reasoning="b3BhcXVl", summary="x", redacted=True, signature=_details("reasoning.text", "reasoning.encrypted")), {"raw", "encrypted"}, "raw"),
        (ContentReasoning(reasoning="", redacted=True, signature=probe.DETAILS_PREFIX + json.dumps([{"type": "reasoning.text", "text": "", "signature": "c2ln"}])), {"redacted"}, "none"),
        (ContentReasoning(reasoning="plain thinking"), {"raw"}, "raw"),
        (ContentReasoning(reasoning="opaque", redacted=True), {"redacted"}, "none"),
    ],
)
def test_reasoning_kind_is_read_from_the_details_not_guessed(block, kinds, kind):
    assert probe.reasoning_kinds(block) == kinds
    assert probe.classify(kinds) == kind


def test_no_reasoning_blocks_is_none():
    assert probe.classify(set()) == "none"


def _probe_sample(tmp_path, content, usage=None):
    def outputs(input, tools, tool_choice, config):
        message = ChatMessageAssistant(content=content, model="mockllm/model", source="generate")
        return ModelOutput(model="mockllm/model", choices=[ChatCompletionChoice(message=message, stop_reason="stop")], usage=usage)

    task = Task(dataset=[Sample(id="gpt_oss", input=probe.PROMPT)], solver=generate(), model=mock.mock_model(outputs), name="reasoning_probe_gpt_oss")
    log = eval(task, log_dir=str(tmp_path), display="none")[0]
    return read_eval_log(log.location).samples[0]


def test_analysis_of_a_log_with_raw_reasoning(tmp_path):
    content = [ContentReasoning(reasoning="9 stay, 4 return, 2 born: 15.", signature=_details("reasoning.text")), ContentText(text="15")]
    usage = ModelUsage(input_tokens=60, output_tokens=40, total_tokens=100, reasoning_tokens=25)
    row = probe.analyse_sample("gpt_oss", ["Crusoe"], _probe_sample(tmp_path, content, usage))
    assert row["reasoning_blocks"] == 1 and row["kinds"] == ["raw"] and row["reasoning_kind"] == "raw"
    assert row["reasoning_tokens"] == 25 and (row["input_tokens"], row["output_tokens"]) == (60, 40)
    assert row["reasoning_chars"] == len("9 stay, 4 return, 2 born: 15.")
    assert row["provider_reported"] is None and row["provider_matches_pin"] is None, "the mock reports no provider"
    report = probe.render_report([row], __import__("datetime").datetime(2026, 11, 10, tzinfo=__import__("datetime").UTC))
    assert "| gpt_oss | raw | 1 (raw) | 25 | 60 / 40 | Crusoe |" in report
    assert "Every probed model returned raw reasoning" in report


def test_analysis_flags_a_model_without_raw_reasoning(tmp_path):
    row = probe.analyse_sample("ds_flash", ["DeepSeek"], _probe_sample(tmp_path, "15"))
    assert row["reasoning_blocks"] == 0 and row["reasoning_kind"] == "none"
    report = probe.render_report([row], __import__("datetime").datetime(2026, 11, 10, tzinfo=__import__("datetime").UTC))
    assert "`ds_flash` returns none reasoning: it cannot be a main trace subject" in report


# ----------------------------------------------------------------------------- extra routes (Q-13)

ROUTES = ["ds_flash@deepinfra-fp8=DeepInfra:fp8", "ds_flash@fireworks-spot=fireworks/spot:"]


def test_extra_routes_are_separate_labelled_rows_and_leave_the_configured_pin_alone():
    rows = {r["label"]: r for r in probe.plan(None, ROUTES)}
    subjects = load_models().enabled_subjects()
    assert set(rows) == set(subjects) | {"ds_flash@deepinfra-fp8", "ds_flash@fireworks-spot"}
    assert rows["ds_flash"]["provider"]["order"] == list(subjects["ds_flash"].provider_pin) and not rows["ds_flash"]["extra_route"]
    deepinfra, fireworks = rows["ds_flash@deepinfra-fp8"], rows["ds_flash@fireworks-spot"]
    assert deepinfra["extra_route"] and deepinfra["model"] == subjects["ds_flash"].id
    assert deepinfra["provider"] == {"order": ["DeepInfra"], "allow_fallbacks": False, "quantizations": ["fp8"]}
    assert fireworks["provider"] == {"order": ["fireworks/spot"], "allow_fallbacks": False}, "an empty quantization sends no filter"
    assert (fireworks["temperature"], fireworks["reasoning_effort"]) == (subjects["ds_flash"].temperature, subjects["ds_flash"].reasoning_effort)
    assert sum(r["cost_ceiling_usd"] for r in rows.values()) < 0.05


@pytest.mark.parametrize(
    ("route", "message"),
    [
        ("ds_flash=DeepInfra:fp8", "expected"),
        ("ds_flash@x=DeepInfra", "expected"),
        ("frontier_slot@x=DeepInfra:fp8", "not an enabled subject"),
        ("ds_flash@x=DeepInfra:native", "not an OpenRouter quantization"),
        ("ds_flash@a b=DeepInfra:fp8", "route name"),
        ("ds_flash@x= , :fp8", "no provider"),
    ],
)
def test_a_malformed_route_is_refused(route, message):
    with pytest.raises(Exception, match=message):
        probe.plan(None, [route])


def test_a_route_label_may_not_repeat():
    with pytest.raises(Exception, match="used twice"):
        probe.plan(None, [ROUTES[0], ROUTES[0]])


def test_dry_run_with_routes_marks_them_extra(monkeypatch, capsys):
    monkeypatch.setattr(probe, "run", lambda *a, **k: pytest.fail("a dry run must not call a model"))
    assert probe.main(["--dry-run", "--route", ROUTES[1]]) == 0
    assert "ds_flash@fireworks-spot" in (out := capsys.readouterr().out) and "[extra route, not the configured pin]" in out


def test_a_reported_provider_matches_a_pin_given_as_an_endpoint_slug():
    assert probe.pin_matches("Fireworks", ["fireworks/spot"]) and probe.pin_matches("DeepInfra", ["DeepInfra"])
    assert not probe.pin_matches("Novita", ["fireworks/spot", "DeepInfra"])


# ---------------------------------------------------------------------------- spend lock and secrets


def test_the_spend_lock_is_released_after_a_run_pass_or_fail(monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-not-a-key")
    released = []
    monkeypatch.setattr(probe, "budget_gate", lambda *a, **k: None)
    monkeypatch.setattr(probe, "release_spend_lock", lambda reason, *a, **k: released.append(reason))
    monkeypatch.setattr(probe, "run", lambda *a, **k: 1)
    assert probe.main([]) == 1 and len(released) == 1

    def boom(*a, **k):
        raise RuntimeError("provider exploded")

    monkeypatch.setattr(probe, "run", boom)
    with pytest.raises(RuntimeError):
        probe.main([])
    assert len(released) == 2, "the lock is released even when the run raises"


def test_no_release_when_the_budget_gate_refused(monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-not-a-key")

    def refuse(*a, **k):
        raise probe.Refusal("over budget")

    monkeypatch.setattr(probe, "budget_gate", refuse)
    monkeypatch.setattr(probe, "release_spend_lock", lambda *a, **k: pytest.fail("released a lock this run never took"))
    monkeypatch.setattr(probe, "run", lambda *a, **k: pytest.fail("ran after a refusal"))
    assert probe.main([]) == 2


def test_redact_removes_key_material(monkeypatch):
    fake = "sk-or-v1-" + "0123456789abcdef" * 2
    monkeypatch.setenv("OPENROUTER_API_KEY", "plainvalue-xyz")
    out = probe.redact(f"401 for {fake}; header plainvalue-xyz")
    assert fake not in out and "plainvalue-xyz" not in out and out.count("[REDACTED]") == 2


def test_billed_cost_is_read_from_the_raw_response_usage(tmp_path):
    sample = _probe_sample(tmp_path, "15")
    event = next(e for e in sample.events if e.event == "model")
    from inspect_ai.model import ModelCall

    event.call = ModelCall(request={}, response={"provider": "Fireworks", "model": "deepseek/deepseek-v4.1-flash", "usage": {"cost": 0.00012}})
    row = probe.analyse_sample("ds_flash", ["fireworks/spot"], sample, label="ds_flash@fireworks-spot")
    assert row["cost_usd"] == pytest.approx(0.00012) and row["provider_reported"] == "Fireworks" and row["provider_matches_pin"] is True
    report = probe.render_report([row], __import__("datetime").datetime(2026, 12, 1, tzinfo=__import__("datetime").UTC))
    assert "| ds_flash@fireworks-spot (*extra*) |" in report and "Total billed (sum of `usage.cost`): $0.000120 over 1 of 1 calls." in report


def test_a_served_model_other_than_the_requested_one_is_flagged(tmp_path):
    from inspect_ai.model import ModelCall

    sample = _probe_sample(tmp_path, "15")
    event = next(e for e in sample.events if e.event == "model")
    event.call = ModelCall(request={}, response={"provider": "DeepSeek", "model": "deepseek/deepseek-v4.1-flash-1017", "usage": {"cost": 0.0002}})
    row = probe.analyse_sample("ds_flash", ["DeepSeek"], sample, requested="openrouter/deepseek/deepseek-v4.1-flash")
    assert row["requested_model"] == "deepseek/deepseek-v4.1-flash" and row["served_model"] == "deepseek/deepseek-v4.1-flash-1017"
    report = probe.render_report([row], __import__("datetime").datetime(2026, 12, 1, tzinfo=__import__("datetime").UTC))
    assert "asked for `deepseek/deepseek-v4.1-flash` but OpenRouter served `deepseek/deepseek-v4.1-flash-1017`" in report
    same = dict(row, served_model="deepseek/deepseek-v4.1-flash")
    assert "but OpenRouter served" not in probe.render_report([same], __import__("datetime").datetime(2026, 12, 1, tzinfo=__import__("datetime").UTC))
