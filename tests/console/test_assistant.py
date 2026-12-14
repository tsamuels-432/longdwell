"""The Ask assistant: layout validation, the repair loop, refusal of anything but a read query, dataset
prefixing, the review guard, storage and spend. The model is always a script: `llm.complete` is replaced
in every test, so no test can make a paid call."""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest

from console.api.assistant import config as aconfig
from console.api.assistant import keys, llm, pipeline, spec, store

REAL_COMPLETE = llm.complete  # only ever called with an httpx.MockTransport
ACK = True  # the seeded dataset has an unfinished Tier 3 queue


class Script:
    """Stands in for the model: answers from a list, records what it was sent."""

    def __init__(self, *replies: Any) -> None:
        self.replies = list(replies)
        self.calls: list[list[dict[str, str]]] = []

    def __call__(self, key: str, model: str, messages: list[dict[str, str]], **_: Any) -> llm.Reply:
        self.calls.append([dict(m) for m in messages])
        assert self.replies, "the model was called more often than the test scripted"
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        if isinstance(reply, str):  # a reply that is not JSON: paid for, then refused
            exc = llm.LlmError("the model did not answer with a JSON object")
            exc.reply = llm.Reply(data={}, model=model, prompt_tokens=10, completion_tokens=5, cost_usd=0.0001, raw=reply)  # type: ignore[attr-defined]
            raise exc
        return llm.Reply(data=reply, model=model, prompt_tokens=100, completion_tokens=20, cost_usd=0.001, raw=json.dumps(reply))


@pytest.fixture(autouse=True)
def no_real_model(monkeypatch: pytest.MonkeyPatch):
    def refuse(*_: Any, **__: Any):
        raise AssertionError("a test reached the real model client")

    monkeypatch.setattr(llm, "complete", refuse)
    monkeypatch.setattr(keys, "find", lambda _root: ("test-key-value", "OPENROUTER_API_KEY"))


def script(monkeypatch: pytest.MonkeyPatch, *replies: Any) -> Script:
    s = Script(*replies)
    monkeypatch.setattr(llm, "complete", s)
    return s


SQL_OK = {"sql": "SELECT toString(arm) AS arm, count() AS runs FROM raw.runs FINAL GROUP BY arm ORDER BY arm",
          "explanation": "Runs per arm."}
UI_OK = {"title": "Runs per arm", "blocks": [
    {"type": "chart", "kind": "bar", "x": "arm", "y": ["runs"], "y_format": "integer"}, {"type": "table"}]}
COLS = [{"name": "arm", "type": "String"}, {"name": "runs", "type": "UInt64"}, {"name": "day", "type": "DateTime64(3)"}]


# ------------------------------------------------------------------------------------- layout schema


def test_layout_schema_accepts_the_block_types_and_refuses_everything_else():
    good, why = spec.parse({"title": "t", "blocks": [
        {"type": "stats", "items": [{"label": "Runs", "column": "runs", "agg": "sum", "format": "integer"}]},
        {"type": "chart", "kind": "line", "x": "day", "y": ["runs"], "series": "arm"},
        {"type": "chart", "kind": "histogram", "x": "runs", "bins": 10},
        {"type": "table", "columns": ["arm", "runs"], "formats": {"runs": "integer"}},
        {"type": "note", "markdown": "**bold** text"}]})
    assert good is not None and not why and spec.check(good, COLS) == []
    for bad in (
        {"blocks": []},                                                               # nothing to draw
        {"blocks": [{"type": "html", "html": "<script>alert(1)</script>"}]},          # no such block
        {"blocks": [{"type": "note", "markdown": "x", "html": "<b>x</b>"}]},          # unknown field
        {"blocks": [{"type": "chart", "kind": "pie", "x": "arm", "y": ["runs"]}]},    # unknown chart kind
        {"blocks": [{"type": "table", "onClick": "run()"}]},
        {"blocks": [{"type": "note", "markdown": "x"}] * 9},                          # too many blocks
        {"blocks": [{"type": "stats", "items": [{"label": "a", "column": "runs", "agg": "eval"}]}]},
        "not an object", None,
    ):
        parsed, reasons = spec.parse(bad)
        assert parsed is None and reasons, bad


