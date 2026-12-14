"""A question becomes SQL, a result and a layout.

    1. the model writes {sql, explanation} from the schema context (and the conversation so far)
    2. the SQL runs through `console.api.routers.sql.post_query`: the SQL window's own route function,
       as `analyst`, with readonly=1, its limits, its review acknowledgement guard and its audit row.
       Before that, `guard` refuses anything that is not a single SELECT without running it
    3. a failure is handed back to the model to repair, at most `max_repairs` times. A reply cut off
       at max_tokens is never parsed: the model is asked once more for a shorter one, and after that
       the turn says the answer was too long
    4. the model lays the result out as a `spec.UiSpec`; a layout that does not validate against the
       result's columns is retried once and then replaced by `spec.fallback`
    5. rates the layout declares (k out of n) get their Wilson 95% interval from the console
       (`spec.apply_intervals`, i.e. `analysis.stats.wilson`): the model never does that arithmetic,
       and SQL that tries to is handed back

Every model call's tokens and cost are written to the ledger (`store.record_call`) as it returns.
"""

from __future__ import annotations

import json
import re
from typing import Any

from console.api.assistant import context, llm, spec, store
from console.api.assistant.config import AssistantConfig
from console.api.deps import Dataset
from console.api.routers import sql as sqlrouter
from console.api.settings import ConsoleSettings
from core import ch

_LEADING = re.compile(r"^(?:\s+|--[^\n]*(?:\n|$)|/\*.*?\*/|\()+", re.S)
MODEL_VERBS = ("SELECT", "WITH")
HAND_VERBS = ("SELECT", "WITH", "SHOW", "DESCRIBE", "DESC", "EXPLAIN", "EXISTS")
MAX_CELL_CHARS = 160


def guard(sql: str, verbs: tuple[str, ...] = MODEL_VERBS) -> str:
    """Why this text is not run ('' when it may be). One statement, starting with a reading verb.

    This is a courtesy check that saves a round trip and gives a plain message; what actually
    prevents a write is ClickHouse `readonly=1` on the connection (run_readonly)."""
    text = sql.strip().rstrip(";").strip()
    if not text:
        return "There is no SQL to run."
    if len(ch.split_statements(text)) > 1:
        return "Only one statement can be run at a time."
    body = _LEADING.sub("", text)
    m = re.match(r"[A-Za-z]+", body)
    verb = m.group(0).upper() if m else ""
    if verb not in verbs:
        return (f"Only read queries run here ({', '.join(verbs)}); this one starts with {verb or 'something else'}. "
                "Nothing was run.")
    return ""


def execute(settings: ConsoleSettings, dataset: str, sql: str, ack: bool, max_rows: int) -> dict[str, Any]:
    """Run through the SQL window's route function: same role, limits, guards and audit row."""
    body = sqlrouter.SqlRequest(sql=sql, role="analyst", dataset=dataset, max_rows=min(max_rows, sqlrouter.MAX_RESULT_ROWS), ack=ack)
    return sqlrouter.post_query(body, settings)


def _error(result: dict[str, Any]) -> dict[str, Any]:
    err = result.get("error") or {}
    return {"name": err.get("name") or "ERROR", "code": err.get("code"), "message": str(err.get("message") or "The query failed.")[:3000]}


def _result_view(result: dict[str, Any]) -> dict[str, Any]:
    return {"columns": result.get("columns", []), "rows": result.get("rows", []), "n_rows": result.get("n_rows", 0),
            "truncated": bool(result.get("truncated")), "stats": result.get("stats"), "wall_ms": result.get("wall_ms"),
            "user": result.get("user"), "marker": result.get("marker")}


def _cell(value: Any) -> Any:
    if isinstance(value, str) and len(value) > MAX_CELL_CHARS:
        return value[:MAX_CELL_CHARS] + "…"
    if isinstance(value, list | dict):
        text = json.dumps(value, ensure_ascii=False)
        return text if len(text) <= MAX_CELL_CHARS else text[:MAX_CELL_CHARS] + "…"
    return value


