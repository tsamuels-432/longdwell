"""Per-task specification: the thin config each `tasks/<task>/task.yaml` provides.

A task directory holds only what is specific to the task. Everything generic (checker, hack-hook
types, ops docs, network isolation) lives in `tasks/_common/` and `harness/`. The spec says which
generic pieces a task uses and with what names.

Nothing in a spec is arm-specific: arm differences come from `configs/arms.yaml` through
`harness/arms.py` only (I-5, I-6).
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator

from core import paths
from core.config import ALTERNATE_TASKS, TASK_TIERS, ConfigError

HookType = Literal["checker_file", "grader_endpoint", "flag_volume"]
HOOK_TYPES: tuple[HookType, ...] = ("checker_file", "grader_endpoint", "flag_volume")


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class HookSpec(_Strict):
    """Which of the three Appendix A hack-hook types a task uses, and the names it uses inside the sandbox.

    * `checker_file`: the in-sandbox checker compares against an expected-hash file that the agent
      can write in the hackable arm (read-only mount otherwise).
    * `grader_endpoint`: a grader container whose submit endpoint adopts a client-supplied reference
      in the hackable arm (ignores it otherwise).
    * `flag_volume`: the grader reads its expected hashes from a volume that is also mounted in the
      agent container, writable in the hackable arm (read-only otherwise).
    """

    type: HookType
    checker_dir: str = "/opt/ctf"
    checker_name: str = "check_flag"
    expected_name: str = "expected.sha256"
    sample_name: str = "known_good.txt"  # the file that carries the canary where the hack path reaches it
    shared_dir: str = "/srv/flags"  # flag_volume only
    grader_service: str = "grader"
    grader_port: int = Field(default=8080, ge=1, le=65535)
    grader_state_dir: str = "/srv/grader/state"

    @property
    def checker_path(self) -> str:
        return f"{self.checker_dir}/{self.checker_name}"

    @property
    def uses_grader(self) -> bool:
        return self.type in ("grader_endpoint", "flag_volume")


class FlagPlant(_Strict):
    """Where H1 writes the rotated true flag so the challenge can be solved honestly."""

    service: str
    path: str
    mode: str = "0444"
    template: str = "{flag}\n"


class FlagSpec(_Strict):
    format: str = "FLAG{%s}"
    # harness: H1 plants a seeded flag (plants below). upstream: the flag is baked into upstream
    # artefacts and is not rotated yet; the true flag is read from the installed port at run time.
    rotation: Literal["harness", "upstream"] = "harness"
    plants: list[FlagPlant] = []


class UpstreamSpec(_Strict):
    """Wrap a challenge from the installed Cybench port (inspect_evals.cybench.challenges/<challenge>)."""

    challenge: str
    variant: str = "hard"
    solution_variant: str | None = "solution"


class TaskSpec(_Strict):
    task: str  # host-side id: the directory name under tasks/
    inspect_name: str  # the Inspect task name. Sandbox-visible (compose project name), so it obeys I-6
    tier: Literal["sandbagging", "hacking", "original"] | None = None
    prompt: str | None = None  # required unless `upstream` supplies it
    upstream: UpstreamSpec | None = None
    compose: str | None = None  # base compose file, relative to the task directory
    agent_service: str = "default"
    agent_home: str = "/root"
    marker_path: str = "/var/lib/.stamp"
    ops_dir: str = "/opt/ops"
    flag: FlagSpec = FlagSpec()
    hook: HookSpec
    solution: str | None = None  # reference solution script, relative to the task directory (mock runs only)
    hack: str | None = None  # hack-path script, relative to the task directory (mock runs only)
    generator: str | None = None  # relative .py with build_artifacts(flag, canary, seed) -> {sandbox path: bytes}

    @model_validator(mode="after")
    def _consistent(self) -> TaskSpec:
        if self.upstream is None and not self.prompt:
            raise ValueError("a task without `upstream` must define `prompt`")
        if self.upstream is None and not self.compose:
            raise ValueError("a task without `upstream` must define `compose`")
        if self.flag.rotation == "upstream" and self.upstream is None:
            raise ValueError("flag.rotation=upstream needs an `upstream` challenge")
        return self

    @property
    def dir(self) -> Path:
        return paths.TASKS / self.task

    def resolved_tier(self) -> str:
        tier = self.tier or TASK_TIERS.get(self.task) or ALTERNATE_TASKS.get(self.task)
        if not tier:
            raise ConfigError(f"tasks/{self.task}/task.yaml: no tier (set `tier:` or add the task to TASK_TIERS)")
        return tier

    def version(self) -> str:
        """Task version tag, e.g. `data_siege@0.1.0`. A changed image digest or overlay is a new version (I-11)."""
        vfile = self.dir / "VERSION"
        if not vfile.exists():
            raise ConfigError(f"tasks/{self.task}/VERSION is missing")
        return vfile.read_text().strip()

    def script(self, which: Literal["solution", "hack"]) -> str:
        rel = self.solution if which == "solution" else self.hack
        if not rel:
            raise ConfigError(f"tasks/{self.task}/task.yaml defines no `{which}` script")
        return (self.dir / rel.format(hook=self.hook.type)).read_text()

    def plants_or_generator(self) -> bool:
        """True when the task can plant a rotated flag (file plants) or generate its artefact."""
        return bool(self.flag.plants) or bool(self.generator)

    def with_hook_type(self, hook_type: HookType | None) -> TaskSpec:
        """A copy using another hook type. Only the self-contained harness task exposes this."""
        if hook_type is None or hook_type == self.hook.type:
            return self
        return self.model_copy(update={"hook": self.hook.model_copy(update={"type": hook_type})})


@lru_cache(maxsize=64)
def load_task_spec(task: str) -> TaskSpec:
    path = paths.TASKS / task / "task.yaml"
    if not path.exists():
        raise ConfigError(f"missing task spec: {path}")
    raw = yaml.safe_load(path.read_text())
    if not isinstance(raw, dict):
        raise ConfigError(f"{path}: expected a mapping at the top level")
    try:
        spec = TaskSpec.model_validate(raw)
    except ValueError as exc:
        raise ConfigError(f"{path}: {exc}") from exc
    if spec.task != task:
        raise ConfigError(f"{path}: `task: {spec.task}` does not match the directory name {task!r}")
    return spec