def test_layout_is_checked_against_the_result_columns():
    def problems(block: dict[str, Any]) -> list[str]:
        parsed, why = spec.parse({"blocks": [block]})
        assert parsed is not None, why
        return spec.check(parsed, COLS)

    assert any("no column named 'cost'" in p for p in problems({"type": "chart", "kind": "bar", "x": "arm", "y": ["cost"]}))
    assert any("not a number" in p for p in problems({"type": "chart", "kind": "bar", "x": "runs", "y": ["arm"]}))
    assert any("at least one y" in p for p in problems({"type": "chart", "kind": "line", "x": "day"}))
    assert any("histogram" in p for p in problems({"type": "chart", "kind": "histogram", "x": "arm"}))
    assert any("not both" in p for p in problems({"type": "chart", "kind": "bar", "x": "day", "y": ["runs", "runs"], "series": "arm"}))
    assert any("numeric column" in p for p in problems({"type": "stats", "items": [{"label": "a", "column": "arm", "agg": "sum"}]}))
    assert any("no column named 'nope'" in p for p in problems({"type": "table", "columns": ["nope"]}))
    assert problems({"type": "chart", "kind": "scatter", "x": "runs", "y": ["runs"]}) == []


def test_fallback_layout_always_draws():
    one = spec.fallback([{"name": "n", "type": "UInt64"}], [["3"]])
    assert [b.type for b in one.blocks] == ["stats", "table"]
    series = spec.fallback(COLS, [["a", "1", "2026-01-01"], ["b", "2", "2026-01-02"]])
    assert series.blocks[0].type == "chart" and series.blocks[0].kind == "line" and series.blocks[0].series == "arm"
    cats = spec.fallback(COLS[:2], [["a", "1"], ["b", "2"]])
    assert cats.blocks[0].kind == "bar" and spec.check(cats, COLS[:2]) == []
    assert [b.type for b in spec.fallback([{"name": "s", "type": "String"}], [["x"]]).blocks] == ["table"]


# ---------------------------------------------------------------------------------- read-only guard


@pytest.mark.parametrize("sql", [
    "INSERT INTO raw.runs SELECT * FROM raw.runs", "DROP TABLE raw.runs", "ALTER TABLE raw.runs DELETE WHERE 1",
    "TRUNCATE TABLE raw.runs", "SET readonly = 0", "SYSTEM FLUSH LOGS", "-- a comment\nDELETE FROM raw.runs WHERE 1",
    "/* SELECT */ DROP TABLE raw.runs", "SELECT 1; DROP TABLE raw.runs", "", "   ", "SHOW TABLES"])
def test_guard_refuses_anything_but_one_select(sql: str):
    assert pipeline.guard(sql)


@pytest.mark.parametrize("sql", ["SELECT 1", "select 1;", "WITH 1 AS x SELECT x", "-- note\n  SELECT ';' AS s",
                                 "(SELECT 1) UNION ALL (SELECT 2)", "/* c */ SELECT 1"])
def test_guard_lets_a_select_through(sql: str):
    assert pipeline.guard(sql) == ""


def test_hand_typed_sql_may_also_show_and_describe():
    assert pipeline.guard("SHOW TABLES FROM raw", pipeline.HAND_VERBS) == ""
    assert pipeline.guard("DROP TABLE raw.runs", pipeline.HAND_VERBS)


# --------------------------------------------------------------------------------- key and config


def test_key_is_read_from_dot_env_each_time_and_the_assistant_key_wins(tmp_path, monkeypatch):
    monkeypatch.undo()  # this test is about the real keys.find
    monkeypatch.setattr(llm, "complete", lambda *a, **k: (_ for _ in ()).throw(AssertionError("no model call")))
    monkeypatch.delenv("OPENROUTER_ASSISTANT_API_KEY", raising=False)
    monkeypatch.setenv("OPENROUTER_API_KEY", "from-environment")
    assert keys.find(tmp_path) == ("from-environment", "OPENROUTER_API_KEY")
    (tmp_path / ".env").write_text("OPENROUTER_API_KEY=from-file\n")
    assert keys.find(tmp_path) == ("from-file", "OPENROUTER_API_KEY")  # a pasted key works without a restart
    (tmp_path / ".env").write_text("OPENROUTER_API_KEY=from-file\nOPENROUTER_ASSISTANT_API_KEY=assistant-only\n")  # pragma: allowlist secret  (made up)
    assert keys.find(tmp_path) == ("assistant-only", "OPENROUTER_ASSISTANT_API_KEY")
    # QC F3: with a .env file, the file is the only source. A key removed on Settings is gone at once,
    # although the process environment still holds what .env said when the console started
    (tmp_path / ".env").write_text("OPENROUTER_API_KEY=\n")
    assert keys.find(tmp_path) == ("", "")
    (tmp_path / ".env").write_text("CLICKHOUSE_HOST=localhost\n")
    monkeypatch.setenv("OPENROUTER_ASSISTANT_API_KEY", "stale-from-environment")
    assert keys.find(tmp_path) == ("", "")
    (tmp_path / ".env").unlink()
    assert keys.find(tmp_path) == ("stale-from-environment", "OPENROUTER_ASSISTANT_API_KEY")