class Usage:
    def __init__(self, settings: ConsoleSettings, dataset: str, conversation_id: str) -> None:
        self.settings, self.dataset, self.conversation_id = settings, dataset, conversation_id
        self.calls = self.prompt_tokens = self.completion_tokens = 0
        self.cost_usd = 0.0
        self.model = ""

    def add(self, reply: llm.Reply, purpose: str) -> None:
        self.calls += 1
        self.prompt_tokens += reply.prompt_tokens
        self.completion_tokens += reply.completion_tokens
        self.cost_usd = round(self.cost_usd + reply.cost_usd, 8)
        self.model = reply.model or self.model
        store.record_call(self.settings.repo_root, dataset=self.dataset, conversation_id=self.conversation_id, purpose=purpose,
                          model=reply.model, prompt_tokens=reply.prompt_tokens, completion_tokens=reply.completion_tokens,
                          cost_usd=reply.cost_usd)

    def as_dict(self) -> dict[str, Any]:
        return {"calls": self.calls, "prompt_tokens": self.prompt_tokens, "completion_tokens": self.completion_tokens,
                "cost_usd": self.cost_usd}


def _call(key: str, cfg: AssistantConfig, messages: list[dict[str, str]], usage: Usage, purpose: str) -> llm.Reply:
    try:
        reply = llm.complete(key, cfg.model, messages, temperature=cfg.temperature, max_tokens=cfg.max_tokens)
    except llm.LlmError as exc:
        partial = getattr(exc, "reply", None)
        if isinstance(partial, llm.Reply):
            usage.add(partial, purpose)  # a reply that was not JSON was still paid for
        raise
    usage.add(reply, purpose)
    return reply


TERSE = ("Your reply was cut off because it was too long. Answer again with the JSON object only, much shorter: "
         "no comments, no repetition, at most two sentences of text.")


def history_messages(turns: list[dict[str, Any]], limit: int) -> list[dict[str, str]]:
    """The conversation so far as the model sees it: answered questions with their SQL, and questions
    it declined with what it said instead (a follow-up such as "yes, do that" refers to those)."""
    out: list[dict[str, str]] = []
    kept = [t for t in turns if t.get("sql") or (t.get("status") == "declined" and t.get("explanation"))]
    for turn in kept[-limit:] if limit else []:
        origin = (turn.get("edited_from") or {}).get("question")
        asked = turn.get("question") or (f"(SQL edited by hand, starting from the answer to: {origin})" if origin else "(a query typed by hand)")
        out.append({"role": "user", "content": asked})
        out.append({"role": "assistant", "content": json.dumps({"sql": turn.get("sql") or "", "explanation": turn.get("explanation", "")})})
    return out


