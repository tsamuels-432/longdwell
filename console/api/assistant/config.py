"""configs/assistant.yaml, read on every request so an edit applies to the next question."""

from __future__ import annotations

from pathlib import Path

import yaml
from pydantic import BaseModel, ConfigDict, Field


class AssistantConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    model: str = Field(default="anthropic/claude-haiku-5.5", min_length=3, max_length=120, pattern=r"^[A-Za-z0-9._:/~-]+$")
    temperature: float = Field(default=0.0, ge=0.0, le=2.0)
    max_tokens: int = Field(default=4000, ge=200, le=16000)
    max_rows: int = Field(default=5000, ge=1, le=100_000)
    max_repairs: int = Field(default=2, ge=0, le=5)
    history_turns: int = Field(default=6, ge=0, le=30)
    sample_rows: int = Field(default=20, ge=1, le=200)
    stored_rows: int = Field(default=1000, ge=1, le=20_000)
    max_usd_per_day: float = Field(default=1.0, ge=0.0)


class ConfigError(RuntimeError):
    """configs/assistant.yaml does not parse or holds a value out of range."""


def load(configs_dir: Path) -> AssistantConfig:
    path = configs_dir / "assistant.yaml"
    if not path.is_file():
        return AssistantConfig()
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        if not isinstance(raw, dict):
            raise ValueError("the file must be a mapping")
        return AssistantConfig(**raw)
    except Exception as exc:  # yaml.YAMLError, pydantic.ValidationError, ValueError
        raise ConfigError(f"configs/assistant.yaml is not usable: {str(exc)[:400]}") from exc
