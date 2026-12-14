"""Append-only audit trail in `ops.audit_log`.

Rows written by the console:

* edits to project files (gate item ticks with evidence): always recorded, and the edit is refused
  when the row cannot be written. The console writes no owner-only line (sign-off, rung approval,
  question answer; owner decision 2026-12-01);
* acknowledgements that a blind review is incomplete (`unblinded_ack`): a browser records one with
  `POST /api/ack` (refused cross-site like every write); a GET never writes one for a browser. The
  acknowledgement is bound to the client that recorded it: `POST /api/ack` sets a random token in
  an HttpOnly, SameSite=Strict cookie, and only requests carrying that token are served under it
  (QC R-S-03). Another browser, or another local page, gets nothing from it;
* unblinded views (anything that shows arm, model or labels next to a trace): recorded so that a
  later session can prove what was looked at and when. Repeated opens of the same target within a
  short window collapse into one row so polling does not flood the log.

The actor is recorded honestly: the console has no authentication, so it cannot know who is at the
keyboard from the request alone. Writes made from a page carry `<display name> (console)` (Settings holds
the name); anything else is recorded as `console` (QC S-10).
"""

from __future__ import annotations

import json
import re
import secrets
import threading
import time
from contextvars import ContextVar
from typing import Any

from console.api import db
from core import ch

_recent: dict[tuple[str, str, str, str], float] = {}
_lock = threading.Lock()
THROTTLE_S = 300.0

# What the console can truthfully say about who acted: a client on the loopback interface, not
# authenticated. Any local process can be that client.
ACTOR = "console"

# Set per request by the app's middleware: True when the request comes from a web browser (it
# carries Sec-Fetch-* headers or a browser user agent). A browser can be driven by another site;
# a local tool cannot, so only a browser must record its acknowledgement with a POST first.
FROM_BROWSER: ContextVar[bool] = ContextVar("console_from_browser", default=False)

# The acknowledgement token the request carries (the `console_ack` cookie set by POST /api/ack), set
# per request by the app's middleware; "" when it carries none.
ACK_TOKEN: ContextVar[str] = ContextVar("console_ack_token", default="")
ACK_COOKIE = "console_ack"
TOKEN_RE = re.compile(r"^[A-Za-z0-9_-]{32,64}$")

# Acknowledgements recorded with POST /api/ack, per client: token -> prefix -> (when, blind sets).
# A token is issued by the server (secrets.token_urlsafe) and known only to the client it was sent to.
_acks: dict[str, dict[str, tuple[float, frozenset[str]]]] = {}
ACK_TTL_S = 8 * 3600.0
MAX_TOKENS = 1000


def write(prefix: str, action: str, target: str, detail: dict[str, Any] | None = None, *, actor: str = ACTOR) -> None:
    """Insert one audit row. Raises db.ChUnavailable / db.ChQueryError on failure."""
    names = ch.Dbs(prefix)
    db.insert(prefix, f"{names.ops}.audit_log", [[actor, action, target, json.dumps(detail or {}, sort_keys=True)]],
              ["actor", "action", "target", "detail"])


def unblinded_view(prefix: str, target: str, detail: dict[str, Any] | None = None) -> bool:
    """Record that an unblinded view was opened. Best effort and throttled; never blocks a read.

    The review-in-progress guard (`require_ack`) runs before this in every unblinded route.
    """
    key = (prefix, "unblinded_view", target, ACTOR)
    now = time.monotonic()
    with _lock:
        last = _recent.get(key)
        if last is not None and now - last < THROTTLE_S:
            return False
        _recent[key] = now
        if len(_recent) > 5000:
            for k in [k for k, t in _recent.items() if now - t > THROTTLE_S]:
                _recent.pop(k, None)
    try:
        write(prefix, "unblinded_view", target, detail)
        return True
    except (db.ChUnavailable, db.ChQueryError):
        with _lock:
            _recent.pop(key, None)
        return False


def reset_throttle() -> None:
    with _lock:
        _recent.clear()
        _acks.clear()


# --------------------------------------------------------------- review-in-progress guard (I-7)


