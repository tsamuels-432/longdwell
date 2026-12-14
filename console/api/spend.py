"""Real provider spend: snapshots of OpenRouter's own account figures. 

    uv run python -m console.api.spend snapshot        fetch once and store a row (cron / launchd)
    uv run python -m console.api.spend show            print the latest stored rows (no fetch)

Why. The run ledger (`analysis.metrics.spend`, `scripts.budget_check.read_spend`) sees only spend
from ingested runs and funnel rows. A call made outside a run set (for example a one-off key smoke
test) never reaches it. OpenRouter itself knows what the key has spent, so this module asks it and
keeps a row per answer in `ops.spend_snapshots` (sql/schema_spend.sql).

What it calls. Only the two free, read-only account endpoints, each with a short timeout:

    GET https://openrouter.ai/api/v1/key       data.usage, usage_daily, usage_monthly, limit,
                                               limit_reset, limit_remaining, is_free_tier, label
    GET https://openrouter.ai/api/v1/credits   data.total_credits, data.total_usage (whole account)

Field names verified against the live endpoints on 2026-12-01. No completion endpoint is ever
called: there is no code path here that could spend money.

The key (I-12). `OPENROUTER_API_KEY` is read from the environment, with `.env` loaded the way
`core.ch` loads it (`load_dotenv(REPO_ROOT/.env, override=False)`). It is used only in the
Authorization header of those two requests. It is never logged, returned, stored or printed, and
every error text passes through `redact` first. OpenRouter's `label` for a key is a masked copy of
the key itself (`sk-or-v1-abc...xyz`), so it is dropped unless it plainly is not key material.

Throttle. A page load fetches only when the newest attempt (stored, or remembered in this process
when the store failed) is older than `THROTTLE_S` (10 minutes); "Refresh now" may fetch sooner but
not more often than every `FORCE_MIN_S`. A network failure is a row with ok = false and never an
exception for the page.

Only the live ops database holds real-money rows: the console passes `settings.audit_prefix`
(live in production), and the CLI defaults to the live prefix.
"""

from __future__ import annotations

import argparse
import math
import os
import re
import sys
import threading
from collections.abc import Callable, Iterable
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from functools import lru_cache
from typing import Any

import httpx
from dotenv import load_dotenv

from core import ch, paths

SOURCE = "openrouter"
BASE_URL = "https://openrouter.ai/api/v1"
KEY_URL = f"{BASE_URL}/key"
CREDITS_URL = f"{BASE_URL}/credits"
KEY_ENV = "OPENROUTER_API_KEY"  # pragma: allowlist secret  (a variable NAME, never a value)
TIMEOUT = httpx.Timeout(6.0, connect=3.0)
THROTTLE_S = 600.0     # a page load fetches at most once per 10 minutes
FORCE_MIN_S = 30.0     # "Refresh now" at most once per 30 seconds
GAP_S = 3 * 3600.0     # consecutive attempts further apart than this are a gap in the series
MAX_ERROR_CHARS = 300
SERIES_LIMIT = 5000
TABLE = "spend_snapshots"
COLUMNS = ("fetched_at", "source", "ok", "error", "usage_usd", "usage_daily_usd", "usage_monthly_usd", "limit_usd",
           "limit_reset", "limit_remaining_usd", "credits_total_usd", "credits_used_usd", "label", "is_free_tier")

SCOPE_NOTE = "real OpenRouter account spend (not dataset-specific)"


@lru_cache(maxsize=1)
def _load_env() -> None:
    load_dotenv(paths.REPO_ROOT / ".env", override=False)


def api_key() -> str:
    """The key from the environment or `.env` ('' when unset). Never print or return it."""
    _load_env()
    return os.environ.get(KEY_ENV, "").strip()


# ------------------------------------------------------------------------------------- redaction

_KEYISH = re.compile(r"(?<![A-Za-z0-9])sk-[A-Za-z0-9_\-.]{4,}")
_BEARER = re.compile(r"(?i)bearer\s+\S+")


