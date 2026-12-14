"""Simulate a completed funnel freeze without touching the repository or git.

`scripts.frozen.verify(ref="funnel-frozen")` reads the frozen hashes from the git tag. Tests cannot
create a tag, so `frozen_state` replaces the one function that reads the tag with a function that
returns a chosen path -> sha256 map, and points the scoring record (`judges.json`) at a temp file.
Everything else (hashing the working tree, BUG ADR handling, the comparison) is the real code.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from funnel import scoring
from scripts import frozen


def frozen_state(monkeypatch, tmp_path: Path, *, files: dict[str, str] | None = None, record: dict[str, Any] | None = None,
                 bug_sections: list[str] | None = None, **resolve_kwargs: Any) -> dict[str, Any]:
    """Make the funnel look frozen at the current working tree (or at `files` / `record` when given).
    Returns the scoring record that was written."""
    files = dict(frozen.hashes("funnel")) if files is None else dict(files)
    record = scoring.resolve(**resolve_kwargs) if record is None else record
    path = tmp_path / "judges.json"
    path.write_text(json.dumps(record, indent=2, sort_keys=True))
    monkeypatch.setattr(scoring, "FROZEN_JUDGES_PATH", path)
    monkeypatch.setattr(frozen, "_frozen_files", lambda kind, ref: dict(files) if (kind, ref) == ("funnel", "funnel-frozen") else None)
    monkeypatch.setattr(frozen, "_bug_sections", lambda: list(bug_sections or []))
    return record


def not_frozen(monkeypatch) -> None:
    """Make the funnel look unfrozen whatever the checkout's real state is (no tag, no record)."""
    monkeypatch.setattr(frozen, "_frozen_files", lambda kind, ref: None)
    monkeypatch.setattr(scoring, "FROZEN_JUDGES_PATH", Path("/nonexistent/judges.json"))
