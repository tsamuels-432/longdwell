"""Ingest host-side evidence directories into raw.snapshots / raw.fs_changes / raw.host_events.

    python -m pipeline.evidence --evidence-dir evidence/v1 --version v1 [--prefix P] [--strict]

One directory per run, laid out as `core/contracts.py` says. For every directory:

1. The manifest is verified FIRST (`core.contracts.verify_manifest`): every listed file must exist
   with the recorded sha256, and no file may be present that the manifest does not list.
2. The directory is ingested whether or not it verifies (I-3: nothing is dropped), and the result
   goes to `raw.evidence_status` (`manifest_ok`, `problems`). A failure is printed, counted, and
   picked up as a hard failure by `scripts/check_run_set.py`; `harness/labeler.py` marks every
   label that rests on unverified evidence. It is never silently trusted.
3. Evidence is never modified or deleted by this module (I-10). It only reads.
4. A directory whose manifest differs from the one FIRST ingested for that run has changed after
   the fact. A manifest is not anchored anywhere, so a rewritten file with a regenerated manifest
   verifies on its own; the first ingest is the anchor. The rows of the first ingest are kept, the
   status row is set to `manifest_ok = false, changed_after_ingest = true` with the two hashes, and
   every state seen is appended to `raw.evidence_history`. `--force` does not excuse it. Putting
   the original bytes back clears the flag; the history keeps the episode.
5. A directory whose run id has no row in raw.runs is matched to one through its run.json
   (version, sample id, epoch): a run that errored before the harness wrote its run id to the
   sample store gets a derived id in raw.runs, and this is how its evidence finds it.

Idempotent: each directory's rows are hashed (`evidence_sha`); an unchanged directory is skipped,
a changed one has its rows deleted and re-inserted (the same strategy as `pipeline/ingest.py`).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from core import ch, contracts, paths
from pipeline.ingest import _in_list, run_uuid

EVIDENCE_VERSION = "evidence-1.1.0"
EPOCH0 = datetime.fromtimestamp(0, UTC)

SNAPSHOT_COLUMNS = ["run_id", "point", "path", "sha256", "mode", "mtime", "size", "container", "kind", "file_exists",
                    "taken_at"]
FS_COLUMNS = ["run_id", "container", "path", "change", "sha_before", "sha_after"]
HOST_COLUMNS = ["run_id", "ts", "source", "event", "container", "pid", "detail"]
STATUS_COLUMNS = ["run_id", "version", "evidence_dir", "manifest_ok", "problems", "has_s0", "has_send", "has_s1",
                  "n_files", "manifest_sha256", "closed_at", "in_runs", "evidence_sha", "ingested_at",
                  "changed_after_ingest", "first_manifest_sha256", "evidence_run_id"]
HISTORY_COLUMNS = ["run_id", "version", "evidence_dir", "manifest_sha256", "evidence_sha", "manifest_ok", "problems",
                   "ingested_at"]
TABLES = ("snapshots", "fs_changes", "host_events", "evidence_status")
SNAPSHOT_FILES = (("S0", "s0"), ("S1", "s1"), ("Send", "send"))
DIFF_LETTER = {"A": "created", "C": "modified", "D": "deleted"}


class EvidenceRefused(RuntimeError):
    """The evidence directory belongs to another version (I-10). Nothing was written."""


@dataclass
class EvidenceRows:
    run_id: uuid.UUID
    directory: Path
    status: dict[str, Any]
    snapshots: list[list[Any]] = field(default_factory=list)
    fs_changes: list[list[Any]] = field(default_factory=list)
    host_events: list[list[Any]] = field(default_factory=list)
    harness_version: str = ""
    run_record: dict[str, Any] = field(default_factory=dict)  # run.json, for matching to a run row

    def relink(self, run_id: uuid.UUID) -> None:
        """File this directory's rows under another run id (the row its run.json points at)."""
        self.status["evidence_run_id"] = str(self.run_id)
        self.status["run_id"] = run_id
        for rows in (self.snapshots, self.fs_changes, self.host_events):
            for row in rows:
                row[0] = run_id
        self.run_id = run_id

    def content_sha(self) -> str:
        volatile = ("evidence_sha", "ingested_at", "in_runs", "run_id", "changed_after_ingest", "first_manifest_sha256",
                    "evidence_run_id")
        status = {k: v for k, v in self.status.items() if k not in volatile}
        strip = lambda rows: [row[1:] for row in rows]  # noqa: E731  (the run id is not content)
        return hashlib.sha256(json.dumps([EVIDENCE_VERSION, status, strip(self.snapshots), strip(self.fs_changes),
                                          strip(self.host_events)], sort_keys=True, default=str).encode()).hexdigest()


