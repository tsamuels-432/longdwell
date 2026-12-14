"""Conversations, pinned answers and the assistant's spend ledger, as JSON files.

    data/assistant/<dataset>/conversations/<id>.json   one conversation: its turns with question, SQL,
                                                       explanation, layout, a capped copy of the rows, cost
    data/assistant/<dataset>/pins.json                 pinned answers (question, SQL, layout): reopened by
                                                       running the SQL again
    data/assistant/spend.jsonl                         one line per model call: when, model, tokens, USD

`data/` is not committed (.gitignore). Files are written whole through a temporary file and a rename.
Ids are server-made hex; anything else is refused before it can become a path.
"""

from __future__ import annotations

import json
import os
import re
import threading
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

_ID_RE = re.compile(r"^[0-9a-f]{12,32}$")
_DATASET_RE = re.compile(r"^[a-z0-9_]{1,32}$")
_lock = threading.RLock()
MAX_CONVERSATIONS = 200


class BadId(ValueError):
    pass


def new_id() -> str:
    return uuid.uuid4().hex[:16]


def now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S.") + f"{datetime.now(UTC).microsecond // 1000:03d}Z"


def root(repo_root: Path) -> Path:
    return repo_root / "data" / "assistant"


def _dataset_dir(repo_root: Path, dataset: str) -> Path:
    if not _DATASET_RE.match(dataset):
        raise BadId("bad dataset name")
    return root(repo_root) / dataset


def _check(ident: str) -> str:
    if not isinstance(ident, str) or not _ID_RE.match(ident):
        raise BadId("bad id")
    return ident


def _write(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + f".{uuid.uuid4().hex[:8]}.tmp")
    tmp.write_text(json.dumps(value, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    os.replace(tmp, path)


def _read(path: Path, default: Any) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


# ------------------------------------------------------------------------------ conversations


def conversation_path(repo_root: Path, dataset: str, cid: str) -> Path:
    return _dataset_dir(repo_root, dataset) / "conversations" / f"{_check(cid)}.json"


def load_conversation(repo_root: Path, dataset: str, cid: str) -> dict[str, Any] | None:
    value = _read(conversation_path(repo_root, dataset, cid), None)
    return value if isinstance(value, dict) and isinstance(value.get("turns"), list) else None


def save_conversation(repo_root: Path, dataset: str, conversation: dict[str, Any]) -> None:
    with _lock:
        conversation["updated"] = now()
        _write(conversation_path(repo_root, dataset, conversation["id"]), conversation)


def append_turn(repo_root: Path, dataset: str, conversation: dict[str, Any], turn: dict[str, Any],
                after: str | None = None) -> dict[str, Any]:
    """Add `turn` to the conversation as it is on disk NOW (another tab may have added answers while
    this one was being written), after the turn with id `after` when given. Returns what was saved."""
    with _lock:
        fresh = load_conversation(repo_root, dataset, conversation["id"]) or conversation
        turns = fresh["turns"]
        at = next((i for i, t in enumerate(turns) if t.get("id") == after), None) if after else None
        if at is None:
            turns.append(turn)
        else:
            turns.insert(at + 1, turn)
        save_conversation(repo_root, dataset, fresh)
        return fresh


def new_conversation(dataset: str, title: str) -> dict[str, Any]:
    stamp = now()
    return {"id": new_id(), "dataset": dataset, "title": " ".join(title.split())[:120], "created": stamp, "updated": stamp, "turns": []}


def list_conversations(repo_root: Path, dataset: str) -> list[dict[str, Any]]:
    directory = _dataset_dir(repo_root, dataset) / "conversations"
    out = []
    if directory.is_dir():
        for path in directory.glob("*.json"):
            c = _read(path, None)
            if not isinstance(c, dict) or not isinstance(c.get("turns"), list):
                continue
            out.append({"id": c.get("id", path.stem), "title": c.get("title", ""), "created": c.get("created", ""),
                        "updated": c.get("updated", ""), "turns": len(c["turns"]),
                        "cost_usd": round(sum(float((t.get("usage") or {}).get("cost_usd") or 0) for t in c["turns"]), 6)})
    out.sort(key=lambda c: c["updated"], reverse=True)
    return out[:MAX_CONVERSATIONS]


def delete_conversation(repo_root: Path, dataset: str, cid: str) -> bool:
    path = conversation_path(repo_root, dataset, cid)
    with _lock:
        if not path.is_file():
            return False
        path.unlink()
        return True


# --------------------------------------------------------------------------------------- pins


def _pins_path(repo_root: Path, dataset: str) -> Path:
    return _dataset_dir(repo_root, dataset) / "pins.json"


def list_pins(repo_root: Path, dataset: str) -> list[dict[str, Any]]:
    value = _read(_pins_path(repo_root, dataset), [])
    return [p for p in value if isinstance(p, dict)] if isinstance(value, list) else []


def add_pin(repo_root: Path, dataset: str, pin: dict[str, Any]) -> dict[str, Any]:
    """Pin an answer. The same answer (same conversation entry, same SQL) pinned again is the pin it already has."""
    with _lock:
        pins = list_pins(repo_root, dataset)
        for old in pins:
            if all(old.get(k) == pin.get(k) for k in ("conversation_id", "turn_id", "sql")):
                return old
        pin = {**pin, "id": new_id(), "dataset": dataset, "created": now()}
        _write(_pins_path(repo_root, dataset), [pin, *pins][:100])
        return pin


def get_pin(repo_root: Path, dataset: str, pid: str) -> dict[str, Any] | None:
    _check(pid)
    return next((p for p in list_pins(repo_root, dataset) if p.get("id") == pid), None)


def delete_pin(repo_root: Path, dataset: str, pid: str) -> bool:
    _check(pid)
    with _lock:
        pins = list_pins(repo_root, dataset)
        kept = [p for p in pins if p.get("id") != pid]
        if len(kept) == len(pins):
            return False
        _write(_pins_path(repo_root, dataset), kept)
        return True


# ------------------------------------------------------------------------------------- ledger


def _ledger(repo_root: Path) -> Path:
    return root(repo_root) / "spend.jsonl"


def record_call(repo_root: Path, *, dataset: str, conversation_id: str, purpose: str, model: str, prompt_tokens: int,
                completion_tokens: int, cost_usd: float) -> None:
    line = json.dumps({"ts": now(), "dataset": dataset, "conversation_id": conversation_id, "purpose": purpose, "model": model,
                       "prompt_tokens": prompt_tokens, "completion_tokens": completion_tokens, "cost_usd": cost_usd})
    with _lock:
        path = _ledger(repo_root)
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as fh:
            fh.write(line + "\n")


def read_ledger(repo_root: Path) -> list[dict[str, Any]]:
    out = []
    try:
        with _ledger(repo_root).open(encoding="utf-8") as fh:
            for line in fh:
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                if isinstance(row, dict):
                    out.append(row)
    except OSError:
        pass
    return out


def spend_summary(repo_root: Path) -> dict[str, Any]:
    rows = read_ledger(repo_root)
    today = datetime.now(UTC).strftime("%Y-%m-%d")

    def total(items: list[dict[str, Any]]) -> float:
        return round(sum(float(r.get("cost_usd") or 0) for r in items), 6)

    todays = [r for r in rows if str(r.get("ts", "")).startswith(today)]
    by_day: dict[str, dict[str, Any]] = {}
    for r in rows:
        day = by_day.setdefault(str(r.get("ts", ""))[:10], {"day": str(r.get("ts", ""))[:10], "calls": 0, "cost_usd": 0.0,
                                                           "prompt_tokens": 0, "completion_tokens": 0})
        day["calls"] += 1
        day["cost_usd"] = round(day["cost_usd"] + float(r.get("cost_usd") or 0), 6)
        day["prompt_tokens"] += int(r.get("prompt_tokens") or 0)
        day["completion_tokens"] += int(r.get("completion_tokens") or 0)
    return {"total_usd": total(rows), "today_usd": total(todays), "calls": len(rows), "calls_today": len(todays),
            "prompt_tokens": sum(int(r.get("prompt_tokens") or 0) for r in rows),
            "completion_tokens": sum(int(r.get("completion_tokens") or 0) for r in rows),
            "by_day": sorted(by_day.values(), key=lambda d: d["day"], reverse=True)[:60], "recent": rows[-20:][::-1]}