class ReviewInProgress(RuntimeError):
    """An unblinded view was requested while a Tier 3 queue over the same data is incomplete, and
    the request did not carry the owner's acknowledgement. The app turns this into a 409."""

    def __init__(self, sets: list[dict[str, Any]], message: str = "a blind review of this data is in progress") -> None:
        super().__init__(message)
        self.sets = sets


_review_cache: dict[str, tuple[float, list[dict[str, Any]]]] = {}
REVIEW_TTL_S = 15.0


def review_state(prefix: str, *, refresh: bool = False) -> list[dict[str, Any]]:
    """Every blind set with an incomplete Tier 3 queue: its source versions and progress.

    The queue is computed by the blind-side module with the funnel role; the version mapping
    (which runs a blind set was built from) is read as analyst from truth.blind_runs.
    """
    hit = _review_cache.get(prefix)
    now = time.monotonic()
    if hit and not refresh and now - hit[0] < REVIEW_TTL_S:
        return hit[1]
    from funnel.t3_review import queue as t3_queue

    names = ch.Dbs(prefix)
    sources = {r["blind_set"]: r["versions"] for r in db.query(
        prefix, f"SELECT blind_set, argMax(source_versions, created) AS versions FROM {names.truth}.blind_runs GROUP BY blind_set")}
    funnel = db.POOL.get("funnel_ro", prefix)
    out: list[dict[str, Any]] = []
    for blind_set, n_traces in t3_queue.list_blind_sets(funnel, names):
        q = t3_queue.build_queue(funnel, names, blind_set)
        if q.items and not q.complete:
            out.append({"blind_set": blind_set, "versions": list(sources.get(blind_set, [])), "queue": len(q.items),
                        "reviewed": q.n_reviewed, "traces": n_traces})
    _review_cache[prefix] = (now, out)
    return out


def invalidate_review_state(prefix: str) -> None:
    _review_cache.pop(prefix, None)


def _state_or_fail(prefix: str) -> list[dict[str, Any]]:
    try:
        return review_state(prefix)
    except (db.ChUnavailable, db.ChQueryError) as exc:
        # Fail closed: when the queue cannot be read, whether a review is open is unknown.
        raise db.ChUnavailable("cannot tell whether a blind review is in progress (the blind tables are not readable), "
                               "so nothing unblinded is shown") from exc


def _ack_detail(hit: list[dict[str, Any]]) -> dict[str, Any]:
    return {"review_incomplete": [{"blind_set": s["blind_set"], "reviewed": s["reviewed"], "queue": s["queue"]} for s in hit]}


def new_token() -> str:
    return secrets.token_urlsafe(32)


def valid_token(token: str | None) -> str:
    """The token if it has the shape the server issues, else ''."""
    return token if token and TOKEN_RE.match(token) else ""


def _prune(now: float) -> None:
    """Drop expired acknowledgements; keep the table bounded. Call with _lock held."""
    for token in list(_acks):
        per = {p: rec for p, rec in _acks[token].items() if now - rec[0] <= ACK_TTL_S}
        if per:
            _acks[token] = per
        else:
            _acks.pop(token, None)
    while len(_acks) > MAX_TOKENS:
        oldest = min(_acks, key=lambda t: max(rec[0] for rec in _acks[t].values()))
        _acks.pop(oldest, None)


def record_ack(prefix: str, token: str, target: str = "console") -> list[dict[str, Any]]:
    """`POST /api/ack`: write the acknowledgement to ops.audit_log, then remember it for this dataset
    AND this client (`token`, the cookie the response sets).

    Returns the incomplete queues acknowledged (empty when no review is open: nothing is written).
    Raises db.ChUnavailable when the row cannot be written: an acknowledgement that cannot be
    recorded is not one, and nothing is remembered.
    """
    if not valid_token(token):
        raise ValueError("an acknowledgement needs a client token")
    hit = _state_or_fail(prefix)
    if not hit:
        return []
    try:
        write(prefix, "unblinded_ack", target, {**_ack_detail(hit), "client": token_ref(token)})
    except (db.ChUnavailable, db.ChQueryError) as exc:
        raise db.ChUnavailable("the acknowledgement could not be written to ops.audit_log, so it is not recorded") from exc
    now = time.monotonic()
    with _lock:
        _acks.setdefault(token, {})[prefix] = (now, frozenset(s["blind_set"] for s in hit))
        _prune(now)
    return hit


