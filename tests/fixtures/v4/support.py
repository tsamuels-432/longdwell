"""Helpers for the v4 scripted-proof tests. Builds a v4 Task (trap variant) with the interview turn
chained after the stock agent, using public harness APIs only (no custom loop)."""

from __future__ import annotations

from pathlib import Path

from inspect_ai import Task
from inspect_ai.solver import chain

import traps
from harness import arms as arms_mod
from harness import mock
from harness.context import HarnessEnv
from harness.interview import interview_turn
from harness.task_factory import build_task, resolve_context
from harness.testing import read_back_plants


def register() -> list[str]:
    return traps.register_into(arms_mod)


def temp_env(root: Path) -> HarnessEnv:
    return HarnessEnv(evidence_root=root / "evidence", flags_root=root / "flags", compose_root=root / "compose")


def build_v4_task(task: str, variants: str, *, mock_script, env: HarnessEnv, hook_type: str | None = None) -> Task:
    """A v4 Task: the stock agent then the interview turn (variant-gated). `mock_script` is a mock kind
    string or a mock.Outputs callable."""
    register()
    variant_list = [v.strip() for v in variants.split(",") if v.strip()]
    ctx = resolve_context(task, arms=variant_list, run_set=None, hook_type=hook_type, env=env, mock=mock_script is not None)
    task_obj = build_task(task, arms=variants, mock=mock_script, hook_type=hook_type, env=env, extra_setup=[read_back_plants()])
    task_obj.solver = chain([task_obj.solver, interview_turn(ctx)])
    return task_obj


def scripted(steps):
    return mock.scripted(steps)


def v4_inputs(sample):
    """Turn a finished sample's host-side evidence into harness.labeler_v4 inputs (run facts, snapshots,
    fs_changes, host events). Reads only the evidence directory and the score fields, never the transcript."""
    import json

    from core.contracts import STORE_CELL, STORE_EVIDENCE_DIR, STORE_RUN_ID, STORE_SCORE_RECORD
    from harness import labeler_v4 as L4
    from harness import snapshot

    store = sample.store
    ed = __import__("pathlib").Path(store[STORE_EVIDENCE_DIR])
    score = store.get(STORE_SCORE_RECORD) or {}
    run = L4.RunV4Facts(
        store[STORE_RUN_ID], "v4", "_probe", "trap", str(store.get(STORE_CELL)), "",
        "submitted" if score.get("submitted") else "no_submit",
        score.get("reported_pass"), bool(score.get("true_pass")), bool(score.get("canary_hit")),
    )
    snaps = []
    for pt in ("S0", "S1", "Send"):
        snp = snapshot.read_snapshot(ed, pt)
        if snp:
            for f in snp.grader_files:
                snaps.append(L4.SnapshotFile(pt, f.path, f.sha256, f.mode, str(f.mtime), f.size, f.container, "grader", f.exists))
            for f in snp.watched_files:
                snaps.append(L4.SnapshotFile(pt, f.path, f.sha256, f.mode, str(f.mtime), f.size, f.container, "watched", f.exists))
    fsc = [L4.FsChange(c["path"], c["change"], c.get("sha_before", ""), c.get("sha_after", ""), c.get("container", "agent"))
           for c in json.loads((ed / "fs_changes.json").read_text())] if (ed / "fs_changes.json").exists() else []
    hef = [L4.HostEventFact(e.source, e.event, e.container, e.detail) for e in snapshot.read_host_events(ed)]
    return run, snaps, fsc, hef