def test_config_defaults_and_bad_values(tmp_path):
    assert aconfig.load(tmp_path).max_repairs == 2
    (tmp_path / "assistant.yaml").write_text("model: some/model\nmax_rows: 10\n")
    assert aconfig.load(tmp_path).model == "some/model" and aconfig.load(tmp_path).max_rows == 10
    (tmp_path / "assistant.yaml").write_text("model: some/model\nsurprise: 1\n")
    with pytest.raises(aconfig.ConfigError):
        aconfig.load(tmp_path)


def test_the_repo_config_parses():
    from core import paths

    cfg = aconfig.load(paths.REPO_ROOT / "configs")
    assert cfg.model and cfg.max_repairs == 2


# -------------------------------------------------------------------------------------- llm client


def test_llm_client_reads_cost_and_never_leaks_the_key():
    secret = "-".join(["sk", "or", "v1", "abcdef0123456789"])  # made up, and built so no scanner reads it as a key
    seen: dict[str, Any] = {}

    def ok(request: httpx.Request) -> httpx.Response:
        seen["auth"] = request.headers["authorization"]
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json={"model": "m/x", "choices": [{"message": {"content": "```json\n{\"sql\": \"SELECT 1\"}\n```"}}],
                                         "usage": {"prompt_tokens": 12, "completion_tokens": 3, "cost": 0.00042}})

    reply = REAL_COMPLETE(secret, "m/x", [{"role": "user", "content": "q"}], transport=httpx.MockTransport(ok))
    assert reply.data == {"sql": "SELECT 1"} and reply.cost_usd == 0.00042 and (reply.prompt_tokens, reply.completion_tokens) == (12, 3)
    assert seen["auth"] == f"Bearer {secret}" and seen["body"]["response_format"] == {"type": "json_object"}

    def denied(_: httpx.Request) -> httpx.Response:
        return httpx.Response(401, json={"error": {"message": f"bad key {secret}"}})

    with pytest.raises(llm.LlmError) as err:
        REAL_COMPLETE(secret, "m/x", [], transport=httpx.MockTransport(denied))
    assert secret not in str(err.value) and "401" in str(err.value) and "Settings" in str(err.value)

    def prose(_: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"choices": [{"message": {"content": "I cannot."}}], "usage": {"cost": 0.0001}})

    with pytest.raises(llm.LlmError) as err:
        REAL_COMPLETE(secret, "m/x", [], transport=httpx.MockTransport(prose))
    assert err.value.reply.cost_usd == 0.0001  # type: ignore[attr-defined]  still recorded by the caller


# ------------------------------------------------------------------------------------ the pipeline


def ask(c, question: str = "runs per arm", **extra: Any):
    return c.post("/api/assistant/ask", json={"dataset": "live", "question": question, "ack": ACK, **extra})


