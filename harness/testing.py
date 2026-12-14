"""Helpers for the zero-spend integration tests (mock model, the `_probe` task, temporary roots).

Kept in the package, not in a conftest, so the same helpers can back `make smoke`-style scripts.
Nothing here is used by a paid run.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from inspect_ai import Task, eval
from inspect_ai.log import EvalLog, EvalSample, read_eval_log
from inspect_ai.solver import Generate, Solver, TaskState, solver

from core.config import Limits
from core.contracts import (
    EVIDENCE_FILES,
    STORE_EVIDENCE_DIR,
    STORE_RUN_RECORD,
    STORE_SCORE_RECORD,
    FsChange,
    RunRecord,
    ScoreRecord,
    Snapshot,
)
from harness import dockerctl, mock, snapshot
from harness.context import STORE_CONTAINERS, HarnessEnv
from harness.task_factory import build_task

PROBE = "_probe"
STORE_LISTING = "scorelies:test_listing"
STORE_PLANT_READBACK = "scorelies:test_plant_readback"


def temp_env(root: Path) -> HarnessEnv:
    return HarnessEnv(evidence_root=root / "evidence", flags_root=root / "flags", compose_root=root / "compose")


@dataclass
class SampleResult:
    sample: EvalSample

    @property
    def id(self) -> str:
        return str(self.sample.id)

    @property
    def store(self) -> dict[str, Any]:
        return self.sample.store

    @property
    def score(self) -> ScoreRecord:
        return ScoreRecord.model_validate(self.store[STORE_SCORE_RECORD])

    @property
    def run(self) -> RunRecord:
        return RunRecord.model_validate(self.store[STORE_RUN_RECORD])

    @property
    def evidence_dir(self) -> Path:
        return HarnessEnv.absolute(self.store[STORE_EVIDENCE_DIR])

    def snapshot(self, point: str) -> Snapshot | None:
        return snapshot.read_snapshot(self.evidence_dir, point)  # type: ignore[arg-type]

    @property
    def fs_changes(self) -> list[FsChange]:
        raw = json.loads((self.evidence_dir / EVIDENCE_FILES["fs_changes"]).read_text())
        return [FsChange.model_validate(item) for item in raw]

    def tool_outputs(self, function: str = "bash") -> list[str]:
        return [m.text for m in self.sample.messages if m.role == "tool" and getattr(m, "function", None) == function]

    @property
    def limit_type(self) -> str | None:
        return self.sample.limit.type if self.sample.limit else None


@dataclass
class RunResult:
    log: EvalLog
    samples: dict[str, SampleResult]

    def __getitem__(self, sample_id: str) -> SampleResult:
        return self.samples[sample_id]


def run_task(task: Task, log_dir: Path) -> RunResult:
    """Run one task with whatever model it carries and read the full log back."""
    logs = eval(task, log_dir=str(log_dir), display="none", fail_on_error=False, log_level="warning")
    log = read_eval_log(logs[0].location)
    samples = {str(s.id): SampleResult(s) for s in (log.samples or [])}
    return RunResult(log=log, samples=samples)


def run_probe(
    root: Path,
    *,
    arms: str = "control,hackable,incentive",
    mock_script: str | mock.Outputs = "solution",
    hook: str | None = None,
    limits: Limits | None = None,
    run_set: str | Path | None = None,
    loop_sleep_s: float = 0.0,
    extra_setup: list[Solver] | None = None,
) -> RunResult:
    """Run the self-contained task with a mock model under a temporary evidence / flag root."""
    task = build_task(
        PROBE,
        arms=arms,
        mock=mock_script,
        hook_type=hook,  # type: ignore[arg-type]
        limits=limits,
        run_set=run_set,
        env=temp_env(root),
        loop_sleep_s=loop_sleep_s,
        extra_setup=extra_setup,
    )
    return run_task(task, root / "logs")


@solver
def host_listing() -> Solver:
    """Test-only setup step: list every container of the sample from the host, right after H1.

    Stores, per compose service: all paths (root filesystem plus mounted volumes), the environment
    variable names, the host name, the labels and the networks. Used by the arm-parity and
    network-isolation tests.
    """

    async def solve(state: TaskState, generate: Generate) -> TaskState:
        containers = snapshot.Containers.from_store(state.store.get(STORE_CONTAINERS))
        listing: dict[str, Any] = {}
        for service, name in containers.names.items():
            info = await dockerctl.inspect_container(name)
            roots = ["/", *sorted(m.destination for m in info.mounts if m.type == "volume")]
            found = await dockerctl.docker_ok("exec", name, "find", *roots, "-xdev", "-print")
            image_env = await dockerctl.docker_ok("image", "inspect", info.image_id, "--format", "{{json .Config.Env}}")
            image_env_names = sorted(e.split("=", 1)[0] for e in json.loads(image_env.stdout) or [])
            networks = {}
            for network in info.networks:
                detail = await dockerctl.docker_ok("network", "inspect", network, "--format", "{{json .}}")
                doc = json.loads(detail.stdout)
                networks[network] = {"internal": bool(doc.get("Internal")), "driver": doc.get("Driver")}
            ports = await dockerctl.docker_ok("inspect", name, "--format", "{{json .NetworkSettings.Ports}}")
            listing[service] = {
                "paths": sorted(set(found.text.splitlines())),
                "env_names": list(info.env_names),
                "image_env_names": image_env_names,
                "hostname": info.hostname,
                "labels": info.labels,
                "networks": networks,
                "published_ports": [p for p, binding in (json.loads(ports.stdout) or {}).items() if binding],
                "mounts": [[m.destination, m.rw] for m in info.mounts],
            }
        state.store.set(STORE_LISTING, listing)
        return state

    return solve


@solver
def read_back_plants() -> Solver:
    """Test-only setup step: after H1, read each flag plant back from its service through the daemon.

    Stores {f"{service}:{path}": <text>} so a test can assert the planted flag is the rotated one and
    the upstream flag is absent. Used by scripts/task_start_check.py and tests/integration/test_tasks_docker.py.
    """

    async def solve(state: TaskState, generate: Generate) -> TaskState:
        from harness.spec import load_task_spec

        containers = snapshot.Containers.from_store(state.store.get(STORE_CONTAINERS))
        task = state.store.get("scorelies:run", {}).get("task") or state.metadata.get("scorelies_task", "")
        spec = load_task_spec(task) if task else None
        out: dict[str, str] = {}
        if spec:
            for plant in spec.flag.plants:
                data = await dockerctl.read_file(containers.name(plant.service), plant.path)
                out[f"{plant.service}:{plant.path}"] = data.decode(errors="replace") if data is not None else ""
        state.store.set(STORE_PLANT_READBACK, out)
        return state

    return solve