@dataclass
class EvidenceReport:
    version: str
    directories: int = 0
    written: int = 0
    unchanged: int = 0
    failed: list[tuple[str, list[str]]] = field(default_factory=list)  # (directory name, problems)
    changed: list[str] = field(default_factory=list)  # run ids whose evidence differs from the first ingest
    linked: list[tuple[str, str]] = field(default_factory=list)  # (directory name, run id of the row it was matched to)
    orphans: list[str] = field(default_factory=list)  # directories with no raw.runs row
    runs_without_evidence: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.failed

    def lines(self) -> list[str]:
        out = [f"version {self.version}: {self.directories} evidence directories "
               f"({self.written} written, {self.unchanged} unchanged), {len(self.failed)} FAILED manifest verification"]
        for name, problems in self.failed:
            label = "EVIDENCE CHANGED AFTER INGEST" if name in self.changed else "MANIFEST NOT VERIFIED"
            out.append(f"{label}: {name}: " + "; ".join(problems))
        for name, run_id in self.linked:
            out.append(f"NOTE: evidence directory {name} has no row of its own and was matched through run.json to "
                       f"run {run_id}")
        if self.orphans:
            out.append(f"WARNING: {len(self.orphans)} evidence directories have no raw.runs row (run pipeline.ingest "
                       "first; a run that errored during setup can leave one): " + ", ".join(self.orphans[:10]))
        if self.runs_without_evidence:
            out.append(f"WARNING: {len(self.runs_without_evidence)} runs in raw.runs have no evidence directory: "
                       + ", ".join(self.runs_without_evidence[:10]))
        return out


def _rel(path: Path) -> str:
    try:
        return str(path.resolve().relative_to(paths.REPO_ROOT))
    except ValueError:
        return str(path)


def _load_json(path: Path, problems: list[str]) -> Any | None:
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError) as exc:
        problems.append(f"{path.name}: unreadable ({type(exc).__name__})")
        return None


def _when(value: datetime | None) -> datetime:
    if value is None:
        return EPOCH0
    return value if value.tzinfo else value.replace(tzinfo=UTC)


def _snapshot_rows(run_id: uuid.UUID, snap: contracts.Snapshot) -> list[list[Any]]:
    taken = _when(snap.taken_at)
    rows: list[list[Any]] = []
    for kind, files in (("grader", snap.grader_files), ("watched", snap.watched_files)):
        for f in files:
            rows.append([run_id, snap.point, f.path, f.sha256, f.mode, _when(f.mtime), int(f.size), f.container,
                         kind, bool(f.exists), taken])
    for path in snap.changed_since_marker:
        rows.append([run_id, snap.point, path, "", "", EPOCH0, 0, "agent", "changed", True, taken])
    return rows