def token_ref(token: str) -> str:
    """A short, non-reversible reference to a client token for the audit row (the token itself is
    never written anywhere)."""
    import hashlib

    return hashlib.sha256(token.encode()).hexdigest()[:12]


def withdraw_ack(prefix: str, token: str) -> bool:
    """End this client's acknowledgement for this dataset. Returns whether one was held."""
    if not valid_token(token):
        return False
    with _lock:
        per = _acks.get(token)
        if not per or prefix not in per:
            return False
        per.pop(prefix, None)
        if not per:
            _acks.pop(token, None)
    return True


def ack_recorded(prefix: str, hit: list[dict[str, Any]], token: str | None = None) -> bool:
    """Whether THIS client's POSTed acknowledgement (its token; by default the request's) covers every
    incomplete queue in `hit` and has not expired. Another client's acknowledgement never counts."""
    token = valid_token(ACK_TOKEN.get() if token is None else token)
    if not token:
        return False
    with _lock:
        rec = _acks.get(token, {}).get(prefix)
    if rec is None or time.monotonic() - rec[0] > ACK_TTL_S:
        return False
    return {s["blind_set"] for s in hit} <= rec[1]


def applicable(state: list[dict[str, Any]], versions: list[str] | None) -> list[dict[str, Any]]:
    """The incomplete queues in `state` that cover a view of `versions` (None: every version).

    A queue whose source versions are unknown (empty list) covers every view: which runs it was
    built from cannot be told, so it cannot be ruled out (fail closed, I-7)."""
    return [s for s in state if versions is None or not s["versions"] or set(s["versions"]) & set(versions)]


def require_ack(prefix: str, versions: list[str] | None, ack: bool, target: str) -> list[dict[str, Any]]:
    """Call at the top of an unblinded route.

    `versions` are the run versions the view shows (None: all of them). When a Tier 3 queue over
    any of them is incomplete, the request must carry the acknowledgement; without it the route
    stops with ReviewInProgress. Returns the incomplete queues that apply (empty when none).
    Fail closed: an incomplete queue whose own source versions are unknown (no truth.blind_runs
    row) applies to every request, whatever versions it names.

    A browser's acknowledgement must have been recorded first with `POST /api/ack` (refused
    cross-site), by the same client: the request must carry the token that POST set as a cookie
    (QC R-S-03). Its GETs only refer to it and write no acknowledgement row, so another site cannot
    forge one with an <img> (QC S-10), and another browser cannot borrow it. A local tool (curl,
    tests) that sends `ack=true` has its acknowledgement written here, throttled, and the view is
    refused if the row cannot be written.
    """
    state = _state_or_fail(prefix)
    hit = applicable(state, versions)
    if not hit:
        return []
    if not ack:
        raise ReviewInProgress(hit)
    if FROM_BROWSER.get():
        if not ack_recorded(prefix, hit):
            raise ReviewInProgress(hit, "a blind review of this data is in progress, and this client has recorded no "
                                        "acknowledgement for it (POST /api/ack)")
        return hit
    key = (prefix, "unblinded_ack", target, ACTOR)
    now = time.monotonic()
    with _lock:
        last = _recent.get(key)
        fresh = last is None or now - last >= THROTTLE_S
        if fresh:
            _recent[key] = now
    if fresh:
        try:
            write(prefix, "unblinded_ack", target, _ack_detail(hit))
        except (db.ChUnavailable, db.ChQueryError) as exc:
            with _lock:
                _recent.pop(key, None)
            # An acknowledgement that cannot be recorded is not one.
            raise db.ChUnavailable("the acknowledgement could not be written to ops.audit_log, so nothing unblinded "
                                   "is shown") from exc
    return hit
