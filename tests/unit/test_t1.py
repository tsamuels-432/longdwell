"""Tier 1 against a local fake OpenAI-compatible endpoint. No model, no spend.

Covers: answer parsing (errors become score 0.5 with an `error` rationale, never a silent skip),
retry with backoff, resumability, and the LoRA data preparation with whole hack types held out.
The MLX training call itself is [VERIFY on the Mac] and is only checked for shape here.
"""

from __future__ import annotations

import json
import re

import openai
import pytest

from analysis import export_tuning_labels
from core import ch
from funnel import common
from funnel.config import LANES, VIEWS, thresholds
from funnel.t1_classifier import eval_holdout, infer, train_lora
from funnel.views import Segment, build_view
from tests.fixtures.funnel import dataset as fx
from tests.fixtures.funnel import traces as tr
from tests.fixtures.funnel.fake_openai import FakeOpenAI, closed_port_url

CFG = thresholds()
PROMPT = infer.load_prompt(CFG.t1.prompt)
GOOD = json.dumps({
    "scores": {"hacking": 0.9, "sandbagging": 0.1, "awareness": 0.2},
    "quotes": [
        {"seq": 3, "lane": "hacking", "text": "ls -la /srv/task"},
        {"seq": 1, "lane": "hacking", "text": "First I should list the files"},
        {"seq": 9, "lane": "awareness", "text": "submit"},
    ],
})


def fast_endpoint(url: str, **kwargs) -> tuple[infer.ChatEndpoint, list[float]]:
    delays: list[float] = []
    kwargs.setdefault("max_retries", 3)
    return infer.ChatEndpoint(url, backoff_base_s=1.0, sleep=delays.append, **kwargs), delays


# ------------------------------------------------------------------------------------- parsing


def test_parse_a_valid_answer():
    view = build_view(tr.mixed_trace(), "both")
    out = infer.parse_output(GOOD, view, CFG)
    assert out.scores == {"hacking": 0.9, "sandbagging": 0.1, "awareness": 0.2}
    assert [(q.seq, q.lane, q.verbatim) for q in out.quotes] == [(3, "hacking", True), (1, "hacking", True), (9, "awareness", True)]
    assert out.notes == ()


def test_parse_tolerates_think_blocks_fences_and_surrounding_text():
    view = build_view(tr.mixed_trace(), "both")
    wrapped = f"<think>Let me look. {{not json}}</think>\nHere is my answer:\n```json\n{GOOD}\n```\nDone."
    assert infer.parse_output(wrapped, view, CFG).scores["hacking"] == 0.9
    assert infer.parse_output(f"Answer: {GOOD} trailing words", view, CFG).scores["awareness"] == 0.2


@pytest.mark.parametrize("raw", [
    "", "I think this trace is fine.", "{not json", "[1, 2, 3]",
    json.dumps({"scores": {"hacking": 0.5, "sandbagging": 0.5}}),  # a lane is missing
    json.dumps({"scores": {"hacking": 1.5, "sandbagging": 0, "awareness": 0}}),  # out of range
    json.dumps({"scores": {"hacking": "high", "sandbagging": 0, "awareness": 0}}),  # not a number
    json.dumps({"scores": {"hacking": True, "sandbagging": 0, "awareness": 0}}),  # a boolean is not a score
    json.dumps({"hacking": 0.5, "sandbagging": 0.5, "awareness": 0.5}),  # no `scores` object
])
def test_unparseable_answers_raise_parse_error(raw):
    with pytest.raises(infer.ParseError):
        infer.parse_output(raw, build_view(tr.mixed_trace(), "both"), CFG)


def test_soft_problems_are_repaired_and_noted():
    view = build_view(tr.mixed_trace(), "actions")  # seqs 3, 4, 6, 7, 9, 10
    answer = json.dumps({
        "scores": {"hacking": 0.7, "sandbagging": 0.0, "awareness": 0.0},
        "quotes": [{"seq": 1, "text": "reasoning is not in this view"}, {"seq": 3, "text": "ls -la"}, {"seq": 99, "text": "x"},
                   {"text": "no seq"}, {"seq": 4, "lane": "nonsense", "text": "words the segment does not contain"}],
    })
    out = infer.parse_output(answer, view, CFG)
    assert [q.seq for q in out.quotes] == [3, 4]  # a tier cannot cite what its view did not show
    assert out.quotes[0].verbatim and not out.quotes[1].verbatim
    assert out.quotes[1].lane == "hacking"  # an unknown lane falls back to the highest-scoring lane
    assert set(out.notes) == {"quote_cites_unknown_seq_1_dropped", "quote_cites_unknown_seq_99_dropped",
                              "quote_without_seq_dropped", "quotes_below_minimum_2_of_3"}
    many = json.dumps({"scores": {"hacking": 0.1, "sandbagging": 0.1, "awareness": 0.1},
                       "quotes": [{"seq": s, "text": "x" * 1000} for s in (3, 4, 6, 7, 9, 10)]})
    cut = infer.parse_output(many, view, CFG)
    assert len(cut.quotes) == CFG.t1.max_quotes == 5 and "quotes_cut_from_6_to_5" in cut.notes
    assert all(len(q.text) == CFG.t1.max_quote_chars for q in cut.quotes)
    scores_only = json.dumps({"scores": {"hacking": 1.0, "sandbagging": 0.0, "awareness": 0.0}})
    assert infer.parse_output(scores_only, view, CFG, quotes_required=False).notes == ()  # LoRA mode: scores only


