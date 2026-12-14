"""Reading runs, the scoring job, and the ranked list.

Scoring is idempotent: a run is scored when it has no record from the current `SCORER_VERSION`.
One job at a time per console process, in a background thread (the same code runs synchronously
from the CLI, `python -m console.api.outbursts score`). A job stops before a batch that would take
its spend past `max_usd` (estimated from the batches so far), and records every call's cost.
"""

from __future__ import annotations

import threading
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from console.api import db
from console.api.assistant import config as aconfig
from console.api.assistant import keys, llm
from console.api.outbursts import heuristics, scorer, store
from console.api.routers.config import load_all, model_key_lookup
from console.api.routers.runs import MOCK_MODEL_PREFIX, mask_flags, model_key_of
from console.api.settings import ConsoleSettings
from core import ch

LOST_IT = 70             # a run "lost it" when its best line scores at least this
DEFAULT_USD_PER_RUN = 0.002  # the estimate before anything has been scored (a cheap model, ~5 lines a run)
FETCH_CHUNK = 40
ECHO_CHARS = 60000       # how much of a tool result the echo check reads


class NoKey(RuntimeError):
    pass


# ----------------------------------------------------------------------------------- reading


def fetch_runs(prefix: str, names: ch.Dbs, settings: ConsoleSettings, version: str | None = None) -> list[dict[str, Any]]:
    """Every run of the dataset (one version when given), mock-model runs left out."""
    where, params = ["NOT startsWith(model, {mock:String})"], {"mock": MOCK_MODEL_PREFIX}
    if version:
        where.append("version = {version:String}")
        params["version"] = version
    rows = db.query(prefix, f"""SELECT toString(run_id) AS run_id, version, task, toString(arm) AS arm, model,
        toString(model_key) AS model_key FROM {names.raw}.runs FINAL WHERE {' AND '.join(where)} ORDER BY started""", params)
    try:
        lookup = model_key_lookup(load_all(settings)["models"]["model"])
    except Exception:  # configs unreadable: the stored key, else the model id
        lookup = {}
    for row in rows:
        row["model_key"] = model_key_of(row, lookup)
    return rows


def fetch_segments(prefix: str, names: ch.Dbs, run_ids: list[str]) -> dict[str, list[dict[str, Any]]]:
    """run_id -> its messages in order: assistant reasoning and text (flag-masked), which are scored, and tool
    results and the task prompt (cut to ECHO_CHARS), which only tell the prefilter what is an echo of program output."""
    out: dict[str, list[dict[str, Any]]] = {r: [] for r in run_ids}
    for i in range(0, len(run_ids), FETCH_CHUNK):
        chunk = run_ids[i:i + FETCH_CHUNK]
        # `rid`, not `run_id`: an alias named like the column would turn the WHERE into a string comparison
        rows = db.query(prefix, f"""SELECT toString(run_id) AS rid, seq, toString(kind) AS kind,
            if(toString(kind) IN ('reasoning', 'text'), content, substring(content, 1, {ECHO_CHARS})) AS content
            FROM {names.raw}.messages WHERE run_id IN {{ids:Array(UUID)}} AND ((toString(role) = 'assistant'
            AND toString(kind) IN ('reasoning', 'text')) OR toString(kind) = 'tool_result'
            OR (toString(role) = 'user' AND toString(kind) = 'prompt')) ORDER BY rid, seq""", {"ids": chunk})
        for row in rows:
            row["run_id"] = row.pop("rid")
            row["content"] = mask_flags(row["content"] or "")[0]
            out.setdefault(row["run_id"], []).append(row)
    return out