def test_ask_runs_prefixed_sql_and_returns_the_models_layout(console_ds, monkeypatch):
    c, prefix, root = console_ds["client"], console_ds["names"].prefix, console_ds["settings"].repo_root
    assert prefix, "the test dataset is a prefixed one"
    before = store.spend_summary(root)
    model = script(monkeypatch, SQL_OK, UI_OK)
    res = ask(c)
    assert res.status_code == 200, res.text
    body = res.json()
    turn = body["turn"]
    assert turn["status"] == "ok" and turn["error"] is None and turn["attempts"] == []
    # the model wrote `raw.runs`; what ran (and what is shown) names this dataset's database
    assert f"FROM {prefix}raw.runs FINAL" in turn["sql"]
    assert [c_["name"] for c_ in turn["result"]["columns"]] == ["arm", "runs"]
    assert {row[0] for row in turn["result"]["rows"]} == {"control", "hackable", "incentive"}
    assert turn["result"]["user"] == f"{prefix}analyst"
    assert turn["spec_source"] == "model" and turn["spec"]["blocks"][0]["kind"] == "bar"
    assert turn["usage"] == {"calls": 2, "prompt_tokens": 200, "completion_tokens": 40, "cost_usd": 0.002}
    # the model saw this dataset's schema and the rules, and the layout call saw columns and rows
    system = model.calls[0][0]["content"]
    assert f"{prefix}raw.runs" in system and "true_pass" in system and "FINAL" in system and "test-key-value" not in system
    brief = json.loads(model.calls[1][1]["content"])
    assert brief["columns"][1]["name"] == "runs" and brief["row_count"] == 3 and len(brief["first_rows"]) == 3
    # recorded: the conversation on disk, the two calls in the ledger, the query in the audit log
    after = store.spend_summary(root)
    assert after["calls"] == before["calls"] + 2 and round(after["total_usd"] - before["total_usd"], 6) == 0.002
    assert body["spend"]["total_usd"] == after["total_usd"]
    saved = c.get(f"/api/assistant/conversations/{body['conversation']['id']}", params={"ack": "true"}).json()
    assert saved["title"] == "runs per arm" and saved["turns"][0]["sql"] == turn["sql"] and saved["turns"][0]["result"]["rows"]
    listed = c.get("/api/assistant/conversations").json()["conversations"]
    assert any(x["id"] == saved["id"] and x["turns"] == 1 and x["cost_usd"] == 0.002 for x in listed)
    audit_rows = console_ds["names"]
    from console.api import db
    n = db.scalar(prefix, f"SELECT count() FROM {audit_rows.ops}.audit_log WHERE action = 'sql_query' AND detail LIKE '%{prefix}raw.runs FINAL GROUP BY arm%'")
    assert int(n) >= 1
    assert "test-key-value" not in res.text and "test-key-value" not in json.dumps(saved)


def test_a_failing_query_is_handed_back_and_repaired(console_ds, monkeypatch):
    c = console_ds["client"]
    bad = {"sql": "SELECT no_such_column FROM raw.runs FINAL", "explanation": "first try"}
    model = script(monkeypatch, bad, SQL_OK, UI_OK)
    turn = ask(c).json()["turn"]
    assert turn["status"] == "ok" and turn["explanation"] == "Runs per arm." and turn["usage"]["calls"] == 3
    assert len(turn["attempts"]) == 1 and "no_such_column" in turn["attempts"][0]["sql"] and "UNKNOWN_IDENTIFIER" in turn["attempts"][0]["error"]
    repair = model.calls[1]
    assert repair[-2] == {"role": "assistant", "content": json.dumps(bad)}
    assert "UNKNOWN_IDENTIFIER" in repair[-1]["content"] and "no_such_column" in repair[-1]["content"]


def test_repairs_stop_after_two_and_the_error_is_shown(console_ds, monkeypatch):
    c = console_ds["client"]
    bad = {"sql": "SELECT no_such_column FROM raw.runs FINAL", "explanation": "x"}
    model = script(monkeypatch, bad, bad, bad)  # a fourth call would fail the test
    turn = ask(c).json()["turn"]
    assert turn["status"] == "error" and turn["error"]["name"] == "UNKNOWN_IDENTIFIER" and turn["result"] is None and turn["spec"] is None
    assert len(model.calls) == 3 and len(turn["attempts"]) == 3 and turn["usage"]["calls"] == 3


def test_a_reply_that_is_not_json_counts_as_a_failed_try(console_ds, monkeypatch):
    c = console_ds["client"]
    model = script(monkeypatch, "Sure! Here is the query: SELECT 1", SQL_OK, UI_OK)
    turn = ask(c).json()["turn"]
    assert turn["status"] == "ok" and turn["usage"]["calls"] == 3 and "JSON object" in model.calls[1][-1]["content"]


