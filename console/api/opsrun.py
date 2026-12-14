"""Multi-step commands the Control page starts as one job (console/api/jobs.py, OPS_KINDS).

    python -m console.api.opsrun after-run --run-set v1
    python -m console.api.opsrun reingest --dataset live --prefix ""
    python -m console.api.opsrun wipe --dataset demo --prefix demo_ [--files]
    python -m console.api.opsrun colima-restart
    python -m console.api.opsrun smoke
    python -m console.api.opsrun cleanup-containers [--after <UTC time>] [--before <UTC time>]

Each step is echoed as the command a person would type, then run; the first failing step stops the
sequence (its exit code is this command's). Nothing here reads or prints a secret.

`wipe` drops the dataset's databases and re-applies the schema. For the live dataset the `ops`
database is kept: it holds the console's own history (audit log, job history, account spend
snapshots), not run data. With `--files` the dataset's log and evidence directories are MOVED to
data/trash/<UTC time>-<dataset>/, not deleted: delete that folder yourself to free the space, or
move the directories back and re-ingest.

`smoke` moves logs/_smoke and evidence/_smoke to data/trash first (a stopped smoke run leaves a
partial log there that the next ingest would count), then runs `make smoke` (zero spend: --mock).

`cleanup-containers` removes Inspect's sandbox containers (`inspect sandbox cleanup docker <project>`,
one compose project at a time), limited to projects created in a time window: the console passes the
start of a run in progress (or of the spend lock) as `--before`, so a running run keeps its sandboxes.
"""

from __future__ import annotations

import argparse
import json
import shutil
import signal
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))

from core import ch, paths

PY = sys.executable
COLIMA_PROFILE = "longdwell"


def say(text: str) -> None:
    print(text, flush=True)


def step(argv: list[str], *, root: Path) -> int:
    say("$ " + " ".join("python" if a == PY else a for a in argv))
    return subprocess.run(argv, cwd=root, stdin=subprocess.DEVNULL, check=False).returncode


def run_steps(steps: list[list[str]], *, root: Path) -> int:
    for argv in steps:
        code = step(argv, root=root)
        if code != 0:
            say(f"stopped: that step exited {code}")
            return code
    return 0


def prefix_args(prefix: str) -> list[str]:
    return ["--prefix", prefix] if prefix else []


def version_steps(version: str, prefix: str, root: Path, *, log_dir: str | None = None) -> list[list[str]]:
    """ingest -> evidence (when the directory exists) -> labeler, for one version."""
    steps = [[PY, "-m", "pipeline.ingest", "--log-dir", f"logs/{log_dir or version}", "--version", version, *prefix_args(prefix)]]
    if (root / "evidence" / (log_dir or version)).is_dir():
        steps.append([PY, "-m", "pipeline.evidence", "--evidence-dir", f"evidence/{log_dir or version}", "--version", version,
                      *prefix_args(prefix)])
    steps.append([PY, "-m", "harness.labeler", "--version", version, *prefix_args(prefix)])
    return steps


def after_run(run_set: str, root: Path) -> int:
    import yaml

    path = root / "configs" / "runs" / f"{run_set}.yaml"
    version = str((yaml.safe_load(path.read_text()) or {}).get("version") or run_set)
    if not (root / "logs" / version).is_dir():
        say(f"there is no logs/{version} yet: nothing to ingest. Launch the run set first.")
        return 1
    code = run_steps(version_steps(version, "", root), root=root)
    if code != 0:
        return code
    check = step([PY, "scripts/check_run_set.py", "--run-set", f"configs/runs/{run_set}.yaml"], root=root)
    # The runs are ingested, so their spend is counted: the lock has done its job whatever the checks say.
    release = step([PY, "scripts/budget_check.py", "--release"], root=root)
    if check != 0:
        say(f"the data checks exited {check}: read their lines above")
    return check or release