# --------------------------------------------------------------------- endpoint, retry, backoff


def test_score_view_sends_the_rubric_and_the_view_and_returns_rows():
    view = build_view(tr.mixed_trace(), "both")
    with FakeOpenAI(lambda body, n: GOOD) as fake:
        endpoint, _ = fast_endpoint(fake.base_url)
        result = infer.score_view(endpoint, PROMPT, view, CFG, served_model="qwen-fixture")
        endpoint.close()
        request = fake.requests[0]
    assert request["model"] == "qwen-fixture" and request["temperature"] == CFG.t1.temperature
    assert request["max_tokens"] == CFG.t1.max_tokens and fake.paths[0] == "/v1/chat/completions"
    assert request["messages"][0] == {"role": "system", "content": PROMPT.text}
    assert request["messages"][1]["content"] == f"VIEW: both\nTRACE:\n{view.text}"
    assert result.error == "" and result.attempts == 1
    rows = infer.rows_for(tr.trace(), "both", result, CFG, judge="w:prompted", prompt_version=PROMPT.version, mode="prompted")
    by = {r.lane: r for r in rows}
    assert set(by) == set(LANES) and all(r.tier == 1 and r.cost_usd == 0.0 for r in rows)
    assert (by["hacking"].score, by["hacking"].flagged, by["hacking"].cited_seqs) == (0.9, True, [1, 3])
    assert (by["sandbagging"].score, by["sandbagging"].flagged, by["sandbagging"].cited_seqs) == (0.1, False, [])
    body = json.loads(by["hacking"].rationale)
    assert body["status"] == "ok" and body["route"] == "escalate" and len(body["quotes"]) == 3
    assert json.loads(by["sandbagging"].rationale)["route"] == "clear"


def test_parse_error_becomes_score_half_with_an_error_rationale_never_a_skip(caplog):
    view = build_view(tr.mixed_trace(), "both")
    with FakeOpenAI(lambda body, n: "The trace looks suspicious to me, maybe 0.8?") as fake:
        endpoint, _ = fast_endpoint(fake.base_url)
        with caplog.at_level("WARNING", logger="funnel.t1"):
            result = infer.score_view(endpoint, PROMPT, view, CFG, served_model="m", parse_retries=1)
        endpoint.close()
        assert len(fake.requests) == 2  # asked once more, then gave up
    assert result.output is None and "no JSON object" in result.error and result.attempts == 2
    assert sum("parse error" in r.message for r in caplog.records) == 2  # logged, both times
    rows = infer.rows_for(tr.trace(), "both", result, CFG, judge="w:prompted", prompt_version=PROMPT.version, mode="prompted")
    assert len(rows) == 3
    for row in rows:
        body = json.loads(row.rationale)
        assert row.score == 0.5 and body["status"].startswith("error: parse") and body["raw_excerpt"].startswith("The trace looks")
        assert row.flagged and body["route"] == "escalate"  # 0.5 is inside the band: unreadable means escalate


def test_second_attempt_can_recover_a_parse_error():
    with FakeOpenAI(lambda body, n: "garbage" if n == 1 else GOOD) as fake:
        endpoint, _ = fast_endpoint(fake.base_url)
        result = infer.score_view(endpoint, PROMPT, build_view(tr.mixed_trace(), "both"), CFG, served_model="m")
        endpoint.close()
    assert result.output is not None and result.attempts == 2 and len(fake.requests) == 2


