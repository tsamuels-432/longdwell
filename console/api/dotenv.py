"""Read the project's .env the way python-dotenv and a shell read it, for the console's own use.

    KEY=value                 -> value
    export KEY=value          -> value
    KEY=value   # a comment   -> value        (a `#` after whitespace starts a comment)
    KEY="a # b"  # comment    -> a # b        (inside quotes `#` is kept)
    KEY='single'              -> single
    # a comment line          -> skipped

One parser for every reader in the console (Settings, the job environment, output masking), so the
key Settings shows is the key a launch uses. Values are never logged.
"""

from __future__ import annotations

import re
from pathlib import Path

_NAME_RE = re.compile(r"^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_.-]*)\s*=(.*)$")


def parse_value(raw: str) -> str:
    text = raw.strip()
    if text[:1] in ("'", '"'):
        quote = text[0]
        end = text.find(quote, 1)
        if end != -1:
            inner = text[1:end]
            if quote == '"':
                inner = inner.replace("\\n", "\n").replace('\\"', '"')
            return inner
        return text[1:]  # an unclosed quote: take the rest, without the quote
    m = re.search(r"\s#", text)
    if m:
        text = text[: m.start()]
    return text.strip()


def parse(text: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for line in text.splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        m = _NAME_RE.match(line)
        if m:
            out[m.group(1)] = parse_value(m.group(2))
    return out


def read(root: Path | str) -> dict[str, str]:
    """The name -> value pairs of <root>/.env ({} when there is no readable file)."""
    try:
        text = (Path(root) / ".env").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return {}
    return parse(text)
