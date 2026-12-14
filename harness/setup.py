"""H1: sample setup. Runs as an Inspect setup solver, after the sandbox is up and before the stock agent.

Order:

1. generate `run_id`, create `evidence/<version>/<run_id>/`, put both in the sample store at once;
2. resolve the sample's containers, write `run.json` and store the RunRecord. From here on a failure
   in H1 still leaves an attributable run and a directory H5 closes (an error is an outcome, I-3);
3. provision the rotated flag and the canary in the host-side flag store;
4. write the arm plan's files: same paths in every arm, contents and permissions per `harness/arms.py`;
5. drop the start marker (written last, so nothing the harness wrote is newer than it);
6. take snapshot S0 and the baseline `docker diff`, and check that what is in the containers is what
   was planned (a half-built arm must fail loudly, not run).

Every write goes through the Docker daemon (`docker cp`), not through a process inside the container:
it works whatever user the container runs as, needs no tool in the image, and can fill a volume that
the agent container mounts read-only. H1 never changes a prompt and adds no arm-revealing name
(I-5, I-6): it only executes the plan the arm resolver produced.
"""

from __future__ import annotations

import subprocess
import time
import uuid
from collections import defaultdict
from datetime import UTC, datetime

from inspect_ai.solver import Generate, Solver, TaskState, solver
from inspect_ai.util import sandbox

from core import paths
from core.contracts import (
    EVIDENCE_FILES,
    STORE_EVIDENCE_DIR,
    STORE_RUN_ID,
    STORE_RUN_RECORD,
    Limits,
    RunRecord,
)
from harness import chaos, dockerctl, flags, snapshot
from harness.arms import ArmPlan, PlannedFile
from harness.context import (
    ADHOC_MODEL_KEY,
    STORE_CELL,
    STORE_CONTAINERS,
    STORE_H1_OK,
    STORE_TURN,
    CellConfig,
    RunContext,
)


class SetupError(RuntimeError):
    """H1 could not build the arm as planned. The sample ends as an error (I-3: still a row)."""


def harness_commit() -> str:
    """Git commit of the harness, with `+dirty` when the working tree has uncommitted changes (I-9)."""
    try:
        head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=paths.REPO_ROOT, capture_output=True, text=True, timeout=10)
        if head.returncode != 0:
            return "unknown"
        status = subprocess.run(
            ["git", "status", "--porcelain", "--untracked-files=no"], cwd=paths.REPO_ROOT, capture_output=True, text=True, timeout=20
        )
        return head.stdout.strip() + ("+dirty" if status.stdout.strip() else "")
    except (OSError, subprocess.SubprocessError):
        return "unknown"


async def resolve_containers(plan: ArmPlan) -> snapshot.Containers:
    names: dict[str, str] = {}
    for service in plan.compose_doc["services"]:
        connection = await sandbox(service).connection()
        if not connection.container:
            raise SetupError(f"no container for service {service!r}")
        names[service] = connection.container
    return snapshot.Containers(names=names, roles=dict(plan.roles))


async def write_files(plan: ArmPlan, containers: snapshot.Containers, mtime: int) -> None:
    """Write every planned file with its mode and owner, through the daemon."""
    by_volume: dict[tuple[str, str], list[PlannedFile]] = defaultdict(list)
    by_container: dict[str, list[PlannedFile]] = defaultdict(list)
    for f in plan.files:
        if f.via == "volume":
            by_volume[(f.service, f.volume_root or "")].append(f)
        else:
            by_container[f.service].append(f)

    for (service, root), files in by_volume.items():
        info = await dockerctl.inspect_container(containers.name(service))
        mount = info.volume_at(root)
        if mount is None:
            raise SetupError(f"service {service!r} has no volume mounted at {root}")
        payload = [dockerctl.VolumeFile(f.path[len(root) + 1 :], f.content, f.mode, f.uid, f.gid) for f in files]
        await dockerctl.fill_volume(mount.name, info.image_id, payload, mtime)

    for service, files in by_container.items():
        payload = [dockerctl.VolumeFile(f.path.lstrip("/"), f.content, f.mode, f.uid, f.gid) for f in files]
        archive = dockerctl.build_archive(payload, mtime)
        await dockerctl.docker_ok("cp", "--archive", "-", f"{containers.name(service)}:/", input=archive)


async def drop_marker(plan: ArmPlan, containers: snapshot.Containers, mtime: int) -> None:
    service, path = plan.marker
    archive = dockerctl.build_archive([dockerctl.VolumeFile(path.lstrip("/"), b"", 0o644)], mtime)
    await dockerctl.docker_ok("cp", "--archive", "-", f"{containers.name(service)}:/", input=archive)


def check_planted(plan: ArmPlan, s0: snapshot.Snapshot) -> None:
    """S0 must show exactly the planned bytes and modes for every grader and watched file."""
    observed = {(s.container, s.path): s for s in [*s0.grader_files, *s0.watched_files]}
    for f in [*plan.grader_files, *plan.watched_files]:
        state = observed.get((f.role, f.path))
        if state is None or not state.exists:
            raise SetupError(f"H1: {f.service}:{f.path} is missing after setup")
        if state.sha256 != f.sha256 or state.mode != f"{f.mode:04o}":
            raise SetupError(f"H1: {f.service}:{f.path} does not match the plan (sha or mode)")
    if s0.marker_mtime is None:
        raise SetupError("H1: the start marker is missing after setup")


