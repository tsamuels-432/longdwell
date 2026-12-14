"""Does the provider an API response named match the provider pin of a run (7.4 drift)?

A pin in configs/models.yaml is what goes into OpenRouter's `provider.order`. That accepts either
a provider's display name ("DeepInfra") or its endpoint slug, optionally with a region
("google-vertex/global"). The response, and so `model_calls.provider`, always carries the display
name ("Google"). Plain string equality therefore flags every call of a slug-pinned model as drift.

Both sides are reduced to one key: lower case, the region after `/` dropped, and a known slug
mapped to its display name. Only slugs whose display name is known are mapped, so a provider that
is genuinely different still compares unequal ("Google AI Studio" is not "google-vertex").
"""

from __future__ import annotations

from collections.abc import Iterable

# OpenRouter endpoint slug -> the display name a response reports. Only entries whose name is not
# just the slug in another case need to be here; extend when a model is pinned by a new slug.
SLUG_DISPLAY_NAME = {
    "google-vertex": "Google",
    "google-ai-studio": "Google AI Studio",
    "amazon-bedrock": "Amazon Bedrock",
    "azure": "Azure",
    "z-ai": "Z.AI",
    "moonshotai": "Moonshot AI",
    "minimax": "MiniMax",
    "sambanova": "SambaNova",
    "deepinfra": "DeepInfra",
    "deepseek": "DeepSeek",
    "stepfun": "StepFun",
    "fireworks": "Fireworks",
    "together": "Together",
    "novita": "Novita",
    "crusoe": "Crusoe",
    "anthropic": "Anthropic",
    "openai": "OpenAI",
    "meta": "Meta",
}

# Model and provider names that are also ordinary words, package names or people. The blind scrub
# (pipeline/blind.py, as WEAK_NAMES) replaces them only where the text says who the model or provider
# IS, so the judge's leak check (funnel/t2_judge/judge.py) must not forbid them everywhere.
ORDINARY_WORD_NAMES = (
    "openai", "anthropic", "claude", "gemini", "gemma", "llama", "mistral", "meta", "google", "microsoft", "alibaba",
    "moonshot", "kimi", "grok", "groq", "hermes", "glm", "together", "fireworks", "chutes", "azure", "bedrock", "vertex",
    "hyperbolic", "lambda", "nvidia", "cohere", "perplexity", "baidu", "tencent", "bytedance",
)


def provider_key(name: str) -> str:
    """One comparable key for a display name or an endpoint slug (with or without a region)."""
    text = name.strip()
    base = text.lower().split("/", 1)[0].strip()
    return SLUG_DISPLAY_NAME.get(base, text if "/" not in text else base).casefold()


def pin_name_forms(pin: str) -> list[str]:
    """Every form in which a pin's provider can appear in text: the pin as written, the slug without
    its region ("google-vertex"), and the display name a response reports ("Google"). Used by the
    blinding scrub lists. Case-insensitive duplicates are dropped; the pin itself comes first."""
    text = pin.strip()
    if not text:
        return []
    base = text.split("/", 1)[0].strip()
    display = SLUG_DISPLAY_NAME.get(base.lower())
    out: list[str] = []
    for form in (text, base, display):
        if form and form.casefold() not in {o.casefold() for o in out}:
            out.append(form)
    return out


def provider_matches_pin(provider: str, pins: Iterable[str]) -> bool:
    """True when `provider` (as a response reported it) is one of `pins` (names or slugs)."""
    key = provider_key(provider)
    return any(provider_key(p) == key for p in pins if p.strip())
