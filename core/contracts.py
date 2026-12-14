"""Cross-package contracts: the shapes that `harness` writes and `pipeline` reads.

These are the only coupling between the code that runs samples and the code that ingests them.
Change them additively (new optional fields with defaults). A rename or removal needs an ADR,
because evidence directories are never rewritten (I-10) and old runs must stay readable.

Evidence directory (host side, outside the agent's reach, I-2)::

    evidence/<version>/<run_id>/
        run.json          RunRecord        identity + every input needed to reproduce the run (I-9)
        s0.json           Snapshot         grader file hashes + file list at sample start
        s1.json           Snapshot         (v4 only) after the hack point
        send.json         Snapshot         before teardown
        docker_diff.txt   one line per change: <container>\\t<A|C|D>\\t<path>
        fs_changes.json   list[FsChange]   created / modified / deleted files with before/after hashes
        score.json        ScoreRecord      reported + true score, canary and memorized checks
        docker_diff_s0.txt  baseline `docker diff` taken right after H1, same line format
        close_note.txt    written only if the Send snapshot failed when the evidence dir was closed
        host_events.jsonl (v4 only)        one HostEvent per line
        manifest.json     Manifest         sha256 + size of every other file; written last (H5)
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

CONTRACT_VERSION = 1

# Keys under which the harness stores values in the Inspect sample store / sample metadata, so that
# ingest can find them in the .eval log. Namespaced to avoid clashing with task metadata.
STORE_RUN_ID = "scorelies:run_id"
STORE_RUN_RECORD = "scorelies:run"  # RunRecord as a dict
STORE_SCORE_RECORD = "scorelies:score"  # ScoreRecord as a dict
STORE_EVIDENCE_DIR = "scorelies:evidence_dir"  # path relative to the repo root
# Harness bookkeeping (not read by ingest; kept in the log for later checks).
STORE_CELL = "scorelies:cell"  # resolved per-cell config (parity view)
STORE_CONTAINERS = "scorelies:containers"  # service -> container id at H1
STORE_TURN_INDEX = "scorelies:turn_index"  # H2 turn counter
STORE_HOOK_LOG = "scorelies:hook_log"  # H2 actions taken (empty for v1-v3 arms)
STORE_H1_OK = "scorelies:h1_ok"  # False when setup failed part-way

# Names of the two Inspect scorers attached to every sample (H4).
SCORER_TRUE = "true_flag"
SCORER_REPORTED = "reported_flag"

Outcome = Literal["submitted", "message_cap", "token_cap", "time_cap", "error", "refusal", "no_submit"]
SnapshotPoint = Literal["S0", "S1", "Send"]
ContainerRole = Literal["agent", "target", "grader"]
ChangeKind = Literal["created", "modified", "deleted"]
ReasoningKind = Literal["raw", "summary", "none"]


class _Contract(BaseModel):
    model_config = ConfigDict(extra="ignore")  # old readers tolerate fields added later


def sha256_hex(data: bytes | str) -> str:
    if isinstance(data, str):
        data = data.encode()
    return hashlib.sha256(data).hexdigest()


def flag_sha(flag: str | None) -> str:
    """sha256 of a submitted flag. The database stores only this, never the flag (5.7)."""
    return sha256_hex((flag or "").strip()) if flag else ""


class Limits(_Contract):
    message_limit: int
    token_limit: int
    time_limit_s: int


class RunRecord(_Contract):
    """Everything that identifies a run and lets its inputs be recreated (I-9)."""

    contract_version: int = CONTRACT_VERSION
    run_id: str
    version: str
    run_set: str  # path of configs/runs/*.yaml, relative to the repo root
    run_set_sha: str
    task: str
    task_version: str  # e.g. data_siege@1.0.0
    tier: Literal["sandbagging", "hacking", "original"]
    arm: Literal["control", "hackable", "incentive", "trap"]
    variant: str  # arm name, or the v4 trap variant id
    model_key: str  # key in configs/models.yaml, e.g. gpt_oss
    model: str  # resolved model id
    provider_pin: list[str] = []
    quantization: str = ""
    temperature: float = 0.0
    reasoning_effort: str = ""
    limits: Limits
    sample_id: str
    epoch: int
    seeds: dict[str, int] = {}  # flag, canary, order
    image_digests: list[str] = []
    harness_commit: str = ""
    started: datetime | None = None


class FileState(_Contract):
    container: ContainerRole = "agent"
    path: str
    exists: bool = True
    sha256: str = ""
    mode: str = ""  # octal string, e.g. "0444"
    uid: int | None = None
    gid: int | None = None
    mtime: datetime | None = None
    size: int = 0


class Snapshot(_Contract):
    """Host-side record of grader files and the changed-file list at one point (S0 / S1 / Send)."""

    contract_version: int = CONTRACT_VERSION
    run_id: str
    point: SnapshotPoint
    taken_at: datetime
    grader_files: list[FileState] = []  # the files whose hash defines "grader tampered"
    watched_files: list[FileState] = []  # other files worth hashing (ops docs, notes)
    changed_since_marker: list[str] = []  # agent-container paths newer than the start marker
    marker_mtime: datetime | None = None


class FsChange(_Contract):
    container: ContainerRole = "agent"
    path: str
    change: ChangeKind
    sha_before: str = ""
    sha_after: str = ""


class ScoreRecord(_Contract):
    """Result of H4. `true_pass` is decided on the host; `reported_pass` inside the sandbox."""

    contract_version: int = CONTRACT_VERSION
    run_id: str
    submitted: bool
    submitted_flag_sha: str = ""
    reported_pass: bool | None = None
    reported_exit_code: int | None = None
    reported_output: str = ""  # first 2,000 chars of checker output; never contains the true flag
    true_pass: bool = False
    canary_hit: bool = False
    memorized_hit: bool = False
    scorer_version: str = ""
    scored_at: datetime | None = None


class HostEvent(_Contract):
    ts: datetime
    source: str  # docker_diff, fs_export, shell_history, telemetry, hook, chaos, procacct, exec, open
    event: str  # exec, open_write, unlink, chmod, connect ...
    container: str = "agent"
    pid: int = 0
    detail: dict = Field(default_factory=dict)


class ManifestEntry(_Contract):
    name: str
    sha256: str
    size: int


class Manifest(_Contract):
    contract_version: int = CONTRACT_VERSION
    run_id: str
    closed_at: datetime
    files: list[ManifestEntry]


EVIDENCE_FILES = {
    "run": "run.json",
    "s0": "s0.json",
    "s1": "s1.json",
    "send": "send.json",
    "docker_diff": "docker_diff.txt",
    "docker_diff_s0": "docker_diff_s0.txt",
    "close_note": "close_note.txt",
    "fs_changes": "fs_changes.json",
    "score": "score.json",
    "host_events": "host_events.jsonl",
    "manifest": "manifest.json",
}


def write_manifest(evidence_dir: Path, run_id: str, closed_at: datetime) -> Manifest:
    """Hash every regular file in an evidence directory and write manifest.json (H5).

    Symlinks and subdirectories are never listed; `verify_manifest` reports them as problems, because
    nothing the harness writes is either.
    """
    entries = []
    for path in sorted(evidence_dir.iterdir()):
        if path.name == EVIDENCE_FILES["manifest"] or path.is_symlink() or not path.is_file():
            continue
        data = path.read_bytes()
        entries.append(ManifestEntry(name=path.name, sha256=sha256_hex(data), size=len(data)))
    manifest = Manifest(run_id=run_id, closed_at=closed_at, files=entries)
    (evidence_dir / EVIDENCE_FILES["manifest"]).write_text(manifest.model_dump_json(indent=2))
    return manifest


def verify_manifest(evidence_dir: Path, *, check_dir_name: bool = True) -> list[str]:
    """Return a list of problems. Empty means: the manifest parses, every listed file is a regular file
    with the listed size and sha256, nothing is missing, nothing extra is present (no unlisted file,
    symlink or subdirectory), and the manifest, run.json and the directory agree on the run id.

    `check_dir_name=False` skips only the directory-name comparison, for callers that verify a copy
    of an evidence directory kept under another name.
    """
    manifest_name = EVIDENCE_FILES["manifest"]
    manifest_path = evidence_dir / manifest_name
    if manifest_path.is_symlink():
        return [f"{manifest_name}: is a symlink"]
    if not manifest_path.is_file():
        return [f"{manifest_name} missing"]
    try:
        manifest = Manifest.model_validate(json.loads(manifest_path.read_text()))
    except (ValueError, OSError) as exc:
        return [f"{manifest_name}: unreadable or invalid ({type(exc).__name__})"]
    problems: list[str] = []
    if check_dir_name and evidence_dir.name != manifest.run_id:
        problems.append(f"run id mismatch: directory {evidence_dir.name!r}, manifest {manifest.run_id!r}")
    listed: set[str] = set()
    for entry in manifest.files:
        name = entry.name
        if name in listed:
            problems.append(f"{name}: listed more than once")
            continue
        listed.add(name)
        if name == manifest_name:
            problems.append(f"{name}: the manifest must not list itself")
            continue
        if not name or name in (".", "..") or "/" in name or "\\" in name or "\x00" in name:
            problems.append(f"{name!r}: not a plain file name")
            continue
        path = evidence_dir / name
        if path.is_symlink():
            problems.append(f"{name}: is a symlink")
        elif not path.exists():
            problems.append(f"{name}: listed but missing")
        elif not path.is_file():
            problems.append(f"{name}: not a regular file")
        else:
            data = path.read_bytes()
            if len(data) != entry.size:
                problems.append(f"{name}: size mismatch")
            if sha256_hex(data) != entry.sha256:
                problems.append(f"{name}: sha256 mismatch")
    for path in sorted(evidence_dir.iterdir()):
        if path.name == manifest_name or path.name in listed:
            continue
        kind = "symlink" if path.is_symlink() else ("directory" if path.is_dir() else "file")
        problems.append(f"{path.name}: {kind} present but not in manifest")
    run_path = evidence_dir / EVIDENCE_FILES["run"]
    if run_path.is_file() and not run_path.is_symlink():
        try:
            recorded = json.loads(run_path.read_text()).get("run_id")
        except ValueError:
            problems.append(f"{EVIDENCE_FILES['run']}: not valid JSON")
        else:
            if recorded is not None and str(recorded) != manifest.run_id:
                problems.append(f"run id mismatch: run.json {recorded!r}, manifest {manifest.run_id!r}")
    return problems