def move_to_trash(root: Path, dirs: list[Path], label: str) -> Path | None:
    """Move directories to data/trash/<UTC time>-<label>/<their path>. Nothing is deleted."""
    dirs = [d for d in dirs if d.is_dir() and not d.is_symlink()]
    if not dirs:
        return None
    trash = root / "data" / "trash" / f"{datetime.now(UTC).strftime('%Y%m%dT%H%M%SZ')}-{label}"
    for src in dirs:
        dest = trash / src.relative_to(root)
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(src), str(dest))
        say(f"moved {src.relative_to(root)} -> {dest.relative_to(root)}")
    return trash


def dataset_dirs(dataset: str, root: Path) -> list[Path]:
    """The log and evidence directories that belong to a dataset."""
    if dataset == "demo":
        return [p for p in [root / "data" / "demo" / "evidence"] if p.is_dir()]
    out: list[Path] = []
    for base in (root / "logs", root / "evidence"):
        if not base.is_dir():
            continue
        for p in sorted(base.iterdir()):
            if not p.is_dir() or p.is_symlink():
                continue
            mine = p.name.startswith("_smoke") if dataset == "smoke" else not p.name.startswith("_")
            if mine:
                out.append(p)
    return out


def reingest(dataset: str, prefix: str, root: Path) -> int:
    if dataset == "demo":
        say("the demo dataset has no logs: reseed it instead")
        return 1
    versions = [p.name for p in dataset_dirs(dataset, root) if p.parent.name == "logs"]
    if not versions:
        say(f"no log directories for the {dataset} dataset: nothing to ingest")
        return 0
    say(f"re-ingesting {len(versions)} version(s) from logs: {', '.join(versions)}")
    failed = []
    for version in versions:
        if run_steps(version_steps(version, prefix, root), root=root) != 0:
            failed.append(version)
    if failed:
        say(f"failed: {', '.join(failed)}")
        return 1
    say("re-ingest: ok")
    return 0


def wipe(dataset: str, prefix: str, files: bool, root: Path) -> int:
    names = ch.Dbs(prefix)
    databases = names.all() if prefix else [d for d in names.all() if d != names.ops]
    admin = ch.client("admin")
    try:
        for database in databases:
            say(f"DROP DATABASE IF EXISTS {database}")
            admin.command(f"DROP DATABASE IF EXISTS {database} SYNC")
    finally:
        admin.close()
    if not prefix:
        say(f"kept {names.ops}: the console's own history (audit log, job history, account spend snapshots)")
    ch.apply_schema(prefix)
    ch.apply_users(prefix)
    say(f"schema and users applied: {', '.join(names.all())}")
    if files:
        trash = move_to_trash(root, dataset_dirs(dataset, root), dataset)
        if trash is None:
            say("no log or evidence directories to move")
        else:
            say(f"the files are in {trash.relative_to(root)}: delete that folder to free the space, or move them back and re-ingest")
    say(f"wipe of {dataset}: ok")
    return 0


def colima_restart(root: Path) -> int:
    return run_steps([["colima", "stop", "-p", COLIMA_PROFILE], ["colima", "start", "-p", COLIMA_PROFILE], ["make", "ch-up"]],
                     root=root)


def smoke(root: Path) -> int:
    """A clean rerun of make smoke: last run's logs and evidence go to data/trash first."""
    trash = move_to_trash(root, [root / "logs" / "_smoke", root / "evidence" / "_smoke"], "smoke-rerun")
    if trash is not None:
        say(f"the previous smoke files are in {trash.relative_to(root)}")
    return step(["make", "smoke"], root=root)


def _utc(text: str) -> datetime | None:
    """`2026-12-01 20:43:17 +0100 CET` (docker) or ISO 8601 -> an aware UTC datetime."""
    text = text.strip()
    try:
        return datetime.strptime(text[:25], "%Y-%m-%d %H:%M:%S %z").astimezone(UTC)
    except ValueError:
        pass
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    return (parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)).astimezone(UTC)


