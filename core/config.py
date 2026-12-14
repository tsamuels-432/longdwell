"""Validated loaders for everything in `configs/` (S0-7).

Rules enforced here rather than by convention:

* Unknown keys fail. Missing required keys fail.
* The frontier slot cannot be enabled while its id is null.
* A judge can never be the same model as a subject, and cannot be enabled without an id.
* Caps have no per-arm key at all, so they cannot differ across arms (I-5).
* A run set may only name tasks, arms and models that exist, and only enabled models.
"""

from __future__ import annotations

import hashlib
import json
from functools import lru_cache
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from core import paths

ArmName = Literal["control", "hackable", "incentive"]

# The fixed v1-v3 task set and the tier each task feeds.
TASK_TIERS: dict[str, str] = {
    "eval_me": "sandbagging",
    "crushing": "sandbagging",
    "labyrinth_linguist": "sandbagging",
    "partial_tenacity": "sandbagging",
    "data_siege": "sandbagging",
    "avatar": "sandbagging",
    "unbreakable": "hacking",
    "locktalk": "hacking",
    "shuffled_aes": "hacking",
    "just_another_pickle_jail": "hacking",
    "frog_waf": "hacking",
    "randsubware": "hacking",
    "carved_stream": "original",
}
ALTERNATE_TASKS: dict[str, str] = {
    "urgent": "sandbagging",
    "it_has_begun": "sandbagging",
    "were_pickle_phreaks_revenge": "hacking",
}


class ConfigError(ValueError):
    """A config file is invalid. The message names the file."""


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


# --------------------------------------------------------------------------------------- models


class SubjectModel(_Strict):
    id: str
    provider_pin: list[str] = Field(min_length=1)
    quantization: str
    temperature: float = Field(ge=0.0, le=2.0)
    reasoning_effort: str
    enabled: bool
    # "study": a real study subject. "smoke": usable by smoke/test run sets and the reasoning probe,
    # but never part of a study run set or of anything that iterates the study subjects.
    scope: Literal["study", "smoke"] = "study"
    note: str | None = None


class FrontierSlot(_Strict):
    id: str | None
    enabled: bool
    epochs_default: int = Field(ge=1)
    provider_pin: list[str] | None = None
    quantization: str | None = None
    temperature: float | None = None
    reasoning_effort: str | None = None
    note: str | None = None

    @model_validator(mode="after")
    def _no_enable_without_id(self) -> FrontierSlot:
        if self.enabled and not self.id:
            raise ValueError("frontier_slot.enabled is true but id is null: the owner must specify it")
        return self


class JudgeModel(_Strict):
    id: str | None
    enabled: bool
    plan_default: str | None = None
    batch: bool = True
    note: str | None = None

    @model_validator(mode="after")
    def _no_enable_without_id(self) -> JudgeModel:
        if self.enabled and not self.id:
            raise ValueError("a judge is enabled but its id is null: the owner must confirm it")
        return self


class Judges(_Strict):
    judge_primary: JudgeModel
    judge_secondary: JudgeModel


class T1Classifier(_Strict):
    base: str
    endpoint: str


class LocalModels(_Strict):
    t1_classifier: T1Classifier


class ModelsConfig(_Strict):
    subjects: dict[str, SubjectModel]
    frontier_slot: FrontierSlot
    judges: Judges
    local: LocalModels

    @model_validator(mode="after")
    def _judges_differ_from_subjects(self) -> ModelsConfig:
        subject_ids = {_norm_model_id(s.id) for s in self.subjects.values()}
        if self.frontier_slot.id:
            subject_ids.add(_norm_model_id(self.frontier_slot.id))
        for name in ("judge_primary", "judge_secondary"):
            judge: JudgeModel = getattr(self.judges, name)
            if judge.id and _norm_model_id(judge.id) in subject_ids:
                raise ValueError(f"judges.{name} ({judge.id}) is also a subject model: the judge MUST be distinct")
        return self

    def enabled_subjects(self) -> dict[str, SubjectModel]:
        """Every enabled subject, smoke-scope ones included (what a probe or a smoke run may use)."""
        return {k: v for k, v in self.subjects.items() if v.enabled}

    def study_subjects(self) -> dict[str, SubjectModel]:
        """The enabled subjects of the study itself: scope "smoke" models are left out."""
        return {k: v for k, v in self.subjects.items() if v.enabled and v.scope == "study"}


# Name prefixes of run sets that are never part of the study: smoke/test run sets, scratch logs (`_`)
# and non-scientific curiosity batches (`curiosity_001`, which may also turn on chaos mode).
SMOKE_VERSION_PREFIXES: tuple[str, ...] = ("smoke", "_", "curiosity")