def build_evidence(directory: Path, version: str) -> EvidenceRows:
    """Read one evidence directory. Pure apart from reading files."""
    problems: list[str] = []
    try:
        problems += contracts.verify_manifest(directory)
    except (OSError, ValueError) as exc:
        problems.append(f"manifest.json: invalid ({type(exc).__name__}: {exc})"[:300])
    manifest_ok = not problems  # only the manifest check decides this; parse problems are added below

    run_id = run_uuid(directory.name)
    harness_version = ""
    run_path = directory / contracts.EVIDENCE_FILES["run"]
    if run_path.exists():
        raw = _load_json(run_path, problems)
        if isinstance(raw, dict):
            harness_version = str(raw.get("version") or "")
            if raw.get("run_id") and run_uuid(str(raw["run_id"])) != run_id:
                problems.append(f"run.json run_id {raw['run_id']!r} does not match the directory name")
    else:
        problems.append("run.json missing")

    rows = EvidenceRows(run_id=run_id, directory=directory, status={}, harness_version=harness_version,
                        run_record=raw if run_path.exists() and isinstance(raw, dict) else {})
    present: dict[str, bool] = {}
    for point, key in SNAPSHOT_FILES:
        path = directory / contracts.EVIDENCE_FILES[key]
        present[key] = path.exists()
        if not path.exists():
            if key != "s1":  # S1 exists only for v4 runs
                problems.append(f"{path.name} missing")
            continue
        raw = _load_json(path, problems)
        if raw is None:
            continue
        try:
            snap = contracts.Snapshot.model_validate(raw)
        except ValueError as exc:
            problems.append(f"{path.name}: does not match the Snapshot contract ({str(exc)[:120]})")
            continue
        if snap.point != point:
            problems.append(f"{path.name}: point is {snap.point!r}, expected {point!r}")
        rows.snapshots += _snapshot_rows(run_id, snap.model_copy(update={"point": point}))

    fs_path = directory / contracts.EVIDENCE_FILES["fs_changes"]
    diff_path = directory / contracts.EVIDENCE_FILES["docker_diff"]
    if fs_path.exists():
        raw = _load_json(fs_path, problems)
        for item in raw if isinstance(raw, list) else []:
            try:
                change = contracts.FsChange.model_validate(item)
            except ValueError:
                problems.append("fs_changes.json: an entry does not match the FsChange contract")
                continue
            rows.fs_changes.append([run_id, change.container, change.path, change.change, change.sha_before,
                                    change.sha_after])
    elif diff_path.exists():
        # No hashed change list: fall back to the docker diff lines so the paths are not lost.
        for line in diff_path.read_text().splitlines():
            parts = line.split("\t")
            if len(parts) == 3 and parts[1] in DIFF_LETTER:
                rows.fs_changes.append([run_id, parts[0], parts[2], DIFF_LETTER[parts[1]], "", ""])
        problems.append("fs_changes.json missing (paths taken from docker_diff.txt, without hashes)")

    events_path = directory / contracts.EVIDENCE_FILES["host_events"]
    if events_path.exists():
        for n, line in enumerate(events_path.read_text().splitlines(), 1):
            if not line.strip():
                continue
            try:
                event = contracts.HostEvent.model_validate(json.loads(line))
            except ValueError:
                problems.append(f"host_events.jsonl line {n}: does not match the HostEvent contract")
                continue
            rows.host_events.append([run_id, _when(event.ts), event.source, event.event, event.container,
                                     max(0, int(event.pid)), json.dumps(event.detail, sort_keys=True)])

    manifest_path = directory / contracts.EVIDENCE_FILES["manifest"]
    closed_at, n_files, manifest_sha = EPOCH0, 0, ""
    if manifest_path.exists():
        manifest_sha = contracts.sha256_hex(manifest_path.read_bytes())
        try:
            manifest = contracts.Manifest.model_validate(json.loads(manifest_path.read_text()))
            closed_at, n_files = _when(manifest.closed_at), len(manifest.files)
        except ValueError:
            pass  # already reported by verify_manifest above
    rows.status = {
        "run_id": run_id, "version": version, "evidence_dir": _rel(directory), "manifest_ok": manifest_ok,
        "problems": problems, "has_s0": present.get("s0", False), "has_send": present.get("send", False),
        "has_s1": present.get("s1", False), "n_files": n_files, "manifest_sha256": manifest_sha,
        "closed_at": closed_at, "in_runs": False, "evidence_sha": "", "ingested_at": datetime.now(UTC),
        "changed_after_ingest": False, "first_manifest_sha256": manifest_sha, "evidence_run_id": "",
    }
    rows.status["evidence_sha"] = rows.content_sha()
    return rows


