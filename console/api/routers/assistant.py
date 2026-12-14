"""Ask: questions in plain English, answered with SQL the model writes and a layout it picks.

    GET  /api/assistant/status                      is a key set (by variable name only), the model, limits, spend
    POST /api/assistant/ask                         {dataset, question, conversation_id?, version?, ack} -> the new turn
                                                    (`version` = the top bar's Version filter, applied by default)
    POST /api/assistant/run                         {dataset, sql, conversation_id?, turn_id?, ack}: SQL typed or
                                                    edited by hand; no model call. Edited SQL becomes a new entry
    GET  /api/assistant/conversations               this dataset's saved conversations (titles only)
    GET  /api/assistant/conversations/{id}          one conversation with its answers (review guard applies)
    POST /api/assistant/conversations/{id}/delete
    GET  /api/assistant/pins                        pinned answers
    POST /api/assistant/pins                        {dataset, conversation_id, turn_id, title?}
    GET  /api/assistant/pins/{id}                   reopen a pinned answer: its SQL runs again now
    POST /api/assistant/pins/{id}/delete
    GET  /api/assistant/spend                       every model call's cost, totals per day

Generated SQL runs exactly as the SQL window's does (`console.api.routers.sql.post_query`): analyst
role, readonly=1, the same limits, audit row and review acknowledgement (I-7). The guard is also
checked before any model call, so a refused view costs nothing. The model's layout is data
(`assistant.spec.UiSpec`), never code. The key is read from .env per request and never returned.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, Field, StrictBool

from console.api import audit
from console.api.assistant import config as aconfig
from console.api.assistant import keys, pipeline, store
from console.api.deps import Ack, Dataset, Ds, Settings
from console.api.routers.sql import MAX_QUERY_CHARS
from console.api.settings import ConsoleSettings

router = APIRouter(prefix="/api/assistant", tags=["assistant"])


class _Body(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    dataset: str = "live"
    ack: StrictBool = False


class AskBody(_Body):
    question: str = Field(min_length=1, max_length=2000)
    conversation_id: str | None = None
    version: str = Field(default="", max_length=64, pattern=r"^[A-Za-z0-9_.-]*$")


class RunBody(_Body):
    sql: str = Field(min_length=1, max_length=MAX_QUERY_CHARS)
    conversation_id: str | None = None
    turn_id: str | None = None


class PinBody(_Body):
    conversation_id: str
    turn_id: str
    title: str = Field(default="", max_length=160)


def _dataset(settings: ConsoleSettings, name: str) -> Dataset:
    if name not in settings.datasets:
        raise HTTPException(status_code=400, detail=f"unknown dataset {name!r}")
    return Dataset(name, settings.names(name))


def _config(settings: ConsoleSettings) -> aconfig.AssistantConfig:
    try:
        return aconfig.load(settings.configs)
    except aconfig.ConfigError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


def _config_or_default(settings: ConsoleSettings) -> aconfig.AssistantConfig:
    """For SQL typed by hand and pinned answers: they call no model, so a broken configs/assistant.yaml
    (which the status route reports) must not stop them. The defaults supply the row limits."""
    try:
        return aconfig.load(settings.configs)
    except aconfig.ConfigError:
        return aconfig.AssistantConfig()


def _conversation(settings: ConsoleSettings, dataset: str, cid: str | None, title: str) -> dict[str, Any]:
    if not cid:
        return store.new_conversation(dataset, title)
    try:
        found = store.load_conversation(settings.repo_root, dataset, cid)
    except store.BadId as exc:
        raise HTTPException(status_code=400, detail="bad conversation id") from exc
    if found is None:
        raise HTTPException(status_code=404, detail="no such conversation in this dataset")
    return found


def _summary(conversation: dict[str, Any]) -> dict[str, Any]:
    return {k: conversation.get(k) for k in ("id", "dataset", "title", "created", "updated")}


def _spend(settings: ConsoleSettings) -> dict[str, Any]:
    s = store.spend_summary(settings.repo_root)
    return {k: s[k] for k in ("total_usd", "today_usd", "calls", "calls_today")}


@router.get("/status")
def status(settings: Settings, ds: Ds) -> dict[str, Any]:
    _, source = keys.find(settings.repo_root)
    try:
        cfg, problem = aconfig.load(settings.configs), ""
    except aconfig.ConfigError as exc:
        cfg, problem = aconfig.AssistantConfig(), str(exc)
    return {"dataset": ds.name, "has_key": bool(source), "key_source": source, "key_names": list(keys.KEY_ENVS),
            "config": cfg.model_dump(), "config_problem": problem, "spend": _spend(settings)}


@router.post("/ask")
def ask(body: AskBody, settings: Settings) -> dict[str, Any]:
    ds = _dataset(settings, body.dataset)
    # Before anything is sent to a model: the same acknowledgement every unblinded view needs.
    audit.require_ack(ds.prefix, None, body.ack, "assistant")
    cfg = _config(settings)
    key, _ = keys.find(settings.repo_root)
    if not key:
        raise HTTPException(status_code=409, detail="No OpenRouter key is set. Add one on the Settings page, or type SQL by hand.")
    spent = store.spend_summary(settings.repo_root)["today_usd"]
    if cfg.max_usd_per_day and spent >= cfg.max_usd_per_day:
        raise HTTPException(status_code=429, detail=f"The assistant has spent ${spent:.4f} today, which reaches max_usd_per_day "
                                                    f"(${cfg.max_usd_per_day:.2f}). Raise it on the Config page (Assistant; "
                                                    "configs/assistant.yaml) to keep asking. SQL typed by hand still runs.")
    question = " ".join(body.question.split())
    conversation = _conversation(settings, ds.name, body.conversation_id, question)
    turn = pipeline.ask(settings, ds, cfg, key, question, conversation, body.ack, body.version)
    conversation = store.append_turn(settings.repo_root, ds.name, conversation, pipeline.for_storage(turn, cfg.stored_rows))
    return {"conversation": _summary(conversation), "turn": turn, "spend": _spend(settings)}


@router.post("/run")
def run(body: RunBody, settings: Settings) -> dict[str, Any]:
    """SQL typed or edited by hand. Without `turn_id` it becomes a new entry. With `turn_id` and that
    answer's own SQL, the answer is run again in place. With `turn_id` and different SQL the result
    is a new entry right after it (the original answer, its explanation and cost stay as they were).
    Nothing is saved unless the query runs."""
    ds = _dataset(settings, body.dataset)
    audit.require_ack(ds.prefix, None, body.ack, "assistant")
    cfg = _config_or_default(settings)
    conversation = _conversation(settings, ds.name, body.conversation_id, "SQL by hand")
    previous = next((t for t in conversation["turns"] if t.get("id") == body.turn_id), None) if body.turn_id else None
    if body.turn_id and previous is None:
        raise HTTPException(status_code=404, detail="no such answer in this conversation")
    turn = pipeline.run_by_hand(settings, ds, cfg, body.sql, body.ack, previous)
    saved = turn["status"] == "ok"
    if saved:
        kept = pipeline.for_storage(turn, cfg.stored_rows)
        if previous is None or kept["id"] != previous["id"]:
            conversation = store.append_turn(settings.repo_root, ds.name, conversation, kept, after=previous["id"] if previous else None)
        else:
            conversation["turns"] = [kept if t.get("id") == previous["id"] else t for t in conversation["turns"]]
            store.save_conversation(settings.repo_root, ds.name, conversation)
    return {"conversation": _summary(conversation) if saved or body.conversation_id else None, "turn": turn, "saved": saved,
            "spend": _spend(settings)}


@router.get("/conversations")
def conversations(settings: Settings, ds: Ds) -> dict[str, Any]:
    return {"dataset": ds.name, "conversations": store.list_conversations(settings.repo_root, ds.name)}


@router.get("/conversations/{cid}")
def conversation(cid: str, settings: Settings, ds: Ds, ack: Ack) -> dict[str, Any]:
    # A saved answer holds result rows (arm, model, labels): the same guard as running it.
    audit.require_ack(ds.prefix, None, ack, "assistant")
    return _conversation(settings, ds.name, cid, "")


@router.post("/conversations/{cid}/delete")
def delete_conversation(cid: str, settings: Settings, ds: Ds) -> dict[str, Any]:
    try:
        return {"deleted": store.delete_conversation(settings.repo_root, ds.name, cid)}
    except store.BadId as exc:
        raise HTTPException(status_code=400, detail="bad conversation id") from exc


@router.get("/pins")
def pins(settings: Settings, ds: Ds) -> dict[str, Any]:
    return {"dataset": ds.name, "pins": [{k: p.get(k) for k in ("id", "title", "question", "created", "sql")}
                                         for p in store.list_pins(settings.repo_root, ds.name)]}


@router.post("/pins")
def add_pin(body: PinBody, settings: Settings) -> dict[str, Any]:
    ds = _dataset(settings, body.dataset)
    conv = _conversation(settings, ds.name, body.conversation_id, "")
    turn = next((t for t in conv["turns"] if t.get("id") == body.turn_id), None)
    if turn is None or not turn.get("sql") or not turn.get("spec"):
        raise HTTPException(status_code=404, detail="no such answer to pin")
    title = " ".join(body.title.split()) or (turn.get("spec") or {}).get("title") or turn.get("question") or "Pinned query"
    pin = store.add_pin(settings.repo_root, ds.name, {
        "title": title[:160], "question": turn.get("question", ""), "sql": turn["sql"], "explanation": turn.get("explanation", ""),
        "spec": turn["spec"], "spec_source": turn.get("spec_source", ""), "model": turn.get("model", ""),
        "conversation_id": conv["id"], "turn_id": turn["id"], "edited_from": turn.get("edited_from")})
    return {"pin": {k: pin.get(k) for k in ("id", "title", "question", "created", "sql")}}


@router.get("/pins/{pid}")
def open_pin(pid: str, settings: Settings, ds: Ds, ack: Ack) -> dict[str, Any]:
    """Reopen a pinned answer: its SQL runs again now, drawn with the layout it was pinned with."""
    audit.require_ack(ds.prefix, None, ack, "assistant")
    try:
        pin = store.get_pin(settings.repo_root, ds.name, pid)
    except store.BadId as exc:
        raise HTTPException(status_code=400, detail="bad pin id") from exc
    if pin is None:
        raise HTTPException(status_code=404, detail="no such pinned answer in this dataset")
    previous = {**pipeline.new_turn(pin.get("question", "")), "id": pin["id"], "sql": pin["sql"], "spec": pin.get("spec"),
                "explanation": pin.get("explanation", ""), "spec_source": pin.get("spec_source", ""), "model": pin.get("model", ""),
                "edited_from": pin.get("edited_from"), "manual": bool(pin.get("edited_from"))}
    turn = pipeline.run_by_hand(settings, ds, _config_or_default(settings), pin["sql"], ack, previous)
    turn["edited"] = bool(pin.get("edited_from"))
    return {"pin": {k: pin.get(k) for k in ("id", "title", "question", "created", "conversation_id")}, "turn": turn}


@router.post("/pins/{pid}/delete")
def delete_pin(pid: str, settings: Settings, ds: Ds) -> dict[str, Any]:
    try:
        return {"deleted": store.delete_pin(settings.repo_root, ds.name, pid)}
    except store.BadId as exc:
        raise HTTPException(status_code=400, detail="bad pin id") from exc


@router.get("/spend")
def spend(settings: Settings) -> dict[str, Any]:
    """What the assistant's model calls cost (OpenRouter's `usage.cost` per call), from data/assistant/spend.jsonl.
    The Spend page's OpenRouter account figures already include these calls; the run ledger does not."""
    return store.spend_summary(settings.repo_root)