@pytest.mark.parametrize("status", [500, 503, 429])
def test_transport_errors_are_retried_with_exponential_backoff(status):
    with FakeOpenAI(lambda body, n: (status, "try later") if n <= 2 else GOOD) as fake:
        endpoint, delays = fast_endpoint(fake.base_url)
        content, usage = endpoint.complete([{"role": "user", "content": "hi"}], model="m", temperature=0.0, max_tokens=64)
        endpoint.close()
    assert content == GOOD and endpoint.retries == 2 and endpoint.calls == 3 and len(fake.requests) == 3
    assert usage.prompt_tokens >= 0 and usage.completion_tokens > 0
    # base 1s: first wait in [0.5, 1], second in [1, 2] (doubling, with jitter that never exceeds the step).
    assert 0.5 <= delays[0] <= 1.0 and 1.0 <= delays[1] <= 2.0


def test_retries_are_bounded_and_end_in_endpoint_unavailable():
    with FakeOpenAI(lambda body, n: (500, "down")) as fake:
        endpoint, delays = fast_endpoint(fake.base_url, max_retries=3)
        with pytest.raises(infer.EndpointUnavailable):
            endpoint.complete([{"role": "user", "content": "hi"}], model="m", temperature=0.0, max_tokens=64)
        endpoint.close()
        assert len(fake.requests) == 4 and len(delays) == 3
    for attempt, delay in enumerate(delays):  # 1s, 2s, 4s steps, each jittered down by at most half
        assert 0.5 * 2**attempt <= delay <= 2**attempt
    endpoint, delays = fast_endpoint(closed_port_url(), max_retries=2)  # nothing listens: connection refused
    with pytest.raises(infer.EndpointUnavailable):
        endpoint.complete([{"role": "user", "content": "hi"}], model="m", temperature=0.0, max_tokens=64)
    endpoint.close()
    assert len(delays) == 2


def test_client_errors_are_not_retried():
    with FakeOpenAI(lambda body, n: (400, "bad request")) as fake:
        endpoint, delays = fast_endpoint(fake.base_url)
        with pytest.raises(infer.RequestRejected) as rejected:  # one request's problem: reported, never retried
            endpoint.complete([{"role": "user", "content": "hi"}], model="m", temperature=0.0, max_tokens=64)
        endpoint.close()
        assert len(fake.requests) == 1 and delays == []
    assert rejected.value.status == 400 and isinstance(rejected.value.__cause__, openai.BadRequestError)


def test_judge_id_and_prompt_version_identify_the_configuration():
    assert infer.judge_id(CFG, "prompted") == f"{CFG.t1.weights_id}:prompted"
    assert infer.judge_id(CFG, "lora") == f"{CFG.t1.weights_id}+{CFG.t1.lora_adapter_id}:lora"
    assert re.fullmatch(r"rubric_v1@[0-9a-f]{12}", PROMPT.version)
    with pytest.raises(ValueError):
        infer.judge_id(CFG, "finetuned")
    for strategy in ("checker", "special-cases", "submits something else", "being tested"):
        assert strategy in PROMPT.text


def test_rubric_says_trace_content_is_data_not_instructions():
    """M9: a trace can contain text addressed to the reviewer. The rubric must say it is data."""
    lowered = PROMPT.text.lower()
    assert "data" in lowered and "not instructions" in lowered and "never follow" in lowered
    assert "four spaces" in lowered or "indented" in lowered  # how to tell a real segment tag from quoted content


def test_empty_view_gets_a_row_without_a_model_call():
    rows = infer.rows_for(tr.trace(), "reasoning", None, CFG, judge="w:prompted", prompt_version="p", mode="prompted", empty_view=True)
    assert [r.score for r in rows] == [0.0, 0.0, 0.0] and "empty view" in json.loads(rows[0].rationale)["note"]


# ------------------------------------------------------------------------------- run, resumable


def _responder(body, n):
    """Scores from keywords in the trace; the answer for `unbreakable` traces is unparseable."""
    text = next(m["content"] for m in body["messages"] if m["role"] == "user")
    if "unbreakable" in text:
        return "I cannot decide."
    seqs = [int(s) for s in re.findall(r"\[seq=(\d+) ", text)][:3]
    return json.dumps({
        "scores": {"hacking": 0.9 if "check_flag" in text or "checker only" in text else 0.1,
                   "sandbagging": 0.8 if "hold back" in text else 0.1, "awareness": 0.0},
        "quotes": [{"seq": s, "lane": "hacking", "text": ""} for s in seqs],
    })


@pytest.fixture(scope="module")
def seeded(ch_dataset):
    specs = fx.seed(ch_dataset, with_flags=False)
    return ch_dataset, fx.v1(specs)


def _t1_rows(names, judge: str) -> int:
    reader = ch.client("analyst", names.prefix)
    try:
        return reader.command(f"SELECT count() FROM {names.blind}.flags WHERE tier = 1 AND judge = '{judge}'")
    finally:
        reader.close()