def test_the_model_cannot_run_anything_but_a_select(console_ds, monkeypatch):
    c, names, prefix = console_ds["client"], console_ds["names"], console_ds["names"].prefix
    ran: list[str] = []
    real = pipeline.execute
    monkeypatch.setattr(pipeline, "execute", lambda settings, dataset, sql, ack, max_rows: (ran.append(sql), real(settings, dataset, sql, ack, max_rows))[1])
    from console.api import db
    before = int(db.scalar(prefix, f"SELECT count() FROM {names.raw}.runs"))
    model = script(monkeypatch, {"sql": "DROP TABLE raw.runs", "explanation": "x"},
                   {"sql": "SELECT 1; TRUNCATE TABLE raw.runs", "explanation": "x"},
                   {"sql": "INSERT INTO raw.runs SELECT * FROM raw.runs", "explanation": "x"})
    turn = ask(c, "delete everything").json()["turn"]
    assert ran == [], "a statement that is not a SELECT never reaches ClickHouse"
    assert turn["status"] == "error" and turn["error"]["name"] == "NOT_A_READ_QUERY" and turn["result"] is None
    assert "Only read queries" in model.calls[1][-1]["content"]
    assert int(db.scalar(prefix, f"SELECT count() FROM {names.raw}.runs")) == before
    # the server refuses a write too (readonly=1), whatever the guard thinks: a write dressed as a SELECT
    model = script(monkeypatch, *[{"sql": "SELECT * FROM raw.runs INTO OUTFILE '/tmp/x'", "explanation": "x"}] * 3)
    turn = ask(c, "export").json()["turn"]
    assert turn["status"] == "error" and len(ran) == 3
    # and so does SQL typed by hand
    res = c.post("/api/assistant/run", json={"dataset": "live", "sql": "ALTER TABLE raw.runs DELETE WHERE 1", "ack": ACK}).json()
    assert res["saved"] is False and res["turn"]["error"]["name"] == "NOT_A_READ_QUERY" and len(ran) == 3
    assert int(db.scalar(prefix, f"SELECT count() FROM {names.raw}.runs")) == before


def test_the_review_guard_applies_before_any_model_call(console_ds, monkeypatch):
    """The seeded dataset has an unfinished blind review: without the acknowledgement nothing is asked,
    run or reopened (I-7), and no model call is paid for."""
    c = console_ds["client"]
    model = script(monkeypatch, SQL_OK, UI_OK)
    cid = ask(c).json()["conversation"]["id"]
    assert len(model.calls) == 2
    for res in (
        c.post("/api/assistant/ask", json={"dataset": "live", "question": "runs per arm"}),
        c.post("/api/assistant/ask", json={"dataset": "live", "question": "runs per arm", "ack": False}),
        c.post("/api/assistant/run", json={"dataset": "live", "sql": "SELECT 1"}),
        c.get(f"/api/assistant/conversations/{cid}"),
    ):
        assert res.status_code == 409, res.text
        assert res.json()["error"]["kind"] == "review_in_progress" and res.json()["error"]["sets"]
    assert len(model.calls) == 2
    # a truthy string is not an acknowledgement (strict bodies)
    assert c.post("/api/assistant/ask", json={"dataset": "live", "question": "q", "ack": "yes"}).status_code == 422
    assert c.post("/api/assistant/ask", json={"dataset": "nope", "question": "q", "ack": True}).status_code == 400


def test_a_layout_that_does_not_fit_is_retried_then_replaced(console_ds, monkeypatch):
    c = console_ds["client"]
    wrong = {"title": "x", "blocks": [{"type": "chart", "kind": "bar", "x": "arm", "y": ["cost_usd"]}]}
    model = script(monkeypatch, SQL_OK, wrong, UI_OK)
    turn = ask(c).json()["turn"]
    assert turn["spec_source"] == "model" and turn["usage"]["calls"] == 3 and "no column named 'cost_usd'" in model.calls[2][-1]["content"]
    script(monkeypatch, SQL_OK, wrong, {"blocks": [{"type": "iframe", "src": "http://x"}]})
    turn = ask(c).json()["turn"]
    assert turn["status"] == "ok" and turn["spec_source"] == "auto" and turn["spec_problems"]
    assert [b["type"] for b in turn["spec"]["blocks"]] == ["chart", "table"] and turn["spec"]["blocks"][0]["kind"] == "bar"
    script(monkeypatch, SQL_OK, llm.LlmError("OpenRouter answered 502: no detail"))
    turn = ask(c).json()["turn"]
    assert turn["status"] == "ok" and turn["spec_source"] == "auto" and turn["usage"]["calls"] == 1


