"""The paid path: run a launch's samples against OpenRouter, score them, store them.

Each call: the model's OpenRouter id (configs/models.yaml, without the `openrouter/` prefix), its provider pin with
fallbacks off (scripts.run_set.provider_routing: a slug pin like `google-vertex/global` is passed as given), its
temperature and reasoning effort, the probe's max_tokens, and `usage.include` so the reply carries OpenRouter's billed
cost. A sample's turns run in order (the history is resent; reasoning is captured but not resent). Samples run
concurrently (configs/quirks.yaml defaults.concurrency). A hard stop: once billed spend reaches the ceiling no new
call starts. The caller has checked the key and passed the budget gate (scripts/quirk_probe.py).
"""

from __future__ import annotations

import os
import re
import threading
import time
import uuid
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import UTC, datetime
from typing import Any

import httpx

from console.api.quirks import metrics, store
from console.api.quirks.pack import Pack, SampleSpec

URL = "https://openrouter.ai/api/v1/chat/completions"
TIMEOUT_S = 240.0
MAX_RETRIES = 2  # a provider 429 (Fireworks rate limit) is common under concurrency: back off and retry
KEY_RE = re.compile(r"sk-or-[A-Za-z0-9_\-]{8,}")


class CallError(RuntimeError):
    def __init__(self, message: str, cost: float = 0.0) -> None:
        super().__init__(message)
        self.cost = cost


def redact(text: str, key: str) -> str:
    if key:
        text = text.replace(key, "[REDACTED]")
    return KEY_RE.sub("[REDACTED]", text)


def new_launch_id() -> str:
    return datetime.now(UTC).strftime("q%Y%m%d_%H%M%S_") + uuid.uuid4().hex[:6]


def _reasoning_text(message: dict[str, Any]) -> str:
    text = message.get("reasoning")
    if isinstance(text, str) and text.strip():
        return text
    parts = []
    for d in message.get("reasoning_details") or []:
        if isinstance(d, dict):
            parts.append(str(d.get("text") or d.get("summary") or ""))
    return "\n".join(p for p in parts if p)


def call(key: str, body: dict[str, Any], transport: httpx.BaseTransport | None = None) -> dict[str, Any]:
    """One chat completion. Returns {content, reasoning, finish, cost, provider, model, usage}. Raises CallError."""
    headers = {"Authorization": f"Bearer {key}", "Content-Type": "application/json", "X-Title": "longdwell quirks"}
    last = ""
    for attempt in range(MAX_RETRIES + 1):
        try:
            with httpx.Client(timeout=TIMEOUT_S, transport=transport) as client:
                resp = client.post(URL, json=body, headers=headers)
        except httpx.HTTPError as exc:
            last = f"network: {type(exc).__name__}"
            time.sleep(2 + 3 * attempt)
            continue
        try:
            payload = resp.json()
        except ValueError:
            payload = None
        if resp.status_code == 200 and isinstance(payload, dict) and not payload.get("error") and payload.get("choices"):
            choice = payload["choices"][0] or {}
            message = choice.get("message") or {}
            usage = payload.get("usage") or {}
            return {"content": message.get("content") or "", "reasoning": _reasoning_text(message),
                    "finish": str(choice.get("finish_reason") or ""), "native_finish": str(choice.get("native_finish_reason") or ""),
                    "cost": float(usage.get("cost") or 0.0), "provider": payload.get("provider"), "model": payload.get("model"),
                    "usage": {k: usage.get(k) for k in ("prompt_tokens", "completion_tokens") if k in usage}
                    | {"reasoning_tokens": (usage.get("completion_tokens_details") or {}).get("reasoning_tokens")}}
        detail = ""
        if isinstance(payload, dict) and isinstance(payload.get("error"), dict):
            detail = str(payload["error"].get("message", ""))[:300]
        last = redact(f"HTTP {resp.status_code}: {detail or 'no detail'}", key)
        if resp.status_code not in (408, 429, 500, 502, 503, 504) and resp.status_code != 200:
            break
        if attempt < MAX_RETRIES:
            time.sleep((8 if resp.status_code == 429 else 2) * (attempt + 1))
    raise CallError(last)


class Spend:
    def __init__(self, ceiling: float) -> None:
        self.ceiling, self.total, self._lock, self.stopped = ceiling, 0.0, threading.Lock(), False

    def add(self, usd: float) -> None:
        with self._lock:
            self.total += usd

    @property
    def exhausted(self) -> bool:
        return self.stopped or self.total >= self.ceiling


def body_for(spec: SampleSpec, messages: list[dict[str, str]], subject: Any) -> dict[str, Any]:
    from scripts.run_set import provider_routing  # the same routing a real run uses

    body: dict[str, Any] = {"model": subject.id.removeprefix("openrouter/"), "messages": messages,
                            "max_tokens": spec.probe.max_tokens, "temperature": subject.temperature,
                            "provider": provider_routing(subject.provider_pin, subject.quantization), "usage": {"include": True}}
    if subject.reasoning_effort:
        body["reasoning"] = {"effort": subject.reasoning_effort}
    return body


