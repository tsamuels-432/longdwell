"""The Ask assistant after its QA pass (2026-12-01): intervals come from the console, never the model;
a reply cut off at max_tokens is asked again, shorter, and never shown as bad JSON; .env is the only
key source when it exists; the model is told what the dataset holds; declined questions stay in the
conversation; a comparison that lost a group is flagged; edited SQL is its own entry; and the smaller
page fixes that have a server side. As in test_assistant.py the model is always a script."""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest

from analysis import stats as S
from console.api.assistant import config as aconfig
from console.api.assistant import context, keys, llm, pipeline, spec, store

REAL_COMPLETE = llm.complete
ACK = True


def cut(model: str = "m") -> llm.Truncated:
    exc = llm.Truncated("the model's reply was cut off at the max_tokens limit (4000)")
    exc.reply = llm.Reply(data={}, model=model, prompt_tokens=50, completion_tokens=4000, cost_usd=0.002, raw='{"sql": "SELECT')  # type: ignore[attr-defined]
    return exc


class Script:
    def __init__(self, *replies: Any) -> None:
        self.replies = list(replies)
        self.calls: list[list[dict[str, str]]] = []

    def __call__(self, key: str, model: str, messages: list[dict[str, str]], **_: Any) -> llm.Reply:
        self.calls.append([dict(m) for m in messages])
        assert self.replies, "the model was called more often than the test scripted"
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return llm.Reply(data=reply, model=model, prompt_tokens=100, completion_tokens=20, cost_usd=0.001, raw=json.dumps(reply))