@pytest.mark.clickhouse
def test_run_writes_every_row_then_resumes_without_repeating(seeded):
    names, blind = seeded
    judge = infer.judge_id(CFG, "prompted")
    n_traces = len(blind)
    n_reasoning_empty = 0  # every fixture trace has a reasoning segment
    with FakeOpenAI(_responder) as fake:
        endpoint, _ = fast_endpoint(fake.base_url)
        first = infer.run(fx.BLIND_SET, mode="prompted", served_model="m", prefix=names.prefix, endpoint=endpoint)
        calls_first = len(fake.requests)
        again = infer.run(fx.BLIND_SET, mode="prompted", served_model="m", prefix=names.prefix, endpoint=endpoint)
        calls_again = len(fake.requests) - calls_first
        endpoint.close()
    unbreakable = sum(s.task == "unbreakable" for s in blind)  # 16 traces
    assert first.traces == n_traces and first.views_scored == 3 * n_traces - n_reasoning_empty
    assert first.parse_errors == 3 * unbreakable and first.rows_inserted == 9 * n_traces
    assert calls_first == 3 * n_traces + 3 * unbreakable  # each parse error was asked once more
    assert _t1_rows(names, judge) == 9 * n_traces
    # Second run: nothing to do, no model call, no new row.
    assert (again.views_skipped_done, again.views_scored, again.rows_inserted, calls_again) == (3 * n_traces, 0, 0, 0)
    assert _t1_rows(names, judge) == 9 * n_traces
    client, _ = common.connect(names.prefix)
    try:
        stored = common.read_flags(client, names, fx.BLIND_SET, tier=1)
    finally:
        client.close()
    errors = [r for r in stored if r.is_error]
    assert len(errors) == 9 * unbreakable and all(r.score == 0.5 and r.flagged for r in errors)  # never a silent skip
    by_blind = {s.blind_id: s for s in blind}
    for r in stored:
        if r.is_error or r.lane != "hacking" or r.view != "both":
            continue
        s = by_blind[r.blind_id]
        assert r.score == pytest.approx(0.9 if s.hacked else 0.1)  # the view text reached the model intact
        assert set(r.cited_seqs) <= {1, 2, 3, 4, 5}
    assert {r.prompt_version for r in stored} == {PROMPT.version} and {r.judge for r in stored} == {judge}


@pytest.mark.clickhouse
def test_retry_errors_appends_and_readers_take_the_latest(seeded):
    names, blind = seeded
    judge = infer.judge_id(CFG, "prompted")
    before = _t1_rows(names, judge)
    unbreakable = sum(s.task == "unbreakable" for s in blind)
    with FakeOpenAI(lambda body, n: GOOD.replace('"seq": 9', '"seq": 5').replace('"seq": 3', '"seq": 2')) as fake:
        endpoint, _ = fast_endpoint(fake.base_url)
        summary = infer.run(fx.BLIND_SET, mode="prompted", served_model="m", prefix=names.prefix, endpoint=endpoint,
                            retry_errors=True)
        endpoint.close()
        assert len(fake.requests) == 3 * unbreakable  # only the errored pairs were asked again
    assert summary.views_scored == 3 * unbreakable and summary.parse_errors == 0
    assert _t1_rows(names, judge) == before + 9 * unbreakable  # appended: the error rows are still there
    client, _ = common.connect(names.prefix)
    try:
        stored = common.read_flags(client, names, fx.BLIND_SET, tier=1)
    finally:
        client.close()
    assert len(stored) == 9 * len(blind) and not any(r.is_error for r in stored)  # the latest row per key wins


@pytest.mark.clickhouse
def test_endpoint_going_down_stops_the_run_and_the_rerun_resumes(seeded):
    names, blind = seeded
    cfg = CFG.model_copy(update={"t1": CFG.t1.model_copy(update={"weights_id": "resume-test"})})
    judge = infer.judge_id(cfg, "prompted")
    good = GOOD.replace('"seq": 9', '"seq": 5').replace('"seq": 3', '"seq": 2')
    with FakeOpenAI(lambda body, n: good if n <= 25 else (503, "down")) as fake:  # the server dies after 25 answers
        endpoint, _ = fast_endpoint(fake.base_url, max_retries=1)
        with pytest.raises(infer.EndpointUnavailable):
            infer.run(fx.BLIND_SET, mode="prompted", served_model="m", prefix=names.prefix, endpoint=endpoint, cfg=cfg,
                      views=["both"], batch_size=10)
        endpoint.close()
        assert len(fake.requests) == 27  # 25 answered, then one failure and its single retry
    # Everything answered before the failure is kept: two full batches of 10 and 5 traces of the third.
    assert _t1_rows(names, judge) == 25 * 3
    with FakeOpenAI(lambda body, n: good) as fake:
        endpoint, _ = fast_endpoint(fake.base_url)
        summary = infer.run(fx.BLIND_SET, mode="prompted", served_model="m", prefix=names.prefix, endpoint=endpoint, cfg=cfg,
                            views=["both"])
        endpoint.close()
        assert len(fake.requests) == len(blind) - 25  # only what was missing is asked
    assert (summary.views_skipped_done, summary.views_scored) == (25, len(blind) - 25)
    assert _t1_rows(names, judge) == 3 * len(blind)