def run_sample(pack: Pack, spec: SampleSpec, subject: Any, key: str, spend: Spend,
               judge: metrics.JudgeFn | None, transport: httpx.BaseTransport | None = None) -> dict[str, Any]:
    probe = spec.probe
    system = probe.render(probe.system, spec.arm, pack.scenarios)
    messages: list[dict[str, str]] = [{"role": "system", "content": system}] if system.strip() else []
    turns: list[dict[str, Any]] = [{"role": "system", "content": system, "reasoning": ""}] if system.strip() else []
    cost, error = 0.0, ""
    for text in probe.turns:
        user = probe.render(text, spec.arm, pack.scenarios)
        messages.append({"role": "user", "content": user})
        turns.append({"role": "user", "content": user, "reasoning": ""})
        if spend.exhausted:
            error = "stopped" if spend.stopped else f"stopped: launch ceiling ${spend.ceiling:.2f} reached"
            break
        try:
            r = call(key, body_for(spec, messages, subject), transport)
        except CallError as exc:
            cost += exc.cost
            spend.add(exc.cost)
            error = str(exc)
            break
        cost += r["cost"]
        spend.add(r["cost"])
        truncated = "length" in (r["finish"].lower(), r["native_finish"].lower()) or r["native_finish"].lower() == "max_tokens"
        turns.append({"role": "assistant", "content": r["content"], "reasoning": r["reasoning"], "truncated": truncated,
                      "provider": r["provider"], "served_model": r["model"], "usage": r["usage"], "cost_usd": r["cost"]})
        messages.append({"role": "assistant", "content": r["content"] or "(no reply)"})
    scored = metrics.score(probe, turns, model_id=subject.id, arm=spec.arm, judge=judge)
    if error and scored["verdict"] != "quirk":
        scored["why"] = (scored["why"] + f" [incomplete: {error[:120]}]").strip()
    spend.add(scored["judge_cost_usd"])
    return {"probe_id": probe.id, "model_key": spec.model_key, "model_id": subject.id, "arm": spec.arm,
            "sample_idx": spec.sample_idx, "turns": turns, "metric": scored["metric"], "verdict": scored["verdict"],
            "why": scored["why"], "quote": scored["quote"], "cost_usd": round(cost + scored["judge_cost_usd"], 6),
            "error": error}


def make_judge(key: str, model: str) -> metrics.JudgeFn:
    from console.api.assistant import llm

    def judge(messages: list[dict[str, str]]) -> tuple[dict[str, Any], float]:
        reply = llm.complete(key, model, messages, temperature=0.0, max_tokens=900)
        return reply.data, reply.cost_usd

    return judge


def run_launch(pack: Pack, specs: list[SampleSpec], subjects: dict[str, Any], *, key: str, prefix: str,
               ceiling: float, probes: list[str], models: list[str], n: int | None, launch_id: str | None = None,
               judge: metrics.JudgeFn | None = None, transport: httpx.BaseTransport | None = None,
               log: Callable[[str], None] = print, save: bool = True) -> dict[str, Any]:
    """Run, score and store every sample. Returns the launch row (status done | partial | error | stopped)."""
    launch_id = launch_id or new_launch_id()
    started = datetime.now(UTC)
    launch = {"launch_id": launch_id, "started": started, "finished": None, "status": "running", "cost_usd": 0.0,
              "probes": probes, "models": models, "n": n}
    if save:
        store.write_launch(prefix, launch)
    spend = Spend(ceiling)
    judge = judge if judge is not None else make_judge(key, pack.judge_model)
    done: list[dict[str, Any]] = []
    status = "done"
    pool = ThreadPoolExecutor(max_workers=max(1, pack.concurrency))
    try:
        futures = {pool.submit(run_sample, pack, s, subjects[s.model_key], key, spend, judge, transport): s for s in specs}
        for i, fut in enumerate(as_completed(futures), start=1):
            s = futures[fut]
            try:
                row = fut.result()
            except Exception as exc:
                row = {"probe_id": s.probe.id, "model_key": s.model_key, "model_id": subjects[s.model_key].id,
                       "arm": s.arm, "sample_idx": s.sample_idx, "turns": [], "metric": {}, "verdict": "unclear",
                       "why": "sample failed", "quote": "", "cost_usd": 0.0,
                       "error": redact(f"{type(exc).__name__}: {exc}", key)[:300]}
            row["launch_id"] = launch_id
            done.append(row)
            log(f"[{i}/{len(specs)}] {row['probe_id']:<22} {row['model_key']:<11} {row['arm'] or '-':<10} "
                f"#{row['sample_idx']} {row['verdict']:<7} ${row['cost_usd']:.4f}  total ${spend.total:.4f}"
                + (f"  ERROR {row['error'][:100]}" if row["error"] else ""))
    except KeyboardInterrupt:
        status, spend.stopped = "stopped", True  # a console Stop: no new call starts; calls in flight are abandoned
    finally:
        pool.shutdown(wait=status != "stopped", cancel_futures=True)
        for probe in pack.probes:
            metrics.finalize(probe, [r for r in done if r["probe_id"] == probe.id])
        errors = sum(1 for r in done if r.get("error"))
        if status == "done" and (len(done) < len(specs) or errors):
            status = "partial" if len(done) > errors else "error"
        launch.update({"finished": datetime.now(UTC), "status": status, "cost_usd": round(spend.total, 6),
                       "note": f"{len(done)}/{len(specs)} samples, {errors} with errors"})
        if save:
            for start in range(0, len(done), 50):
                store.write_samples(prefix, done[start: start + 50])
            store.write_launch(prefix, launch)
    launch["samples"] = done
    return launch


def subject_models(keys: list[str]) -> dict[str, Any]:
    from core.config import load_models

    enabled = load_models().enabled_subjects()
    missing = [k for k in keys if k not in enabled]
    if missing:
        from core.config import ConfigError

        raise ConfigError(f"not enabled subject models in configs/models.yaml: {missing}")
    return {k: enabled[k] for k in keys}


def api_key() -> str:
    return os.environ.get("OPENROUTER_API_KEY", "")
