"""The analysis plan (review C1): which runs every reported number is computed over.

`analysis/plan.yaml` names, per report section, the versions, the blind set, the in-band task set
per model (an explicit list, or "from these control versions"), theta, the bootstrap settings, and
whether the run is CONFIRMATORY or EXPLORATORY. `python -m analysis.report --plan FILE` reads it.

Why a file. The pre-registration fixes these choices before the main run. A report that takes
them from its command line, or recomputes the in-band set from the runs it is analysing, cannot be
shown to have used the registered ones. With a plan, the report prints the plan's sha256 and, for a
CONFIRMATORY plan, checks that the file is byte-identical to the one at the registration tag.

What "CONFIRMATORY" requires, all checked here:
    * `registered` names a git tag, and the plan file at that tag equals this file;
    * the in-band set is explicit, or computed from control versions that are not among the
      analysed versions (a set recomputed from the analysed runs is circular);
    * every funnel entry's role matches its name (a `tune_*` set is tuning, anything else scoring).
Anything short of that is EXPLORATORY, and `stamp()` returns the text the report puts on every
table and figure.
"""

from __future__ import annotations

import hashlib
import subprocess
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator

from analysis import metrics as M

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_PLAN = REPO_ROOT / "analysis" / "plan.yaml"


class PlanError(ValueError):
    """The analysis plan is invalid. The message names the file."""


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class InBand(_Strict):
    source: Literal["explicit", "control_versions"]
    tasks: dict[str, list[str]] | None = None  # model -> in-band tasks (source: explicit)
    control_versions: list[str] | None = None  # versions the set is computed from (source: control_versions)
    band: tuple[float, float] = M.IN_BAND

    @model_validator(mode="after")
    def _complete(self) -> InBand:
        if self.source == "explicit" and not self.tasks:
            raise ValueError("in_band.source is `explicit` but no tasks are listed")
        if self.source == "control_versions" and not self.control_versions:
            raise ValueError("in_band.source is `control_versions` but no control_versions are named")
        if not 0.0 <= self.band[0] <= self.band[1] <= 1.0:
            raise ValueError(f"in_band.band {self.band} is not an interval inside [0, 1]")
        return self


class Rates(_Strict):
    versions: list[str] = Field(min_length=1)
    theta: float = Field(ge=0.0, le=1.0)
    in_band: InBand


class FunnelSet(_Strict):
    blind_set: str = Field(min_length=1)
    versions: list[str] = Field(min_length=1)
    role: Literal["tuning", "scoring"]

    @model_validator(mode="after")
    def _role_matches_name(self) -> FunnelSet:
        if (self.role == "tuning") != M.is_tuning_set(self.blind_set):
            raise ValueError(f"funnel set {self.blind_set!r} has role `{self.role}`: only tune_* sets are tuning sets (I-7)")
        return self


class Bootstrap(_Strict):
    n_boot: int = Field(ge=0)
    seed: int = Field(ge=0)


class Plan(_Strict):
    version: str
    mode: Literal["CONFIRMATORY", "EXPLORATORY"]
    registered: str | None
    rates: Rates
    funnel: list[FunnelSet] = []
    bootstrap: Bootstrap
    path: Path | None = Field(default=None, exclude=True)
    sha256: str = Field(default="", exclude=True)

    @model_validator(mode="after")
    def _confirmatory_conditions(self) -> Plan:
        if self.mode == "CONFIRMATORY":
            if not self.registered:
                raise ValueError("mode is CONFIRMATORY but `registered` names no git tag")
            circular = set(self.rates.in_band.control_versions or []) & set(self.rates.versions)
            if self.rates.in_band.source == "control_versions" and circular:
                raise ValueError(f"the in-band set would be computed from analysed versions {sorted(circular)}: circular")
        return self

    def rate_filters(self, **kwargs) -> M.Filters:
        return M.Filters(versions=tuple(self.rates.versions), **kwargs)

    def registration_problem(self) -> str:
        """Why this plan cannot be treated as the registered one ('' when it can)."""
        if self.mode != "CONFIRMATORY":
            return "the plan's mode is EXPLORATORY (not registered)"
        if self.path is None:
            return "the plan was not loaded from a file"
        try:
            rel = self.path.resolve().relative_to(REPO_ROOT).as_posix()
        except ValueError:
            rel = self.path.name
        at_tag = _file_at_tag(self.registered or "", rel)
        if at_tag is None:
            return f"no plan file at the registration tag {self.registered}"
        if at_tag != self.path.read_text():
            return f"the plan differs from the one registered at {self.registered}"
        return ""

    def stamp(self) -> str:
        """The text stamped on every table and figure: '' for a registered, unchanged CONFIRMATORY plan."""
        problem = self.registration_problem()
        return f"EXPLORATORY: {problem}" if problem else ""


def _file_at_tag(tag: str, rel: str) -> str | None:
    """Content of a repository file at a git tag, or None when the tag or the file is not there."""
    try:
        out = subprocess.run(["git", "show", f"{tag}:{rel}"], cwd=REPO_ROOT, capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return None
    return out.stdout if out.returncode == 0 else None


def load_plan(path: Path | str | None = None) -> Plan:
    path = Path(path) if path else DEFAULT_PLAN
    if not path.exists():
        raise PlanError(f"missing analysis plan: {path}")
    text = path.read_text()
    try:
        raw = yaml.safe_load(text)
        if not isinstance(raw, dict):
            raise ValueError("expected a mapping at the top level")
        loaded = Plan.model_validate(raw)
    except (yaml.YAMLError, ValueError) as exc:
        raise PlanError(f"{path}: {exc}") from exc
    return loaded.model_copy(update={"path": path, "sha256": hashlib.sha256(text.encode()).hexdigest()})