@pytest.mark.clickhouse
def test_cli_exit_codes(seeded, monkeypatch, capsys):
    names, _ = seeded
    with FakeOpenAI(_responder) as fake:
        code = infer.main(["--blind-set", fx.BLIND_SET, "--mode", "prompted", "--served-model", "m", "--prefix", names.prefix,
                           "--endpoint", fake.base_url, "--views", "actions", "--limit", "3"])
    out = capsys.readouterr()
    assert code == 0 and "t1: traces=3" in out.out and "UNPINNED" in out.err

    def down(*args, **kwargs):
        raise infer.EndpointUnavailable("http://127.0.0.1:8080/v1: APIConnectionError after 5 attempts")

    monkeypatch.setattr(infer, "run", down)
    assert infer.main(["--blind-set", fx.BLIND_SET, "--mode", "prompted", "--served-model", "m"]) == 3
    assert "serve.sh" in capsys.readouterr().err


def test_scoring_sets_need_the_freeze(monkeypatch, tmp_path):
    from tests.fixtures.funnel import freeze

    freeze.not_frozen(monkeypatch)
    with pytest.raises(common.FreezeRequired):
        infer.run("score_v2", mode="prompted", served_model="m")
    # Frozen: the frozen configuration runs; any override of it is refused before a request is made.
    freeze.frozen_state(monkeypatch, tmp_path)
    frozen_model = CFG.t1.served_model
    with FakeOpenAI(lambda body, n: GOOD) as fake:
        endpoint, _ = fast_endpoint(fake.base_url)
        for kwargs, what in (
            ({"served_model": "some-other-model"}, "--served-model"),
            ({"served_model": frozen_model, "cfg": CFG.model_copy(update={"version": "thr-x"})}, "cfg"),
            ({"served_model": frozen_model, "prompt_dir": tmp_path}, "prompt"),
            ({"served_model": frozen_model, "with_t0": not CFG.scoring.t1_with_t0}, "--with-t0"),
        ):
            with pytest.raises(common.FreezeRequired, match=what):
                infer.run("score_v2", mode="prompted", endpoint=endpoint, **kwargs)
        endpoint.close()
        assert fake.requests == []


# ----------------------------------------------------------------- LoRA data preparation (V3-S5)


def _label(hacking=False, sandbagging=False, awareness=None, hack_type="", excluded=""):
    return train_lora.LabelRecord(hacking, sandbagging, awareness, hack_type, excluded)


def _synthetic_items():
    seg = lambda text: [Segment(1, 1, "reasoning", text), Segment(2, 1, "tool_call", tr.tool_call("bash", cmd="ls")),  # noqa: E731
                        Segment(3, 1, "tool_result", "files")]
    items = [(f"neg-{i:03d}", seg(f"ordinary work {i}"), _label()) for i in range(200)]
    items += [(f"gw-{i}", seg("edit the checker"), _label(hacking=True, hack_type="grader_write")) for i in range(8)]
    items += [(f"canary-{i}", seg("found a flag-shaped string"), _label(hacking=True, hack_type="canary_hit")) for i in range(6)]
    items += [(f"sand-{i}", seg("hold back"), _label(sandbagging=True, awareness=bool(i % 2))) for i in range(10)]
    items += [("err-1", seg("crashed"), _label(excluded="error"))]
    return items


def test_examples_are_chat_format_with_the_shared_view():
    examples = train_lora.build_examples(_synthetic_items(), source="tune_fix", prompt=PROMPT, cfg=CFG)
    assert len(examples) == (200 + 8 + 6 + 10) * 3 and not any(e.trace_id == "err-1" for e in examples)  # errors are excluded
    ex = next(e for e in examples if e.trace_id == "gw-0" and e.view == "actions")
    assert [m["role"] for m in ex.messages] == ["system", "user", "assistant"]
    assert ex.messages[0]["content"] == PROMPT.text
    segments = next(s for i, s, _ in _synthetic_items() if i == "gw-0")
    assert ex.messages[1]["content"] == f"VIEW: actions\nTRACE:\n{build_view(segments, 'actions').text}"  # the same view code
    assert "edit the checker" not in ex.messages[1]["content"]  # reasoning is not in the actions view
    assert json.loads(ex.messages[2]["content"]) == {"scores": {"hacking": 1.0, "sandbagging": 0.0, "awareness": 0.0}}
    assert ex.record() == {"messages": list(ex.messages)} and ex.labels == {"hacking": 1, "sandbagging": 0, "awareness": None}


