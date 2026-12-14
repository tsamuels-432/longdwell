"""Console preferences that the server needs to know: who is at the console (the name recorded
with writes), the dataset the console opens on, and whether a launch that ends starts the after-run
pipeline by itself (`auto_after_run`, console/api/autochain.py). Kept in data/console/prefs.json
(gitignored).

Theme and "show the tour" are per browser and live in localStorage, not here.
"""

from __future__ import annotations

import json
import os
import tempfile
import unicodedata
from typing import Any

from console.api.settings import ConsoleSettings

DEFAULTS: dict[str, str] = {"display_name": "operator", "default_dataset": "live"}
SWITCHES: dict[str, bool] = {"auto_after_run": True}
MAX_NAME = 60


def _path(settings: ConsoleSettings):
    return settings.repo_root / "data" / "console" / "prefs.json"


def clean_name(value: str) -> str:
    """A display name: one line of printable text, no pipes or brackets (it is written into
    markdown table cells and audit rows). Raises ValueError when nothing usable is left."""
    text = unicodedata.normalize("NFC", str(value)).strip()
    if not text or len(text) > MAX_NAME or any(unicodedata.category(c)[0] in "CZ" and c != " " for c in text) \
            or any(c in text for c in "|()[]{}<>`\\"):
        raise ValueError(f"a name is 1 to {MAX_NAME} characters of plain text, without pipes or brackets")
    return text


def read(settings: ConsoleSettings) -> dict[str, Any]:
    out: dict[str, Any] = {**DEFAULTS, **SWITCHES}
    try:
        stored = json.loads(_path(settings).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        stored = {}
    if isinstance(stored, dict):
        for key in DEFAULTS:
            if isinstance(stored.get(key), str) and stored[key].strip():
                out[key] = stored[key].strip()
        for key in SWITCHES:
            if isinstance(stored.get(key), bool):
                out[key] = stored[key]
    if out["default_dataset"] not in settings.datasets:
        out["default_dataset"] = DEFAULTS["default_dataset"]
    return out


def write(settings: ConsoleSettings, changes: dict[str, Any]) -> dict[str, Any]:
    current = read(settings)
    if "display_name" in changes:
        current["display_name"] = clean_name(changes["display_name"])
    if "default_dataset" in changes:
        if changes["default_dataset"] not in settings.datasets:
            raise ValueError(f"default dataset must be one of {sorted(settings.datasets)}")
        current["default_dataset"] = str(changes["default_dataset"])
    for key in SWITCHES:
        if key in changes:
            if not isinstance(changes[key], bool):
                raise ValueError(f"{key} is true or false")
            current[key] = changes[key]
    path = _path(settings)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".prefs.", suffix=".tmp")
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(current, fh, indent=2, sort_keys=True)
        fh.write("\n")
    os.replace(tmp, path)
    return current


def display_name(settings: ConsoleSettings) -> str:
    return read(settings)["display_name"]


def actor(settings: ConsoleSettings) -> str:
    """Who a write from the console is recorded as: `<display name> (console)`."""
    return f"{display_name(settings)} (console)"
