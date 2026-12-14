"""Scores and spend as JSONL under data/outbursts/ (not committed: data/ is gitignored).

    data/outbursts/<dataset>/scores.jsonl   one line per scored run; the last line for a run wins:
                                            {run_id, version, task, arm, model, model_key, scorer,
                                             ts, items: [{seq, kind, quote, context_before, h_score,
                                             score, category, why}]}
    data/outbursts/spend.jsonl              one line per model call: ts, dataset, model, tokens, USD

A separate ledger from the Ask assistant's (data/assistant/spend.jsonl), so scoring never uses up
the Ask page's daily allowance.
"""

from __future__ import annotations

import json
import re
import threading
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

_DATASET_RE = re.compile(r"^[a-z0-9_]{1,32}$")
_lock = threading.RLock()


def now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def root(repo_root: Path) -> Path:
    return repo_root / "data" / "outbursts"


def _scores_path(repo_root: Path, dataset: str) -> Path:
    if not _DATASET_RE.match(dataset):
        raise ValueError("bad dataset name")
    return root(repo_root) / dataset / "scores.jsonl"


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    try:
        with path.open(encoding="utf-8") as fh:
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


def _append(path: Path, rows: list[dict[str, Any]]) -> None:
    if not rows:
        return
    with _lock:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as fh:
            for row in rows:
                fh.write(json.dumps(row, ensure_ascii=False, separators=(",", ":")) + "\n")


def save_runs(repo_root: Path, dataset: str, records: list[dict[str, Any]]) -> None:
    _append(_scores_path(repo_root, dataset), records)


def load_runs(repo_root: Path, dataset: str) -> dict[str, dict[str, Any]]:
    """run_id -> its latest record."""
    out: dict[str, dict[str, Any]] = {}
    for row in _read_jsonl(_scores_path(repo_root, dataset)):
        if isinstance(row.get("run_id"), str):
            out[row["run_id"]] = row
    return out


def record_call(repo_root: Path, *, dataset: str, model: str, prompt_tokens: int, completion_tokens: int,
                cost_usd: float, candidates: int) -> None:
    _append(root(repo_root) / "spend.jsonl", [{"ts": now(), "dataset": dataset, "purpose": "outbursts", "model": model,
                                               "prompt_tokens": prompt_tokens, "completion_tokens": completion_tokens,
                                               "cost_usd": cost_usd, "candidates": candidates}])


def spend(repo_root: Path, dataset: str | None = None) -> dict[str, Any]:
    rows = [r for r in _read_jsonl(root(repo_root) / "spend.jsonl") if dataset is None or r.get("dataset") == dataset]
    cost = sum(float(r.get("cost_usd") or 0) for r in rows)
    cands = sum(int(r.get("candidates") or 0) for r in rows)
    return {"cost_usd": round(cost, 6), "calls": len(rows), "candidates": cands}
