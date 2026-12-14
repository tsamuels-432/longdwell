"""The SQL workbench: run a query as a chosen role, browse the schema, list saved queries.

The workbench can never change data. Every statement runs with ClickHouse `readonly=1` whatever
the role, with time, row and byte limits. Errors come back as structured results rather than
HTTP 500s; an ACCESS_DENIED for `funnel_ro` on `raw` or `truth` is the blinding working (I-7),
and the workbench shows it as such.
"""

from __future__ import annotations

import hashlib
import json
import re
import threading
import time
from typing import Any, Literal

from clickhouse_connect.driver.exceptions import ClickHouseError, OperationalError
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, Field, StrictBool

from console.api import audit, db
from console.api.deps import Ds, Settings
from core import ch

router = APIRouter(prefix="/api/sql", tags=["sql"])

WorkbenchRole = Literal["analyst", "funnel_ro", "ingest_rw"]
MAX_EXECUTION_TIME_S = 20
MAX_RESULT_ROWS = 100_000
MAX_RESULT_BYTES = 64 * 1024 * 1024
MAX_QUERY_CHARS = 100_000

_UNBLINDED_DBS = ("raw", "truth")
_ACCESS_CACHE: dict[str, tuple[float, dict[str, dict[str, bool]]]] = {}
ACCESS_TTL_S = 30.0


class SqlRequest(BaseModel):
    # Strict, like every other request body (QC R-S-07): `"ack": "yes"` or `1` is a 422, not an acknowledgement,
    # and an unknown field is refused rather than ignored.
    model_config = ConfigDict(extra="forbid", strict=True)

    sql: str = Field(max_length=MAX_QUERY_CHARS)
    role: WorkbenchRole = "analyst"
    dataset: str = "live"
    max_rows: int = Field(default=MAX_RESULT_ROWS, ge=1, le=MAX_RESULT_ROWS)
    params: dict[str, str] = Field(default_factory=dict, description="values for {name:Type} placeholders")
    # Only a reference to an acknowledgement, never one by itself: a browser must have recorded it first with
    # POST /api/ack and send that client's cookie; a local tool's ack=true writes its own audited row
    # (audit.require_ack, QC R-S-03 / S-10).
    ack: StrictBool = Field(default=False, description="the owner acknowledges that a blind review of this data is incomplete")


MAX_MEMORY_BYTES = 2 * 1024**3
# Each workbench query may hold 2 GiB for 20 s: at most this many run at once per console process.
MAX_CONCURRENT_QUERIES = 3
_running = threading.BoundedSemaphore(MAX_CONCURRENT_QUERIES)


def _strip(sql: str) -> str:
    return re.sub(r"[;\s]+$", "", sql.strip())


PLACEHOLDER_RE = re.compile(r"\{([A-Za-z_][A-Za-z0-9_]{0,40}):([A-Za-z0-9_(), ]{1,60})\}")


def placeholders(sql: str) -> list[dict[str, str]]:
    """`{name:Type}` placeholders in a statement, in order of first appearance."""
    seen: dict[str, str] = {}
    for m in PLACEHOLDER_RE.finditer(sql):
        seen.setdefault(m.group(1), m.group(2).strip())
    return [{"name": k, "type": v} for k, v in seen.items()]