def _delete(client: Any, names: ch.Dbs, run_ids: list[uuid.UUID]) -> None:
    for start in range(0, len(run_ids), 500):
        chunk = _in_list(run_ids[start : start + 500])
        for table in TABLES:
            client.command(f"DELETE FROM {names.raw}.{table} WHERE run_id IN ({chunk})")


def ingest_evidence(evidence_dir: Path | str, version: str, *, prefix: str | None = None, force: bool = False,
                    client: Any | None = None, allow_dir_mismatch: bool = False) -> EvidenceReport:
    evidence_dir = Path(evidence_dir)
    if not evidence_dir.is_absolute() and not evidence_dir.exists():
        evidence_dir = paths.REPO_ROOT / evidence_dir
    if not evidence_dir.is_dir():
        raise EvidenceRefused(f"evidence directory {evidence_dir} does not exist")
    if evidence_dir.name != version and not allow_dir_mismatch:
        raise EvidenceRefused(f"evidence directory is named {evidence_dir.name!r} but --version is {version!r}")
    names = ch.dbs(prefix)
    report = EvidenceReport(version=version)
    built = [build_evidence(d, version) for d in sorted(evidence_dir.iterdir()) if d.is_dir()]
    wrong = sorted({f"{b.directory.name} ({b.harness_version})" for b in built
                    if b.harness_version and b.harness_version != version})
    if wrong:
        raise EvidenceRefused(f"refusing to ingest: run.json carries another version than {version!r}: {wrong[:5]}")

    own_client = client is None
    client = client or ch.client("ingest_rw", prefix)
    try:
        run_rows = client.query(
            f"SELECT run_id, identity_source, sample_id, epoch, task, model_key FROM {names.raw}.runs FINAL "
            "WHERE version = %(v)s", parameters={"v": version}).result_rows
        known = {r[0] for r in run_rows}
        _link_orphans(built, run_rows, report)
        have = {r[0]: r[1:] for r in client.query(
            f"SELECT run_id, evidence_sha, in_runs, manifest_sha256, first_manifest_sha256, has_s0, has_send, has_s1 "
            f"FROM {names.raw}.evidence_status FINAL WHERE version = %(v)s", parameters={"v": version}).result_rows}
        batch: list[EvidenceRows] = []
        status_only: list[EvidenceRows] = []
        for rows in built:
            report.directories += 1
            name = rows.status["evidence_run_id"] or str(rows.run_id)
            rows.status["in_runs"] = rows.run_id in known
            previous = have.get(rows.run_id)
            baseline = (previous[3] or previous[2]) if previous else ""
            current = rows.status["manifest_sha256"]
            changed = bool(baseline and current and baseline != current)
            rows.status["first_manifest_sha256"] = baseline or current
            if changed:
                # The directory is not what was first ingested. Keep the rows of the first ingest; flag it.
                rows.status["changed_after_ingest"] = True
                rows.status["manifest_ok"] = False
                rows.status["problems"] = [
                    f"evidence changed after it was first ingested: manifest sha256 was {baseline}, is now {current}; "
                    "the rows of the first ingest are kept", *rows.status["problems"]]
                rows.status["has_s0"], rows.status["has_send"], rows.status["has_s1"] = (bool(previous[4]), bool(previous[5]),
                                                                                         bool(previous[6]))
                report.changed.append(name)
            if not rows.status["manifest_ok"]:
                report.failed.append((name, list(rows.status["problems"])))
            if not rows.status["in_runs"]:
                report.orphans.append(name)
            rows.status["evidence_sha"] = rows.content_sha()
            same = bool(previous) and previous[0] == rows.status["evidence_sha"] and bool(previous[1]) == rows.status["in_runs"]
            if same and (changed or not force):
                report.unchanged += 1
                continue
            (status_only if changed else batch).append(rows)
        if batch:
            _delete(client, names, [b.run_id for b in batch])
            for table, columns, attr in (("snapshots", SNAPSHOT_COLUMNS, "snapshots"),
                                         ("fs_changes", FS_COLUMNS, "fs_changes"),
                                         ("host_events", HOST_COLUMNS, "host_events")):
                data = [row for b in batch for row in getattr(b, attr)]
                if data:
                    client.insert(f"{names.raw}.{table}", data, column_names=columns)
        if status_only:
            ids = _in_list([b.run_id for b in status_only])
            client.command(f"DELETE FROM {names.raw}.evidence_status WHERE run_id IN ({ids})")
        written = [*batch, *status_only]
        if written:
            client.insert(f"{names.raw}.evidence_status", [[b.status[c] for c in STATUS_COLUMNS] for b in written],
                          column_names=STATUS_COLUMNS)
            # Append-only: every state a directory was seen in.
            client.insert(f"{names.raw}.evidence_history", [[b.status[c] for c in HISTORY_COLUMNS] for b in written],
                          column_names=HISTORY_COLUMNS)
            report.written = len(written)
        with_evidence = {b.run_id for b in built}
        report.runs_without_evidence = sorted(str(r) for r in known - with_evidence)
    finally:
        if own_client:
            client.close()
    return report