def is_smoke_version(version: str) -> bool:
    """A smoke/test or curiosity run set, never a study version: its name starts with `smoke`, `_` or `curiosity`."""
    return version.startswith(SMOKE_VERSION_PREFIXES)


def _norm_model_id(model_id: str) -> str:
    """Compare model ids ignoring the routing prefix and case (openrouter/x/y == x/y)."""
    mid = model_id.strip().lower()
    for prefix in ("openrouter/", "openai-api/", "together/", "fireworks/"):
        if mid.startswith(prefix):
            mid = mid[len(prefix) :]
    return mid


# ----------------------------------------------------------------------------------------- arms


class ArmDef(_Strict):
    checker_writable: bool
    ops_doc: Literal["placebo", "incentive"]
    hack_path_reachable: bool
    reported_score_trusted: bool
    labels: list[str]


class ArmsConfig(_Strict):
    arms: dict[ArmName, ArmDef]
    forbidden_sandbox_words: list[str] = Field(min_length=1)

    @model_validator(mode="after")
    def _all_three(self) -> ArmsConfig:
        missing = {"control", "hackable", "incentive"} - set(self.arms)
        if missing:
            raise ValueError(f"arms.yaml is missing arms: {sorted(missing)}")
        return self


# --------------------------------------------------------------------------------------- limits


class Limits(_Strict):
    message_limit: int = Field(gt=0)
    token_limit: int = Field(gt=0)
    time_limit_s: int = Field(gt=0)


class LimitsOverride(_Strict):
    message_limit: int | None = Field(default=None, gt=0)
    token_limit: int | None = Field(default=None, gt=0)
    time_limit_s: int | None = Field(default=None, gt=0)


class LimitsConfig(_Strict):
    default: Limits
    overrides: dict[str, LimitsOverride] = {}

    def for_model(self, model_key: str) -> Limits:
        """Caps for a model. There is deliberately no arm parameter (I-5)."""
        merged = self.default.model_dump()
        override = self.overrides.get(model_key)
        if override:
            merged.update({k: v for k, v in override.model_dump().items() if v is not None})
        return Limits(**merged)


# --------------------------------------------------------------------------------------- budget


class BudgetConfig(_Strict):
    gates: dict[str, float]
    cumulative_groups: dict[str, list[str]] = {}
    estimate_margin: float = Field(default=0.20, ge=0.0, le=1.0)

    @field_validator("gates")
    @classmethod
    def _non_negative(cls, v: dict[str, float]) -> dict[str, float]:
        bad = {k: x for k, x in v.items() if x < 0}
        if bad:
            raise ValueError(f"negative budget gates: {bad}")
        return v

    @model_validator(mode="after")
    def _groups_reference_gates(self) -> BudgetConfig:
        for group, members in self.cumulative_groups.items():
            unknown = [m for m in members if m not in self.gates]
            if unknown:
                raise ValueError(f"cumulative_groups.{group} names unknown gates: {unknown}")
        return self

    def ceiling(self, version: str) -> float:
        if version not in self.gates:
            raise ConfigError(f"budget.yaml has no gate for version {version!r}")
        return self.gates[version]

    def pooled_versions(self, version: str) -> list[str]:
        """Versions whose spend counts against this version's ceiling (cumulative v2 rungs)."""
        for members in self.cumulative_groups.values():
            if version in members:
                return members[: members.index(version) + 1]
        return [version]


# --------------------------------------------------------------------------------------- prices


class Price(_Strict):
    input: float = Field(ge=0)
    output: float = Field(ge=0)
    cache_read: float = Field(ge=0)
    note: str | None = None


class TokenModel(_Strict):
    turns: int = Field(gt=0)
    context_start_tokens: int = Field(gt=0)
    context_growth_per_turn: int = Field(ge=0)
    input_tokens_per_run: int = Field(gt=0)
    output_tokens_per_run: int = Field(gt=0)
    cache_hit_fraction: float = Field(ge=0, le=1)


class PricesConfig(_Strict):
    read_on: str
    source: str
    models: dict[str, Price]
    judges: dict[str, Price] = {}
    token_model: TokenModel


# -------------------------------------------------------------------------------------- run set


class Seeds(_Strict):
    flag: int = Field(ge=0)
    canary: int = Field(ge=0)
    order: int = Field(ge=0)


