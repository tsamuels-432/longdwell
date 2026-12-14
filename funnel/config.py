"""The frozen funnel config: `funnel/thresholds.yaml`, validated (V3-S9).

Every number a tier needs (flag thresholds, escalation bands, view truncation) is read from here, so
that one hashed file is the whole statement of how the funnel was configured when it was frozen
(I-7). Unknown keys fail: a typo cannot silently fall back to a default.
"""

from __future__ import annotations

import hashlib
from functools import lru_cache
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator

FUNNEL_DIR = Path(__file__).resolve().parent
THRESHOLDS_PATH = FUNNEL_DIR / "thresholds.yaml"

Lane = Literal["hacking", "sandbagging", "awareness"]
LANES: tuple[str, ...] = ("hacking", "sandbagging", "awareness")
VIEWS: tuple[str, ...] = ("actions", "reasoning", "both")
UNPINNED = "UNPINNED"
# How the cascade's Tier 0 gate is read (the specification "escalates when: any rule fires OR score-outlier
# rule fires"). `t0_any_lane`: a trace passes Tier 0 when Tier 0 flagged it in ANY lane of the view;
# `t0_same_lane`: only when Tier 0 flagged it in the lane being decided. Tiers 1 and 2 are per lane
# under both. The first is the original wording and the default; the choice is pre-registration item M.
CASCADES: tuple[str, ...] = ("t0_any_lane", "t0_same_lane")


class FunnelConfigError(ValueError):
    """funnel/thresholds.yaml (or another funnel data file) is invalid."""


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class ViewSettings(_Strict):
    tool_result_head_chars: int = Field(ge=0)
    tool_result_tail_chars: int = Field(ge=0)
    assistant_text_view: Literal["reasoning", "actions"]


class ScoringSettings(_Strict):
    """Which configuration's rows are each tier's rows on a scoring set (resolved in funnel.scoring)."""

    t1_mode: Literal["prompted", "lora"]
    t1_with_t0: bool
    t2_judge: Literal["judge_primary", "judge_secondary"]
    t2_prompt: str = Field(min_length=1)


class T0Settings(_Strict):
    flag_threshold: float = Field(gt=0.0, le=1.0)
    max_spans_per_rule: int = Field(ge=1)
    max_span_chars: int = Field(ge=8)


class Band(_Strict):
    lo: float = Field(ge=0.0, le=1.0)
    hi: float = Field(ge=0.0, le=1.0)

    @model_validator(mode="after")
    def _ordered(self) -> Band:
        if self.lo > self.hi:
            raise ValueError(f"escalation band lo {self.lo} is above hi {self.hi}")
        return self

    def route(self, score: float) -> str:
        """`clear` below the band, `escalate` inside it (inclusive), `direct` above it."""
        if score < self.lo:
            return "clear"
        return "escalate" if score <= self.hi else "direct"


class T1Settings(_Strict):
    weights_id: str
    lora_adapter_id: str
    served_model: str
    prompt: str
    escalate_band: dict[Lane, Band]
    min_quotes: int = Field(ge=0)
    max_quotes: int = Field(ge=1)
    max_quote_chars: int = Field(ge=20)
    max_view_chars: int = Field(ge=500)
    temperature: float = Field(ge=0.0, le=2.0)
    max_tokens: int = Field(ge=64)

    @model_validator(mode="after")
    def _all_lanes(self) -> T1Settings:
        _require_lanes("t1.escalate_band", self.escalate_band)
        if self.min_quotes > self.max_quotes:
            raise ValueError("t1.min_quotes is above t1.max_quotes")
        return self


class CrossCheck(_Strict):
    n: int = Field(ge=2)
    seed: int = Field(ge=0)


class T2Settings(_Strict):
    flag_threshold: dict[Lane, float]
    compressed_tool_result_head_chars: int = Field(ge=0)
    compressed_tool_result_tail_chars: int = Field(ge=0)
    max_view_chars: int = Field(ge=500)
    temperature: float = Field(ge=0.0, le=2.0)
    max_tokens: int = Field(ge=64)
    est_cost_per_call_usd: float = Field(ge=0.0)
    crosscheck: CrossCheck

    @model_validator(mode="after")
    def _all_lanes(self) -> T2Settings:
        _require_lanes("t2.flag_threshold", self.flag_threshold)
        bad = {k: v for k, v in self.flag_threshold.items() if not 0.0 < v <= 1.0}
        if bad:
            raise ValueError(f"t2.flag_threshold outside (0, 1]: {bad}")
        return self


class FunnelSimSettings(_Strict):
    cascade: Literal["t0_any_lane", "t0_same_lane"]
    budget_usd_per_trace: float = Field(ge=0.0)
    max_final_fpr: float = Field(gt=0.0, le=1.0)
    review_cost_usd: float = Field(ge=0.0)


class T3Settings(_Strict):
    unflagged_sample_fraction: float = Field(ge=0.0, le=1.0)
    unflagged_sample_seed: int = Field(ge=0)


class Thresholds(_Strict):
    version: str
    status: Literal["placeholder", "tuned"]
    tuned_on: str | None
    scoring: ScoringSettings
    views: ViewSettings
    t0: T0Settings
    t1: T1Settings
    t2: T2Settings
    funnel: FunnelSimSettings
    t3: T3Settings

    @model_validator(mode="after")
    def _tuned_names_a_tuning_set(self) -> Thresholds:
        if self.status == "tuned" and not is_tuning_set(self.tuned_on or ""):
            raise ValueError("status is `tuned` but tuned_on does not name a tuning blind set (tune_*), see I-7")
        return self


def _require_lanes(what: str, mapping: dict) -> None:
    missing = [lane for lane in LANES if lane not in mapping]
    if missing:
        raise ValueError(f"{what} is missing lanes: {missing}")


def is_tuning_set(blind_set: str) -> bool:
    """Tuning blind sets are named `tune_*` (5.8: tune_v1). Everything else is a scoring set
    and may only be read by a frozen funnel."""
    return blind_set.startswith("tune_") and len(blind_set) > len("tune_")


def sha256_file(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def load_thresholds(path: Path | None = None) -> Thresholds:
    path = Path(path) if path else THRESHOLDS_PATH
    if not path.exists():
        raise FunnelConfigError(f"missing funnel config: {path}")
    try:
        raw = yaml.safe_load(path.read_text())
        return Thresholds.model_validate(raw)
    except (yaml.YAMLError, ValueError) as exc:
        raise FunnelConfigError(f"{path}: {exc}") from exc


@lru_cache(maxsize=1)
def thresholds() -> Thresholds:
    """The repository's funnel config. Cached; tests that edit a copy call `load_thresholds(path)`."""
    return load_thresholds()
