"""ClickHouse access: one client per role, dataset prefixes, and schema/user application.

Roles
    admin      applies schema and grants; used by setup scripts and test fixtures only
    ingest_rw  pipeline: writes raw.*, truth.*, blind copies
    funnel_ro  the funnel: reads blind.traces / blind.segments, writes blind.flags, nothing else
    analyst    analysis and console: reads everything

Datasets
    Database and user names carry an optional prefix (`CLICKHOUSE_DB_PREFIX`):
        ""        the live dataset (real runs)
        "demo_"   the synthetic demonstration dataset (never mixed with real runs)
        "t<hex>_" throwaway datasets created and dropped by tests
    Code MUST build table names from `Dbs` (or pass literal SQL through `qualify`) so the same
    code runs against any dataset.

Time
    Every timestamp is UTC. Code passes timezone-aware UTC datetimes (`datetime.now(UTC)`). The
    driver reads DateTime columns back as naive datetimes holding UTC wall-clock time, and by
    default it would write a naive datetime as *local* time while binding the same value as a query
    parameter in server time, so on a machine not set to UTC the two differ by the UTC offset. This
    module therefore sets the driver to read a naive datetime as server time on insert too, and
    `client()` refuses a server whose time zone is not UTC: a naive value then means UTC on every
    path, whatever the host's time zone.

CLI
    python -m core.ch apply [--prefix P] [--drop]     apply sql/schema.sql and sql/users.sql
    python -m core.ch ping
"""

from __future__ import annotations

import argparse
import os
import re
import sys
from dataclasses import dataclass
from functools import lru_cache
from typing import Literal

import clickhouse_connect
from clickhouse_connect import common as _driver_common
from clickhouse_connect.driver.client import Client
from dotenv import load_dotenv

from core import paths

Role = Literal["admin", "ingest_rw", "funnel_ro", "analyst"]
ROLES: tuple[str, ...] = ("ingest_rw", "funnel_ro", "analyst")
DATABASES: tuple[str, ...] = ("raw", "truth", "blind_staging", "blind", "ops")  # longest match first

_PREFIX_RE = re.compile(r"^[a-z][a-z0-9_]{0,30}_$")
_DB_REF_RE = re.compile(r"(?<![\w.`])(raw|truth|blind_staging|blind|ops)\.(?=[A-Za-z_*`])")
_DB_DDL_RE = re.compile(r"(DATABASE\s+(?:IF\s+(?:NOT\s+)?EXISTS\s+)?)(raw|truth|blind_staging|blind|ops)\b", re.I)
_USER_RE = re.compile(r"(?<![\w.])(ingest_rw|funnel_ro|analyst)(?![\w.])")
_ENV_RE = re.compile(r"\$\{([A-Z0-9_]+)\}")
SERVER_TIMEZONES: frozenset[str] = frozenset({"UTC", "Etc/UTC", "UCT", "Etc/UCT", "Zulu", "Etc/Zulu", "GMT", "Etc/GMT"})

# A naive datetime is written as server time (UTC), not the host's local time. See "Time" above.
_driver_common.set_setting("naive_datetime_insert", "server")


class ServerTimezoneError(RuntimeError):
    """The ClickHouse server does not run in UTC, so naive timestamps would not mean UTC."""


@dataclass(frozen=True)
class Dbs:
    """Qualified database names for one dataset."""

    prefix: str = ""

    def __post_init__(self) -> None:
        if self.prefix and not _PREFIX_RE.match(self.prefix):
            raise ValueError(f"invalid dataset prefix {self.prefix!r} (want lowercase, ending in '_')")

    @property
    def raw(self) -> str:
        return f"{self.prefix}raw"

    @property
    def truth(self) -> str:
        return f"{self.prefix}truth"

    @property
    def blind(self) -> str:
        return f"{self.prefix}blind"

    @property
    def staging(self) -> str:
        return f"{self.prefix}blind_staging"

    @property
    def ops(self) -> str:
        return f"{self.prefix}ops"

    def all(self) -> list[str]:
        return [self.raw, self.truth, self.blind, self.staging, self.ops]

    def user(self, role: str) -> str:
        return role if role == "admin" else f"{self.prefix}{role}"


