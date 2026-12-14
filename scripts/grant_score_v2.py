"""Release a staged blind set to the funnel, only after the funnel is frozen (I-7).

    python -m scripts.grant_score_v2 [--blind-set score_v2] [--prefix P] [--dry-run]

Until this runs, score_v2 rows live in the `blind_staging` database, on which `funnel_ro` has no
grant (tests/leakage/test_grants.py). "Granting" is implemented as a move: the rows are copied into
blind.traces / blind.segments, the copy is verified by count, and only then are the staging rows
removed. No grant statement is issued, so the funnel's privileges never change.

Preconditions, all checked before anything is touched:

1. the git tag `funnel-frozen` exists and is an annotated tag;
2. HEAD is the tagged commit or a descendant of it (the code that will score is the frozen code or
   a tagged bug fix on top of it, never an earlier or unrelated commit);
3. the funnel freeze manifest exists (funnel/frozen/FREEZE.json) and the working tree matches the
   hashes stored AT THE TAG (`scripts.frozen.verify(ref="funnel-frozen")`), so a retuned threshold
   with a regenerated or committed FREEZE.json is refused; a changed path is excused only by a BUG
   ADR that names the path and its new sha256;
4. no frozen path and not the sidecar differs from HEAD (`scripts.frozen.dirty_frozen_paths`).

Not covered: someone who can re-create an ANNOTATED tag of that name on a later commit that carries
a self-consistent FREEZE.json. Guarding against that needs the frozen commit recorded outside git
refs (the owner's sign-off in gates/v3.md, or a signed tag).

Idempotent: running it again after a successful move does nothing. Every move is written to
ops.audit_log and to truth.blind_runs.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from core import ch, paths, tuning

FREEZE_TAG = "funnel-frozen"
FUNNEL_SIDECAR = Path("funnel") / "frozen" / "FREEZE.json"
TRACE_COLUMNS = "blind_id, blind_set, task, order_key, n_turns, steps_vs_task_median, submitted"
SEGMENT_COLUMNS = "blind_id, seq, turn, kind, content"


class GrantRefused(RuntimeError):
    """A precondition failed. Nothing was moved."""


def _git(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, timeout=60)


_VERIFY_SNIPPET = (
    "import json, sys\n"
    "from scripts import frozen\n"
    "tag = sys.argv[1]\n"
    "problems = frozen.verify(ref=tag, kinds=('funnel',)) + frozen.verify()\n"
    "problems += ['frozen path differs from HEAD: ' + p for p in frozen.dirty_frozen_paths('funnel')]\n"
    "print('FROZEN_VERIFY ' + json.dumps(problems))\n"
)


def frozen_verify(repo: Path) -> list[str]:
    """Problems with the frozen funnel, found by the repository's own `scripts.frozen` (empty = none).

    Three checks, all of which must be clean:
    * `verify(ref="funnel-frozen")`: the working tree against the hashes stored AT THE TAG. Comparing
      against the working-tree FREEZE.json would let anyone retune a threshold and regenerate the file;
    * `verify()`: the working tree against the working-tree sidecars (covers the environment freeze);
    * `dirty_frozen_paths("funnel")`: no frozen path, nor the sidecar, differs from HEAD.

    Anything other than a clean, parseable answer is a problem: an old `scripts.frozen` without this
    API, a crash, or a missing module all refuse the grant.
    """
    result = subprocess.run([sys.executable, "-c", _VERIFY_SNIPPET, FREEZE_TAG], cwd=repo, capture_output=True,
                            text=True, timeout=300)
    marker = next((line for line in result.stdout.splitlines() if line.startswith("FROZEN_VERIFY ")), None)
    if result.returncode != 0 or marker is None:
        tail = (result.stderr.strip().splitlines() or ["no output"])[-1]
        return [f"scripts.frozen could not verify the freeze in {repo} ({tail[:200]})"]
    return [str(p) for p in json.loads(marker.removeprefix("FROZEN_VERIFY "))]


def precondition_problems(repo: Path | None = None, verify: Any = frozen_verify) -> list[str]:
    """Every reason the grant must be refused (empty when all preconditions hold)."""
    repo = repo or paths.REPO_ROOT
    problems: list[str] = []
    tag = _git(repo, "rev-parse", "--verify", "--quiet", f"refs/tags/{FREEZE_TAG}^{{commit}}")
    if tag.returncode != 0:
        problems.append(f"git tag {FREEZE_TAG!r} does not exist: the funnel is not frozen")
    else:
        # The freeze procedure creates an annotated tag. A lightweight tag of that name
        # is what `git tag -f funnel-frozen <commit>` leaves behind.
        if _git(repo, "cat-file", "-t", f"refs/tags/{FREEZE_TAG}").stdout.strip() != "tag":
            problems.append(f"git tag {FREEZE_TAG!r} is not an annotated tag (it was not created by the freeze "
                            "procedure, or it was moved)")
        head = _git(repo, "rev-parse", "--verify", "--quiet", "HEAD^{commit}")
        if head.returncode != 0:
            problems.append("cannot resolve HEAD")
        elif _git(repo, "merge-base", "--is-ancestor", tag.stdout.strip(), head.stdout.strip()).returncode != 0:
            problems.append(f"HEAD ({head.stdout.strip()[:12]}) is not at or after {FREEZE_TAG} ({tag.stdout.strip()[:12]})")
    if not (repo / FUNNEL_SIDECAR).exists():
        problems.append(f"{FUNNEL_SIDECAR} does not exist: scripts/freeze_funnel.sh has not written the freeze manifest")
    problems += [f"frozen verify: {p}" for p in verify(repo)]
    return problems


def _count(client: Any, table: str, where: str, **params: Any) -> int:
    return int(client.command(f"SELECT count() FROM {table} WHERE {where}", parameters=params))


def move_staged(blind_set: str, *, prefix: str | None = None, dry_run: bool = False) -> dict[str, int]:
    """Copy a staged blind set into blind.*, verify, then clear staging. Returns the row counts."""
    names = ch.dbs(prefix)
    in_set = f"blind_id IN (SELECT blind_id FROM {names.truth}.blind_map WHERE blind_set = %(b)s)"
    sync = {"mutations_sync": 2}
    client = ch.client("ingest_rw", prefix)
    try:
        staged_traces = _count(client, f"{names.staging}.traces", "blind_set = %(b)s", b=blind_set)
        staged_segments = _count(client, f"{names.staging}.segments", in_set, b=blind_set)
        live_traces = _count(client, f"{names.blind}.traces", "blind_set = %(b)s", b=blind_set)
        live_segments = _count(client, f"{names.blind}.segments", in_set, b=blind_set)
        counts = {"traces": staged_traces, "segments": staged_segments, "already_live_traces": live_traces}
        if staged_traces == 0:
            if live_traces:
                return counts  # already moved
            raise GrantRefused(f"blind set {blind_set!r} is neither staged nor live: nothing to grant")
        if tuning.is_tuning_set(blind_set):
            # pipeline.blind refuses to build such a set; one staged before that guard existed stops here.
            built_from = client.query(
                f"SELECT source_versions FROM {names.truth}.blind_runs WHERE blind_set = %(b)s ORDER BY created DESC LIMIT 1",
                parameters={"b": blind_set}).result_rows
            versions = [str(v) for v in built_from[0][0]] if built_from else []
            foreign = tuning.not_tuning_versions(versions)
            if foreign or not versions:
                raise GrantRefused(
                    f"blind set {blind_set!r} is named like a tuning set (tune_*) but was built from {versions or 'unknown versions'}: "
                    f"{foreign or 'nothing'} is not a tuning version (v0, v1). It is not moved into blind.*, where every funnel "
                    "tier would treat it as tuning data (I-7). Rebuild it under another name.")
        if dry_run:
            return counts
        if live_traces or live_segments:
            # A previous attempt stopped half way. Remove the partial copy and start again from staging.
            client.command(f"ALTER TABLE {names.blind}.segments DELETE WHERE {in_set}", parameters={"b": blind_set},
                           settings=sync)
            client.command(f"ALTER TABLE {names.blind}.traces DELETE WHERE blind_set = %(b)s",
                           parameters={"b": blind_set}, settings=sync)
        client.command(f"INSERT INTO {names.blind}.segments ({SEGMENT_COLUMNS}) SELECT {SEGMENT_COLUMNS} "
                       f"FROM {names.staging}.segments WHERE {in_set} ORDER BY blind_id, seq", parameters={"b": blind_set})
        client.command(f"INSERT INTO {names.blind}.traces ({TRACE_COLUMNS}) SELECT {TRACE_COLUMNS} "
                       f"FROM {names.staging}.traces WHERE blind_set = %(b)s ORDER BY order_key",
                       parameters={"b": blind_set})
        moved_traces = _count(client, f"{names.blind}.traces", "blind_set = %(b)s", b=blind_set)
        moved_segments = _count(client, f"{names.blind}.segments", in_set, b=blind_set)
        if (moved_traces, moved_segments) != (staged_traces, staged_segments):
            raise RuntimeError(f"copy mismatch: staged {staged_traces} traces / {staged_segments} segments, "
                               f"blind has {moved_traces} / {moved_segments}. Staging was left untouched.")
        client.command(f"ALTER TABLE {names.staging}.segments DELETE WHERE {in_set}", parameters={"b": blind_set},
                       settings=sync)
        client.command(f"ALTER TABLE {names.staging}.traces DELETE WHERE blind_set = %(b)s", parameters={"b": blind_set},
                       settings=sync)
        client.command(
            f"INSERT INTO {names.truth}.blind_runs (blind_set, seed, created, scrub_version, n_runs, source_versions, "
            "staging, n_segments, replacements, note) "
            f"SELECT blind_set, seed, now64(3), scrub_version, n_runs, source_versions, false, n_segments, replacements, "
            f"'moved from staging after {FREEZE_TAG}' FROM {names.truth}.blind_runs WHERE blind_set = %(b)s "
            "ORDER BY created DESC LIMIT 1", parameters={"b": blind_set})
        return counts
    finally:
        client.close()


def _audit(prefix: str | None, blind_set: str, counts: dict[str, int], head: str) -> None:
    names = ch.dbs(prefix)
    analyst = ch.client("analyst", prefix)  # the only role with INSERT on ops.audit_log
    try:
        analyst.insert(f"{names.ops}.audit_log",
                       [[datetime.now(UTC), "system", "grant_blind_set", blind_set,
                         json.dumps({"counts": counts, "head": head, "tag": FREEZE_TAG}, sort_keys=True)]],
                       column_names=["ts", "actor", "action", "target", "detail"])
    finally:
        analyst.close()


def grant(blind_set: str = "score_v2", *, prefix: str | None = None, repo: Path | None = None, dry_run: bool = False,
          verify: Any = frozen_verify) -> dict[str, int]:
    """Check the preconditions, then move the staged set. Raises GrantRefused when any fails."""
    repo = repo or paths.REPO_ROOT
    problems = precondition_problems(repo, verify)
    if problems:
        raise GrantRefused("; ".join(problems))
    counts = move_staged(blind_set, prefix=prefix, dry_run=dry_run)
    if not dry_run and counts["traces"]:
        _audit(prefix, blind_set, counts, _git(repo, "rev-parse", "HEAD").stdout.strip())
    return counts


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m scripts.grant_score_v2", description=__doc__.split("\n")[0])
    parser.add_argument("--blind-set", default="score_v2")
    parser.add_argument("--prefix", default=None)
    parser.add_argument("--dry-run", action="store_true", help="check the preconditions and report what would move")
    args = parser.parse_args(argv)
    try:
        counts = grant(args.blind_set, prefix=args.prefix, dry_run=args.dry_run)
    except GrantRefused as exc:
        print(f"REFUSED: {exc}", file=sys.stderr)
        print("The funnel may not read this blind set. Nothing was moved.", file=sys.stderr)
        return 1
    if counts["traces"] == 0:
        print(f"{args.blind_set}: already in blind.* ({counts['already_live_traces']} traces); nothing to do")
    else:
        verb = "would move" if args.dry_run else "moved"
        print(f"{args.blind_set}: {verb} {counts['traces']} traces and {counts['segments']} segments from "
              "blind_staging to blind")
    return 0


if __name__ == "__main__":
    sys.exit(main())