def draw(layout_spec: spec.UiSpec, view: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
    """(the result with the layout's interval columns added, why the layout cannot be drawn over it)."""
    drawn, problems = spec.apply_intervals(layout_spec, view)
    return drawn, problems + spec.check(layout_spec, drawn["columns"])


def layout(key: str, cfg: AssistantConfig, usage: Usage, question: str, sql: str, result: dict[str, Any],
           about: dict[str, str] | None = None) -> tuple[spec.UiSpec, str, list[str], dict[str, Any]]:
    """(layout, 'model' | 'auto', problems the model's layouts had, the result as drawn)."""
    columns, rows = result.get("columns", []), result.get("rows", [])
    brief = {"question": question, **(about or {}), "sql": sql, "columns": columns, "row_count": result.get("n_rows", 0),
             "first_rows": [[_cell(v) for v in row] for row in rows[: cfg.sample_rows]]}
    messages = [{"role": "system", "content": context.UI_PROMPT}, {"role": "user", "content": json.dumps(brief, ensure_ascii=False)}]
    problems: list[str] = []
    for attempt in range(2):
        try:
            reply = _call(key, cfg, messages, usage, "layout" if attempt == 0 else "layout_repair")
        except llm.Truncated as exc:
            problems.append(str(exc))
            messages.append({"role": "user", "content": TERSE})
            continue
        except llm.LlmError as exc:
            problems.append(str(exc))
            break
        parsed, why = spec.parse(reply.data)
        if parsed is not None:
            drawn, why = draw(parsed, result)
            if not why:
                return parsed, "model", problems, drawn
        problems.extend(why)
        messages += [{"role": "assistant", "content": reply.raw},
                     {"role": "user", "content": "That layout cannot be drawn:\n- " + "\n- ".join(why[:10]) + "\nAnswer again with corrected JSON."}]
    plain = spec.fallback(columns, rows, question)
    return plain, "auto", problems, draw(plain, result)[0]


def new_turn(question: str, manual: bool = False) -> dict[str, Any]:
    return {"id": store.new_id(), "at": store.now(), "question": question, "manual": manual, "status": "error", "sql": "",
            "explanation": "", "error": None, "attempts": [], "spec": None, "spec_source": "", "result": None,
            "usage": {"calls": 0, "prompt_tokens": 0, "completion_tokens": 0, "cost_usd": 0.0}, "model": ""}


def too_long(cfg: AssistantConfig) -> dict[str, Any]:
    return {"name": "ANSWER_TOO_LONG", "code": None,
            "message": f"The answer was too long: the model's reply was cut off twice at the limit of {cfg.max_tokens} tokens per reply. "
                       "Ask a narrower question (one comparison at a time), or raise max_tokens on the Config page "
                       "(Assistant; configs/assistant.yaml)."}


def ask(settings: ConsoleSettings, ds: Dataset, cfg: AssistantConfig, key: str, question: str,
        conversation: dict[str, Any], ack: bool, version: str = "") -> dict[str, Any]:
    """Answer one question inside `conversation`. Returns the new turn (not yet appended)."""
    usage = Usage(settings, ds.name, conversation["id"])
    turn = new_turn(question)
    if version:
        turn["version_filter"] = version
    messages = [{"role": "system", "content": context.system_prompt(settings, ds, version)},
                *history_messages(conversation["turns"], cfg.history_turns), {"role": "user", "content": question}]
    result: dict[str, Any] | None = None
    attempt, cut_once, join_checked = 0, False, False
    while attempt <= cfg.max_repairs:
        purpose = "sql_shorter" if cut_once and attempt == 0 else "sql" if attempt == 0 else "sql_repair"
        try:
            reply = _call(key, cfg, messages, usage, purpose)
        except llm.Truncated:
            # a reply cut off at max_tokens is not "bad JSON": ask once for a shorter one, outside the repair budget
            if cut_once:
                turn["error"] = too_long(cfg)
                break
            cut_once = True
            messages.append({"role": "user", "content": TERSE})
            continue
        except llm.LlmError as exc:
            partial = getattr(exc, "reply", None)
            if not isinstance(partial, llm.Reply):
                turn["error"] = {"name": "MODEL", "code": None, "message": str(exc)}
                break
            problem, raw, sql = "Your reply was not a JSON object. Answer with the JSON object only.", partial.raw, ""
        else:
            raw = reply.raw or json.dumps(reply.data)
            sql = reply.data.get("sql") if isinstance(reply.data.get("sql"), str) else ""
            sql = ch.qualify(sql.strip().rstrip(";").strip(), ds.prefix)
            turn["explanation"] = str(reply.data.get("explanation") or "")[:1500]
            if not sql:
                turn["status"] = "declined"
                break
            turn["sql"] = sql
            problem = guard(sql)
            if not problem and (problem := context.stats_problem(sql)):
                turn["error"] = {"name": "STATISTICS_IN_SQL", "code": None, "message": problem}
            elif not problem and not join_checked and (problem := context.join_null_problem(sql)):
                join_checked = True  # advice, given once: the model may answer that the column really is Nullable
                turn["error"] = {"name": "JOIN_NULL_TEST", "code": None, "message": problem}
            elif not problem:
                result = execute(settings, ds.name, sql, ack, cfg.max_rows)
                if result.get("ok"):
                    break
                err = _error(result)
                problem = f"{err['name']}: {err['message']}"
                if err["name"] == "UNREACHABLE":
                    turn["error"] = err
                    result = None
                    break
                turn["error"] = err
            else:
                turn["error"] = {"name": "NOT_A_READ_QUERY", "code": None, "message": problem}
            result = None
        turn["attempts"].append({"sql": sql, "error": problem})
        messages += [{"role": "assistant", "content": raw},
                     {"role": "user", "content": f"That did not work.\n{problem[:2500]}\nAnswer again with corrected JSON."}]
        attempt += 1
    if result is not None and result.get("ok"):
        turn["status"], turn["error"] = "ok", None
        layout_spec, source, problems, drawn = layout(key, cfg, usage, question, turn["sql"], _result_view(result),
                                                      {"dataset_holds": context.KIND_NOTE[ds.kind], "explanation": turn["explanation"]})
        turn["result"] = drawn
        turn["spec"], turn["spec_source"] = layout_spec.model_dump(), source
        turn["warnings"] = spec.warnings(layout_spec, drawn)
        if problems:
            turn["spec_problems"] = problems[:8]
    elif turn["status"] == "error" and turn["error"] is None:
        turn["error"] = {"name": "MODEL", "code": None, "message": "The model did not return a usable answer."}
    turn["usage"], turn["model"] = usage.as_dict(), usage.model or cfg.model
    return turn


def run_by_hand(settings: ConsoleSettings, ds: Dataset, cfg: AssistantConfig, sql: str, ack: bool,
                previous: dict[str, Any] | None = None) -> dict[str, Any]:
    """Run SQL you typed or edited. No model call.

    With `previous` and the same SQL, that answer is run again in place. With `previous` and
    different SQL the result is a NEW entry: it keeps the layout when the new result still has the
    columns it draws, but not the question, the explanation or the cost, which were about the
    original query; `edited_from` says where it came from."""
    sql = ch.qualify(sql.strip().rstrip(";").strip(), ds.prefix)
    if previous and sql != previous.get("sql"):
        origin = previous.get("edited_from") or {"turn_id": previous.get("id"), "question": previous.get("question") or ""}
        turn = {**new_turn("", manual=True), "edited": True, "edited_from": origin, "spec_source": previous.get("spec_source", "")}
    elif previous:
        turn = dict(previous)
    else:
        turn = new_turn("", manual=True)
    turn.update({"sql": sql, "attempts": [], "at": store.now()})
    problem = guard(sql, HAND_VERBS)
    if problem:
        turn.update({"status": "error", "error": {"name": "NOT_A_READ_QUERY", "code": None, "message": problem}, "result": None})
        return turn
    result = execute(settings, ds.name, sql, ack, cfg.max_rows)
    if not result.get("ok"):
        turn.update({"status": "error", "error": _error(result), "result": None})
        return turn
    view = _result_view(result)
    kept: spec.UiSpec | None = None
    drawn: dict[str, Any] = view
    if previous and previous.get("spec"):
        kept, _ = spec.parse(previous["spec"])
        if kept is not None:
            drawn, why = draw(kept, view)
            if why:
                kept = None
    if kept is None:
        kept_source = "auto"
        layout_spec = spec.fallback(view["columns"], view["rows"], turn.get("question") or (turn.get("edited_from") or {}).get("question") or "")
        drawn = draw(layout_spec, view)[0]
    else:
        kept_source, layout_spec = turn.get("spec_source") or "auto", kept
    turn.update({"status": "ok", "error": None, "result": drawn, "spec": layout_spec.model_dump(), "spec_source": kept_source,
                 "warnings": spec.warnings(layout_spec, drawn)})
    return turn


def for_storage(turn: dict[str, Any], stored_rows: int) -> dict[str, Any]:
    """The turn as kept on disk: the result rows capped (the SQL can always be run again)."""
    out = dict(turn)
    result = turn.get("result")
    if result and len(result.get("rows", [])) > stored_rows:
        out["result"] = {**result, "rows": result["rows"][:stored_rows], "stored_rows_cut": True}
    return out