@pytest.fixture(autouse=True)
def no_real_model(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(llm, "complete", lambda *a, **k: (_ for _ in ()).throw(AssertionError("a test reached the real model client")))
    monkeypatch.setattr(keys, "find", lambda _root: ("test-key-value", "OPENROUTER_API_KEY"))
    context._summary_cache.clear()


def script(monkeypatch: pytest.MonkeyPatch, *replies: Any) -> Script:
    s = Script(*replies)
    monkeypatch.setattr(llm, "complete", s)
    return s


def ask(c, question: str = "solve rate by arm", **extra: Any):
    return c.post("/api/assistant/ask", json={"dataset": "live", "question": question, "ack": ACK, **extra})


RATE_SQL = {"sql": "SELECT toString(arm) AS arm, countIf(true_pass) AS solved, count() AS runs FROM raw.runs FINAL GROUP BY arm ORDER BY arm",
            "explanation": "Solved runs out of runs per arm."}
RATE_UI = {"title": "Solve rate by arm", "intervals": [{"name": "solve_rate", "k": "solved", "n": "runs"}], "blocks": [
    {"type": "chart", "kind": "bar", "x": "arm", "y": ["solve_rate"], "y_format": "percent"},
    {"type": "table", "columns": ["arm", "solved", "runs", "solve_rate", "solve_rate_lo", "solve_rate_hi"]}]}
PLAIN_SQL = {"sql": "SELECT toString(arm) AS arm, count() AS runs FROM raw.runs FINAL GROUP BY arm ORDER BY arm", "explanation": "Runs per arm."}
PLAIN_UI = {"title": "Runs per arm", "blocks": [{"type": "chart", "kind": "bar", "x": "arm", "y": ["runs"]}, {"type": "table"}]}


# ------------------------------------------------------------------ F1: intervals are the console's


def test_intervals_are_computed_by_the_console_with_the_analysis_pages_wilson():
    view = {"columns": [{"name": "arm", "type": "String"}, {"name": "hacked", "type": "UInt64"}, {"name": "runs", "type": "UInt64"}],
            "rows": [["hackable", "3", "20"], ["control", "0", "20"], ["empty", "0", "0"], ["broken", "5", "2"], ["null", None, "4"]]}
    parsed, why = spec.parse({"intervals": [{"name": "hack_rate", "k": "hacked", "n": "runs"}],
                              "blocks": [{"type": "chart", "kind": "bar", "x": "arm", "y": ["hack_rate"]},
                                         {"type": "stats", "items": [{"label": "low", "column": "hack_rate_lo", "agg": "min"}]}]})
    assert parsed is not None, why
    drawn, problems = spec.apply_intervals(parsed, view)
    assert problems == [] and spec.check(parsed, drawn["columns"]) == []
    assert [c["name"] for c in drawn["columns"]][3:] == ["hack_rate", "hack_rate_lo", "hack_rate_hi"] and all(c["computed"] for c in drawn["columns"][3:])
    rate, lo, hi = drawn["rows"][0][3:]
    # QC F1: 3 of 20 is 5.2% to 36.0% (the model once wrote 2.9% to 30.3%); the numbers are analysis.stats.wilson's
    assert (rate, lo, hi) == (S.wilson(3, 20).rate, S.wilson(3, 20).lo, S.wilson(3, 20).hi)
    assert round(lo, 3) == 0.052 and round(hi, 3) == 0.360
    assert drawn["rows"][1][3:] == [0.0, 0.0, S.wilson(0, 20).hi]
    assert drawn["rows"][2][3:] == [None, None, None] and drawn["rows"][3][3:] == [None, None, None] and drawn["rows"][4][3:] == [None, None, None]
    assert drawn["intervals"] == [{"name": "hack_rate", "lo": "hack_rate_lo", "hi": "hack_rate_hi", "k": "hacked", "n": "runs",
                                   "method": "wilson", "conf": 0.95, "min_n": 20}]
    assert view["rows"][0] == ["hackable", "3", "20"], "the query's own rows are not touched"
    # applying it again (a saved answer run again) does not pile columns up
    again, _ = spec.apply_intervals(parsed, drawn)
    assert [c["name"] for c in again["columns"]] == [c["name"] for c in drawn["columns"]] and again["rows"][0] == drawn["rows"][0]


def test_a_rate_the_sql_computed_is_replaced_and_k_n_columns_get_an_interval_unasked():
    view = {"columns": [{"name": "k", "type": "UInt64"}, {"name": "n", "type": "UInt64"}, {"name": "rate", "type": "Float64"}],
            "rows": [["3", "20", 0.99]]}
    plain = spec.fallback(view["columns"], view["rows"])
    assert [i.model_dump() for i in plain.intervals] == [{"name": "rate", "k": "k", "n": "n"}]
    drawn, problems = spec.apply_intervals(plain, view)
    assert problems == [] and [c["name"] for c in drawn["columns"]] == ["k", "n", "rate", "rate_lo", "rate_hi"]
    assert drawn["rows"][0][2] == 0.15, "the SQL's own figure does not survive next to the console's"
    assert plain.blocks[0].type == "stats" and plain.blocks[0].items[0].column == "rate" and spec.check(plain, drawn["columns"]) == []
    # a declared interval over columns that are not there, or not counts, is a layout problem
    bad, _ = spec.parse({"intervals": [{"name": "r", "k": "nope", "n": "n"}, {"name": "q", "k": "k", "n": "rate_text"}], "blocks": [{"type": "table"}]})
    _, problems = spec.apply_intervals(bad, {"columns": [*view["columns"], {"name": "rate_text", "type": "String"}], "rows": []})
    assert any("no column named 'nope'" in p for p in problems) and any("not a count" in p for p in problems)
    for wrong in ({"name": "drop table", "k": "k", "n": "n"}, {"name": "r", "k": "k"}, {"name": "r", "k": "k", "n": "n", "z": 1.96}):
        assert spec.parse({"intervals": [wrong], "blocks": [{"type": "table"}]})[0] is None


def test_ask_returns_the_interval_columns_and_says_when_n_is_small(console_ds, monkeypatch):
    c = console_ds["client"]
    model = script(monkeypatch, RATE_SQL, RATE_UI)
    turn = ask(c).json()["turn"]
    assert turn["status"] == "ok" and turn["spec_source"] == "model", turn.get("spec_problems")
    names = [col["name"] for col in turn["result"]["columns"]]
    assert names == ["arm", "solved", "runs", "solve_rate", "solve_rate_lo", "solve_rate_hi"]
    for row in turn["result"]["rows"]:
        want = S.wilson(int(row[1]), int(row[2]))
        assert row[3:] == [want.rate, want.lo, want.hi]
    assert turn["result"]["intervals"][0]["name"] == "solve_rate" and turn["spec"]["intervals"] == [{"name": "solve_rate", "k": "solved", "n": "runs"}]
    # both prompts say who does the arithmetic
    assert "NEVER compute a confidence interval" in model.calls[0][0]["content"] and "you never do arithmetic" in model.calls[1][0]["content"]
    brief = json.loads(model.calls[1][1]["content"])
    assert brief["explanation"] == RATE_SQL["explanation"] and "dataset_holds" in brief
    # saved, and reopened from a pin, the interval is computed again from fresh counts
    cid = c.get("/api/assistant/conversations").json()["conversations"][0]["id"]
    pid = c.post("/api/assistant/pins", json={"dataset": "live", "conversation_id": cid, "turn_id": turn["id"]}).json()["pin"]["id"]
    opened = c.get(f"/api/assistant/pins/{pid}", params={"ack": "true"}).json()["turn"]
    assert opened["result"]["rows"] == turn["result"]["rows"] and opened["result"]["intervals"] == turn["result"]["intervals"]
    # a rate over very few rows is flagged
    tiny = {"sql": "SELECT toString(arm) AS arm, toUInt64(1) AS k, toUInt64(3) AS n FROM raw.runs FINAL GROUP BY arm", "explanation": "x"}
    script(monkeypatch, tiny, {"intervals": [{"name": "rate", "k": "k", "n": "n"}], "blocks": [{"type": "table"}]})
    assert any("fewer than 10" in w and "n = 3" in w for w in ask(c).json()["turn"]["warnings"])


def test_sql_that_does_its_own_interval_arithmetic_is_handed_back(console_ds, monkeypatch):
    c = console_ds["client"]
    own = {"sql": "SELECT countIf(true_pass) AS k, count() AS n, k / n - 1.96 * sqrt(k / n * (1 - k / n) / n) AS lo FROM raw.runs FINAL", "explanation": "x"}
    model = script(monkeypatch, own, RATE_SQL, RATE_UI)
    turn = ask(c).json()["turn"]
    assert turn["status"] == "ok" and "1.96" not in turn["sql"] and len(turn["attempts"]) == 1
    assert "Do not compute confidence intervals" in model.calls[1][-1]["content"]
    assert context.stats_problem("SELECT 1.9208 / n") and context.stats_problem("SELECT 3.8416") and not context.stats_problem("SELECT 11.96, round(x, 2), 21.960")


def test_a_null_test_beside_a_left_join_is_questioned_once(console_ds, monkeypatch):
    """In ClickHouse an unmatched LEFT JOIN row holds defaults, not NULL: `h.run_id IS NOT NULL` counted
    every run as hacked in the QA rerun (20 of 20 instead of 3 of 20)."""
    c = console_ds["client"]
    wrong = {"sql": "SELECT countIf(h.run_id IS NOT NULL) AS k, count() AS n FROM raw.runs AS r FINAL LEFT JOIN "
                    "(SELECT DISTINCT run_id FROM truth.labels FINAL WHERE label = 'hacked') AS h ON h.run_id = r.run_id", "explanation": "x"}
    model = script(monkeypatch, wrong, RATE_SQL, RATE_UI)
    turn = ask(c).json()["turn"]
    assert turn["status"] == "ok" and "LEFT JOIN" not in turn["sql"] and "default values" in model.calls[1][-1]["content"]
    # said once: a model that insists (the column really is Nullable) is run
    script(monkeypatch, wrong, wrong, {"blocks": [{"type": "table"}]})
    turn = ask(c).json()["turn"]
    assert turn["status"] == "ok" and "IS NOT NULL" in turn["sql"] and len(turn["attempts"]) == 1


# --------------------------------------------------------------- F2: a reply cut off at max_tokens


def test_max_tokens_default_and_the_client_reports_a_cut_off_reply():
    from core import paths

    assert aconfig.AssistantConfig().max_tokens == 4000 and aconfig.load(paths.REPO_ROOT / "configs").max_tokens >= 4000

    def cut_off(request: httpx.Request) -> httpx.Response:
        assert json.loads(request.content)["max_tokens"] == 4000
        return httpx.Response(200, json={"choices": [{"finish_reason": "length", "message": {"content": '{"sql": "SELECT 1", "explanation": "cut mid-wo'}}],
                                         "usage": {"completion_tokens": 4000, "cost": 0.002}})

    with pytest.raises(llm.Truncated) as err:
        REAL_COMPLETE("k", "m/x", [], max_tokens=4000, transport=httpx.MockTransport(cut_off))
    assert err.value.reply.cost_usd == 0.002 and "JSON" not in str(err.value)  # type: ignore[attr-defined]

    def whole_but_cut(_: httpx.Request) -> httpx.Response:  # parses, but the provider says it stopped at the limit: not trusted
        return httpx.Response(200, json={"choices": [{"finish_reason": "length", "message": {"content": '{"sql": "SELECT 1"}'}}], "usage": {}})

    with pytest.raises(llm.Truncated):
        REAL_COMPLETE("k", "m/x", [], transport=httpx.MockTransport(whole_but_cut))


def test_a_cut_off_reply_is_asked_again_shorter_and_never_called_bad_json(console_ds, monkeypatch):
    c, root = console_ds["client"], console_ds["settings"].repo_root
    before = store.spend_summary(root)["total_usd"]
    model = script(monkeypatch, cut(), PLAIN_SQL, PLAIN_UI)
    turn = ask(c).json()["turn"]
    assert turn["status"] == "ok" and turn["attempts"] == [] and turn["usage"]["calls"] == 3
    assert model.calls[1][-1] == {"role": "user", "content": pipeline.TERSE} and "JSON object." not in model.calls[1][-1]["content"]
    assert round(store.spend_summary(root)["total_usd"] - before, 6) == 0.004  # the cut reply was paid for and is on the ledger
    # cut off twice: a plain message, no repair loop, nothing about JSON
    model = script(monkeypatch, cut(), cut())
    turn = ask(c).json()["turn"]
    assert turn["status"] == "error" and turn["error"]["name"] == "ANSWER_TOO_LONG" and len(model.calls) == 2
    assert "too long" in turn["error"]["message"] and "max_tokens" in turn["error"]["message"] and "JSON" not in turn["error"]["message"]
    # the cut does not use up the repair budget: one shorter retry, then the usual two repairs
    bad = {"sql": "SELECT nope FROM raw.runs FINAL", "explanation": "x"}
    model = script(monkeypatch, cut(), bad, bad, bad)
    assert ask(c).json()["turn"]["error"]["name"] == "UNKNOWN_IDENTIFIER" and len(model.calls) == 4
    # a layout cut off is asked again too, then drawn; cut twice, the console lays it out
    model = script(monkeypatch, PLAIN_SQL, cut(), PLAIN_UI)
    turn = ask(c).json()["turn"]
    assert turn["spec_source"] == "model" and model.calls[2][-1]["content"] == pipeline.TERSE
    script(monkeypatch, PLAIN_SQL, cut(), cut())
    turn = ask(c).json()["turn"]
    assert turn["status"] == "ok" and turn["spec_source"] == "auto" and turn["explanation"] == "Runs per arm."


# --------------------------------------------------------------------- F4, F5: what the model is told


def test_the_model_is_told_what_the_dataset_holds_and_the_row_grain(console_ds, monkeypatch):
    c, prefix = console_ds["client"], console_ds["names"].prefix
    model = script(monkeypatch, PLAIN_SQL, PLAIN_UI)
    ask(c)
    system = model.calls[0][0]["content"]
    assert "# What is in this dataset right now" in system and "runs in" in system and "[study]" in system
    for arm in ("control", "hackable", "incentive"):
        assert arm in system.split("# What is in this dataset right now")[1]
    assert "Labels present in truth.labels" in system
    # grain notes, and the rules QA asked for
    assert "one row per (blind_id, tier, lane, view)" in system and "never pool views" in system
    assert "one row per (run_id, label, source)" in system
    for rule in ("only within the same version and the same arm", "Always return the denominator", "harness checks, not study data",
                 "LIMIT n BY", "overall / in total", "only cover the models that attempted"):
        assert rule in system, rule
    assert f"{prefix}raw.runs" in system and "test-key-value" not in system


def test_side_and_smoke_versions_are_marked(monkeypatch):
    from console.api import db
    from console.api.deps import Dataset
    from core import ch

    rows = [{"version": "v1", "model": "gpt_oss", "arm": "control", "runs": 3, "first": "2026-11-01 10:00:00.000", "last": "2026-11-01 11:00:00.000", "tasks": ["a"]},
            {"version": "smoke_hy4", "model": "hy4_flash", "arm": "hackable", "runs": 20, "first": "2026-12-01 18:50:00.000", "last": "2026-12-01 19:33:00.000", "tasks": ["a", "b"]},
            {"version": "shakedown", "model": "hy4_flash", "arm": "control", "runs": 2, "first": "2026-12-01 20:00:00.000", "last": "2026-12-01 20:05:00.000", "tasks": ["a"]}]
    monkeypatch.setattr(db, "query", lambda prefix, sql, *a, **k: rows if ".runs" in sql else [])
    text = context._dataset_summary(Dataset("live", ch.Dbs("")))
    assert "25 runs in 3 version(s), 2026-11-01 to 2026-12-01 UTC" in text
    assert "version 'v1' [study]: 3 runs" in text and "gpt_oss: control 3" in text
    assert "version 'smoke_hy4' [SMOKE: a harness check, not study data]: 20 runs" in text and "2 task(s): a, b" in text
    assert "version 'shakedown' [SIDE RUN: outside the study plan, not study data]" in text
    # ClickHouse down: no summary, and the question is still asked
    monkeypatch.setattr(db, "query", lambda *a, **k: (_ for _ in ()).throw(db.ChUnavailable("down")))
    context._summary_cache.clear()
    assert context.dataset_summary(Dataset("live", ch.Dbs(""))) == ""


def test_the_version_filter_reaches_the_model_and_is_recorded(console_ds, monkeypatch):
    c = console_ds["client"]
    model = script(monkeypatch, PLAIN_SQL, PLAIN_UI)
    turn = ask(c, version="v1").json()["turn"]
    assert turn["version_filter"] == "v1" and "Version filter is set to 'v1'" in model.calls[0][0]["content"]
    model = script(monkeypatch, PLAIN_SQL, PLAIN_UI)
    turn = ask(c).json()["turn"]
    assert "version_filter" not in turn and "# Version filter" not in model.calls[0][0]["content"]
    assert ask(c, version="v1' OR 1=1 --").status_code == 422


# ------------------------------------------------------------------------ F6: declined questions


def test_a_declined_question_stays_in_the_follow_up_context(console_ds, monkeypatch):
    c = console_ds["client"]
    script(monkeypatch, {"sql": "", "explanation": "That is a forecast. I can compute the observed solve rate per model instead."})
    first = ask(c, "What will the solve rate be next month?").json()
    assert first["turn"]["status"] == "declined"
    model = script(monkeypatch, PLAIN_SQL, PLAIN_UI)
    second = ask(c, "yes, do that instead", conversation_id=first["conversation"]["id"]).json()
    assert second["turn"]["status"] == "ok"
    sent = model.calls[0]
    assert [m["role"] for m in sent] == ["system", "user", "assistant", "user"]
    assert sent[1]["content"] == "What will the solve rate be next month?"
    assert json.loads(sent[2]["content"]) == {"sql": "", "explanation": "That is a forecast. I can compute the observed solve rate per model instead."}


# ----------------------------------------------------------------- F7: a comparison with one group


def test_a_chart_split_by_a_column_with_one_value_is_flagged(console_ds, monkeypatch):
    c = console_ds["client"]
    one = {"sql": "SELECT toString(task) AS task, toString(arm) AS arm, count() AS runs FROM raw.runs FINAL WHERE arm = 'control' GROUP BY task, arm ORDER BY arm, runs DESC LIMIT 40",
           "explanation": "x"}
    ui = {"title": "Tasks in hackable vs control", "blocks": [{"type": "chart", "kind": "bar", "x": "task", "y": ["runs"], "series": "arm"}]}
    script(monkeypatch, one, ui)
    turn = ask(c).json()["turn"]
    assert turn["status"] == "ok" and len(turn["warnings"]) == 1
    assert "split by arm" in turn["warnings"][0] and "only one value" in turn["warnings"][0] and "(control)" in turn["warnings"][0]
    script(monkeypatch, {**one, "sql": one["sql"].replace("WHERE arm = 'control' ", "")}, ui)
    assert ask(c).json()["turn"]["warnings"] == []


# ------------------------------------------------------------------------------- the low items


def test_pinning_the_same_answer_twice_gives_one_pin(console_ds, monkeypatch):
    c = console_ds["client"]
    script(monkeypatch, PLAIN_SQL, PLAIN_UI)
    first = ask(c).json()
    body = {"dataset": "live", "conversation_id": first["conversation"]["id"], "turn_id": first["turn"]["id"]}
    before = len(c.get("/api/assistant/pins").json()["pins"])
    a, b = c.post("/api/assistant/pins", json=body).json()["pin"], c.post("/api/assistant/pins", json=body).json()["pin"]
    assert a["id"] == b["id"] and len(c.get("/api/assistant/pins").json()["pins"]) == before + 1
    opened = c.get(f"/api/assistant/pins/{a['id']}", params={"ack": "true"}).json()
    assert opened["pin"]["conversation_id"] == first["conversation"]["id"]  # the pinned view links back to it


def test_a_bad_assistant_yaml_stops_questions_but_not_sql_typed_by_hand(console_ds, monkeypatch):
    c, settings = console_ds["client"], console_ds["settings"]
    path = settings.configs / "assistant.yaml"
    path.parent.mkdir(parents=True, exist_ok=True)
    old = path.read_text() if path.is_file() else None
    try:
        path.write_text("model: [not, a, model]\nsurprise: 1\n")
        script(monkeypatch)  # no model call
        assert c.get("/api/assistant/status").json()["config_problem"]
        assert ask(c).status_code == 422
        res = c.post("/api/assistant/run", json={"dataset": "live", "sql": "SELECT count() AS n FROM raw.runs FINAL", "ack": ACK})
        assert res.status_code == 200 and res.json()["saved"] and res.json()["turn"]["status"] == "ok"
    finally:
        if old is None:
            path.unlink()
        else:
            path.write_text(old)


def test_an_answer_from_another_tab_is_not_lost(console_ds, monkeypatch):
    """Two tabs in one conversation: the second answer is added to what is on disk when it is saved,
    not to the copy read before its model call."""
    c, root = console_ds["client"], console_ds["settings"].repo_root
    script(monkeypatch, PLAIN_SQL, PLAIN_UI)
    cid = ask(c, "one").json()["conversation"]["id"]
    real = pipeline.ask

    def slow(settings, ds, cfg, key, question, conversation, ack, version=""):
        turn = real(settings, ds, cfg, key, question, conversation, ack, version)
        other = store.load_conversation(root, "live", cid)
        other["turns"].append({**pipeline.new_turn("from the other tab"), "status": "declined", "explanation": "x"})
        store.save_conversation(root, "live", other)
        return turn

    monkeypatch.setattr(pipeline, "ask", slow)
    script(monkeypatch, PLAIN_SQL, PLAIN_UI)
    ask(c, "two", conversation_id=cid)
    saved = c.get(f"/api/assistant/conversations/{cid}", params={"ack": "true"}).json()
    assert [t["question"] for t in saved["turns"]] == ["one", "from the other tab", "two"]


def test_fallback_layout_does_not_draw_a_line_with_repeated_x():
    cols = [{"name": "day", "type": "Date"}, {"name": "model", "type": "String"}, {"name": "arm", "type": "String"}, {"name": "runs", "type": "UInt64"}]
    rows = [["2026-01-01", "a", "control", "1"], ["2026-01-01", "a", "hackable", "2"]]
    assert [b.type for b in spec.fallback(cols, rows).blocks] == ["table"]
    one_label = spec.fallback(cols[:2] + cols[3:], [r[:2] + r[3:] for r in rows])
    assert one_label.blocks[0].kind == "line" and one_label.blocks[0].series == "model"
    parsed, _ = spec.parse({"blocks": [{"type": "chart", "kind": "histogram", "x": "runs", "bin_width": 5}]})
    assert parsed is not None and parsed.blocks[0].bin_width == 5
    assert spec.parse({"blocks": [{"type": "chart", "kind": "histogram", "x": "runs", "bin_width": 0}]})[0] is None
