"""The assistant's OpenRouter key (I-12).

`OPENROUTER_ASSISTANT_API_KEY`, falling back to `OPENROUTER_API_KEY`. The repo's `.env` is read on
every request, and when that file exists it is the ONLY source: the Settings page writes `.env`, so
a key pasted there works without a restart and a key removed there is gone at once (the process
environment still holds whatever `.env` said when the console started, so it is not consulted).
Without a `.env` file the process environment is used. The value is only ever placed in the
Authorization header of the completion request. It is never logged, stored or returned; routes report the variable NAME that supplied it.
"""

from __future__ import annotations

import os
from pathlib import Path

from dotenv import dotenv_values

KEY_ENVS = ("OPENROUTER_ASSISTANT_API_KEY", "OPENROUTER_API_KEY")  # pragma: allowlist secret  (variable NAMES)


def find(repo_root: Path) -> tuple[str, str]:
    """(key, name of the variable it came from); ("", "") when none is set."""
    env_file = repo_root / ".env"
    source: dict[str, str | None] | os._Environ[str] = os.environ
    if env_file.is_file():
        try:
            source = dict(dotenv_values(env_file))
        except OSError:
            source = {}
    for name in KEY_ENVS:
        value = (source.get(name) or "").strip()
        if value:
            return value, name
    return "", ""
