"""Read-only facts about the git checkout. The console never runs a command that changes history."""

from __future__ import annotations

import os
import subprocess
import time
from pathlib import Path

_cache: dict[tuple[str, tuple[str, ...]], tuple[float, str | None]] = {}
TTL_S = 15.0


def _git(root: Path, *args: str) -> str | None:
    key = (str(root), args)
    hit = _cache.get(key)
    now = time.monotonic()
    if hit and now - hit[0] < TTL_S:
        return hit[1]
    try:
        # TZ=UTC so that local-time formats come out in UTC (timestamps are UTC end to end).
        proc = subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True, timeout=5,
                              env={**os.environ, "TZ": "UTC"})
        out = proc.stdout.strip() if proc.returncode == 0 else None
    except (OSError, subprocess.SubprocessError):
        out = None
    _cache[key] = (now, out)
    return out


def head(root: Path) -> dict[str, str | bool | int | None]:
    commit = _git(root, "rev-parse", "HEAD")
    status = _git(root, "status", "--porcelain")
    return {
        "commit": commit,
        "short": commit[:7] if commit else None,
        "branch": _git(root, "rev-parse", "--abbrev-ref", "HEAD"),
        "dirty": bool(status) if status is not None else None,
        "dirty_files": len(status.splitlines()) if status else 0,
        "subject": _git(root, "log", "-1", "--format=%s"),
        # UTC with a Z, like every other API timestamp (QC D-19); %cI would carry the committer's offset.
        "committed": _git(root, "log", "-1", "--date=format-local:%Y-%m-%dT%H:%M:%SZ", "--format=%cd"),
    }


def tags(root: Path) -> list[str]:
    out = _git(root, "tag", "--list")
    return out.splitlines() if out else []


def is_ignored(root: Path, rel: str) -> bool | None:
    """True when git ignores `rel`. None when git cannot answer."""
    try:
        proc = subprocess.run(["git", "-C", str(root), "check-ignore", "-q", rel], capture_output=True, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return None
    return proc.returncode == 0 if proc.returncode in (0, 1) else None


def is_tracked(root: Path, rel: str) -> bool | None:
    try:
        proc = subprocess.run(["git", "-C", str(root), "ls-files", "--error-unmatch", rel], capture_output=True, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return None
    return proc.returncode == 0
