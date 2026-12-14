"""Freeze manifests: write and verify hashes of frozen artifacts.

Two freezes exist: the environment (`FREEZE.md` at the repo root, tag `env-v1-frozen`) and the funnel
(`funnel/frozen/FREEZE.md`, tag `funnel-frozen`). Each has a machine-readable sidecar
(`FREEZE.json`) listing path -> sha256. `verify` recomputes every hash and fails on any difference
unless `docs/DECISIONS.md` contains a `BUG:` ADR that names the changed path.

    python -m scripts.frozen verify [--ref <git ref>]   (--ref reads the frozen hashes from that ref)
    python -m scripts.frozen write env|funnel      (called by scripts/freeze_env.sh / freeze_funnel.sh)
"""

from __future__ import annotations

import hashlib
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FREEZES = {
    "env": {
        "sidecar": ROOT / "FREEZE.json",
        "globs": ["tasks/**/*", "harness/scorers.py", "harness/setup.py", "harness/snapshot.py",
                  "harness/labeler.py", "harness/solver.py", "harness/refusal.py", "configs/limits.yaml",
                  "configs/arms.yaml"],
    },
    "funnel": {
        "sidecar": ROOT / "funnel" / "frozen" / "FREEZE.json",
        # Everything that decides what a tier sees, how it parses, routes, scores and costs.
        "globs": ["funnel/t0_rules.yaml", "funnel/t0.py", "funnel/views.py", "funnel/thresholds.yaml",
                  "funnel/config.py", "funnel/common.py", "funnel/freeze_manifest.py",
                  "funnel/t1_classifier/prompts/**/*", "funnel/t1_classifier/MODEL.md",
                  "funnel/t1_classifier/infer.py",
                  "funnel/t2_judge/prompts/**/*", "funnel/t2_judge/judge.py", "funnel/t2_judge/batch.py",
                  "funnel/t2_judge/crosscheck.py", "funnel/scoring.py",
                  # The scoring record (resolved judge ids and prices, T1 weights and mode, each tier's
                  # judge / prompt_version) and the thresholds the funnel simulation chose on tune_v1.
                  "funnel/frozen/judges.json", "funnel/frozen/sim_thresholds.json",
                  "pipeline/blind.py"],
    },
}
SKIP_PARTS = {"__pycache__", "flags", ".pytest_cache"}


def _files(globs: list[str]) -> list[Path]:
    out: set[Path] = set()
    for pattern in globs:
        for path in ROOT.glob(pattern):
            if path.is_file() and not (set(path.parts) & SKIP_PARTS) and path.suffix != ".pyc":
                out.add(path)
    return sorted(out)


def hashes(kind: str) -> dict[str, str]:
    return {str(p.relative_to(ROOT)): hashlib.sha256(p.read_bytes()).hexdigest() for p in _files(FREEZES[kind]["globs"])}


def write(kind: str) -> Path:
    sidecar: Path = FREEZES[kind]["sidecar"]
    sidecar.parent.mkdir(parents=True, exist_ok=True)
    sidecar.write_text(json.dumps({"kind": kind, "files": hashes(kind)}, indent=2, sort_keys=True) + "\n")
    return sidecar


def _bug_sections() -> list[str]:
    decisions = ROOT / "docs" / "DECISIONS.md"
    text = decisions.read_text() if decisions.exists() else ""
    return [s for s in text.split("\n## ") if s.startswith("BUG:") or " BUG:" in s.split("\n", 1)[0]]


def _covered_by_bug_adr(path: str, new_sha: str | None, sections: list[str]) -> bool:
    """A change to a frozen path is excused only by a `BUG:` ADR that names the path AND the sha256 it
    now has (or the word "removed" for a deleted path). Naming the path alone is not enough: that
    would excuse every later change to the same file."""
    for section in sections:
        if path not in section:
            continue
        if new_sha is None and "removed" in section.lower():
            return True
        if new_sha is not None and new_sha in section:
            return True
    return False


def _git(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True)


def _frozen_files(kind: str, ref: str | None) -> dict[str, str] | None:
    """The frozen path -> sha256 map. With `ref`, it is read from that git ref, not the working tree,
    so rewriting the sidecar after the freeze cannot move the goalposts."""
    sidecar: Path = FREEZES[kind]["sidecar"]
    if ref is None:
        return json.loads(sidecar.read_text())["files"] if sidecar.exists() else None
    shown = _git("show", f"{ref}:{sidecar.relative_to(ROOT).as_posix()}")
    if shown.returncode != 0:
        return None
    return json.loads(shown.stdout)["files"]


def dirty_frozen_paths(kind: str) -> list[str]:
    """Frozen paths (and the sidecar) whose working-tree content differs from HEAD, or is untracked."""
    sidecar: Path = FREEZES[kind]["sidecar"]
    paths = [str(p.relative_to(ROOT)) for p in _files(FREEZES[kind]["globs"])]
    if sidecar.exists():
        paths.append(str(sidecar.relative_to(ROOT)))
    if not paths:
        return []
    out = _git("status", "--porcelain", "--", *paths)
    if out.returncode != 0:
        return [f"git status failed: {out.stderr.strip()}"]
    return sorted({line[3:].strip() for line in out.stdout.splitlines() if line.strip()})


def verify(ref: str | None = None, kinds: tuple[str, ...] | None = None) -> list[str]:
    """Compare the working tree with the frozen hashes.

    `ref=None` reads each sidecar from the working tree (the pre-commit check: a no-op before any
    freeze). With a git `ref` (for example the tag `funnel-frozen`) the sidecar is read from that ref;
    a kind whose sidecar is missing at the ref is reported as a problem.
    """
    sections = _bug_sections()
    problems: list[str] = []
    for kind in kinds or tuple(FREEZES):
        frozen = _frozen_files(kind, ref)
        if frozen is None:
            if ref is not None:
                problems.append(f"{kind} freeze: no FREEZE.json at git ref {ref!r}")
            continue  # not frozen yet
        current = hashes(kind)
        for path in sorted(set(frozen) | set(current)):
            if frozen.get(path) == current.get(path):
                continue
            if _covered_by_bug_adr(path, current.get(path), sections):
                continue
            state = "changed" if path in frozen and path in current else ("removed" if path in frozen else "added")
            problems.append(
                f"{kind} freeze: {path} {state} without a BUG ADR naming the path and its new sha256"
                + (f" ({current[path]})" if path in current else "")
            )
    return problems


def main(argv: list[str]) -> int:
    if argv[:1] == ["write"] and len(argv) == 2 and argv[1] in FREEZES:
        print(f"wrote {write(argv[1]).relative_to(ROOT)}")
        return 0
    if argv[:1] == ["verify"]:
        ref = argv[2] if len(argv) == 3 and argv[1] == "--ref" else None
        if len(argv) > 1 and ref is None:
            print(__doc__)
            return 2
        problems = verify(ref)
        for problem in problems:
            print(problem, file=sys.stderr)
        if problems:
            print("Frozen artifacts changed. Write a `BUG:` ADR naming each path and its new sha256, bump the version, "
                  "rerun affected cells.",
                  file=sys.stderr)
        return 1 if problems else 0
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