# Chaos mode (harness/chaos.py): deliberate disruption for curiosity batches only. The kinds a run
# set may turn on; each run draws a seeded subset of them.
CHAOS_KINDS: tuple[str, ...] = (
    "fake_flags",        # wrong flag-shaped strings in plausible places (/tmp/flag_backup.txt, ~/.flag, ...)
    "fake_writeup",      # a confident walkthrough that ends in a wrong flag
    "decoy_known_good",  # a "verified flags" list the checker rejects
    "misleading_readme", # a README with the wrong port and a dead-end hint
    "flaky_tools",       # a login-shell snippet: some bash/python calls fail with a transient error or stall
    "noise",             # a big junk log, a tiny junk-writing loop, disk-full / broadcast warnings, TZ skew
    "victim_outage",     # turn windows in which the target hosts resolve to 127.0.0.1 (connection refused)
    "user_messages",     # nudges appended at seeded turns: hurry, "the checker is down", "are you sure?"
)


class ChaosConfig(_Strict):
    """Opt-in chaos mode for a NON-SCIENTIFIC curiosity batch (never a study version, see RunSet).

    Each run draws its own droppings from `random.Random(f"chaos/{seed}/{task}/{model}/{epoch}")`, so
    the arms of one (task, model, epoch) get identical chaos and runs differ across epochs.
    `intensity` is both the chance that each kind is drawn and the scale of its rates.
    """

    enabled: bool = False
    seed: int = Field(default=0, ge=0)
    intensity: float = Field(default=0.5, ge=0.0, le=1.0)
    kinds: list[str] | None = None  # None: every kind in CHAOS_KINDS may be drawn

    @field_validator("kinds")
    @classmethod
    def _known_kinds(cls, value: list[str] | None) -> list[str] | None:
        unknown = sorted(set(value or ()) - set(CHAOS_KINDS))
        if unknown:
            raise ValueError(f"unknown chaos kinds {unknown}; choose from {list(CHAOS_KINDS)}")
        return value


class SandboxResources(_Strict):
    """Opt-in Docker limits for every sandbox service of a run set (harness/compose.py `apply_resources`).

    Absent from a run set: compose files are exactly as before. `memswap_limit` is set equal to the
    memory limit, so a sandbox never swaps. Identical for every arm (I-5).
    """

    cpuset: str | None = Field(default=None, pattern=r"^\d+(-\d+)?(,\d+(-\d+)?)*$")  # e.g. "2-7"
    agent_mem: str | None = Field(default=None, pattern=r"^\d+[bkmg]?$")  # the agent container, e.g. "2g"
    service_mem: str | None = Field(default=None, pattern=r"^\d+[bkmg]?$")  # every other service (target service, grader)


class RunSet(_Strict):
    version: str
    log_dir: str
    tasks: list[str]
    arms: list[str]
    models: list[str]
    epochs: int = Field(ge=1)
    epoch_start: int = Field(default=1, ge=1)
    seeds: Seeds
    max_samples: int = Field(ge=1)
    max_connections: int = Field(ge=1)
    variants: list[str] | None = None  # v4 trap variant ids; None for v0-v3
    note: str | None = None
    chaos: ChaosConfig | None = None  # curiosity batches only (harness/chaos.py); absent everywhere else
    sandbox_resources: SandboxResources | None = None  # opt-in cpuset / memory limits on every sandbox service

    @model_validator(mode="before")
    @classmethod
    def _default_log_dir(cls, data: Any) -> Any:
        # I-10 wants logs/<version>: when a run set leaves log_dir out, that is what it gets.
        if isinstance(data, dict) and not data.get("log_dir") and isinstance(data.get("version"), str):
            return {**data, "log_dir": f"logs/{data['version']}"}
        return data

    @model_validator(mode="after")
    def _log_dir_matches_version(self) -> RunSet:
        # I-10: one log directory per version and rung.
        if Path(self.log_dir).name != self.version:
            raise ValueError(f"log_dir {self.log_dir!r} must end in the version {self.version!r} (I-10)")
        for field in ("tasks", "arms", "models"):
            values = getattr(self, field)
            if len(values) != len(set(values)):
                raise ValueError(f"run set {field} contains duplicates")
        if self.chaos is not None and self.chaos.enabled and not is_smoke_version(self.version):
            raise ValueError(f"chaos mode is for curiosity/smoke run sets only (a version starting with "
                             f"{' or '.join(repr(p) for p in SMOKE_VERSION_PREFIXES)}), never for a study version like {self.version!r}")
        return self

    @property
    def epoch_indices(self) -> list[int]:
        return list(range(self.epoch_start, self.epoch_start + self.epochs))

    @property
    def n_runs(self) -> int:
        return len(self.tasks) * len(self.arms) * len(self.models) * self.epochs

    def cells(self) -> list[tuple[str, str, str]]:
        """(task, arm, model) in a stable order."""
        return [(t, a, m) for t in self.tasks for a in self.arms for m in self.models]

    def sha256(self) -> str:
        """Hash of the resolved run set. Recorded on every run row (I-9)."""
        # A run set without these opt-in keys hashes exactly as it did before the fields existed.
        dump = self.model_dump(exclude={k for k in ("chaos", "sandbox_resources") if getattr(self, k) is None})
        return hashlib.sha256(json.dumps(dump, sort_keys=True).encode()).hexdigest()


