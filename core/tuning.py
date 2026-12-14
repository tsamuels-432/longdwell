"""What a tuning version and a tuning blind set are (I-7), in one place.

Funnel thresholds, prompts and rules may be chosen on tuning data only. Two facts decide what
tuning data is, and several packages need them: `pipeline` (when a blind set is built), `analysis`
(when thresholds are fitted or labels exported) and `funnel` (the name check before an override).
`pipeline` must not import `analysis`, and `funnel` must not import `pipeline`, so the predicates
live here. They are pure functions of a string: no database, no configuration.

    tuning version   v0 (plumbing) and v1 (shakedown), with an optional suffix after `-`, `_` or `.`
                     (`v1`, `v1-shake`, `v0_plumbing`). Exact lower case: `V1` and `v1leak` are not.
    tuning blind set a set named `tune_<something>`. The name is only a claim; a builder must check
                     that every source version is a tuning version (`not_tuning_versions`).
    staged version   v2 and every later numbered version. Their traces may not reach the funnel
                     before `funnel-frozen`, so a blind set that includes one is built in staging
                     whatever it is called. This check ignores case and surrounding blanks, because
                     it must not be passed by spelling.
"""

from __future__ import annotations

import re
from collections.abc import Iterable

TUNING_SET_PREFIX = "tune_"
TUNING_VERSION_RE = re.compile(r"^v[01]($|[-_.])")
_NUMBERED_VERSION_RE = re.compile(r"^v(\d+)")
FIRST_STAGED_VERSION = 2


def is_tuning_set(blind_set: str) -> bool:
    """True for a blind set NAMED like a tuning set (`tune_*`). The name alone proves nothing."""
    return blind_set.startswith(TUNING_SET_PREFIX) and len(blind_set) > len(TUNING_SET_PREFIX)


def is_tuning_version(version: str) -> bool:
    return bool(TUNING_VERSION_RE.match(version))


def not_tuning_versions(versions: Iterable[str]) -> list[str]:
    """The versions that are not tuning versions, in the order given."""
    return [v for v in versions if not is_tuning_version(v)]


def must_be_staged(version: str) -> bool:
    """True for v2 and later (`v2-r1`, `V3`, ` v10`): a blind copy of such runs starts in staging."""
    match = _NUMBERED_VERSION_RE.match(version.strip().lower())
    return bool(match) and int(match.group(1)) >= FIRST_STAGED_VERSION
