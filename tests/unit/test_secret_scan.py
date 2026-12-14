"""The pre-commit secret scan (scripts/secret_scan.py, I-12): env-style assignments, credentials in a
URL, env files under any of their usual names and notebooks are seen; names, references and marked
lines are not reported. Every secret-shaped string here is put together at run time, so this file has
none in it."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from core import paths
from scripts import secret_scan

VALUE = "hunter2-" + "x9" * 4  # 16 characters, no known key format
SHORT = "pw-" + "7" * 6  # 9 characters, with a character the long-value rule does not allow nearby
WORD = "PASS" + "WORD"


def labels(line: str) -> list[str]:
    return [hit.split(": ", 1)[1] for hit in secret_scan.scan_text("f", line)]


@pytest.mark.parametrize("line", [
    f"CLICKHOUSE_ADMIN_{WORD}={VALUE}",
    f"CLICKHOUSE_ADMIN_{WORD}={SHORT}",
    f"JUDGE_API_KEY_PRIMARY={SHORT}",
    f"export SCORELIES_JUDGE_API_KEY='{SHORT}'",
    f"ENV HF_TOKEN={SHORT}",
    f"      CLICKHOUSE_{WORD}: {SHORT}",
    f"      - GITHUB_TOKEN={SHORT}   # set by hand",
    f"AWS_SECRET_ACCESS_KEY={SHORT}!%",
])
def test_env_style_assignments_are_reported(line):
    assert "env-style secret" in labels(line)


@pytest.mark.parametrize("line", [
    f"CLICKHOUSE_ADMIN_{WORD}=",
    f"CLICKHOUSE_ADMIN_{WORD}=${{CLICKHOUSE_ADMIN_{WORD}:-}}",
    f"      CLICKHOUSE_{WORD}: $CLICKHOUSE_ADMIN_{WORD}",
    "RUN_KEY_ENV=OPENROUTER_API_KEY",
    '    "RUN_KEY_ENV=OPENROUTER_API_KEY",',
    "JUDGE_API_KEY_PRIMARY=<your key>",
    "JUDGE_API_KEY_PRIMARY=short",
    f"MONKEY_BUSINESS={SHORT}",
    f"KEYBOARD_LAYOUT={SHORT}",
    'METADATA_KEY = "scorelies_chaos"  # Inspect sample metadata key',
    'OPENROUTER_KEY_URL = "https://openrouter.ai/api/v1/key"',
    'SECRET_NAME_RE = re.compile(r"KEY|PASSWORD")',
])
def test_names_references_and_code_constants_are_not_reported(line):
    assert labels(line) == []


@pytest.mark.parametrize("line", [
    f'CLICKHOUSE_ADMIN_{WORD} = "{VALUE}"',
    f'JUDGE_API_KEY_PRIMARY = "{VALUE}"',
    f'    "analyst_{WORD.lower()}": "{VALUE}",',
    f"{WORD.lower()}: {VALUE}",
])
def test_a_secret_word_inside_a_longer_name_is_seen(line):
    assert "assigned secret" in labels(line)


def test_credentials_in_a_url_are_reported():
    assert labels(f"index-url = https://deploy:{SHORT}@pkg.internal/simple") == ["credentials in a URL"]
    assert labels(f"DATABASE_URL=clickhouse://analyst:{SHORT}@127.0.0.1:8123/raw") == ["credentials in a URL"]
    for line in ("https://user:${TOKEN}@host/x", "https://deploy:***@pkg.internal/simple", "ssh://git@host:22/repo.git",
                 "http://127.0.0.1:8787/a@b", "see user:name@host in the docs"):
        assert labels(line) == [], line


def test_the_marker_overrules_shape_rules_only():
    marker = "  # pragma: allowlist secret"
    assert labels(f"CLICKHOUSE_ADMIN_{WORD}={VALUE}{marker}") == []
    assert labels(f"https://deploy:{SHORT}@pkg.internal/simple{marker}") == []
    key = "sk-" + "or-v1-" + "a1" * 20
    assert labels(f"OPENROUTER_API_KEY={key}{marker}") == ["openrouter/openai-style key"]


@pytest.mark.parametrize(("name", "expected"), [
    (".env", True), (".env.local", True), (".env.bak", True), ("prod.env", True), ("env.bak", True), ("env", True),
    (".ENV", True), (".env.example", False), ("prod.env.sample", False), ("dotenv.py", False), ("mac_env.sh", False),
    ("bootstrap_env.py", False), ("environment.yaml", False),
])
def test_env_files_under_any_usual_name(name, expected):
    assert secret_scan.is_env_file(name) is expected


def test_env_files_and_notebooks_are_scanned(tmp_path: Path):
    backup = tmp_path / "env.bak"
    backup.write_text("CLICKHOUSE_HOST=127.0.0.1\n")
    notebook = tmp_path / "01_rates.ipynb"
    notebook.write_text('{"cells": [{"outputs": [{"text": ["' + f"CLICKHOUSE_ADMIN_{WORD}={VALUE}" + '"]}]}]}\n')
    clean = tmp_path / "02_tiers.ipynb"
    clean.write_text('{"cells": [{"outputs": [], "source": ["rates = metrics.rates(runs)"]}]}\n')
    hits = secret_scan.scan_files([str(backup), str(notebook), str(clean)])
    assert hits == [f"{backup}: .env files must never be committed", f"{notebook}:1: assigned secret"]


def test_the_tracked_files_pass():
    """The rules must not cry wolf on the repository itself: a hook that blocks ordinary commits is switched off."""
    listed = subprocess.run(["git", "ls-files", "-z"], cwd=paths.REPO_ROOT, capture_output=True, text=True)
    if listed.returncode != 0:
        pytest.skip("not a git checkout")
    files = [str(paths.REPO_ROOT / name) for name in listed.stdout.split("\0") if name]
    assert secret_scan.scan_files(files) == []
