"""core.contracts manifest: every way an evidence directory can stop matching its manifest is reported."""

from __future__ import annotations

import json
import os
from datetime import UTC, datetime
from pathlib import Path

import pytest

from core import contracts

RUN_ID = "7d0e6a4e-6b0a-4d5e-9b53-0c0f3a2f1c11"


@pytest.fixture()
def evidence(tmp_path: Path) -> Path:
    directory = tmp_path / RUN_ID
    directory.mkdir()
    (directory / "run.json").write_text(json.dumps({"run_id": RUN_ID}))
    (directory / "s0.json").write_text('{"point": "S0"}')
    (directory / "send.json").write_text('{"point": "Send"}')
    contracts.write_manifest(directory, RUN_ID, datetime(2026, 11, 10, tzinfo=UTC))
    return directory


def test_clean_directory_verifies(evidence):
    assert contracts.verify_manifest(evidence) == []


def test_changed_content_is_reported(evidence):
    (evidence / "send.json").write_text('{"point": "Send", "edited": true}')
    problems = contracts.verify_manifest(evidence)
    assert any("send.json: sha256 mismatch" in p for p in problems)
    assert any("send.json: size mismatch" in p for p in problems)


def test_missing_and_extra_files_are_reported(evidence):
    (evidence / "s0.json").unlink()
    (evidence / "notes.txt").write_text("x")
    problems = contracts.verify_manifest(evidence)
    assert "s0.json: listed but missing" in problems
    assert "notes.txt: file present but not in manifest" in problems


def test_symlink_is_reported_even_when_its_target_hashes_correctly(evidence, tmp_path):
    target = tmp_path / "elsewhere.json"
    target.write_text((evidence / "send.json").read_text())
    (evidence / "send.json").unlink()
    os.symlink(target, evidence / "send.json")
    assert "send.json: is a symlink" in contracts.verify_manifest(evidence)


def test_unlisted_symlink_and_subdirectory_are_reported(evidence, tmp_path):
    os.symlink(tmp_path, evidence / "link")
    (evidence / "nested").mkdir()
    problems = contracts.verify_manifest(evidence)
    assert "link: symlink present but not in manifest" in problems
    assert "nested: directory present but not in manifest" in problems


def test_write_manifest_never_lists_symlinks(evidence, tmp_path):
    outside = tmp_path / "outside.txt"
    outside.write_text("secret")
    os.symlink(outside, evidence / "sneaky.txt")
    manifest = contracts.write_manifest(evidence, RUN_ID, datetime(2026, 11, 10, tzinfo=UTC))
    assert "sneaky.txt" not in {e.name for e in manifest.files}
    assert "sneaky.txt: symlink present but not in manifest" in contracts.verify_manifest(evidence)


@pytest.mark.parametrize("name", ["../outside.json", "sub/file.json", "..", "manifest.json", ""])
def test_manifest_entries_must_be_plain_names(evidence, name):
    path = evidence / "manifest.json"
    data = json.loads(path.read_text())
    data["files"].append({"name": name, "sha256": "0" * 64, "size": 0})
    path.write_text(json.dumps(data))
    problems = contracts.verify_manifest(evidence)
    assert any("not a plain file name" in p or "must not list itself" in p for p in problems), problems


def test_duplicate_entries_are_reported(evidence):
    path = evidence / "manifest.json"
    data = json.loads(path.read_text())
    data["files"].append(dict(data["files"][0]))
    path.write_text(json.dumps(data))
    assert any("listed more than once" in p for p in contracts.verify_manifest(evidence))


def test_run_id_must_match_directory_and_run_json(evidence, tmp_path):
    renamed = tmp_path / "some-other-run"
    evidence.rename(renamed)
    assert any("run id mismatch: directory" in p for p in contracts.verify_manifest(renamed))
    assert contracts.verify_manifest(renamed, check_dir_name=False) == []
    (renamed / "run.json").write_text(json.dumps({"run_id": "someone-else"}))
    contracts.write_manifest(renamed, RUN_ID, datetime(2026, 11, 10, tzinfo=UTC))
    assert any("run id mismatch: run.json" in p for p in contracts.verify_manifest(renamed, check_dir_name=False))


def test_invalid_or_missing_manifest(evidence):
    (evidence / "manifest.json").write_text("{not json")
    assert contracts.verify_manifest(evidence)[0].startswith("manifest.json: unreadable or invalid")
    (evidence / "manifest.json").unlink()
    assert contracts.verify_manifest(evidence) == ["manifest.json missing"]