def redact(text: str, key: str = "") -> str:
    """Remove the key, anything shaped like a key, and any bearer credential from `text`."""
    out = str(text)
    if key:
        out = out.replace(key, "[redacted]")
    out = _BEARER.sub("Bearer [redacted]", out)
    out = _KEYISH.sub("[redacted]", out)
    out = " ".join(out.split())
    return out[:MAX_ERROR_CHARS]


def safe_label(label: Any, key: str = "") -> str:
    """OpenRouter's key label, only when it is clearly not key material ('' otherwise).

    Today OpenRouter returns a masked copy of the key (`sk-or-v1-abc...xyz`) as the label, which is
    part of the key, so it is dropped. A label a user typed ("console") is kept.
    """
    if not isinstance(label, str):
        return ""
    text = label.strip()
    if not text or len(text) > 64 or "sk-" in text.lower() or "..." in text or "…" in text:
        return ""
    if key and any(key[i:i + 4] in text for i in range(0, max(0, len(key) - 3))):
        return ""
    return text


# -------------------------------------------------------------------------------------- snapshot


@dataclass
class Snapshot:
    """One fetch. Every field is non-secret; `fetched_at` is aware UTC."""

    fetched_at: datetime
    source: str = SOURCE
    ok: bool = False
    error: str = ""
    usage_usd: float | None = None
    usage_daily_usd: float | None = None
    usage_monthly_usd: float | None = None
    limit_usd: float | None = None
    limit_reset: str = ""
    limit_remaining_usd: float | None = None
    credits_total_usd: float | None = None
    credits_used_usd: float | None = None
    label: str = ""
    is_free_tier: bool | None = None

    def row(self) -> list[Any]:
        return [getattr(self, c) for c in COLUMNS]

    def to_dict(self) -> dict[str, Any]:
        out = asdict(self)
        out["fetched_at"] = iso(self.fetched_at)
        return out


def iso(value: datetime) -> str:
    value = value.astimezone(UTC) if value.utcoffset() is not None else value.replace(tzinfo=UTC)
    return value.strftime("%Y-%m-%dT%H:%M:%S.") + f"{value.microsecond // 1000:03d}Z"


