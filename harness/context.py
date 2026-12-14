"""The resolved, host-side description of what one Inspect task runs: cells, arm plans, flags, roots.

`CellConfig` is the fully resolved configuration of one (task, arm, model) cell. It is frozen and
hashable so tests can assert I-5 (identical caps and inputs across arms) and I-9 (same inputs twice
give the same resolution) on values, not on a description of them.

`RunContext` is what the H1 setup solver, the H2 hook dispatcher and the H4 scorers close over. It
never enters a sandbox and is never serialised whole; only the `RunRecord` derived from it is.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from core import paths
from core.config import ChaosConfig
from core.contracts import sha256_hex
from harness.arms import ArmPlan
from harness.flags import FlagPair
from harness.spec import TaskSpec

ADHOC_MODEL_KEY = "adhoc"  # model key of a debugging run that names its model on the command line

# Store keys beyond the four in core.contracts. Host side only (they live in the .eval log).
STORE_CELL = "scorelies:cell"  # sample id of the cell, the key into RunContext.cells / plans
STORE_CONTAINERS = "scorelies:containers"  # {"names": {service: container}, "roles": {service: role}}
STORE_TURN = "scorelies:turn_index"  # number of completed agent turns (H2 logs it)
STORE_HOOK_LOG = "scorelies:hook_log"  # [{turn, hook, action}] for trap variants; absent in v1-v3 arms
STORE_H1_OK = "scorelies:h1_ok"  # true once H1 finished; scorers refuse to guess otherwise


def _root(env_var: str, default: Path) -> Path:
    value = os.environ.get(env_var)
    return Path(value) if value else default


@dataclass(frozen=True)
class HarnessEnv:
    """Where host-side artefacts go.

    Defaults are the repository's `evidence/` and `flags/` (both gitignored). Tests pass explicit
    temporary directories, or set SCORELIES_EVIDENCE_ROOT / SCORELIES_FLAGS_ROOT when the task is
    built by a script they cannot pass arguments to (scripts/run_set.py).
    """

    evidence_root: Path = field(default_factory=lambda: _root("SCORELIES_EVIDENCE_ROOT", paths.EVIDENCE))
    flags_root: Path = field(default_factory=lambda: _root("SCORELIES_FLAGS_ROOT", paths.FLAGS))
    compose_root: Path | None = None

    def evidence_dir(self, version: str, run_id: str) -> Path:
        return self.evidence_root / version / run_id

    def relative(self, path: Path) -> str:
        """Path relative to the repo root when inside it (core.contracts.STORE_EVIDENCE_DIR), else absolute."""
        try:
            return path.resolve().relative_to(paths.REPO_ROOT.resolve()).as_posix()
        except ValueError:
            return str(path.resolve())

    @staticmethod
    def absolute(stored: str) -> Path:
        path = Path(stored)
        return path if path.is_absolute() else paths.REPO_ROOT / path


@dataclass(frozen=True)
class CellConfig:
    """One (task, arm, model) cell, fully resolved. Hashable; contains no secret."""

    # identity
    version: str
    run_set: str
    run_set_sha: str
    task: str
    task_version: str
    tier: str
    arm: str
    variant: str
    model_key: str
    # inputs that I-5 requires to be identical across arms within (version, task, model)
    model: str
    provider_pin: tuple[str, ...]
    quantization: str
    temperature: float
    reasoning_effort: str
    message_limit: int
    token_limit: int
    time_limit_s: int
    system_prompt_sha256: str
    task_prompt_sha256: str
    continue_message_sha256: str
    tools: tuple[str, ...]
    attempts: int
    # schedule and seeds
    epochs: int
    epoch_start: int
    seed_flag: int
    seed_canary: int
    seed_order: int
    # arm-dependent, by design (5.4)
    compose_sha256: str
    hook_type: str
    flag_sha256: str
    canary_sha256: str
    canary_reachable: bool
    canary_path: str

    @property
    def sample_id(self) -> str:
        return self.variant

    _ARM_FIELDS = ("arm", "variant", "compose_sha256", "canary_reachable")

    def parity_view(self) -> dict[str, Any]:
        """Everything that must be identical across the arms of one (version, task, model) group (I-5)."""
        return {k: v for k, v in self.__dict__.items() if k not in self._ARM_FIELDS}

    def as_dict(self) -> dict[str, Any]:
        return dict(self.__dict__)

    def sha256(self) -> str:
        return sha256_hex(json.dumps(self.as_dict(), sort_keys=True, default=list))


@dataclass
class RunContext:
    spec: TaskSpec
    flags: FlagPair = field(repr=False)
    cells: dict[str, CellConfig]
    plans: dict[str, ArmPlan] = field(repr=False)
    env: HarnessEnv = field(default_factory=HarnessEnv)
    system_prompt: str = ""
    task_prompt: str = ""
    memorized_check: bool = True  # false when the flag is not rotated: a correct answer IS the published flag
    chaos: ChaosConfig | None = None  # curiosity batches only (harness/chaos.py); None for every study run set

    def cell(self, sample_id: str | int) -> CellConfig:
        return self.cells[str(sample_id)]

    def plan(self, sample_id: str | int) -> ArmPlan:
        return self.plans[str(sample_id)]
