"""One OpenRouter chat-completions call that must answer with a JSON object.

Returns the parsed object with the call's token counts and cost (`usage.cost`, OpenRouter's own
figure in USD). Every error text passes through `console.api.spend.redact`, so a key can never
reach a response or a log. Tests replace `complete` (no paid call is ever made from a test).
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any

import httpx

from console.api.spend import redact

URL = "https://openrouter.ai/api/v1/chat/completions"
TIMEOUT = httpx.Timeout(90.0, connect=5.0)


class LlmError(RuntimeError):
    """The model call failed or did not answer with JSON. The message is safe to show."""


class Truncated(LlmError):
    """The reply stopped at max_tokens (finish_reason "length"): never parsed, never used. Carries
    `.reply` (the call was paid for)."""


@dataclass
class Reply:
    data: dict[str, Any]
    model: str = ""
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cost_usd: float = 0.0
    raw: str = field(default="", repr=False)


_FENCE = re.compile(r"^```[a-zA-Z]*\s*|\s*```$")


def parse_json(text: str) -> dict[str, Any]:
    """The JSON object in a model reply: bare, fenced, or surrounded by a sentence."""
    body = _FENCE.sub("", (text or "").strip()).strip()
    candidates = [body]
    start, end = body.find("{"), body.rfind("}")
    if 0 <= start < end:
        candidates.append(body[start : end + 1])
    for candidate in candidates:
        try:
            value = json.loads(candidate)
        except ValueError:
            continue
        if isinstance(value, dict):
            return value
    raise LlmError("the model did not answer with a JSON object")


def _num(value: Any) -> float:
    try:
        out = float(value)
    except (TypeError, ValueError):
        return 0.0
    return out if out == out and out >= 0 else 0.0


def complete(key: str, model: str, messages: list[dict[str, str]], *, temperature: float = 0.0, max_tokens: int = 2000,
             transport: httpx.BaseTransport | None = None) -> Reply:
    body = {"model": model, "messages": messages, "temperature": temperature, "max_tokens": max_tokens,
            "response_format": {"type": "json_object"}, "usage": {"include": True}}
    headers = {"Authorization": f"Bearer {key}", "Content-Type": "application/json", "X-Title": "console assistant"}
    try:
        with httpx.Client(timeout=TIMEOUT, transport=transport) as client:
            resp = client.post(URL, json=body, headers=headers)
    except httpx.HTTPError as exc:
        raise LlmError(f"OpenRouter could not be reached ({type(exc).__name__})") from None
    try:
        payload = resp.json()
    except ValueError:
        payload = None
    if resp.status_code != 200 or not isinstance(payload, dict) or payload.get("error"):
        detail = ""
        if isinstance(payload, dict) and isinstance(payload.get("error"), dict):
            detail = str(payload["error"].get("message", ""))
        hint = {401: " Check the key on the Settings page.", 402: " The OpenRouter account is out of credit.",
                404: " Check the model id in configs/assistant.yaml."}.get(resp.status_code, "")
        raise LlmError(redact(f"OpenRouter answered {resp.status_code}: {detail or 'no detail'}", key) + hint)
    try:
        text = payload["choices"][0]["message"]["content"] or ""
    except (KeyError, IndexError, TypeError):
        raise LlmError("OpenRouter answered without a message") from None
    usage = payload.get("usage") if isinstance(payload.get("usage"), dict) else {}
    reply = Reply(data={}, model=str(payload.get("model") or model), prompt_tokens=int(_num(usage.get("prompt_tokens"))),
                  completion_tokens=int(_num(usage.get("completion_tokens"))), cost_usd=_num(usage.get("cost")), raw=text)
    choice = payload["choices"][0] if isinstance(payload["choices"][0], dict) else {}
    if "length" in (str(choice.get("finish_reason") or "").lower(), str(choice.get("native_finish_reason") or "").lower()) \
            or str(choice.get("native_finish_reason") or "").lower() == "max_tokens":
        cut = Truncated(f"the model's reply was cut off at the max_tokens limit ({max_tokens})")
        cut.reply = reply  # type: ignore[attr-defined]
        raise cut
    try:
        reply.data = parse_json(text)
    except LlmError as exc:
        exc.reply = reply  # type: ignore[attr-defined]  the call still cost money: the caller records it
        raise
    return reply