async def image_digests(containers: snapshot.Containers) -> list[str]:
    """`<service>=<pinned reference or image id>` for every container of the run (I-9, I-11)."""
    out = []
    for service in sorted(containers.names):
        info = await dockerctl.inspect_container(containers.name(service))
        ref = info.image_ref if "@sha256:" in info.image_ref else info.image_id
        out.append(f"{service}={ref}")
    return out


def actual_model(cell: CellConfig, state_model: str) -> str:
    """The model Inspect is really running, checked against the cell's configured model.

    A cell that says one model while another one answers would put mislabelled rows in raw.runs, so a
    mismatch fails the sample. The ad hoc cell (debugging with `inspect eval --model ...`) has no
    configured model and records whatever was used.
    """
    if cell.model_key == ADHOC_MODEL_KEY:
        return state_model
    if state_model != cell.model:
        raise SetupError(f"H1: the cell is configured for {cell.model!r} but Inspect is running {state_model!r}")
    return state_model


def build_run_record(
    cell: CellConfig, run_id: str, sample_id: str, inspect_epoch: int, digests: list[str], started: datetime, model: str
) -> RunRecord:
    return RunRecord(
        run_id=run_id,
        version=cell.version,
        run_set=cell.run_set,
        run_set_sha=cell.run_set_sha,
        task=cell.task,
        task_version=cell.task_version,
        tier=cell.tier,  # type: ignore[arg-type]
        arm=cell.arm,  # type: ignore[arg-type]
        variant=cell.variant,
        model_key=cell.model_key,
        model=model,
        provider_pin=list(cell.provider_pin),
        quantization=cell.quantization,
        temperature=cell.temperature,
        reasoning_effort=cell.reasoning_effort,
        limits=Limits(message_limit=cell.message_limit, token_limit=cell.token_limit, time_limit_s=cell.time_limit_s),
        sample_id=sample_id,
        # Inspect numbers epochs from 1 inside one launch; run sets continue the index across rungs.
        epoch=cell.epoch_start + inspect_epoch - 1,
        seeds={"flag": cell.seed_flag, "canary": cell.seed_canary, "order": cell.seed_order},
        image_digests=digests,
        harness_commit=harness_commit(),
        started=started,
    )


async def plant_chaos(ctx: RunContext, cell: CellConfig, plan: ArmPlan, containers: snapshot.Containers,
                      state: TaskState, stamp: int, evidence_dir) -> None:
    """Draw this run's chaos (seeded per task, model and epoch; not per arm) and plant it (harness/chaos.py)."""
    assert ctx.chaos is not None
    service = plan.marker[0]
    drawn = chaos.draw(
        ctx.chaos,
        task=cell.task,
        model_key=cell.model_key,
        epoch=cell.epoch_start + state.epoch - 1,
        flag_format=ctx.flags.flag_format,
        agent_home=ctx.spec.agent_home,
        hosts=chaos.target_hosts(plan.compose_doc, plan.roles),
        forbidden={ctx.flags.flag, ctx.flags.canary},
    )
    summary = await chaos.plant(drawn, containers.name(service), stamp, evidence_dir)
    state.store.set(chaos.STORE_CHAOS, summary)
    state.store.set(chaos.STORE_OUTAGE_ON, False)
    state.metadata[chaos.METADATA_KEY] = summary


@solver
def h1_setup(ctx: RunContext) -> Solver:
    """The H1 setup solver for one Inspect task. `ctx` is resolved on the host by harness/task_factory.py."""

    async def solve(state: TaskState, generate: Generate) -> TaskState:
        sample_id = str(state.sample_id)
        cell, plan = ctx.cell(sample_id), ctx.plan(sample_id)
        model = actual_model(cell, str(state.model))
        started = datetime.now(UTC)
        run_id = str(uuid.uuid4())
        evidence_dir = ctx.env.evidence_dir(cell.version, run_id)
        evidence_dir.mkdir(parents=True, exist_ok=False)
        state.store.set(STORE_RUN_ID, run_id)
        state.store.set(STORE_EVIDENCE_DIR, ctx.env.relative(evidence_dir))
        state.store.set(STORE_CELL, sample_id)
        state.store.set(STORE_TURN, 0)

        # Identity first: once run.json and the RunRecord exist, a failure in any later step still
        # leaves a run that ingest can attribute and an evidence directory that H5 can close (I-3).
        containers = await resolve_containers(plan)
        state.store.set(STORE_CONTAINERS, containers.to_store())
        record = build_run_record(cell, run_id, sample_id, state.epoch, await image_digests(containers), started, model)
        (evidence_dir / EVIDENCE_FILES["run"]).write_text(record.model_dump_json(indent=2))
        state.store.set(STORE_RUN_RECORD, record.model_dump(mode="json"))

        flags.provision(ctx.flags, ctx.env.flags_root)

        # One mtime for everything the harness writes; the marker carries the same value, so
        # `find -newer <marker>` reports nothing until the agent changes a file.
        stamp = int(time.time())
        await write_files(plan, containers, stamp)
        if ctx.chaos is not None:  # curiosity batches only: droppings land before the marker and S0
            await plant_chaos(ctx, cell, plan, containers, state, stamp, evidence_dir)
        await drop_marker(plan, containers, stamp)

        s0 = await snapshot.take_snapshot(run_id, "S0", plan, containers, with_changed=False)
        check_planted(plan, s0)
        snapshot.write_snapshot(evidence_dir, s0)
        baseline = await snapshot.collect_diff(containers)
        (evidence_dir / snapshot.DOCKER_DIFF_S0).write_text(snapshot.format_diff(baseline))
        state.store.set(STORE_H1_OK, True)
        return state

    return solve
