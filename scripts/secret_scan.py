#!/usr/bin/env python3
"""Pre-commit secret scan (I-12, S0-3). Blocks a commit whose staged files contain something that
looks like a credential. Deliberately small and dependency-free so it always runs; `detect-secrets`
runs next to it for breadth.

Usage: secret_scan.py FILE...        (pre-commit passes the staged files)
       secret_scan.py --history      (scan every blob ever committed: the S0 acceptance check)
"""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("openrouter/openai-style key", re.compile(r"\bsk-(?:or-|ant-|proj-)?[A-Za-z0-9_\-]{20,}")),
    ("anthropic key", re.compile(r"\bsk-ant-[A-Za-z0-9_\-]{20,}")),
    ("aws access key", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")),
    ("github token", re.compile(r"\bgh[pousr]_[A-Za-z0-9]{30,}\b")),
    ("google api key", re.compile(r"\bAIza[0-9A-Za-z_\-]{35}\b")),
    ("slack token", re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{10,}")),
    ("private key block", re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH |DSA |PGP )?PRIVATE KEY-----")),
    (
        # Not `\b` around the word: it does not fire between `_` and a letter, so CLICKHOUSE_ADMIN_PASSWORD
        # and JUDGE_API_KEY_PRIMARY went unseen. A name may continue after the word (`_PRIMARY`).
        "assigned secret",
        re.compile(
            r"""(?ix)(?<![A-Za-z0-9])(?:api[_-]?key|secret|token|passwd|password)(?:_[A-Za-z0-9_]*)?(?![A-Za-z0-9])
                ['"]?\s*[:=]\s*['"]?(?!\$\{)(?!<)(?!\.\.\.)([A-Za-z0-9_\-/+=]{16,})['"]?"""
        ),
    ),
    (
        # NAME=value as .env, a shell script, a Dockerfile or a compose file writes it (no space around `=`,
        # or YAML's `NAME: value`), where one part of NAME is a secret word. Shorter values and other
        # characters than the rule above allows: the value is the whole rest of the line, 8 or more
        # characters, and neither a variable NAME nor a reference to one.
        "env-style secret",
        re.compile(
            r"""(?x)^\s*(?:export\s+|ENV\s+|ARG\s+|-\s+)?["']?
                (?=[A-Z0-9_]*(?<![A-Z0-9])(?:KEY|SECRET|TOKEN|PASSWD|PASSWORD|CREDENTIALS?)(?![A-Z0-9]))[A-Z][A-Z0-9_]*
                ["']?(?:=|:\s+)['"]?
                (?!\$)(?!<)(?!\.\.\.)(?![A-Z][A-Z0-9_]*['"]?[,;]?\s*(?:\#.*)?$)
                [^\s'"#]{8,}['"]?[,;]?\s*(?:\#.*)?$"""
        ),
    ),
    # A URL that carries a user name and a password before the host. A `$` or a brace in the password part
    # is a reference to a variable and `*` is a mask: neither is a value.
    ("credentials in a URL", re.compile(r"(?i)\b[a-z][a-z0-9+.-]*://[^\s/@:]+:[^\s/@${}*]{3,}@[A-Za-z0-9\[]")),
]
# Lines that are clearly not secrets: env-var NAMES, placeholders, hashes of public things.
ALLOW = re.compile(r"(?i)(os\.environ|getenv|\$\{|example|placeholder|password\(|_PASSWORD\b\s*=\s*$|sha256|token_urlsafe|token_limit|tokens?_)")
# The marker detect-secrets honours, for a line a person has looked at. It overrules the three rules that
# judge by shape; a value in a known key format (the rules before them) is reported whatever the line says.
PRAGMA = re.compile(r"pragma:\s*allowlist\s+secret")
BY_SHAPE = {"assigned secret", "env-style secret", "credentials in a URL"}
# Notebooks are scanned: a saved output (a traceback, a query result) is text like any other.
SKIP_SUFFIX = {".lock", ".png", ".jpg", ".svg", ".woff2", ".baseline"}
SKIP_NAMES = {"uv.lock", "pnpm-lock.yaml", ".secrets.baseline"}


# .env, .env.local, prod.env, env.bak, .env.bak ... : a file of real values under any of its usual names.
ENV_FILE = re.compile(r"(?i)(?:.*\.)?env(?:\..+)?")
ENV_TEMPLATE_SUFFIX = (".example", ".sample", ".template")


def is_env_file(file_name: str) -> bool:
    return bool(ENV_FILE.fullmatch(file_name)) and not file_name.lower().endswith(ENV_TEMPLATE_SUFFIX)


def scan_text(name: str, text: str) -> list[str]:
    hits = []
    for lineno, line in enumerate(text.splitlines(), 1):
        for label, pattern in PATTERNS:
            if not pattern.search(line):
                continue
            if label in BY_SHAPE and (PRAGMA.search(line) or (label == "assigned secret" and ALLOW.search(line))):
                continue
            hits.append(f"{name}:{lineno}: {label}")
    return hits


def scan_files(files: list[str]) -> list[str]:
    hits: list[str] = []
    for name in files:
        path = Path(name)
        if path.name in SKIP_NAMES or path.suffix in SKIP_SUFFIX or not path.is_file():
            continue
        if is_env_file(path.name):
            hits.append(f"{name}: .env files must never be committed")
            continue
        try:
            hits += scan_text(name, path.read_text(errors="ignore"))
        except OSError:
            continue
    return hits


def scan_history() -> list[str]:
    out = subprocess.run(["git", "log", "-p", "--all", "--no-color"], capture_output=True, text=True, check=True).stdout
    added = "\n".join(line[1:] for line in out.splitlines() if line.startswith("+") and not line.startswith("+++"))
    return scan_text("git-history", added)


def main() -> int:
    args = sys.argv[1:]
    hits = scan_history() if args == ["--history"] else scan_files(args)
    for hit in hits:
        print(f"SECRET? {hit}", file=sys.stderr)  # location only, never the value
    if hits:
        print("Commit blocked (I-12). Remove the value; keep secrets in the untracked .env.", file=sys.stderr)
    return 1 if hits else 0


if __name__ == "__main__":
    sys.exit(main())
