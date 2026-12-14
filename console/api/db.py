"""ClickHouse access for the console: pooled role clients, structured errors, JSON-safe rows.

All console reads go through the `analyst` account. The SQL workbench and the grants probe may also
connect as `funnel_ro` or `ingest_rw`, always with `readonly=1`, to show what each role can see.
The only thing the console ever writes is `ops.audit_log` (analyst has INSERT there, nowhere else).
"""

from __future__ import annotations

import contextlib
import re
import threading
from collections.abc import Sequence
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

from clickhouse_connect.driver.client import Client
from clickhouse_connect.driver.exceptions import ClickHouseError, DatabaseError, OperationalError

from core import ch

_CODE_RE = re.compile(r"Code:\s*(\d+)\.\s*DB::Exception:\s*(.*?)(?:\s*\(([A-Z_0-9]+)\))?\s*\(version [^)]*\)", re.S)


class ChUnavailable(RuntimeError):
    """The server cannot be reached (or credentials are missing). Routes turn this into a 503."""


class ChQueryError(RuntimeError):
    """The server rejected a query. Carries the ClickHouse error code and name."""

    def __init__(self, message: str, code: int | None = None, name: str | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.name = name

    def as_dict(self) -> dict[str, Any]:
        return {"code": self.code, "name": self.name, "message": str(self)}


def parse_error(exc: BaseException) -> ChQueryError:
    """Pull `Code: N. DB::Exception: message. (NAME)` out of a driver exception."""
    text = str(exc)
    m = _CODE_RE.search(text)
    if m:
        return ChQueryError(m.group(2).strip(), int(m.group(1)), m.group(3))
    m = re.search(r"code:\s*(\d+)", text)
    return ChQueryError(text[:2000], int(m.group(1)) if m else None, None)


CONNECT_TIMEOUT_S = 3        # the driver's default is 10 s
SEND_RECEIVE_TIMEOUT_S = 30  # the driver's default is 300 s; the SQL workbench caps a query at 20 s


class Pool:
    """One client per (role, prefix), created lazily. Sessions are disabled so concurrent
    requests from FastAPI's thread pool may share a client."""

    def __init__(self) -> None:
        self._clients: dict[tuple[str, str], Client] = {}
        self._lock = threading.Lock()

    def get(self, role: str, prefix: str) -> Client:
        key = (role, prefix)
        with self._lock:
            client = self._clients.get(key)
        if client is not None:
            return client
        # Connect outside the lock: a server that does not answer must not make every other request
        # queue behind this one. Short timeouts, so "not reachable" shows in seconds, not minutes.
        try:
            client = ch.client(role, prefix, autogenerate_session_id=False,  # type: ignore[arg-type]
                               connect_timeout=CONNECT_TIMEOUT_S, send_receive_timeout=SEND_RECEIVE_TIMEOUT_S)
        except OperationalError as exc:
            raise ChUnavailable("ClickHouse is not reachable") from exc
        except DatabaseError as exc:
            err = parse_error(exc)
            raise ChUnavailable(f"ClickHouse refused the {role} connection ({err.name or err.code})") from exc
        except RuntimeError as exc:  # missing password variable; the message names the variable only
            raise ChUnavailable(str(exc)) from exc
        with self._lock:
            existing = self._clients.get(key)
            if existing is None:
                self._clients[key] = client
                return client
        with contextlib.suppress(Exception):  # another request connected first: keep theirs
            client.close()
        return existing

    def drop(self, role: str, prefix: str) -> None:
        with self._lock:
            client = self._clients.pop((role, prefix), None)
        if client is not None:
            with contextlib.suppress(Exception):
                client.close()

    def close(self) -> None:
        with self._lock:
            clients, self._clients = list(self._clients.values()), {}
        for client in clients:
            with contextlib.suppress(Exception):
                client.close()


POOL = Pool()


def jsonable(value: Any) -> Any:
    """ClickHouse values -> JSON. Timestamps are UTC ISO-8601 with a Z; 64-bit ids stay exact."""
    if value is None or isinstance(value, bool | str | float):
        return value
    if isinstance(value, int):
        return value if -(2**53) < value < 2**53 else str(value)
    if isinstance(value, datetime):
        if value.utcoffset() is not None:  # aware: express in UTC; naive values from ClickHouse already are
            value = value.astimezone(UTC)
        return value.strftime("%Y-%m-%dT%H:%M:%S.") + f"{value.microsecond // 1000:03d}Z"
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, UUID):
        return str(value)
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, bytes):
        return value.decode("utf-8", "replace")
    if isinstance(value, dict):
        return {str(k): jsonable(v) for k, v in value.items()}
    if isinstance(value, list | tuple | set):
        return [jsonable(v) for v in value]
    return str(value)


def query(prefix: str, sql: str, parameters: dict[str, Any] | None = None, *, role: str = "analyst",
          settings: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    """Run a read query and return rows as dicts. Connection problems raise ChUnavailable."""
    client = POOL.get(role, prefix)
    try:
        result = client.query(sql, parameters=parameters or {}, settings=settings or {})
    except OperationalError as exc:
        POOL.drop(role, prefix)
        raise ChUnavailable("ClickHouse is not reachable") from exc
    except ClickHouseError as exc:
        raise parse_error(exc) from exc
    names = result.column_names
    return [{n: jsonable(v) for n, v in zip(names, row, strict=True)} for row in result.result_rows]


def scalar(prefix: str, sql: str, parameters: dict[str, Any] | None = None, *, role: str = "analyst") -> Any:
    rows = query(prefix, sql, parameters, role=role)
    return next(iter(rows[0].values())) if rows else None


def insert(prefix: str, table: str, rows: Sequence[Sequence[Any]], column_names: Sequence[str], *,
           role: str = "analyst") -> None:
    client = POOL.get(role, prefix)
    try:
        client.insert(table, list(rows), column_names=list(column_names))
    except OperationalError as exc:
        POOL.drop(role, prefix)
        raise ChUnavailable("ClickHouse is not reachable") from exc
    except ClickHouseError as exc:
        raise parse_error(exc) from exc


def server_version(prefix: str) -> str | None:
    try:
        return str(scalar(prefix, "SELECT version()"))
    except (ChUnavailable, ChQueryError):
        return None


def analyst(prefix: str) -> Client:
    """The shared analyst client, for code that takes a client (analysis.metrics, scripts.*)."""
    return POOL.get("analyst", prefix)


def call(prefix: str, fn: Any, *args: Any, role: str = "analyst", **kwargs: Any) -> Any:
    """Run `fn(client, ...)` with a pooled client and the console's error mapping."""
    client = POOL.get(role, prefix)
    try:
        return fn(client, *args, **kwargs)
    except OperationalError as exc:
        POOL.drop(role, prefix)
        raise ChUnavailable("ClickHouse is not reachable") from exc
    except ClickHouseError as exc:
        raise parse_error(exc) from exc
