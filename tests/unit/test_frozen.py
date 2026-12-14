"""scripts.frozen: the freeze cannot be moved after the fact (I-1, I-7).

Runs in a throwaway git repository with its own tiny set of frozen paths.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from scripts import frozen


def _git(repo: Path, *args: str) -> str:
    result = subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True, check=True)
    return result.stdout


@pytest.fixture()
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = tmp_path / "repo"
    (root / "funnel" / "frozen").mkdir(parents=True)
    (root / "docs").mkdir()
    (root / "funnel" / "thresholds.yaml").write_text("t2: 0.5\n")
    (root / "funnel" / "t0_rules.yaml").write_text("version: t0-0.1\n")
    (root / "docs" / "DECISIONS.md").write_text("# DECISIONS\n")
    _git(root, "init", "-q")
    _git(root, "config", "user.email", "t@example.invalid")
    _git(root, "config", "user.name", "t")
    monkeypatch.setattr(frozen, "ROOT", root)
    monkeypatch.setattr(frozen, "FREEZES", {
        "funnel": {"sidecar": root / "funnel" / "frozen" / "FREEZE.json",
                   "globs": ["funnel/thresholds.yaml", "funnel/t0_rules.yaml"]},
    })
    frozen.write("funnel")
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "freeze")
    _git(root, "tag", "funnel-frozen")
    return root


def test_clean_freeze_verifies(repo):
    assert frozen.verify() == []
    assert frozen.verify(ref="funnel-frozen") == []
    assert frozen.dirty_frozen_paths("funnel") == []


def test_not_frozen_yet_is_a_no_op_without_ref_and_a_problem_with_one(repo):
    assert frozen.verify(ref="HEAD~0") == []
    (repo / "funnel" / "frozen" / "FREEZE.json").unlink()
    assert frozen.verify() == []
    _git(repo, "commit", "-q", "-am", "drop sidecar")
    assert any("no FREEZE.json at git ref" in p for p in frozen.verify(ref="HEAD"))


def test_changed_file_is_reported(repo):
    (repo / "funnel" / "thresholds.yaml").write_text("t2: 0.3\n")
    assert any("funnel/thresholds.yaml changed" in p for p in frozen.verify())
    assert frozen.dirty_frozen_paths("funnel") == ["funnel/thresholds.yaml"]


@pytest.mark.parametrize("commit", [False, True])
def test_rewriting_the_sidecar_after_the_tag_does_not_pass(repo, commit):
    """The reviewer's bypass: edit a threshold, regenerate FREEZE.json, optionally commit on top."""
    (repo / "funnel" / "thresholds.yaml").write_text("t2: 0.3\n")
    frozen.write("funnel")
    if commit:
        _git(repo, "commit", "-q", "-am", "quietly retune")
    assert frozen.verify() == []  # the working-tree sidecar agrees with the tree: that is the hole
    problems = frozen.verify(ref="funnel-frozen")
    assert any("funnel/thresholds.yaml changed" in p for p in problems)
    if not commit:
        assert set(frozen.dirty_frozen_paths("funnel")) == {"funnel/thresholds.yaml", "funnel/frozen/FREEZE.json"}


def test_bug_adr_must_name_the_path_and_its_new_sha(repo):
    target = repo / "funnel" / "thresholds.yaml"
    target.write_text("t2: 0.3\n")
    decisions = repo / "docs" / "DECISIONS.md"
    decisions.write_text("# DECISIONS\n\n## BUG: threshold typo (2026-12-01)\nfunnel/thresholds.yaml was wrong.\n")
    assert frozen.verify(ref="funnel-frozen"), "naming the path alone must not excuse the change"
    new_sha = frozen.hashes("funnel")["funnel/thresholds.yaml"]
    decisions.write_text(decisions.read_text() + f"New sha256: {new_sha}\n")
    assert frozen.verify(ref="funnel-frozen") == []
    target.write_text("t2: 0.1\n")  # a LATER change to the same path is not covered by the old ADR
    assert any("funnel/thresholds.yaml changed" in p for p in frozen.verify(ref="funnel-frozen"))


def test_added_and_removed_paths_are_reported(repo):
    (repo / "funnel" / "t0_rules.yaml").unlink()
    problems = frozen.verify(ref="funnel-frozen")
    assert any("funnel/t0_rules.yaml removed" in p for p in problems)


def test_sidecar_content_is_sorted_and_stable(repo):
    first = (repo / "funnel" / "frozen" / "FREEZE.json").read_text()
    frozen.write("funnel")
    assert (repo / "funnel" / "frozen" / "FREEZE.json").read_text() == first
    assert list(json.loads(first)["files"]) == sorted(json.loads(first)["files"])