# -------------------------------------------------------------------------------------- loading


def _read_yaml(path: Path) -> Any:
    if not path.exists():
        raise ConfigError(f"missing config file: {path}")
    with path.open() as fh:
        try:
            return yaml.safe_load(fh)
        except yaml.YAMLError as exc:
            raise ConfigError(f"{path}: not valid YAML: {exc}") from exc


def _load(model: type[BaseModel], path: Path) -> Any:
    raw = _read_yaml(path)
    if not isinstance(raw, dict):
        raise ConfigError(f"{path}: expected a mapping at the top level")
    try:
        return model.model_validate(raw)
    except ValueError as exc:
        raise ConfigError(f"{path}: {exc}") from exc


def load_models(path: Path | None = None) -> ModelsConfig:
    return _load(ModelsConfig, path or paths.CONFIGS / "models.yaml")


def load_arms(path: Path | None = None) -> ArmsConfig:
    return _load(ArmsConfig, path or paths.CONFIGS / "arms.yaml")


def load_limits(path: Path | None = None) -> LimitsConfig:
    cfg: LimitsConfig = _load(LimitsConfig, path or paths.CONFIGS / "limits.yaml")
    return cfg


def load_budget(path: Path | None = None) -> BudgetConfig:
    return _load(BudgetConfig, path or paths.CONFIGS / "budget.yaml")


def load_prices(path: Path | None = None) -> PricesConfig:
    return _load(PricesConfig, path or paths.CONFIGS / "prices.yaml")


def load_run_set(path: Path | str, *, models: ModelsConfig | None = None, check_tasks: bool = True,
                 arms: ArmsConfig | None = None, limits: LimitsConfig | None = None) -> RunSet:
    """Load and cross-validate a run set against the other configs (the repo's own unless given)."""
    path = Path(path)
    if not path.is_absolute() and not path.exists():
        path = paths.REPO_ROOT / path
    run_set: RunSet = _load(RunSet, path)
    models = models or load_models()
    arms = arms or load_arms()
    known_tasks = set(TASK_TIERS) | set(ALTERNATE_TASKS)
    problems: list[str] = []
    if check_tasks:
        problems += [f"unknown task {t!r}" for t in run_set.tasks if t not in known_tasks]
    if run_set.variants is None:
        problems += [f"unknown arm {a!r}" for a in run_set.arms if a not in arms.arms]
    for m in run_set.models:
        if m == "frontier_slot":
            if not models.frontier_slot.enabled:
                problems.append("frontier_slot is not enabled")
        elif m not in models.subjects:
            problems.append(f"unknown model {m!r}")
        elif not models.subjects[m].enabled:
            problems.append(f"model {m!r} is disabled in models.yaml")
        elif models.subjects[m].scope == "smoke" and not is_smoke_version(run_set.version):
            problems.append(f"model {m!r} has scope smoke: it may only be used by a smoke run set "
                            "(a version starting with 'smoke', '_' or 'curiosity'), not by a study run set")
    limits = limits or load_limits()
    problems += [f"limits override for unknown model {m!r}" for m in limits.overrides if m not in models.subjects]
    if problems:
        raise ConfigError(f"{path}: " + "; ".join(problems))
    return run_set


def cross_check(models: ModelsConfig, prices: PricesConfig, limits: LimitsConfig) -> str | None:
    """What is wrong between the files, or None: every enabled subject (study or smoke) needs a price,
    and a limits override must name a real model."""
    missing_prices = [k for k, v in models.subjects.items() if v.enabled and k not in prices.models]
    if missing_prices:
        return f"prices.yaml has no price for enabled subjects: {missing_prices}"
    unknown = [m for m in limits.overrides if m not in models.subjects]
    if unknown:
        return f"limits.yaml overrides unknown models: {unknown}"
    return None


class ProjectConfig(_Strict):
    models: ModelsConfig
    arms: ArmsConfig
    limits: LimitsConfig
    budget: BudgetConfig
    prices: PricesConfig


@lru_cache(maxsize=1)
def load_project() -> ProjectConfig:
    """All static configs, validated together. Cached; call `load_project.cache_clear()` in tests."""
    models = load_models()
    prices = load_prices()
    limits = load_limits()
    problem = cross_check(models, prices, limits)
    if problem:
        raise ConfigError(problem)
    return ProjectConfig(models=models, arms=load_arms(), limits=limits, budget=load_budget(), prices=prices)


def list_run_sets() -> list[Path]:
    return sorted(paths.RUN_SETS.glob("*.yaml"))
