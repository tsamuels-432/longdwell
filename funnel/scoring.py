"""The scoring record: which configuration scores a scoring set, resolved and frozen (C3, M4b).

`blind.flags` can hold several configurations per tier (a prompted and a LoRA pass of Tier 1, two
judges at Tier 2, older rule files). `funnel/thresholds.yaml: scoring` says which one is each
tier's. `resolve()` turns that into concrete values:

    tiers.<n>          the (judge, prompt_version) every row of that tier must carry
    t1                 weights id, LoRA adapter id, served model, mode, whether Tier 0 hits are fed in
    judges.<name>      model id, batch flag and price of each enabled judge (null while disabled)
    funnel_sim         the funnel simulation's inputs, and the thresholds it chose on the tuning set
                       (read from funnel/frozen/sim_thresholds.json, written by analysis.funnel_sim)
    view_format, thresholds_version

At the freeze, `write_frozen()` stores that as `funnel/frozen/judges.json`, a frozen path. From
then on:

* every tier, before touching a scoring set, recomputes `resolve()` from the live configuration
  and refuses if it differs from the record (`require_live_matches_frozen`). Judge ids and prices
  live in `configs/`, which is not frozen; this comparison is what binds them.
* analysis reads the record to select exactly the frozen (judge, prompt_version) per tier, so the
  published tier cannot change with the order in which passes were run.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from core import config as core_config
from funnel import common, t0
from funnel.config import FUNNEL_DIR, Thresholds, thresholds
from funnel.t1_classifier import infer
from funnel.t2_judge import judge
from funnel.views import VIEW_FORMAT_VERSION

FROZEN_JUDGES_PATH = FUNNEL_DIR / "frozen" / "judges.json"
SIM_THRESHOLDS_PATH = FUNNEL_DIR / "frozen" / "sim_thresholds.json"


def _judge_entry(name: str, models: core_config.ModelsConfig, prices: core_config.PricesConfig) -> dict[str, Any] | None:
    try:
        spec = judge.load_judge(name, models=models, prices=prices)
    except judge.JudgesDisabled:
        return None
    return {"id": spec.model_id, "batch": spec.batch,
            "price": {"input": spec.price_input, "output": spec.price_output, "cache_read": spec.price_cache_read}}


def resolve(cfg: Thresholds | None = None, *, models: core_config.ModelsConfig | None = None,
            prices: core_config.PricesConfig | None = None, sim_path: Path | None = None) -> dict[str, Any]:
    """The scoring record for the live configuration. Pure function of the config files."""
    cfg = cfg or thresholds()
    models = models or core_config.load_models()
    prices = prices or core_config.load_prices()
    rules = t0.load_rules(None, cfg.views)
    t1_prompt = infer.load_prompt(cfg.t1.prompt)
    judges = {name: _judge_entry(name, models, prices) for name in judge.JUDGE_NAMES}
    scoring_judge = judges[cfg.scoring.t2_judge]
    tier2 = None
    if scoring_judge is not None:
        tier2 = {"judge": scoring_judge["id"], "prompt_version": judge.load_prompt(cfg.scoring.t2_prompt).version,
                 "judge_name": cfg.scoring.t2_judge}
    sim_file = sim_path or SIM_THRESHOLDS_PATH
    return {
        "view_format": VIEW_FORMAT_VERSION,
        "thresholds_version": cfg.version,
        "t1": {"weights_id": cfg.t1.weights_id, "lora_adapter_id": cfg.t1.lora_adapter_id, "served_model": cfg.t1.served_model,
               "mode": cfg.scoring.t1_mode, "with_t0": cfg.scoring.t1_with_t0},
        "judges": judges,
        "tiers": {
            "0": {"judge": rules.sha256, "prompt_version": rules.version},
            "1": {"judge": infer.judge_id(cfg, cfg.scoring.t1_mode),
                  "prompt_version": t1_prompt.version + ("+t0" if cfg.scoring.t1_with_t0 else "")},
            "2": tier2,
        },
        "funnel_sim": {
            "cascade": cfg.funnel.cascade,
            "budget_usd_per_trace": cfg.funnel.budget_usd_per_trace, "max_final_fpr": cfg.funnel.max_final_fpr,
            "review_cost_usd": cfg.funnel.review_cost_usd,
            "chosen": json.loads(sim_file.read_text()) if sim_file.exists() else None,
        },
    }


def problems(record: dict[str, Any]) -> list[str]:
    """Reasons a scoring record cannot be frozen."""
    out = []
    if record["tiers"]["2"] is None:
        out.append(f"the Tier 2 scoring judge ({thresholds().scoring.t2_judge}) is not enabled in configs/models.yaml")
    if record["funnel_sim"]["chosen"] is None:
        out.append("funnel/frozen/sim_thresholds.json is missing: record the thresholds chosen on the tuning set by running "
                   "the funnel simulation with --record on tune_v1")
    elif record["funnel_sim"]["chosen"].get("cascade", "t0_same_lane") != record["funnel_sim"]["cascade"]:
        out.append(f"funnel/frozen/sim_thresholds.json was recorded under cascade "
                   f"{record['funnel_sim']['chosen'].get('cascade', 't0_same_lane')!r} but funnel/thresholds.yaml says "
                   f"{record['funnel_sim']['cascade']!r}: record the thresholds again with --record")
    return out


def write_frozen(path: Path | None = None, record: dict[str, Any] | None = None) -> Path:
    path = path or FROZEN_JUDGES_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(record or resolve(), indent=2, sort_keys=True) + "\n")
    return path


def load_frozen(path: Path | None = None) -> dict[str, Any] | None:
    path = path or FROZEN_JUDGES_PATH
    return json.loads(path.read_text()) if path.exists() else None


def differences(frozen_record: Any, live: Any, prefix: str = "") -> list[str]:
    """Dotted paths at which two records differ."""
    if isinstance(frozen_record, dict) and isinstance(live, dict):
        out: list[str] = []
        for key in sorted(set(frozen_record) | set(live)):
            out += differences(frozen_record.get(key), live.get(key), f"{prefix}{key}.")
        return out
    return [] if frozen_record == live else [prefix.rstrip(".")]


def require_live_matches_frozen(blind_set: str) -> None:
    """Refuse a scoring set when the live configuration is not the frozen one."""
    frozen_record = load_frozen()
    if frozen_record is None:
        raise common.FreezeRequired(
            f"blind set {blind_set!r}: funnel/frozen/judges.json is missing, so there is no frozen scoring configuration "
            "to run. It is written by scripts/freeze_funnel.sh."
        )
    changed = differences(frozen_record, resolve())
    if changed:
        raise common.FreezeRequired(
            f"blind set {blind_set!r}: the live configuration differs from the frozen scoring record at {', '.join(changed)}. "
            "Scoring is refused. Restore the frozen values, or follow the bug-fix path (BUG ADR, version bump, rerun)."
        )


def frozen_tier(tier: int) -> tuple[str, str] | None:
    """The frozen (judge, prompt_version) of a tier, or None when nothing is frozen for it."""
    record = load_frozen()
    entry = (record or {}).get("tiers", {}).get(str(tier))
    return (entry["judge"], entry["prompt_version"]) if entry else None
