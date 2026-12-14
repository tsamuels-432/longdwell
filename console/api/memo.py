"""A small memo for deterministic, expensive reads (the Tiers bootstrap, spend per gate, the Budget page).

Nothing is computed a second way: the memo stores what the project's own functions returned and
hands it back while the inputs are the same. "The same" is decided by the key, which the caller
builds from

* the dataset prefix and the request parameters;
* `watermark(prefix)`: one cheap query (row counts and newest timestamps of the tables the analysis
  and budget code reads), so an ingest, a label, a funnel run or a reset changes the key at once;
* `files_mark(...)`: size and mtime of the config files a result depends on (budget.yaml, the run
  sets, the gate files, the analysis plan, the thresholds), so an edit from the console or an
  editor changes the key too.

A stale answer therefore needs no timer to go away; the TTL is only a backstop for inputs the key
does not see. Concurrent identical requests share one computation (the 13 s bootstrap is computed
once however many tabs ask). Errors are never stored. Review guards and audit rows are NOT part of
what is memoised: routes run them on every request, before and after the lookup.
"""

from __future__ import annotations

import copy
import threading
import time
from collections import OrderedDict
from collections.abc import Callable, Hashable, Iterable
from pathlib import Path
from typing import Any

from console.api import db
from core import ch

MAX_ENTRIES = 128
DEFAULT_TTL_S = 300.0


class _Flight:
    __slots__ = ("done", "error", "value")

    def __init__(self) -> None:
        self.done = threading.Event()
        self.value: Any = None
        self.error: BaseException | None = None


class Memo:
    def __init__(self, max_entries: int = MAX_ENTRIES) -> None:
        self._lock = threading.Lock()
        self._entries: OrderedDict[Hashable, tuple[float, Any]] = OrderedDict()
        self._flights: dict[Hashable, _Flight] = {}
        self._max = max_entries
        self.hits = 0
        self.misses = 0

    def get(self, key: Hashable, compute: Callable[[], Any], *, ttl_s: float = DEFAULT_TTL_S, clone: bool = True) -> Any:
        """The stored value for `key`, else `compute()` (once, however many threads ask at the same
        time). `clone` hands every caller its own deep copy, so a route may edit what it gets."""
        while True:
            with self._lock:
                hit = self._entries.get(key)
                if hit is not None and time.monotonic() - hit[0] < ttl_s:
                    self._entries.move_to_end(key)
                    self.hits += 1
                    return copy.deepcopy(hit[1]) if clone else hit[1]
                flight = self._flights.get(key)
                owner = flight is None
                if owner:
                    flight = self._flights[key] = _Flight()
                    self.misses += 1
            if owner:
                break
            flight.done.wait()
            if flight.error is None:
                return copy.deepcopy(flight.value) if clone else flight.value
            if not isinstance(flight.error, db.ChUnavailable):
                raise flight.error  # the same refusal for everyone who asked the same thing
            # a dropped connection is worth one more try by each waiter: loop and compute
        try:
            value = compute()
        except BaseException as exc:
            flight.error = exc
            raise
        else:
            flight.value = value
            with self._lock:
                self._entries[key] = (time.monotonic(), value)
                self._entries.move_to_end(key)
                while len(self._entries) > self._max:
                    self._entries.popitem(last=False)
            return copy.deepcopy(value) if clone else value
        finally:
            with self._lock:
                self._flights.pop(key, None)
            flight.done.set()

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()

    def __len__(self) -> int:
        return len(self._entries)


MEMO = Memo()


def clear() -> None:
    """Forget everything (a new app, a test, or anything that changes data behind the watermark)."""
    MEMO.clear()


def watermark(prefix: str) -> tuple[Any, ...]:
    """What the data looked like just now: counts and newest timestamps of every table the analysis,
    budget and spend code reads. One round-trip. Any insert, re-ingest, label, flag or wipe moves it."""
    n = ch.Dbs(prefix)
    row = db.query(prefix, f"""SELECT
        (SELECT (count(), max(ingested_at), sum(cost_usd)) FROM {n.raw}.runs) AS runs,
        (SELECT (count(), max(created)) FROM {n.truth}.labels) AS labels,
        (SELECT (count(), max(created)) FROM {n.truth}.blind_runs) AS blind_runs,
        (SELECT count() FROM {n.truth}.blind_map) AS blind_map,
        (SELECT (count(), max(created), sum(cost_usd)) FROM {n.blind}.flags) AS flags,
        (SELECT count() FROM {n.blind}.traces) AS traces""")[0]
    return tuple(_hashable(row[k]) for k in ("runs", "labels", "blind_runs", "blind_map", "flags", "traces"))


def _hashable(value: Any) -> Any:
    return tuple(_hashable(v) for v in value) if isinstance(value, list | tuple) else value


def files_mark(paths: Iterable[Path]) -> tuple[tuple[str, int, int], ...]:
    """(name, size, mtime_ns) per file; a missing file is (name, -1, -1). Directories list their files."""
    out: list[tuple[str, int, int]] = []
    for path in paths:
        if path.is_dir():
            out.extend(_stat(p) for p in sorted(path.iterdir()) if p.is_file())
        else:
            out.append(_stat(path))
    return tuple(out)


def _stat(path: Path) -> tuple[str, int, int]:
    try:
        st = path.stat()
    except OSError:
        return (str(path), -1, -1)
    return (str(path), st.st_size, st.st_mtime_ns)