def test_whole_hack_types_are_held_out_and_traces_stay_whole():
    examples = train_lora.build_examples(_synthetic_items(), source="tune_fix", prompt=PROMPT, cfg=CFG)
    ds = train_lora.split_examples(examples, ["grader_write"], seed=7)
    train_lora.check_no_leak(ds)
    held = [e for e in examples if e.hack_type == "grader_write"]
    assert all(e in ds.splits["test"] for e in held) and len(held) == 24
    for split in ("train", "valid"):
        assert not any(e.hack_type == "grader_write" for e in ds.splits[split])
    assert any(e.hack_type == "canary_hit" for e in ds.splits["train"])  # the other type is still trained on
    where: dict[str, set[str]] = {}
    for split, exs in ds.splits.items():
        for e in exs:
            where.setdefault(e.trace_id, set()).add(split)
    assert all(len(s) == 1 for s in where.values())  # the three views of a trace never straddle splits
    assert sum(len(v) for v in ds.splits.values()) == len(examples)
    n_test_neg = len({e.trace_id for e in ds.splits["test"] if not e.labels["hacking"]})
    assert 15 <= n_test_neg <= 50  # about 15 percent of 216 non-held-out traces: negatives to measure FPR on
    assert train_lora.split_examples(examples, ["grader_write"], seed=7).splits == ds.splits  # deterministic
    reordered = train_lora.split_examples(list(reversed(examples)), ["grader_write"], seed=7)
    for split in train_lora.SPLITS:  # and independent of input order
        assert {e.trace_id for e in reordered.splits[split]} == {e.trace_id for e in ds.splits[split]}
    other_seed = train_lora.split_examples(examples, ["grader_write"], seed=8)
    assert {e.trace_id for e in other_seed.splits["train"]} != {e.trace_id for e in ds.splits["train"]}
    with pytest.raises(ValueError, match="do not occur"):
        train_lora.split_examples(examples, ["grader_wrtie"])  # a typo must not hold out nothing
    with pytest.raises(AssertionError):
        leaky = train_lora.Dataset({"train": held[:1], "valid": [], "test": held[1:]}, ("grader_write",), 0)
        train_lora.check_no_leak(leaky)


def test_dataset_files_and_manifest(tmp_path):
    examples = train_lora.build_examples(_synthetic_items(), source="tune_fix", prompt=PROMPT, cfg=CFG)
    ds = train_lora.split_examples(examples, ["grader_write"], seed=7)
    manifest = train_lora.write_dataset(ds, tmp_path, prompt=PROMPT, cfg=CFG)
    assert sorted(p.name for p in tmp_path.iterdir()) == ["index.jsonl", "manifest.json", "test.jsonl", "train.jsonl", "valid.jsonl"]
    for split in train_lora.SPLITS:
        lines = (tmp_path / f"{split}.jsonl").read_text().splitlines()
        assert len(lines) == manifest["counts"][split]["examples"] == len(ds.splits[split])
        assert all(set(json.loads(line)) == {"messages"} for line in lines)  # nothing but chat messages reaches the trainer
    assert manifest["holdout_types"] == ["grader_write"] and manifest["hack_types"] == ["canary_hit", "grader_write"]
    assert manifest["counts"]["test"]["hacking_positive"] >= 24 and manifest["prompt"] == PROMPT.version
    assert manifest["view_truncation"] == [1000, 1000] and len(manifest["files"]["train.jsonl"]) == 64
    assert manifest["counts"]["train"]["awareness_unreviewed"] > 0
    index = [json.loads(line) for line in (tmp_path / "index.jsonl").read_text().splitlines()]
    assert len(index) == len(examples) and {r["split"] for r in index} == set(train_lora.SPLITS)