def _num(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    out = float(value)
    return out if math.isfinite(out) else None


def _data(resp: httpx.Response, what: str, key: str) -> tuple[dict[str, Any] | None, str]:
    """The `data` object of a 200 JSON answer, else (None, a redacted reason)."""
    if resp.status_code != 200:
        reason = f"{what}: HTTP {resp.status_code}"
        try:
            message = resp.json().get("error", {}).get("message")
        except Exception:
            message = None
        if isinstance(message, str) and message:
            reason += f" ({message})"
        return None, redact(reason, key)
    try:
        body = resp.json()
    except Exception:
        return None, f"{what}: the answer is not JSON"
    data = body.get("data") if isinstance(body, dict) else None
    if not isinstance(data, dict):
        return None, f"{what}: the answer has no data object"
    return data, ""


def _net_reason(exc: BaseException) -> str:
    """A network failure in words (no exception class name: this text is shown on the page)."""
    if isinstance(exc, httpx.TimeoutException):
        kind = "timed out"
    elif isinstance(exc, httpx.ConnectError):
        kind = "could not connect"
    elif isinstance(exc, httpx.NetworkError):
        kind = "network error"
    else:
        kind = "request failed"
    detail = " ".join(str(exc).split())
    return f"{kind} ({detail})" if detail else kind


def fetch(key: str | None = None, *, transport: httpx.BaseTransport | None = None,
          now: Callable[[], datetime] | None = None) -> Snapshot:
    """Ask OpenRouter's two read-only account endpoints. Never raises; a failure is ok = False."""
    key = api_key() if key is None else key
    clock = now or (lambda: datetime.now(UTC))
    if not key:
        return Snapshot(fetched_at=clock(), error=f"{KEY_ENV} is not set (in the environment or .env)")
    errors: list[str] = []
    snap = Snapshot(fetched_at=clock())
    try:
        with httpx.Client(timeout=TIMEOUT, transport=transport, follow_redirects=False,
                          headers={"Authorization": f"Bearer {key}", "Accept": "application/json"}) as client:
            try:
                data, why = _data(client.get(KEY_URL), "key endpoint", key)
            except httpx.HTTPError as exc:
                data, why = None, redact(f"key endpoint: {_net_reason(exc)}", key)
            if data is None:
                errors.append(why)
            else:
                snap.usage_usd = _num(data.get("usage"))
                snap.usage_daily_usd = _num(data.get("usage_daily"))
                snap.usage_monthly_usd = _num(data.get("usage_monthly"))
                snap.limit_usd = _num(data.get("limit"))
                reset = data.get("limit_reset")
                snap.limit_reset = redact(reset, key)[:32] if isinstance(reset, str) else ""
                snap.limit_remaining_usd = _num(data.get("limit_remaining"))
                snap.label = safe_label(data.get("label"), key)
                free = data.get("is_free_tier")
                snap.is_free_tier = free if isinstance(free, bool) else None
                snap.ok = snap.usage_usd is not None
                if not snap.ok:
                    errors.append("key endpoint: no numeric data.usage in the answer")
            try:
                credits, why = _data(client.get(CREDITS_URL), "credits endpoint", key)
            except httpx.HTTPError as exc:
                credits, why = None, redact(f"credits endpoint: {_net_reason(exc)}", key)
            if credits is None:
                errors.append(why)
            else:
                snap.credits_total_usd = _num(credits.get("total_credits"))
                snap.credits_used_usd = _num(credits.get("total_usage"))
    except Exception as exc:  # anything else (a bad transport, TLS setup): still a row, never a crash
        errors.append(redact(f"the fetch could not be made: {exc}" if str(exc).strip() else "the fetch could not be made", key))
    snap.fetched_at = clock()
    snap.error = redact("; ".join(e for e in errors if e), key)
    return snap


# --------------------------------------------------------------------------------------- storage


def table(prefix: str) -> str:
    return f"{ch.Dbs(prefix).ops}.{TABLE}"


def store(prefix: str, snap: Snapshot) -> None:
    """Insert one row as the `analyst` account (it has INSERT on ops.*). Raises db errors."""
    from console.api import db

    db.insert(prefix, table(prefix), [snap.row()], list(COLUMNS))


def latest_attempt_ms(prefix: str) -> int | None:
    """Epoch milliseconds of the newest stored attempt (ok or not), None when there is none."""
    from console.api import db

    rows = db.query(prefix, f"SELECT count() AS n, toUnixTimestamp64Milli(max(fetched_at)) AS ms FROM {table(prefix)} "
                            "WHERE source = {s:String}", {"s": SOURCE})
    if not rows or not int(rows[0]["n"]):
        return None
    return int(rows[0]["ms"])


def read_series(prefix: str, limit: int = SERIES_LIMIT) -> list[dict[str, Any]]:
    """Stored attempts, oldest first (the newest `limit`)."""
    from console.api import db

    cols = ", ".join(COLUMNS)
    rows = db.query(prefix, f"SELECT {cols} FROM {table(prefix)} WHERE source = {{s:String}} "
                            f"ORDER BY fetched_at DESC LIMIT {int(limit)}", {"s": SOURCE})
    return list(reversed(rows))


# -------------------------------------------------------------------------------------- throttle

_lock = threading.Lock()
_last_attempt: dict[str, float] = {}   # prefix -> epoch seconds of this process's last fetch
_unstored: dict[str, Snapshot] = {}    # prefix -> this process's newest fetch that could not be stored


def reset_throttle() -> None:
    with _lock:
        _last_attempt.clear()
        _unstored.clear()


def last_unstored(prefix: str) -> Snapshot | None:
    """This process's newest fetch that could not be written (ClickHouse down, table missing), so the
    page can still show it after the request that took it; None once a later fetch was stored."""
    return _unstored.get(prefix)  # no lock: `maybe_snapshot` holds it for the whole fetch, and a page must not wait for that


@dataclass
class Refresh:
    """What a call to `maybe_snapshot` did."""

    attempted: bool
    reason: str                      # fresh | stale | forced | first | too_soon | refreshing (in the background)
    snapshot: Snapshot | None = None
    stored: bool = False
    store_error: str | None = None
    age_s: float | None = None       # age of the newest attempt before this call
    next_allowed_in_s: float | None = None
    notes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {"attempted": self.attempted, "reason": self.reason, "stored": self.stored,
                "store_error": self.store_error, "age_s": self.age_s, "next_allowed_in_s": self.next_allowed_in_s,
                "snapshot": self.snapshot.to_dict() if self.snapshot else None}


def maybe_snapshot(prefix: str, *, force: bool = False, max_age_s: float = THROTTLE_S,
                   fetcher: Callable[[], Snapshot] | None = None,
                   now: Callable[[], datetime] | None = None) -> Refresh:
    """Fetch and store a snapshot when the newest attempt is older than `max_age_s` (or `force`,
    but never twice within FORCE_MIN_S). One fetch at a time per process. Never raises for a
    network failure; a store failure is reported in `store_error` and the fetch is still returned."""
    clock = now or (lambda: datetime.now(UTC))
    fetcher = fetcher or fetch
    with _lock:
        t_now = clock().timestamp()
        newest: float | None = _last_attempt.get(prefix)
        store_error: str | None = None
        try:
            ms = latest_attempt_ms(prefix)
            if ms is not None:
                newest = max(newest or 0.0, ms / 1000.0)
        except Exception as exc:  # the table may not exist yet, or ClickHouse is down
            store_error = db_error(exc)
        age = None if newest is None else max(0.0, t_now - newest)
        if age is not None:
            if force and age < FORCE_MIN_S:
                return Refresh(False, "too_soon", age_s=age, next_allowed_in_s=FORCE_MIN_S - age, store_error=store_error)
            if not force and age < max_age_s:
                return Refresh(False, "fresh", age_s=age, next_allowed_in_s=max_age_s - age, store_error=store_error)
        reason = "forced" if force else ("first" if age is None else "stale")
        snap = fetcher()
        _last_attempt[prefix] = snap.fetched_at.timestamp()
        stored = False
        try:
            store(prefix, snap)
            stored = True
            store_error = None
            _unstored.pop(prefix, None)
        except Exception as exc:
            store_error = db_error(exc)
            _unstored[prefix] = snap
        return Refresh(True, reason, snapshot=snap, stored=stored, store_error=store_error, age_s=age)


BACKGROUND_WAIT_S = 0.5   # how long a page load waits for a background snapshot before answering without it


class _Background:
    def __init__(self) -> None:
        self.done = threading.Event()
        self.result: Refresh | None = None
        self.error: BaseException | None = None


_bg_lock = threading.Lock()
_bg: dict[str, _Background] = {}


def snapshot_soon(prefix: str, *, wait_s: float | None = None) -> Refresh:
    """`maybe_snapshot(prefix)` on a background thread, for a page load (QC backend #4).

    The throttle check and, when the newest attempt is stale, the two provider requests and the
    insert run off the request. The caller waits at most `wait_s` (default BACKGROUND_WAIT_S): a
    fresh series or a quick provider answer comes back exactly as `maybe_snapshot` reports it; a
    slow provider gives `Refresh(False, "refreshing")` and the stored series is served as it is.
    One background snapshot per prefix at a time; later callers join the one in flight."""
    with _bg_lock:
        job = _bg.get(prefix)
        if job is None:
            job = _bg[prefix] = _Background()
            current = job

            def work() -> None:
                try:
                    current.result = maybe_snapshot(prefix)
                except BaseException as exc:  # a thread must not die silently; the waiter re-raises
                    current.error = exc
                finally:
                    with _bg_lock:
                        if _bg.get(prefix) is current:
                            del _bg[prefix]
                    current.done.set()

            threading.Thread(target=work, name=f"spend-snapshot-{prefix or 'live'}", daemon=True).start()
    if job.done.wait(BACKGROUND_WAIT_S if wait_s is None else wait_s):
        if job.error is not None:
            raise job.error
        assert job.result is not None
        return job.result
    return Refresh(False, "refreshing", notes=["a snapshot is being taken in the background"])


def db_error(exc: BaseException) -> str:
    """A storage failure in words for the page: the error's own message, never its class name
    (`ChUnavailable: ...` is not something to show an owner)."""
    message = " ".join(str(exc).split())
    name = getattr(exc, "name", None)
    if "UNKNOWN_TABLE" in message or name == "UNKNOWN_TABLE" or "doesn't exist" in message or "does not exist" in message:
        return ("ops.spend_snapshots does not exist yet: run `uv run python -m core.ch apply` "
                "(it applies sql/schema_spend.sql)")
    return redact(message or "the ops database gave no reason", api_key())


# ------------------------------------------------------------------------------------ arithmetic


def _ts(row: dict[str, Any]) -> float:
    value = row["fetched_at"]
    if isinstance(value, datetime):
        return (value if value.utcoffset() is not None else value.replace(tzinfo=UTC)).timestamp()
    return datetime.fromisoformat(str(value).replace("Z", "+00:00")).replace(tzinfo=UTC).timestamp()


def _when(row: dict[str, Any]) -> str:
    """`2026-12-01 13:49:34Z`: the format the page's tables use (no milliseconds, no `T`)."""
    return datetime.fromtimestamp(_ts(row), UTC).strftime("%Y-%m-%d %H:%M:%SZ")


def _hours(seconds: float) -> str:
    return f"{seconds / 3600:.1f} h" if seconds >= 3600 else f"{seconds / 60:.0f} min"


def gaps(series: Iterable[dict[str, Any]], gap_s: float = GAP_S) -> list[dict[str, Any]]:
    """One note per break in the series: attempts further apart than `gap_s`, failed fetches (a run
    of consecutive failures is one note), and a drop in key usage between two good fetches (a
    rotated key or a reset: usage is per key)."""
    rows = list(series)
    out: list[dict[str, Any]] = []
    prev: dict[str, Any] | None = None
    prev_ok: dict[str, Any] | None = None
    fail_run: list[dict[str, Any]] = []

    def flush_failures() -> None:
        if not fail_run:
            return
        first, last = fail_run[0], fail_run[-1]
        n = len(fail_run)
        out.append({"kind": "failed", "from": first["fetched_at"], "to": last["fetched_at"], "count": n,
                    "note": (f"{n} failed fetch{'es' if n > 1 else ''} from {_when(first)} to {_when(last)}: "
                             if n > 1 else f"fetch failed at {_when(first)}: ") + (last.get("error") or "no reason recorded")})
        fail_run.clear()

    for row in rows:
        if prev is not None and _ts(row) - _ts(prev) > gap_s:
            dt = _ts(row) - _ts(prev)
            out.append({"kind": "gap", "from": prev["fetched_at"], "to": row["fetched_at"], "seconds": dt,
                        "note": f"no snapshot for {_hours(dt)} ({_when(prev)} to {_when(row)}): "
                                "usage in between is counted at the next point, its timing is unknown"})
        if row.get("ok"):
            flush_failures()
            if prev_ok is not None and row.get("usage_usd") is not None and prev_ok.get("usage_usd") is not None \
                    and float(row["usage_usd"]) + 1e-9 < float(prev_ok["usage_usd"]):
                out.append({"kind": "usage_drop", "from": prev_ok["fetched_at"], "to": row["fetched_at"],
                            "note": f"key usage fell from ${float(prev_ok['usage_usd']):.6f} to ${float(row['usage_usd']):.6f} "
                                    f"between {_when(prev_ok)} and {_when(row)}: a different (rotated) key, "
                                    "usage is per key; the earlier key's usage is not in later points"})
            prev_ok = row
        else:
            fail_run.append(row)
        prev = row
    flush_failures()
    return out


def unattributed(key_usage_usd: float | None, ledger_total_usd: float | None) -> float | None:
    """Provider usage of the current key minus run-ledger spend. None when either is unknown."""
    if key_usage_usd is None or ledger_total_usd is None:
        return None
    return float(key_usage_usd) - float(ledger_total_usd)


UNATTRIBUTED_NOTE = (
    "Unattributed = this key's usage as OpenRouter reports it minus the run ledger (analysis.metrics.spend on the "
    "live dataset: run costs plus funnel judge costs). It is spend the ledger never saw, such as an ad-hoc key check. "
    "It does not cover usage before the first snapshot on another key: usage is per key, and today's key replaced a "
    "rotated one, so the old key's usage is in neither figure (and ledger spend made on an old key can make this "
    "negative). Ledger costs are the harness's own figures, so small differences from OpenRouter's billing are "
    "expected; funnel judge spend billed by another provider would also make this smaller."
)

ACCOUNT_NOTE = (
    "Account credits are the whole OpenRouter account: every key, including keys outside this project, since the "
    "account opened. 'Used since the first snapshot' is the change in account usage while this page has been "
    "watching, which also catches spend on rotated keys."
)

LIMIT_NOTE = ("The hard cap is set on the key at OpenRouter (data.limit) and resets per data.limit_reset; "
              "limit remaining is what the cap leaves in the current period. OpenRouter refuses calls past it.")


# ------------------------------------------------------------------------------------------- CLI


def _fmt(value: float | None, digits: int = 6) -> str:
    return "-" if value is None else f"${value:.{digits}f}"


def describe(snap: Snapshot | dict[str, Any]) -> str:
    """One line of non-secret figures."""
    d = snap.to_dict() if isinstance(snap, Snapshot) else snap
    if not d.get("ok"):
        return f"{d['fetched_at']} FAILED: {d.get('error') or 'no reason recorded'}"
    line = (f"{d['fetched_at']} key usage {_fmt(d.get('usage_usd'))} (month {_fmt(d.get('usage_monthly_usd'))}), "
            f"limit {_fmt(d.get('limit_usd'), 2)} {d.get('limit_reset') or ''}, remaining {_fmt(d.get('limit_remaining_usd'))}; "
            f"account credits {_fmt(d.get('credits_total_usd'), 2)}, account used {_fmt(d.get('credits_used_usd'))}")
    if d.get("error"):
        line += f" [{d['error']}]"
    return line


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m console.api.spend", description=__doc__.split("\n")[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    p_snap = sub.add_parser("snapshot", help="fetch OpenRouter's account figures once and store a row (free, read-only)")
    p_snap.add_argument("--prefix", default="", help="dataset prefix of the ops database (default: live)")
    p_snap.add_argument("--if-stale", action="store_true", help=f"only when the newest row is older than {THROTTLE_S:.0f} s")
    p_show = sub.add_parser("show", help="print the newest stored rows (no fetch)")
    p_show.add_argument("--prefix", default="")
    p_show.add_argument("-n", type=int, default=10)
    args = parser.parse_args(argv)
    if args.cmd == "show":
        for row in read_series(args.prefix, args.n):
            print(describe(row))
        return 0
    if args.if_stale:
        result = maybe_snapshot(args.prefix)
        if not result.attempted:
            print(f"newest snapshot is {result.age_s or 0:.0f} s old: not fetched ({result.reason})")
            return 0
        snap = result.snapshot
        assert snap is not None
        stored, store_error = result.stored, result.store_error
    else:
        snap = fetch()
        try:
            store(args.prefix, snap)
            stored, store_error = True, None
        except Exception as exc:
            stored, store_error = False, db_error(exc)
    print(describe(snap))
    print(f"stored in {table(args.prefix)}" if stored else f"NOT stored: {store_error}")
    return 0 if snap.ok and stored else 1


if __name__ == "__main__":
    sys.exit(main())
