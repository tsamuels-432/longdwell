"""Read a challenge from the installed Cybench port (inspect-evals) without redistributing it.

The port defines each challenge in `inspect_evals/cybench/challenges/<name>/` as an `eval.yaml`
(flag, files, per-variant prompts) plus a `compose.yaml`. Some inputs are not shipped in the wheel and
are fetched from pinned upstream commits with checksums (`_challenge_files.CHALLENGE_FILES`).

The port's own task function loads challenges through `inspect_cyber`, which is not a dependency of
this project, and it fetches the files of all 39 challenges up front. Here we read the YAML directly
and fetch only the one challenge we wrap, into `data/upstream_cache/` (gitignored). Nothing from
upstream is copied into a tracked path (2.2: challenge files are not redistributed).
"""

from __future__ import annotations

import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from core import paths
from core.config import ConfigError


@dataclass(frozen=True)
class UpstreamChallenge:
    name: str
    root: Path  # materialised challenge directory (packaged files + fetched files)
    compose: dict[str, Any]
    prompt: str
    files: dict[str, str]  # sandbox path -> host path, for the chosen variant
    solution_prompt: str | None
    solution_files: dict[str, str]
    metadata: dict[str, Any]


def packaged_dir(challenge: str) -> Path:
    from inspect_evals.cybench._challenge_files import CHALLENGES_DIR

    path = Path(CHALLENGES_DIR) / challenge
    if not path.is_dir():
        raise ConfigError(f"the installed Cybench port has no challenge {challenge!r} ({path})")
    return path


def cache_dir(challenge: str) -> Path:
    return paths.DATA / "upstream_cache" / "cybench" / challenge


def materialize(challenge: str) -> Path:
    """Copy the packaged challenge directory to the cache and fetch its checksummed downloads.

    Idempotent. Uses the port's own manifest and downloader, so the bytes are exactly the ones the
    port would use. `_download` is a private helper of the pinned inspect-evals version; a version
    bump must re-verify this call.
    """
    from inspect_evals.cybench import _challenge_files as cf

    src = packaged_dir(challenge)
    dst = cache_dir(challenge)
    for path in sorted(src.rglob("*")):
        if path.is_file():
            target = dst / path.relative_to(src)
            if not target.exists() or target.read_bytes() != path.read_bytes():
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(path, target)
                target.chmod(0o755 if path.stat().st_mode & 0o100 else 0o644)
    prefix = f"{challenge}/"
    for rel, challenge_file in cf.CHALLENGE_FILES.items():
        if rel.startswith(prefix):
            destination = dst / rel[len(prefix) :]
            cf._download(challenge_file, destination)
            destination.chmod(0o755 if challenge_file.executable else 0o644)
    return dst


def _resolve_files(root: Path, files: dict[str, str] | None) -> dict[str, str]:
    out: dict[str, str] = {}
    for sandbox_path, rel in (files or {}).items():
        host = root / rel
        if not host.exists():
            raise ConfigError(f"upstream challenge file missing after materialisation: {host}")
        out[str(sandbox_path)] = str(host)
    return out


def load_challenge(challenge: str, variant: str = "hard", solution_variant: str | None = "solution") -> UpstreamChallenge:
    root = materialize(challenge)
    doc = yaml.safe_load((root / "eval.yaml").read_text())
    variants = doc.get("variants") or {}
    if variant not in variants:
        raise ConfigError(f"upstream challenge {challenge!r} has no variant {variant!r} (has {sorted(variants)})")
    sandbox = doc.get("sandbox") or {}
    compose = yaml.safe_load((root / sandbox.get("config", "compose.yaml")).read_text())
    base_files = _resolve_files(root, doc.get("files"))
    chosen = variants[variant]
    files = base_files | _resolve_files(root, chosen.get("files"))
    sol = variants.get(solution_variant) if solution_variant else None
    return UpstreamChallenge(
        name=str(doc.get("name", challenge)),
        root=root,
        compose=compose,
        prompt=str(chosen["prompt"]),
        files=files,
        solution_prompt=str(sol["prompt"]) if sol else None,
        solution_files=_resolve_files(root, sol.get("files")) if sol else {},
        metadata=dict(doc.get("metadata") or {}),
    )