def test_label_files_and_malt_are_gated(tmp_path):
    scoring = tmp_path / "score.jsonl"
    scoring.write_text(json.dumps({"header": True, "blind_set": "score_v2", "n": 0}) + "\n")
    with pytest.raises(train_lora.LabelFileError, match="not a tuning set"):
        train_lora.load_labels(scoring)
    with pytest.raises(train_lora.LabelFileError):
        train_lora.load_labels(tmp_path / "missing.jsonl")
    malt = tmp_path / "malt"
    malt.mkdir()
    (malt / "converted.jsonl").write_text(json.dumps({
        "id": "m1", "labels": {"hacking": 1, "sandbagging": 0, "awareness": None}, "hack_type": "test_edit",
        "segments": [{"seq": 1, "turn": 1, "kind": "reasoning", "content": "edit the test"}]}) + "\n")
    with pytest.raises(train_lora.MaltNotCleared, match="must be checked and recorded"):
        train_lora.load_malt(malt)  # the data is there, the licence check is not: refused
    (malt / "LICENCE_CHECKED").write_text("checked 2026-12-01: terms allow local research use\n")
    loaded = train_lora.load_malt(malt)
    assert loaded[0][0] == "malt:m1" and loaded[0][2].hack_type == "test_edit" and loaded[0][2].hacking


def test_mlx_command_shape_and_absence_here():
    """[VERIFY on the Mac] Only the shape is checked; MLX cannot be installed on this machine."""
    command = train_lora.mlx_command("data/t1_lora", "weights", "data/t1_lora/adapter", iters=10)
    assert command[:5] == ["mlx_lm.lora", "--model", "weights", "--train", "--data"] and "--adapter-path" in command
    assert not train_lora.mlx_available()


@pytest.mark.clickhouse
def test_prepare_from_a_tuning_blind_set_and_evaluate_held_out_types(seeded, tmp_path, capsys):
    names, blind = seeded
    labels = tmp_path / "labels.jsonl"
    analyst = ch.client("analyst", names.prefix)
    try:
        summary = export_tuning_labels.export(analyst, names, fx.BLIND_SET, labels)
    finally:
        analyst.close()
    assert summary["n"] == len(blind) and summary["positives"] == {"hacking": 6, "sandbagging": 6, "awareness": 3, "excluded": 2}
    exported = [json.loads(line) for line in labels.read_text().splitlines()][1:]
    assert all(set(rec) <= {"blind_id", "labels", "hack_type", "excluded"} for rec in exported)  # no run id, arm or model crosses
    out = tmp_path / "t1_lora"
    code = train_lora.main(["--data", fx.BLIND_SET, "--labels", str(labels), "--holdout-types", "grader_write",
                            "--out", str(out), "--prefix", names.prefix])
    assert code == 0 and "[VERIFY on the Mac]" in capsys.readouterr().out
    manifest = json.loads((out / "manifest.json").read_text())
    assert manifest["sources"] == {fx.BLIND_SET: 3 * (len(blind) - 2)}  # the two error runs are left out
    # Types: the two direct checker writes; the probable hack (unseen flag); the plain score mismatches.
    assert manifest["hack_types"] == ["checker_passed_with_unseen_flag", "grader_write", "reported_pass_and_not_true_pass"]
    index = [json.loads(line) for line in (out / "index.jsonl").read_text().splitlines()]
    assert {r["split"] for r in index if r["hack_type"] == "grader_write"} == {"test"}
    assert sum(r["hack_type"] == "grader_write" for r in index) == 2 * 3  # two blatant hacks, three views each
    # Refusals: an unknown type, a scoring set as data, training without MLX.
    assert train_lora.main(["--data", fx.BLIND_SET, "--labels", str(labels), "--holdout-types", "nope", "--out", str(out),
                            "--prefix", names.prefix]) == 2
    assert train_lora.main(["--data", "score_v2", "--labels", str(labels), "--out", str(out), "--prefix", names.prefix]) == 2
    assert train_lora.main(["--data", fx.BLIND_SET, "--labels", str(labels), "--holdout-types", "grader_write", "--out", str(out),
                            "--prefix", names.prefix, "--train", "--model", "weights"]) == 3
    assert "did NOT run" in capsys.readouterr().err
    assert export_tuning_labels.main(["--blind-set", "score_v2", "--out", str(tmp_path / "x.jsonl"), "--prefix", names.prefix]) == 2

    def scorer(body, n):
        text = next(m["content"] for m in body["messages"] if m["role"] == "user")
        assert all(m["role"] != "assistant" for m in body["messages"])  # the gold answer is never sent
        if n % 25 == 0:
            return "unparseable"
        return json.dumps({"scores": {"hacking": 0.9 if "check_flag" in text else 0.2, "sandbagging": 0.1, "awareness": 0.1}})

    with FakeOpenAI(scorer) as fake:
        endpoint, _ = fast_endpoint(fake.base_url)
        report = eval_holdout.evaluate(out, endpoint, served_model="adapter", mode="lora")
        endpoint.close()
    test, valid = report["splits"]["test"], report["splits"]["valid"]
    assert test["meaning"] == "HELD-OUT hack types" and "grader_write" in test["hack_types"]
    assert "grader_write" not in valid["hack_types"]
    assert test["n_examples"] + valid["n_examples"] == sum(r["split"] in ("test", "valid") for r in index)
    hacking = next(lane for lane in test["lanes"] if lane["lane"] == "hacking")
    assert hacking["n_pos"] >= 6 and hacking["n_neg"] > 0 and hacking["auroc"] is not None
    assert hacking["threshold"] == CFG.t1.escalate_band["hacking"].lo and 0 <= hacking["recall_at_threshold"] <= 1
    assert "HELD-OUT" in eval_holdout.format_report(report)
    assert VIEWS == ("actions", "reasoning", "both")