@dataclass(frozen=True)
class ChSettings:
    host: str
    port: int
    prefix: str
    admin_user: str

    def password(self, role: str) -> str:
        var = f"CLICKHOUSE_{role.upper()}_PASSWORD"
        value = os.environ.get(var, "")
        if not value:
            raise RuntimeError(f"{var} is not set. Run `make env` (values are never printed).")
        return value


@lru_cache(maxsize=1)
def _load_env() -> None:
    load_dotenv(paths.REPO_ROOT / ".env", override=False)


def load_env() -> None:
    """Load the project's .env once (variables already set win). For code that reads an optional setting
    from the environment without going through `settings()`."""
    _load_env()


def settings() -> ChSettings:
    _load_env()
    return ChSettings(
        host=os.environ.get("CLICKHOUSE_HOST", "127.0.0.1"),
        port=int(os.environ.get("CLICKHOUSE_HTTP_PORT", "8123")),
        prefix=os.environ.get("CLICKHOUSE_DB_PREFIX", ""),
        admin_user=os.environ.get("CLICKHOUSE_ADMIN_USER", "admin"),
    )


def dbs(prefix: str | None = None) -> Dbs:
    return Dbs(settings().prefix if prefix is None else prefix)


def client(role: Role, prefix: str | None = None, **kwargs) -> Client:
    """A new client authenticated as `role` for the dataset `prefix`.

    The caller owns the client and should `close()` it. Role separation is enforced by the server:
    a `funnel_ro` client physically cannot read `raw` or `truth` (I-7).
    """
    cfg = settings()
    names = dbs(prefix)
    username = cfg.admin_user if role == "admin" else names.user(role)
    c = clickhouse_connect.get_client(
        host=cfg.host,
        port=cfg.port,
        username=username,
        password=cfg.password(role),
        **kwargs,
    )
    check_server_timezone(c)
    return c


def check_server_timezone(c: Client) -> None:
    """Refuse a server not in UTC: every stored timestamp in this project is UTC (see "Time")."""
    tz = str(getattr(c, "server_tz", "UTC"))
    if tz not in SERVER_TIMEZONES:
        c.close()
        raise ServerTimezoneError(f"ClickHouse server time zone is {tz!r}; this project stores UTC only "
                                  "(set the server's <timezone> to UTC)")


def is_reachable() -> bool:
    """Whether the server answers. Tries the admin role, then any role whose password this process
    has: a pipeline step or check runs without the admin password (console/api/jobs.py job_env) and
    must still see that the server is up."""
    for role in ("admin", "ingest_rw", "analyst", "funnel_ro"):
        try:
            c = client(role)  # type: ignore[arg-type]
        except Exception:
            continue  # no password for this role here, or the server refused it: try the next one
        try:
            return c.command("SELECT 1") in (1, "1")
        except Exception:
            continue
        finally:
            c.close()
    return False


def qualify(sql: str, prefix: str | None = None) -> str:
    """Rewrite literal `raw.` / `truth.` / `blind.` / `blind_staging.` / `ops.` references and the
    three role names for a dataset prefix. A no-op for the live dataset."""
    names = dbs(prefix)
    if not names.prefix:
        return sql
    sql = _DB_DDL_RE.sub(lambda m: f"{m.group(1)}{names.prefix}{m.group(2)}", sql)
    sql = _DB_REF_RE.sub(lambda m: f"{names.prefix}{m.group(1)}.", sql)
    return _USER_RE.sub(lambda m: f"{names.prefix}{m.group(1)}", sql)


