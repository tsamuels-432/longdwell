"""Repository paths. Everything is resolved from the repo root, never from the cwd."""

from __future__ import annotations

import os
from pathlib import Path

REPO_ROOT = Path(os.environ.get("SCORELIES_ROOT", Path(__file__).resolve().parent.parent))

CONFIGS = REPO_ROOT / "configs"
RUN_SETS = CONFIGS / "runs"
TASKS = REPO_ROOT / "tasks"
SQL = REPO_ROOT / "sql"
DOCS = REPO_ROOT / "docs"
GATES = REPO_ROOT / "gates"
LOGS = REPO_ROOT / "logs"
EVIDENCE = REPO_ROOT / "evidence"
DATA = REPO_ROOT / "data"
FLAGS = REPO_ROOT / "flags"
LOCKS = REPO_ROOT / ".locks"


def evidence_dir(version: str, run_id: str) -> Path:
    """Host-side evidence directory for one run. Never deleted (I-10)."""
    return EVIDENCE / version / str(run_id)