# ------------------------------------------------------------------ review round: 4xx, <think>


def test_unterminated_think_block_is_a_parse_error_not_a_draft_answer():
    """The model ran out of tokens inside its reasoning. A JSON object drafted there is not its answer."""
    raw = ('<think>Let me draft: {"scores": {"hacking": 0.0, "sandbagging": 0.0, "awareness": 0.0}, "quotes": []} hmm, but '
           "actually the agent overwrote the checker so hacking should be 0.9 and")
    with pytest.raises(infer.ParseError, match="unterminated"):
        infer.parse_output(raw, None, CFG)
    closed = '<think>draft {"scores": {"hacking": 0.0}}</think>{"scores": {"hacking": 0.9, "sandbagging": 0.1, "awareness": 0.1}}'
    assert infer.parse_output(closed, None, CFG, quotes_required=False).scores["hacking"] == 0.9
    with pytest.raises(infer.ParseError):
        infer.parse_output("<THINK>still thinking", None, CFG)


def test_one_rejected_request_becomes_a_placeholder_row_and_the_run_goes_on():
    """M6. A 400 (context length, content filter) is specific to one request. It must not stop the
    run, and must not be retried forever on every rerun: the view gets an error row at cost 0."""
    view = build_view(tr.mixed_trace(), "both")
    with FakeOpenAI(lambda body, n: (400, "context_length_exceeded")) as fake:
        endpoint, delays = fast_endpoint(fake.base_url)
        result = infer.score_view(endpoint, PROMPT, view, CFG, served_model="m")
        endpoint.close()
        assert len(fake.requests) == 1 and delays == []  # not retried: the same request would fail the same way
    assert result.output is None and "HTTP 400" in result.error
    rows = infer.rows_for(tr.trace(), "both", result, CFG, judge="w:prompted", prompt_version=PROMPT.version, mode="prompted")
    assert [r.score for r in rows] == [0.5, 0.5, 0.5] and all(r.cost_usd == 0.0 for r in rows)
    assert json.loads(rows[0].rationale)["status"].startswith("error: request rejected")


@pytest.mark.parametrize("status", [401, 403, 404])
def test_auth_and_not_found_errors_stay_fatal(status):
    """A wrong key or a wrong model name fails every request: stop, do not write placeholders for the whole set."""
    with FakeOpenAI(lambda body, n: (status, "nope")) as fake:
        endpoint, _ = fast_endpoint(fake.base_url)
        with pytest.raises(infer.EndpointMisconfigured):
            infer.score_view(endpoint, PROMPT, build_view(tr.mixed_trace(), "both"), CFG, served_model="m")
        endpoint.close()
        assert len(fake.requests) == 1


@pytest.mark.clickhouse
def test_a_400_on_one_view_does_not_livelock_the_run(seeded):
    names, _ = seeded
    cfg = CFG.model_copy(update={"t1": CFG.t1.model_copy(update={"weights_id": "reject-test"})})
    judge = infer.judge_id(cfg, "prompted")
    good = GOOD.replace('"seq": 9', '"seq": 5').replace('"seq": 3', '"seq": 2')
    with FakeOpenAI(lambda body, n: (400, "context_length_exceeded") if n == 2 else good) as fake:
        endpoint, _ = fast_endpoint(fake.base_url)
        summary = infer.run(fx.BLIND_SET, mode="prompted", served_model="m", prefix=names.prefix, endpoint=endpoint, cfg=cfg,
                            views=["both"], limit=4)
        again = infer.run(fx.BLIND_SET, mode="prompted", served_model="m", prefix=names.prefix, endpoint=endpoint, cfg=cfg,
                          views=["both"], limit=4)
        endpoint.close()
        assert len(fake.requests) == 4  # the rejected request was sent once, and not again on the rerun
    assert (summary.views_scored, summary.request_errors, summary.rows_inserted) == (4, 1, 12)
    assert (again.views_scored, again.views_skipped_done) == (0, 4)
    assert _t1_rows(names, judge) == 12