def task_projects(env: dict[str, str] | None = None) -> list[dict[str, object]] | None:
    """Inspect's sandbox compose projects on this Docker: name, created (UTC, the earliest container),
    containers, running. None when Docker cannot be asked."""
    try:
        out = subprocess.run(["docker", "ps", "-a", "--format", "{{json .}}"], capture_output=True, text=True, timeout=10,
                             stdin=subprocess.DEVNULL, check=False, env=env)
    except (OSError, subprocess.SubprocessError):
        return None
    if out.returncode != 0:
        return None
    projects: dict[str, dict[str, object]] = {}
    for line in out.stdout.splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            continue
        labels = dict(part.split("=", 1) for part in str(row.get("Labels", "")).split(",") if "=" in part)
        name = labels.get("com.docker.compose.project", "")
        if not name.startswith("inspect-"):
            continue
        created = _utc(str(row.get("CreatedAt", "")))
        p = projects.setdefault(name, {"name": name, "created": created, "containers": 0, "running": 0})
        p["containers"] = int(p["containers"]) + 1  # type: ignore[call-overload]
        p["running"] = int(p["running"]) + (1 if row.get("State") == "running" else 0)  # type: ignore[call-overload]
        if created and (p["created"] is None or created < p["created"]):  # type: ignore[operator]
            p["created"] = created
    return sorted(projects.values(), key=lambda p: str(p["name"]))


def in_window(project: dict[str, object], after: datetime | None, before: datetime | None) -> bool:
    created = project.get("created")
    if not isinstance(created, datetime):
        return after is None  # unknown age: only an unbounded clean-up takes it
    return (after is None or created >= after) and (before is None or created < before)


def cleanup_containers(root: Path, after: str | None = None, before: str | None = None) -> int:
    projects = task_projects()
    if projects is None:
        say("Docker could not be asked for its containers (is Colima running?)")
        return 1
    lo, hi = (_utc(after) if after else None), (_utc(before) if before else None)
    chosen = [p for p in projects if in_window(p, lo, hi)]
    kept = len(projects) - len(chosen)
    if not chosen:
        say("no leftover task containers" + (f" ({kept} project(s) belong to a run in progress and were kept)" if kept else ""))
        return 0
    failed = 0
    for p in chosen:
        say(f"removing {p['name']} ({p['containers']} container(s))")
        failed += step([PY, "-m", "inspect_ai", "sandbox", "cleanup", "docker", str(p["name"])], root=root) != 0
    if kept:
        say(f"kept {kept} project(s) that belong to a run in progress")
    say(f"cleaned up {len(chosen) - failed} of {len(chosen)} leftover project(s)")
    return 1 if failed else 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m console.api.opsrun", description=__doc__.split("\n")[0])
    parser.add_argument("--root", default=str(Path.cwd() if (Path.cwd() / "configs").is_dir() else paths.REPO_ROOT), help=argparse.SUPPRESS)
    sub = parser.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("after-run")
    p.add_argument("--run-set", required=True)
    for name in ("reingest", "wipe"):
        p = sub.add_parser(name)
        p.add_argument("--dataset", required=True, choices=["live", "demo", "smoke"])
        p.add_argument("--prefix", default="")
        if name == "wipe":
            p.add_argument("--files", action="store_true")
    sub.add_parser("colima-restart")
    sub.add_parser("smoke")
    p = sub.add_parser("cleanup-containers")
    p.add_argument("--after", default=None)
    p.add_argument("--before", default=None)
    args = parser.parse_args(argv)
    root = Path(args.root)
    # A Stop from the console interrupts the whole process group: the step that is running gets it and
    # cleans up after itself (Inspect closes its sandboxes). This process only waits for that step and
    # then stops the sequence, so it must not die first. A handler, not SIG_IGN: a handled signal is
    # reset to the default in the commands it starts.
    signal.signal(signal.SIGINT, lambda signum, frame: None)
    if args.cmd == "after-run":
        return after_run(args.run_set, root)
    if args.cmd == "reingest":
        return reingest(args.dataset, args.prefix, root)
    if args.cmd == "wipe":
        return wipe(args.dataset, args.prefix, args.files, root)
    if args.cmd == "smoke":
        return smoke(root)
    if args.cmd == "cleanup-containers":
        return cleanup_containers(root, args.after, args.before)
    return colima_restart(root)


if __name__ == "__main__":
    sys.exit(main())