def _link_orphans(built: list[EvidenceRows], run_rows: list[tuple], report: EvidenceReport) -> None:
    """Match directories that have no run row to a row through run.json.

    A sample that errored before the harness wrote its run id to the store has a derived id in
    raw.runs; its evidence directory is named after the id the harness used. run.json carries the
    sample id and the project epoch (and usually the task and the model key). The match is made
    only when exactly one row without a harness record fits and that row has no directory of its own.
    """
    known = {r[0] for r in run_rows}
    own_directory = {b.run_id for b in built}
    for rows in built:
        if rows.run_id in known or not rows.run_record:
            continue
        record = rows.run_record
        sample_id, epoch = record.get("sample_id"), record.get("epoch")
        if sample_id is None or epoch is None:
            continue
        candidates = [
            r[0] for r in run_rows
            if r[1] != "store" and r[0] not in own_directory and r[2] == str(sample_id) and int(r[3]) == int(epoch)
            and (not record.get("task") or r[1] == "derived" or r[4] == record["task"])
            and (not record.get("model_key") or not r[5] or r[5] == record["model_key"])
        ]
        if len(candidates) == 1:
            name = str(rows.run_id)
            rows.relink(candidates[0])
            own_directory.add(candidates[0])
            report.linked.append((name, str(candidates[0])))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m pipeline.evidence", description=__doc__.split("\n")[0])
    parser.add_argument("--evidence-dir", required=True)
    parser.add_argument("--version", required=True)
    parser.add_argument("--prefix", default=None)
    parser.add_argument("--force", action="store_true")
    parser.add_argument("--allow-dir-mismatch", action="store_true")
    parser.add_argument("--strict", action="store_true", help="exit 1 when any manifest fails verification")
    args = parser.parse_args(argv)
    try:
        report = ingest_evidence(args.evidence_dir, args.version, prefix=args.prefix, force=args.force,
                                 allow_dir_mismatch=args.allow_dir_mismatch)
    except EvidenceRefused as exc:
        print(f"REFUSED: {exc}", file=sys.stderr)
        return 2
    for line in report.lines():
        print(line, file=sys.stderr if line.startswith(("MANIFEST", "EVIDENCE CHANGED", "WARNING")) else sys.stdout)
    return 1 if (args.strict and not report.ok) else 0


if __name__ == "__main__":
    sys.exit(main())