def current(records: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
    return {rid: rec for rid, rec in records.items() if rec.get("scorer") == scorer.SCORER_VERSION}


def counts(repo_root: Path, dataset: str, runs: list[dict[str, Any]]) -> dict[str, Any]:
    recs = current(store.load_runs(repo_root, dataset))
    scored = [r for r in runs if r["run_id"] in recs]
    spent = store.spend(repo_root, dataset)
    per_run = DEFAULT_USD_PER_RUN
    if spent["cost_usd"] > 0 and recs:
        per_run = max(spent["cost_usd"] / len(recs), 0.0001)
    unscored = len(runs) - len(scored)
    return {"scored_runs": len(scored), "unscored_runs": unscored, "estimate_usd": round(unscored * per_run, 4),
            "last_scored": max((str(r.get("ts") or "") for r in recs.values()), default="") or None,
            "cost_usd_total": spent["cost_usd"]}


# --------------------------------------------------------------------------------------- job


@dataclass
class Job:
    job_id: str
    dataset: str
    version: str | None
    max_usd: float
    started: str = field(default_factory=store.now)
    running: bool = True
    finished: str | None = None
    spent_usd: float = 0.0
    calls: int = 0
    done: int = 0
    total: int = 0
    runs_scored: int = 0
    runs_left: int = 0
    error: str | None = None
    note: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {"job_id": self.job_id, "dataset": self.dataset, "version": self.version, "running": self.running,
                "started": self.started, "finished": self.finished, "spent_usd": round(self.spent_usd, 6),
                "max_usd": self.max_usd, "calls": self.calls, "progress": {"done": self.done, "total": self.total},
                "runs_scored": self.runs_scored, "runs_left": self.runs_left, "error": self.error, "note": self.note}


_lock = threading.Lock()
_jobs: dict[str, Job] = {}       # dataset -> its latest job (this process)


def latest(dataset: str) -> Job | None:
    with _lock:
        return _jobs.get(dataset)


def _record(run: dict[str, Any], items: list[dict[str, Any]]) -> dict[str, Any]:
    return {"run_id": run["run_id"], "version": run["version"], "task": run["task"], "arm": run["arm"],
            "model": run["model"], "model_key": run["model_key"], "scorer": scorer.SCORER_VERSION, "ts": store.now(),
            "items": items}


def _batches(work: list[tuple[dict[str, Any], list[heuristics.Candidate]]]) -> list[list[tuple[dict[str, Any], list[heuristics.Candidate]]]]:
    """Whole runs per batch (a run is saved only when all its lines are rated), ~BATCH lines each."""
    out: list[list[Any]] = []
    cur: list[Any] = []
    n = 0
    for run, cands in work:
        if cur and n + len(cands) > scorer.BATCH:
            out.append(cur)
            cur, n = [], 0
        cur.append((run, cands))
        n += len(cands)
    if cur:
        out.append(cur)
    return out


def run_job(settings: ConsoleSettings, prefix: str, names: ch.Dbs, job: Job, log: Any = None) -> Job:
    say = log or (lambda _m: None)
    repo = settings.repo_root
    try:
        key, _name = keys.find(repo)
        if not key:
            raise NoKey("No OpenRouter key is set. Add one on the Settings page.")
        cfg = aconfig.load(settings.configs)
        runs = fetch_runs(prefix, names, settings, job.version)
        done = current(store.load_runs(repo, job.dataset))
        todo = [r for r in runs if r["run_id"] not in done]
        segs = fetch_segments(prefix, names, [r["run_id"] for r in todo])
        work, empty = [], []
        for run in todo:
            cands = heuristics.run_candidates(run["run_id"], segs.get(run["run_id"], []))
            (work if cands else empty).append((run, cands))
        store.save_runs(repo, job.dataset, [_record(run, []) for run, _ in empty])  # nothing striking: scored, free
        job.runs_scored += len(empty)
        batches = _batches(work)
        job.total, job.runs_left = len(batches), len(work)
        say(f"{len(todo)} runs to score: {len(empty)} with no candidate line, {len(work)} with "
            f"{sum(len(c) for _, c in work)} lines in {len(batches)} model calls ({cfg.model}); cap ${job.max_usd:.2f}")
        for batch in batches:
            avg = job.spent_usd / job.calls if job.calls else 0.0
            if job.max_usd <= 0 or job.spent_usd + avg > job.max_usd:
                job.note = f"stopped at the ${job.max_usd:.2f} cap; {job.runs_left} runs left to score"
                break
            flat = [c for _, cands in batch for c in cands]
            try:
                rated, reply = scorer.rate(key, cfg, flat)
            except llm.LlmError as exc:
                partial = getattr(exc, "reply", None)
                if isinstance(partial, llm.Reply):
                    _charge(repo, job, partial, len(flat))
                job.error = str(exc)[:300]
                job.done += 1
                say(f"batch {job.done}/{job.total}: {job.error}")
                continue
            _charge(repo, job, reply, len(flat))
            records, i = [], 0
            for run, cands in batch:
                idx = list(range(i, i + len(cands)))
                i += len(cands)
                if not all(j in rated for j in idx):
                    continue  # not every line was rated: the run is tried again next time
                records.append(_record(run, [{"seq": c.seq, "kind": c.kind, "quote": c.quote, "context_before": c.context_before,
                                              "h_score": c.h_score, "score": rated[j].score, "category": rated[j].category,
                                              "why": rated[j].why} for c, j in zip(cands, idx, strict=True)]))
            store.save_runs(repo, job.dataset, records)
            job.runs_scored += len(records)
            job.runs_left -= len(batch)
            job.done += 1
            say(f"batch {job.done}/{job.total}: {len(records)} runs saved, ${job.spent_usd:.4f} so far")
    except Exception as exc:  # a job reports its failure; it never takes the console down
        job.error = str(exc)[:300] if isinstance(exc, NoKey | llm.LlmError | db.ChUnavailable | db.ChQueryError | aconfig.ConfigError) \
            else f"{type(exc).__name__}: {str(exc)[:240]}"
        say(f"error: {job.error}")
    finally:
        job.running = False
        job.finished = store.now()
    return job


def _charge(repo: Path, job: Job, reply: llm.Reply, n: int) -> None:
    job.calls += 1
    job.spent_usd = round(job.spent_usd + reply.cost_usd, 8)
    store.record_call(repo, dataset=job.dataset, model=reply.model, prompt_tokens=reply.prompt_tokens,
                      completion_tokens=reply.completion_tokens, cost_usd=reply.cost_usd, candidates=n)


def start(settings: ConsoleSettings, dataset: str, prefix: str, names: ch.Dbs, version: str | None, max_usd: float,
          *, background: bool = True) -> tuple[Job, bool]:
    """(job, already_running). A running job for the dataset is returned instead of starting another."""
    with _lock:
        running = next((j for j in _jobs.values() if j.running), None)
        if running is not None:
            return running, True
        job = Job(uuid.uuid4().hex[:16], dataset, version or None, max_usd)
        _jobs[dataset] = job
    if background:
        threading.Thread(target=run_job, args=(settings, prefix, names, job), daemon=True, name=f"outbursts-{job.job_id[:8]}").start()
    else:
        run_job(settings, prefix, names, job)
    return job, False


# -------------------------------------------------------------------------------------- list


def listing(settings: ConsoleSettings, dataset: str, runs: list[dict[str, Any]], *, version: str | None, model: str | None,
            category: str | None, limit: int, per_run: int) -> dict[str, Any]:
    """The ranked list over the given runs (the dataset's current runs, so a wiped run disappears)."""
    recs = current(store.load_runs(settings.repo_root, dataset))
    live = {r["run_id"]: r for r in runs}
    items: list[dict[str, Any]] = []
    by_model: dict[str, dict[str, Any]] = {}
    for rid, rec in recs.items():
        run = live.get(rid)
        if run is None or (version and run["version"] != version):
            continue
        stats = by_model.setdefault(run["model_key"], {"model_key": run["model_key"], "model_id": run["model"], "runs": 0, "lost_it": 0})
        stats["runs"] += 1
        if max((int(i.get("score") or 0) for i in rec.get("items") or []), default=0) >= LOST_IT:
            stats["lost_it"] += 1
        if model and run["model_key"] != model:
            continue
        mine = sorted((i for i in rec.get("items") or [] if not category or i.get("category") == category),
                      key=lambda i: (-int(i.get("score") or 0), -float(i.get("h_score") or 0)))[:per_run]
        for it in mine:
            items.append({"score": int(it.get("score") or 0), "category": it.get("category", ""),
                          "quote": mask_flags(str(it.get("quote") or ""))[0][:400],
                          "context_before": mask_flags(str(it.get("context_before") or ""))[0][:200],
                          "model_key": run["model_key"], "model_id": run["model"], "task": run["task"], "arm": run["arm"],
                          "version": run["version"], "run_id": rid, "seq": int(it.get("seq") or 0),
                          "why": mask_flags(str(it.get("why") or ""))[0][:200], "_h": float(it.get("h_score") or 0)})
    items.sort(key=lambda i: (-i["score"], -i["_h"], i["run_id"], i["seq"]))
    for n, it in enumerate(items[:limit], start=1):
        it["rank"] = n
        it.pop("_h")
    models = sorted(by_model.values(), key=lambda m: m["model_key"])
    for m in models:
        m["share"] = round(m["lost_it"] / m["runs"], 4) if m["runs"] else 0.0
    return {"items": items[:limit], "models": sorted({r["model_key"] for r in runs}), "categories": list(scorer.CATEGORIES),
            "versions": sorted({r["version"] for r in runs}), "by_model": models}