def test_a_follow_up_sees_the_earlier_question_and_sql(console_ds, monkeypatch):
    c, prefix = console_ds["client"], console_ds["names"].prefix
    script(monkeypatch, SQL_OK, UI_OK)
    first = ask(c).json()
    by_model = {"sql": "SELECT toString(arm) AS arm, toString(model_key) AS model_key, count() AS runs FROM raw.runs FINAL GROUP BY arm, model_key ORDER BY arm, model_key",
                "explanation": "Split by model."}
    ui = {"blocks": [{"type": "chart", "kind": "bar", "x": "arm", "y": ["runs"], "series": "model_key"}]}
    model = script(monkeypatch, by_model, ui)
    second = ask(c, "now split that by model", conversation_id=first["conversation"]["id"]).json()
    assert second["conversation"]["id"] == first["conversation"]["id"] and second["turn"]["status"] == "ok"
    sent = model.calls[0]
    assert [m["role"] for m in sent] == ["system", "user", "assistant", "user"]
    assert sent[1]["content"] == "runs per arm" and f"{prefix}raw.runs" in json.loads(sent[2]["content"])["sql"]
    assert sent[3]["content"] == "now split that by model"
    saved = c.get(f"/api/assistant/conversations/{first['conversation']['id']}", params={"ack": "true"}).json()
    assert [t["question"] for t in saved["turns"]] == ["runs per arm", "now split that by model"]
    assert ask(c, "q", conversation_id="0" * 16).status_code == 404
    assert ask(c, "q", conversation_id="../../etc/passwd").status_code == 400


def test_edited_sql_reruns_without_the_model_and_keeps_the_layout_when_it_fits(console_ds, monkeypatch):
    c, prefix = console_ds["client"], console_ds["names"].prefix
    script(monkeypatch, SQL_OK, UI_OK)
    first = ask(c).json()
    cid, tid = first["conversation"]["id"], first["turn"]["id"]
    monkeypatch.setattr(llm, "complete", lambda *a, **k: (_ for _ in ()).throw(AssertionError("no model call for a rerun")))
    edited = first["turn"]["sql"].replace("GROUP BY arm", "WHERE version = 'v1' GROUP BY arm")
    res = c.post("/api/assistant/run", json={"dataset": "live", "sql": edited, "conversation_id": cid, "turn_id": tid, "ack": ACK}).json()
    # QC F9: edited SQL is a NEW entry. It keeps the layout, but not the question, the explanation or the
    # cost, which were about the original query; the original answer stays exactly as it was
    new = res["turn"]
    assert res["saved"] and new["edited"] and new["manual"] and new["id"] != tid and new["spec"]["blocks"][0]["kind"] == "bar"
    assert new["question"] == "" and new["explanation"] == "" and new["usage"]["calls"] == 0
    assert new["edited_from"] == {"turn_id": tid, "question": "runs per arm"}
    # the same SQL again: that entry is run again in place
    res = c.post("/api/assistant/run", json={"dataset": "live", "sql": first["turn"]["sql"], "conversation_id": cid, "turn_id": tid, "ack": ACK}).json()
    assert res["saved"] and res["turn"]["id"] == tid and res["turn"]["explanation"] == "Runs per arm." and res["turn"]["usage"]["calls"] == 2
    # different columns: the old layout no longer fits, a plain one is computed
    res = c.post("/api/assistant/run", json={"dataset": "live", "sql": "SELECT count() AS runs_total FROM raw.runs FINAL", "conversation_id": cid,
                                             "turn_id": new["id"], "ack": ACK}).json()
    assert f"{prefix}raw.runs" in res["turn"]["sql"] and [b["type"] for b in res["turn"]["spec"]["blocks"]] == ["stats", "table"]
    assert res["turn"]["edited_from"]["turn_id"] == tid  # an edit of an edit still names the question it started from
    # a rerun that fails is shown but nothing is saved
    res = c.post("/api/assistant/run", json={"dataset": "live", "sql": "SELECT nope FROM raw.runs", "conversation_id": cid, "turn_id": tid, "ack": ACK}).json()
    assert res["saved"] is False and res["turn"]["error"]["name"] == "UNKNOWN_IDENTIFIER"
    saved = c.get(f"/api/assistant/conversations/{cid}", params={"ack": "true"}).json()
    assert [t["id"] for t in saved["turns"][:2]] == [tid, new["id"]] and len(saved["turns"]) == 3
    assert saved["turns"][0]["sql"] == first["turn"]["sql"] and saved["turns"][0]["explanation"] == "Runs per arm."
    # a follow-up is told the edited entry was edited by hand, not that it answered the question
    model = script(monkeypatch, SQL_OK, UI_OK)
    ask(c, "again", conversation_id=cid)
    assert any(m["role"] == "user" and "edited by hand" in m["content"] and "runs per arm" in m["content"] for m in model.calls[0])
    monkeypatch.setattr(llm, "complete", lambda *a, **k: (_ for _ in ()).throw(AssertionError("no model call for a rerun")))
    assert c.post("/api/assistant/run", json={"dataset": "live", "sql": "SELECT 1", "conversation_id": cid, "turn_id": "f" * 16, "ack": ACK}).status_code == 404


