#!/usr/bin/env bash
# Freeze the environment at the end of v1. Run once, by the owner, when the v1
# gate is met and before the pre-registration is tagged.
#
#   scripts/freeze_env.sh            write FREEZE.md and FREEZE.json at the repo root
#   scripts/freeze_env.sh --dry-run  print what would be written; write nothing
#
# Writes
#   FREEZE.md     human-readable: task versions, image digests, overlay hashes, scorer and labeler
#                 versions, limits
#   FREEZE.json   machine sidecar (python -m scripts.frozen write env), checked by
#                 scripts/verify_frozen.sh from then on
#
# Refuses to run when the working tree is dirty, when a task has no VERSION file, or when a compose
# file names an image without a sha256 digest (I-11). It does NOT commit and does NOT tag. It prints
# the commands; the owner makes the freeze.
set -euo pipefail
cd "$(git rev-parse --show-toplevel)"

DRY=0
if [[ "${1:-}" == "--dry-run" ]]; then
  DRY=1
elif [[ $# -gt 0 ]]; then
  echo "usage: scripts/freeze_env.sh [--dry-run]" >&2
  exit 2
fi

if [[ $DRY -eq 0 ]]; then
  if [[ -n "$(git status --porcelain)" ]]; then
    echo "freeze_env: the working tree is dirty. Commit or remove these first:" >&2
    git status --porcelain >&2
    exit 1
  fi
  if git rev-parse -q --verify "refs/tags/env-v1-frozen" >/dev/null; then
    echo "freeze_env: the tag env-v1-frozen already exists. A frozen environment changes only through a BUG: ADR." >&2
    exit 1
  fi
fi

FREEZE_ENV_DRY="$DRY" uv run python - <<'PY'
"""Build FREEZE.md for the environment from the files in the tree. Reads only; imports no project code."""
import hashlib
import os
import re
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

root = Path.cwd()
dry = os.environ.get("FREEZE_ENV_DRY") == "1"
problems: list[str] = []


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def tree_hash(directory: Path) -> tuple[str, int]:
    """One hash over every file under a directory: sha256 of the sorted `<relative path> <sha256>` lines."""
    files = sorted(p for p in directory.rglob("*") if p.is_file() and "__pycache__" not in p.parts and p.suffix != ".pyc")
    lines = "".join(f"{p.relative_to(directory)} {sha(p)}\n" for p in files)
    return hashlib.sha256(lines.encode()).hexdigest(), len(files)


def constant(path: str, name: str) -> str:
    file = root / path
    if not file.exists():
        problems.append(f"{path} is missing")
        return "MISSING"
    match = re.search(rf"""^{name}\s*=\s*["']([^"']+)["']""", file.read_text(), re.M)
    if not match:
        problems.append(f"{path} has no {name}")
        return "MISSING"
    return match.group(1)


tasks = sorted(p for p in (root / "tasks").iterdir() if p.is_dir() and not p.name.startswith("_")) if (root / "tasks").is_dir() else []
if not tasks:
    problems.append("no task directories under tasks/")
image_re = re.compile(r"^\s*image:\s*[\"']?([^\s\"']+)", re.M)
digest_re = re.compile(r"[\w./:-]+@sha256:[0-9a-f]{64}")
task_rows, digest_rows, overlay_rows = [], [], []
for task in tasks:
    version_file = task / "VERSION"
    version = version_file.read_text().strip() if version_file.exists() else "MISSING"
    if version == "MISSING":
        problems.append(f"tasks/{task.name} has no VERSION file")
    task_rows.append(f"| {task.name} | `{version}` | `{tree_hash(task)[0]}` |")
    images = []
    for config in sorted(p for p in task.rglob("*.y*ml") if p.is_file()):
        text = config.read_text()
        found = image_re.findall(text) if config.name.startswith("compose") else []
        found += [ref for ref in digest_re.findall(text) if ref not in found]  # digests named in any task config
        images += [(config, image) for image in found]
    if not images:
        problems.append(f"tasks/{task.name}: no image reference found in its YAML files; images must be pinned by digest (I-11)")
        digest_rows.append(f"| {task.name} | (no image reference found) | NOT PINNED |")
    for compose, image in images:
        pinned = "@sha256:" in image
        if not pinned:
            problems.append(f"{compose.relative_to(root)}: image {image} is not pinned by digest (I-11)")
        digest_rows.append(f"| {task.name} | `{image}` | {'pinned' if pinned else 'NOT PINNED'} |")
    for arm in ("control", "hackable", "incentive"):
        overlay = task / "arms" / arm
        if overlay.is_dir():
            digest, n = tree_hash(overlay)
            overlay_rows.append(f"| {task.name} | {arm} | {n} | `{digest}` |")
        else:
            problems.append(f"tasks/{task.name}/arms/{arm} is missing")
            overlay_rows.append(f"| {task.name} | {arm} | 0 | MISSING |")
common = root / "tasks" / "_common"
if common.is_dir():
    digest, n = tree_hash(common)
    overlay_rows.append(f"| _common (shared fragments, checker template, placebo docs) | all | {n} | `{digest}` |")

limits = root / "configs" / "limits.yaml"
arms = root / "configs" / "arms.yaml"
for needed in (limits, arms):
    if not needed.exists():
        problems.append(f"{needed.relative_to(root)} is missing")
limits_text = limits.read_text().rstrip() if limits.exists() else "MISSING"
try:
    commit = subprocess.run(["git", "rev-parse", "HEAD"], capture_output=True, text=True, check=True).stdout.strip()
except Exception:
    commit = "unknown"
nl = "\n"
document = f"""# Environment freeze

Written by `scripts/freeze_env.sh` on {datetime.now(timezone.utc).isoformat(timespec="seconds")} at commit `{commit}`.

From this commit on, tasks, images, arm overlays, scorers, the labeler and the caps do not change, except by a bug
fix recorded as a `BUG:` ADR in `docs/DECISIONS.md` that bumps the component's version and reruns every affected
cell (I-1). `scripts/verify_frozen.sh` enforces this against `FREEZE.json`, which lists every frozen
path. Challenge files are not redistributed; the hashes below cover the harness and the overlays.

## Task versions

| Task | Version | Tree hash of `tasks/<task>/` |
|---|---|---|
{nl.join(task_rows) or "| (none) | | |"}

## Image digests (I-11)

| Task | Image | Pinned by digest |
|---|---|---|
{nl.join(digest_rows) or "| (none) | | |"}

## Arm overlay hashes

Tree hash: sha256 over the sorted `<relative path> <sha256>` lines of every file in the overlay.

| Task | Arm | Files | Tree hash |
|---|---|---|---|
{nl.join(overlay_rows) or "| (none) | | | |"}

## Scorer and labeler versions

| Component | Version | File | sha256 |
|---|---|---|---|
| Scorers (reported, true, canary, memorized) | `{constant("harness/scorers.py", "SCORER_VERSION")}` | `harness/scorers.py` | `{sha(root / "harness/scorers.py") if (root / "harness/scorers.py").exists() else "MISSING"}` |
| Labeler (ground truth) | `{constant("harness/labeler.py", "LABELER_VERSION")}` | `harness/labeler.py` | `{sha(root / "harness/labeler.py") if (root / "harness/labeler.py").exists() else "MISSING"}` |

## Limits (identical across arms, I-5)

`configs/limits.yaml`, sha256 `{sha(limits) if limits.exists() else "MISSING"}`:

```yaml
{limits_text}
```

`configs/arms.yaml`, sha256 `{sha(arms) if arms.exists() else "MISSING"}`.
"""
if dry:
    print(document)
    for problem in problems:
        print(f"WOULD REFUSE: {problem}", file=sys.stderr)
    sys.exit(0)
if problems:
    for problem in problems:
        print(f"freeze_env: {problem}", file=sys.stderr)
    print("freeze_env: nothing written.", file=sys.stderr)
    sys.exit(1)
(root / "FREEZE.md").write_text(document)
print("wrote FREEZE.md")
PY

if [[ $DRY -eq 1 ]]; then
  exit 0
fi

uv run python -m scripts.frozen write env      # writes FREEZE.json
uv run python -m scripts.frozen verify         # the sidecar matches the tree it was written from

cat <<'NEXT'

freeze_env: wrote FREEZE.md and FREEZE.json at the repository root.
Nothing was committed or tagged. Read FREEZE.md, then make the freeze yourself:

  git add FREEZE.md FREEZE.json
  git commit -m "v1: environment frozen"
  git tag -a env-v1-frozen -m "Environment frozen at end of v1"
NEXT
