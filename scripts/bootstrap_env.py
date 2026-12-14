#!/usr/bin/env python3
"""Create `.env` from `.env.example` and fill in random local ClickHouse passwords.

Never prints a value (I-12). Existing values are kept. API keys are left empty for the owner.
"""

from __future__ import annotations

import secrets
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
GENERATED = (
    "CLICKHOUSE_ADMIN_PASSWORD",
    "CLICKHOUSE_INGEST_RW_PASSWORD",
    "CLICKHOUSE_FUNNEL_RO_PASSWORD",
    "CLICKHOUSE_ANALYST_PASSWORD",
)


def main() -> int:
    example = (ROOT / ".env.example").read_text().splitlines()
    env_path = ROOT / ".env"
    current: dict[str, str] = {}
    if env_path.exists():
        for line in env_path.read_text().splitlines():
            if "=" in line and not line.lstrip().startswith("#"):
                key, _, value = line.partition("=")
                current[key.strip()] = value
    out: list[str] = []
    filled: list[str] = []
    seen: set[str] = set()
    for line in example:
        if "=" not in line or line.lstrip().startswith("#"):
            out.append(line)
            continue
        key, _, default = line.partition("=")
        key = key.strip()
        seen.add(key)
        value = current.get(key, default)
        if key in GENERATED and not value:
            value = secrets.token_urlsafe(24)
            filled.append(key)
        out.append(f"{key}={value}")
    for key, value in current.items():  # keep anything the owner added
        if key not in seen:
            out.append(f"{key}={value}")
    env_path.write_text("\n".join(out) + "\n")
    env_path.chmod(0o600)
    print(f".env written ({len(filled)} local passwords generated: {', '.join(filled) or 'none'}).")
    missing = [k for k in ("OPENROUTER_API_KEY",) if not current.get(k)]
    if missing:
        print(f"Owner still needs to fill: {', '.join(missing)} (values are never printed).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
