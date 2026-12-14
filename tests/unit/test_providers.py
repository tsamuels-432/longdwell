"""core.providers: a provider pin given as an OpenRouter slug matches the display name a response reports."""

from __future__ import annotations

import pytest

from core.providers import pin_name_forms, provider_key, provider_matches_pin


@pytest.mark.parametrize("provider, pins", [
    ("Google", ["google-vertex/global"]),           # muse_ember, batch 3: slug with region
    ("Google", ["google-vertex"]),
    ("Google AI Studio", ["google-ai-studio"]),
    ("Fireworks", ["fireworks"]),
    ("DeepInfra", ["DeepInfra"]),                   # display-name pins keep working
    ("Z.AI", ["z-ai"]),
    ("Novita", ["DeepInfra", "novita"]),
    ("Anthropic", [" Anthropic "]),
])
def test_matches(provider: str, pins: list[str]) -> None:
    assert provider_matches_pin(provider, pins)


@pytest.mark.parametrize("provider, pins", [
    ("Novita", ["DeepInfra"]),                       # the e2e drift fixture stays drift
    ("Google AI Studio", ["google-vertex/global"]),  # another Google endpoint is a different provider
    ("Google", ["google-ai-studio"]),
    ("Meta", ["google-vertex/global"]),
    ("Fireworks", ["fireworks-ai"]),                 # an unknown slug is not guessed at
    ("Google", []),
    ("Google", ["", " "]),
])
def test_drift_still_flagged(provider: str, pins: list[str]) -> None:
    assert not provider_matches_pin(provider, pins)


def test_key() -> None:
    assert provider_key("google-vertex/global") == provider_key("Google") == "google"
    assert provider_key("Google AI Studio") == "google ai studio"


@pytest.mark.parametrize("pin, forms", [
    ("google-vertex/global", ["google-vertex/global", "google-vertex", "Google"]),
    ("google-vertex", ["google-vertex", "Google"]),
    ("moonshotai", ["moonshotai", "Moonshot AI"]),
    ("DeepInfra", ["DeepInfra"]),              # a display-name pin: nothing to add
    ("deepinfra", ["deepinfra"]),              # case-only difference is not a new form
    ("Crusoe", ["Crusoe"]),
    ("  ", []),
])
def test_pin_name_forms(pin, forms):
    assert pin_name_forms(pin) == forms