def split_statements(sql: str) -> list[str]:
    """Split a multi-statement SQL file. Handles `--` comments and quoted strings."""
    out: list[str] = []
    buf: list[str] = []
    i, n = 0, len(sql)
    quote: str | None = None
    while i < n:
        ch = sql[i]
        if quote:
            buf.append(ch)
            if ch == "\\" and i + 1 < n:
                buf.append(sql[i + 1])
                i += 1
            elif ch == quote:
                quote = None
        elif ch in ("'", '"', "`"):
            quote = ch
            buf.append(ch)
        elif ch == "-" and sql[i : i + 2] == "--":
            while i < n and sql[i] != "\n":
                i += 1
            continue
        elif ch == ";":
            stmt = "".join(buf).strip()
            if stmt:
                out.append(stmt)
            buf = []
        else:
            buf.append(ch)
        i += 1
    tail = "".join(buf).strip()
    if tail:
        out.append(tail)
    return out


def _substitute_env(sql: str) -> str:
    _load_env()

    def repl(m: re.Match[str]) -> str:
        value = os.environ.get(m.group(1))
        if not value:
            raise RuntimeError(f"{m.group(1)} is not set. Run `make env`.")
        if "'" in value or "\\" in value:
            raise RuntimeError(f"{m.group(1)} contains a quote or backslash; regenerate it.")
        return value

    return _ENV_RE.sub(repl, sql)


def apply_schema(prefix: str | None = None, *, drop: bool = False, extra_files: tuple[str, ...] = ()) -> None:
    """Apply sql/schema.sql (and any extra schema files) to a dataset. Idempotent."""
    names = dbs(prefix)
    admin = client("admin")
    try:
        if drop:
            if not names.prefix:
                raise RuntimeError("refusing to drop the live dataset (I-3, I-10)")
            for database in names.all():
                admin.command(f"DROP DATABASE IF EXISTS {database} SYNC")
        files = ["schema.sql", *extra_files]
        for extra in sorted(paths.SQL.glob("schema_*.sql")):
            if extra.name not in files:
                files.append(extra.name)
        for name in files:
            for stmt in split_statements(qualify((paths.SQL / name).read_text(), names.prefix)):
                admin.command(stmt)
    finally:
        admin.close()


def apply_users(prefix: str | None = None) -> None:
    """Apply sql/users.sql: (re)create the three role users for a dataset with their grants."""
    names = dbs(prefix)
    admin = client("admin")
    try:
        # Comments are stripped by split_statements before ${VAR} substitution.
        for stmt in split_statements(qualify((paths.SQL / "users.sql").read_text(), names.prefix)):
            admin.command(_substitute_env(stmt))
    finally:
        admin.close()


def drop_dataset(prefix: str) -> None:
    """Drop a prefixed dataset and its users. Refuses the live dataset."""
    names = Dbs(prefix)
    if not names.prefix:
        raise RuntimeError("refusing to drop the live dataset (I-3, I-10)")
    admin = client("admin")
    try:
        for database in names.all():
            admin.command(f"DROP DATABASE IF EXISTS {database} SYNC")
        for role in ROLES:
            admin.command(f"DROP USER IF EXISTS {names.user(role)}")
    finally:
        admin.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m core.ch", description=__doc__.split("\n")[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    p_apply = sub.add_parser("apply", help="apply schema and users")
    p_apply.add_argument("--prefix", default=None)
    p_apply.add_argument("--drop", action="store_true", help="drop the (prefixed) dataset first")
    sub.add_parser("ping", help="check the server is reachable")
    p_drop = sub.add_parser("drop", help="drop a prefixed dataset")
    p_drop.add_argument("--prefix", required=True)
    args = parser.parse_args(argv)
    if args.cmd == "ping":
        ok = is_reachable()
        print("clickhouse: ok" if ok else "clickhouse: unreachable")
        return 0 if ok else 1
    if args.cmd == "drop":
        drop_dataset(args.prefix)
        print(f"dropped dataset {args.prefix!r}")
        return 0
    apply_schema(args.prefix, drop=args.drop)
    apply_users(args.prefix)
    names = dbs(args.prefix)
    print(f"schema and users applied: {', '.join(names.all())}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