def run_readonly(
    prefix: str, role: str, sql: str, max_rows: int = MAX_RESULT_ROWS, params: dict[str, str] | None = None
) -> dict[str, Any]:
    """Execute one statement with readonly=1 and limits. Never raises for a query error."""
    started = time.perf_counter()
    statement = _strip(sql)
    if not statement:
        return {"ok": False, "error": {"code": None, "name": "EMPTY_QUERY", "message": "Nothing to run."}}
    settings = {
        "readonly": 1,
        "max_execution_time": MAX_EXECUTION_TIME_S,
        "max_result_rows": max_rows + 1,  # one more than the cap, so "truncated" is known exactly
        "max_memory_usage": MAX_MEMORY_BYTES,
        "max_result_bytes": MAX_RESULT_BYTES,
        "result_overflow_mode": "break",
        "output_format_json_quote_64bit_integers": 1,
        "output_format_json_quote_denormals": 1,
    }
    try:
        client = db.POOL.get(role, prefix)
        wanted = placeholders(statement)
        missing = [p["name"] for p in wanted if not (params or {}).get(p["name"])]
        if missing:
            return {
                "ok": False,
                "error": {"code": None, "name": "MISSING_PARAMETER", "message": f"Give a value for: {', '.join(missing)}"},
                "placeholders": wanted,
            }
        # Values are bound by the server (query parameters), never spliced into the statement.
        bound = {p["name"]: (params or {})[p["name"]] for p in wanted}
        raw = client.raw_query(statement, parameters=bound or None, settings=settings, fmt="JSONCompact")
    except db.ChUnavailable as exc:
        return {"ok": False, "error": {"code": None, "name": "UNREACHABLE", "message": str(exc)},
                "wall_ms": round((time.perf_counter() - started) * 1000, 1)}
    except OperationalError:
        db.POOL.drop(role, prefix)
        return {"ok": False, "error": {"code": None, "name": "UNREACHABLE", "message": "ClickHouse is not reachable"},
                "wall_ms": round((time.perf_counter() - started) * 1000, 1)}
    except ClickHouseError as exc:
        err = db.parse_error(exc)
        error = err.as_dict()
        if isinstance(error.get("message"), str):
            # the server appends the output format to the statement it quotes; the user never typed it
            error["message"] = error["message"].replace("\n FORMAT JSONCompact", "").replace(" FORMAT JSONCompact", "")
        return {"ok": False, "error": error, "denied": err.name == "ACCESS_DENIED" or err.code == 497,
                "readonly_violation": err.name == "READONLY" or err.code == 164,
                "wall_ms": round((time.perf_counter() - started) * 1000, 1)}
    wall_ms = round((time.perf_counter() - started) * 1000, 1)
    try:
        payload = json.loads(raw)
    except ValueError:
        # Statements that return no table (EXISTS, SHOW in some forms) or a user-supplied FORMAT.
        text = raw.decode("utf-8", "replace")
        return {"ok": True, "columns": [{"name": "output", "type": "String"}],
                "rows": [[line] for line in text.splitlines()[:max_rows]], "n_rows": min(len(text.splitlines()), max_rows),
                "truncated": len(text.splitlines()) > max_rows, "stats": {"elapsed_s": None, "rows_read": None, "bytes_read": None},
                "wall_ms": wall_ms, "result_bytes": len(raw)}
    if isinstance(payload, dict) and payload.get("exception"):
        err = db.parse_error(RuntimeError(str(payload["exception"])))
        return {"ok": False, "error": err.as_dict(), "denied": err.name == "ACCESS_DENIED" or err.code == 497,
                "readonly_violation": err.name == "READONLY", "wall_ms": wall_ms}
    # The server stops at a block boundary, which can be far past the cap: cut to the cap here.
    data = payload.get("data", [])
    rows = data[:max_rows]
    truncated = len(data) > max_rows
    stats = payload.get("statistics", {})
    return {
        "ok": True,
        "columns": payload.get("meta", []),
        "rows": rows,
        "n_rows": len(rows),
        "truncated": truncated,
        "stats": {"elapsed_s": stats.get("elapsed"), "rows_read": stats.get("rows_read"), "bytes_read": stats.get("bytes_read")},
        "wall_ms": wall_ms,
        "result_bytes": len(raw),
    }


@router.post("/query")
def post_query(body: SqlRequest, settings: Settings) -> dict[str, Any]:
    if body.dataset not in settings.datasets:
        raise HTTPException(status_code=400, detail=f"unknown dataset {body.dataset!r}")
    prefix = settings.datasets[body.dataset]
    names = ch.Dbs(prefix)
    # The workbench can show arm, model and labels as well as any page: while a blind review of this
    # dataset is unfinished, every role but the blind one needs the same audited acknowledgement.
    if body.role != "funnel_ro":
        audit.require_ack(prefix, None, body.ack, "sql_workbench")
    if not _running.acquire(blocking=False):
        raise HTTPException(status_code=429, detail=f"{MAX_CONCURRENT_QUERIES} workbench queries are already running in this "
                                                    "console; wait for one to finish and run it again. Nothing was run.")
    try:
        result = run_readonly(prefix, body.role, body.sql, body.max_rows, body.params)
    finally:
        _running.release()
    marker = {"live": "live", "demo": "demo-synthetic", "smoke": "smoke-mock"}.get(body.dataset, body.dataset)
    result.update({"role": body.role, "user": names.user(body.role), "dataset": body.dataset,
                   "synthetic": body.dataset != "live", "marker": marker,
                   "limits": {"readonly": 1, "max_execution_time_s": MAX_EXECUTION_TIME_S,
                              "max_result_rows": body.max_rows, "max_result_bytes": MAX_RESULT_BYTES,
                              "max_memory_usage": MAX_MEMORY_BYTES}})
    # EVERY query is recorded, whatever it names and whether or not it worked: no pattern decides.
    try:
        audit.write(prefix, "sql_query", f"{body.dataset}:{body.role}", {
            "role": body.role, "dataset": body.dataset, "sha256": hashlib.sha256(body.sql.encode("utf-8", "replace")).hexdigest(),
            "sql_head": body.sql[:200], "rows": result.get("n_rows", 0), "ok": bool(result.get("ok"))})
    except (db.ChUnavailable, db.ChQueryError) as exc:
        if result.get("ok"):
            raise HTTPException(status_code=503, detail="the query ran but could not be recorded in ops.audit_log, so its "
                                                        "result is not shown") from exc
    return result