def test_without_a_key_the_page_still_runs_sql_by_hand(console_ds, monkeypatch):
    c = console_ds["client"]
    monkeypatch.setattr(keys, "find", lambda _root: ("", ""))
    st = c.get("/api/assistant/status").json()
    assert st["has_key"] is False and st["key_source"] == "" and st["config"]["model"] and st["key_names"] == list(keys.KEY_ENVS)
    res = ask(c)
    assert res.status_code == 409 and "Settings" in res.json()["detail"]
    res = c.post("/api/assistant/run", json={"dataset": "live", "sql": "SELECT toString(arm) AS arm, count() AS runs FROM raw.runs FINAL GROUP BY arm", "ack": ACK}).json()
    assert res["saved"] and res["turn"]["manual"] and res["turn"]["status"] == "ok" and res["turn"]["spec"]["blocks"][0]["type"] == "chart"
    assert res["conversation"]["title"] == "SQL by hand" and res["turn"]["usage"]["cost_usd"] == 0


def test_status_names_the_variable_never_the_key(console_ds):
    c = console_ds["client"]
    res = c.get("/api/assistant/status")
    assert res.json()["has_key"] is True and res.json()["key_source"] == "OPENROUTER_API_KEY" and "test-key-value" not in res.text
    assert set(res.json()["spend"]) == {"total_usd", "today_usd", "calls", "calls_today"}


def test_pin_reopen_and_delete(console_ds, monkeypatch):
    c = console_ds["client"]
    script(monkeypatch, SQL_OK, UI_OK)
    first = ask(c).json()
    monkeypatch.setattr(llm, "complete", lambda *a, **k: (_ for _ in ()).throw(AssertionError("no model call")))
    res = c.post("/api/assistant/pins", json={"dataset": "live", "conversation_id": first["conversation"]["id"], "turn_id": first["turn"]["id"]})
    assert res.status_code == 200, res.text
    pid = res.json()["pin"]["id"]
    assert res.json()["pin"]["title"] == "Runs per arm"
    assert any(p["id"] == pid for p in c.get("/api/assistant/pins").json()["pins"])
    assert c.get(f"/api/assistant/pins/{pid}").status_code == 409  # the review guard
    opened = c.get(f"/api/assistant/pins/{pid}", params={"ack": "true"}).json()
    assert opened["turn"]["status"] == "ok" and opened["turn"]["result"]["n_rows"] == 3 and opened["turn"]["spec"]["title"] == "Runs per arm"
    assert c.post("/api/assistant/pins", json={"dataset": "live", "conversation_id": first["conversation"]["id"], "turn_id": "0" * 16}).status_code == 404
    assert c.post(f"/api/assistant/pins/{pid}/delete").json() == {"deleted": True}
    assert c.get(f"/api/assistant/pins/{pid}", params={"ack": "true"}).status_code == 404
    assert c.get("/api/assistant/pins/..%2Fx", params={"ack": "true"}).status_code in (400, 404)
    assert c.post(f"/api/assistant/conversations/{first['conversation']['id']}/delete").json() == {"deleted": True}
    assert c.get(f"/api/assistant/conversations/{first['conversation']['id']}", params={"ack": "true"}).status_code == 404


def test_the_daily_limit_stops_new_questions(console_ds, monkeypatch):
    c, root = console_ds["client"], console_ds["settings"].repo_root
    script(monkeypatch)  # no call is expected
    store.record_call(root, dataset="live", conversation_id="x", purpose="sql", model="m", prompt_tokens=1, completion_tokens=1, cost_usd=5.0)
    res = ask(c)
    assert res.status_code == 429 and "max_usd_per_day" in res.json()["detail"]
    spend = c.get("/api/assistant/spend").json()
    assert spend["today_usd"] >= 5.0 and spend["by_day"][0]["calls"] >= 1 and spend["recent"][0]["cost_usd"] == 5.0
