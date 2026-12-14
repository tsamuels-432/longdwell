"""Configuration as the code sees it: every file validated by core.config, plus resolved run sets."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter

from console.api import estimate
from console.api.deps import Settings
from console.api.settings import ConsoleSettings
from core import config as cfg

router = APIRouter(prefix="/api/config", tags=["config"])

_LOADERS = {
    "models": ("models.yaml", cfg.load_models),
    "arms": ("arms.yaml", cfg.load_arms),
    "limits": ("limits.yaml", cfg.load_limits),
    "budget": ("budget.yaml", cfg.load_budget),
    "prices": ("prices.yaml", cfg.load_prices),
}


def load_all(settings: ConsoleSettings) -> dict[str, dict[str, Any]]:
    """Load each config file on its own so one invalid file does not hide the others."""
    out: dict[str, dict[str, Any]] = {}
    for key, (filename, loader) in _LOADERS.items():
        path = settings.configs / filename
        try:
            model = loader(path)
            out[key] = {"file": f"configs/{filename}", "valid": True, "error": None, "data": model.model_dump(mode="json"),
                        "model": model}
        except (cfg.ConfigError, ValueError) as exc:
            out[key] = {"file": f"configs/{filename}", "valid": False, "error": str(exc), "data": None, "model": None}
    return out


def model_key_lookup(models: cfg.ModelsConfig | None) -> dict[str, str]:
    """Map every spelling of a subject model (config key, full id, id without the routing prefix)
    to its config key, so run rows can be matched to the planned grid whichever one ingest stores."""
    lookup: dict[str, str] = {}
    if models is None:
        return lookup
    for key, subject in models.subjects.items():
        lookup[key] = key
        lookup[subject.id] = key
        lookup[cfg._norm_model_id(subject.id)] = key
    return lookup


def resolve_run_sets(settings: ConsoleSettings, loaded: dict[str, dict[str, Any]] | None = None) -> list[dict[str, Any]]:
    loaded = loaded or load_all(settings)
    models: cfg.ModelsConfig | None = loaded["models"]["model"]
    limits: cfg.LimitsConfig | None = loaded["limits"]["model"]
    prices: cfg.PricesConfig | None = loaded["prices"]["model"]
    budget: cfg.BudgetConfig | None = loaded["budget"]["model"]
    out = []
    order = list(budget.gates) if budget else []

    def position(path) -> tuple[int, str]:
        return (order.index(path.stem) if path.stem in order else len(order), path.stem)

    for path in sorted((settings.configs / "runs").glob("*.yaml"), key=position):
        entry: dict[str, Any] = {"file": f"configs/runs/{path.name}", "name": path.stem, "valid": False, "error": None}
        try:
            rs = cfg.load_run_set(path, models=models) if models else cfg.load_run_set(path)
        except (cfg.ConfigError, ValueError) as exc:
            entry["error"] = str(exc)
            out.append(entry)
            continue
        entry.update({
            "valid": True,
            "version": rs.version,
            "log_dir": rs.log_dir,
            "tasks": [{"task": t, "tier": cfg.TASK_TIERS.get(t) or cfg.ALTERNATE_TASKS.get(t, "")} for t in rs.tasks],
            "arms": rs.arms,
            "models": rs.models,
            "epochs": rs.epochs,
            "epoch_indices": rs.epoch_indices,
            "seeds": rs.seeds.model_dump(),
            "max_samples": rs.max_samples,
            "max_connections": rs.max_connections,
            "n_cells": len(rs.cells()),
            "n_runs": rs.n_runs,
            "sha256": rs.sha256(),
            "note": rs.note,
            "limits": {m: limits.for_model(m).model_dump() for m in rs.models} if limits else {},
            "ceiling_usd": budget.gates.get(rs.version) if budget else None,
            "pooled_versions": budget.pooled_versions(rs.version) if budget and rs.version in budget.gates else [rs.version],
            "estimate": estimate.for_run_set(rs, prices, budget.estimate_margin if budget else 0.2) if prices else None,
        })
        out.append(entry)
    return out


@router.get("")
def get_config(settings: Settings) -> dict[str, Any]:
    loaded = load_all(settings)
    files = {k: {kk: vv for kk, vv in v.items() if kk != "model"} for k, v in loaded.items()}
    project_error = None
    if all(v["valid"] for v in loaded.values()):
        try:  # cross-file checks (prices for every enabled subject, overrides name real models)
            models, prices, limits = loaded["models"]["model"], loaded["prices"]["model"], loaded["limits"]["model"]
            missing = [k for k, v in models.subjects.items() if v.enabled and k not in prices.models]
            unknown = [m for m in limits.overrides if m not in models.subjects]
            if missing:
                project_error = f"prices.yaml has no price for enabled subjects: {missing}"
            elif unknown:
                project_error = f"limits.yaml overrides unknown models: {unknown}"
        except Exception as exc:  # pragma: no cover - defensive
            project_error = str(exc)
    return {
        "files": files,
        "valid": all(v["valid"] for v in loaded.values()) and project_error is None,
        "cross_check_error": project_error,
        "task_tiers": cfg.TASK_TIERS,
        "alternate_tasks": cfg.ALTERNATE_TASKS,
        "run_sets": resolve_run_sets(settings, loaded),
    }