def role_access(prefix: str, *, refresh: bool = False) -> dict[str, dict[str, bool]]:
    """What each role can actually read, probed live: {role: {"db.table": can_select}}.

    The probe is a `SELECT ... LIMIT 0` as that role with readonly=1, so the answer is what the
    server enforces, not what sql/users.sql intends.
    """
    hit = _ACCESS_CACHE.get(prefix)
    if hit and not refresh and time.monotonic() - hit[0] < ACCESS_TTL_S:
        return hit[1]
    names = ch.Dbs(prefix)
    tables = db.query(prefix, "SELECT database, name FROM system.tables WHERE database IN {dbs:Array(String)} "
                              "ORDER BY database, name", {"dbs": names.all()})
    out: dict[str, dict[str, bool]] = {}
    for role in ch.ROLES:
        access: dict[str, bool] = {}
        for t in tables:
            fq = f"{t['database']}.{t['name']}"
            res = run_readonly(prefix, role, f"SELECT * FROM {t['database']}.`{t['name']}` LIMIT 0", 1)
            if not res["ok"] and res["error"]["name"] == "UNREACHABLE":
                raise db.ChUnavailable(res["error"]["message"])
            access[fq] = bool(res["ok"])
        out[role] = access
    _ACCESS_CACHE[prefix] = (time.monotonic(), out)
    return out


@router.get("/schema")
def schema(ds: Ds) -> dict[str, Any]:
    """Databases, tables, columns, engines and row counts, with per-role visibility."""
    names = ds.names
    tables = db.query(ds.prefix, """
        SELECT database, name, engine, total_rows, total_bytes, sorting_key, comment
        FROM system.tables WHERE database IN {dbs:Array(String)} ORDER BY database, name""", {"dbs": names.all()})
    columns = db.query(ds.prefix, """
        SELECT database, table, name, type, comment, is_in_sorting_key
        FROM system.columns WHERE database IN {dbs:Array(String)} ORDER BY database, table, position""", {"dbs": names.all()})
    access = role_access(ds.prefix)
    by_table: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for c in columns:
        by_table.setdefault((c["database"], c["table"]), []).append(
            {"name": c["name"], "type": c["type"], "in_sorting_key": bool(c["is_in_sorting_key"])})
    logical = {names.raw: "raw", names.truth: "truth", names.blind: "blind", names.staging: "blind_staging", names.ops: "ops"}
    purpose = {"raw": "what happened", "truth": "ground truth (the funnel cannot read)", "blind": "what the funnel sees",
               "blind_staging": "blind copies the funnel may not read yet", "ops": "console audit log"}
    databases = []
    for database in names.all():
        tabs = []
        for t in tables:
            if t["database"] != database:
                continue
            fq = f"{database}.{t['name']}"
            tabs.append({
                "name": t["name"], "qualified": fq, "engine": t["engine"], "rows": t["total_rows"], "bytes": t["total_bytes"],
                "sorting_key": t["sorting_key"], "columns": by_table.get((database, t["name"]), []),
                "access": {role: access[role].get(fq, False) for role in ch.ROLES},
            })
        databases.append({"name": database, "logical": logical[database], "purpose": purpose[logical[database]], "tables": tabs})
    return {"dataset": ds.name, "prefix": ds.prefix, "roles": list(ch.ROLES),
            "users": {role: names.user(role) for role in ch.ROLES}, "databases": databases}


@router.get("/saved")
def saved(settings: Settings, ds: Ds) -> dict[str, Any]:
    """sql/queries/*.sql. The leading `--` comment block is the description. Literal database
    names are rewritten for the selected dataset with core.ch.qualify."""
    out = []
    directory = settings.sql_queries
    if directory.is_dir():
        for path in sorted(directory.glob("*.sql")):
            text = path.read_text(encoding="utf-8", errors="replace")
            head = []
            for line in text.splitlines():
                if line.startswith("--"):
                    head.append(line[2:].strip())
                elif line.strip():
                    break
            out.append({"name": path.stem, "file": f"sql/queries/{path.name}", "description": " ".join(h for h in head if h),
                        "sql": ch.qualify(text, ds.prefix), "placeholders": placeholders(text)})
    return {"dataset": ds.name, "queries": out}
