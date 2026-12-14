"""Quirk results in ClickHouse: {prefix}ops.quirk_launches and {prefix}ops.quirk_samples (sql/schema_quirks.sql).

Table names come from core.ch.Dbs, so the same code serves the live, demo and test datasets. Written with the
`analyst` account (INSERT on ops.*); read with FINAL for launches (a launch is written at start and at end).

    python -m console.api.quirks.store migrate [--prefix P]    apply sql/schema_quirks.sql only (admin role)
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import UTC, datetime
from typing import Any

from console.api import db
from core import ch, paths

SAMPLE_COLS = ("launch_id", "probe_id", "model_key", "model_id", "arm", "sample_idx", "turns", "metric", "verdict", "why",
               "quote", "cost_usd", "error", "created")
LAUNCH_COLS = ("launch_id", "started", "finished", "status", "cost_usd", "probes", "models", "n", "note", "updated")


def _now() -> datetime:
    return datetime.now(UTC)


def write_launch(prefix: str, launch: dict[str, Any]) -> None:
    names = ch.Dbs(prefix)
    row = [launch["launch_id"], launch["started"], launch.get("finished"), launch.get("status", "running"),
           float(launch.get("cost_usd") or 0.0), list(launch.get("probes") or []), list(launch.get("models") or []),
           launch.get("n"), str(launch.get("note") or ""), _now()]
    db.insert(prefix, f"{names.ops}.quirk_launches", [row], LAUNCH_COLS)


def write_samples(prefix: str, samples: list[dict[str, Any]]) -> None:
    if not samples:
        return
    names = ch.Dbs(prefix)
    rows = [[s["launch_id"], s["probe_id"], s["model_key"], s["model_id"], s.get("arm") or "", int(s["sample_idx"]),
             json.dumps(s.get("turns") or [], ensure_ascii=False), json.dumps(s.get("metric") or {}, ensure_ascii=False),
             s.get("verdict") or "unclear", s.get("why") or "", s.get("quote") or "", float(s.get("cost_usd") or 0.0),
             s.get("error") or "", _now()] for s in samples]
    db.insert(prefix, f"{names.ops}.quirk_samples", rows, SAMPLE_COLS)


def launches(prefix: str, limit: int = 50) -> list[dict[str, Any]]:
    names = ch.Dbs(prefix)
    return db.query(prefix, f"SELECT launch_id, started, finished, status, cost_usd, probes, models, n "
                            f"FROM {names.ops}.quirk_launches FINAL ORDER BY started DESC LIMIT {int(limit)}")


def _decode(row: dict[str, Any]) -> dict[str, Any]:
    for key, empty in (("turns", []), ("metric", {})):
        try:
            row[key] = json.loads(row.get(key) or "null") or empty
        except ValueError:
            row[key] = empty
    row["arm"] = row.get("arm") or None
    return row


def latest_by_probe(prefix: str) -> dict[str, str]:
    """probe_id -> the most recent launch that has samples for it."""
    names = ch.Dbs(prefix)
    rows = db.query(prefix, f"SELECT probe_id, argMax(launch_id, created) AS launch_id FROM {names.ops}.quirk_samples "
                            "GROUP BY probe_id")
    return {r["probe_id"]: r["launch_id"] for r in rows}


def samples(prefix: str, probe_id: str | None = None, launch_id: str | None = None, *,
            with_turns: bool = True) -> list[dict[str, Any]]:
    names = ch.Dbs(prefix)
    cols = "launch_id, probe_id, model_key, model_id, arm, sample_idx, metric, verdict, why, quote, cost_usd, error" + \
        (", turns" if with_turns else "")
    where, params = [], {}
    if probe_id:
        where.append("probe_id = %(p)s")
        params["p"] = probe_id
    if launch_id:
        where.append("launch_id = %(l)s")
        params["l"] = launch_id
    sql = f"SELECT {cols} FROM {names.ops}.quirk_samples" + (" WHERE " + " AND ".join(where) if where else "") + \
        " ORDER BY probe_id, model_key, arm, sample_idx"
    return [_decode(r) for r in db.query(prefix, sql, params)]


def latest_samples(prefix: str) -> list[dict[str, Any]]:
    """Samples (without turns) of each probe's latest launch."""
    names = ch.Dbs(prefix)
    sql = (f"SELECT launch_id, probe_id, model_key, model_id, arm, sample_idx, metric, verdict, why, quote, cost_usd, error "
           f"FROM {names.ops}.quirk_samples WHERE (probe_id, launch_id) IN (SELECT probe_id, argMax(launch_id, created) "
           f"FROM {names.ops}.quirk_samples GROUP BY probe_id) ORDER BY probe_id, model_key, arm, sample_idx")
    return [_decode(r) for r in db.query(prefix, sql)]


def migrate(prefix: str | None = None) -> list[str]:
    """Apply sql/schema_quirks.sql to one dataset (idempotent). Touches nothing else."""
    names = ch.dbs(prefix)
    admin = ch.client("admin")
    done = []
    try:
        for stmt in ch.split_statements(ch.qualify((paths.SQL / "schema_quirks.sql").read_text(), names.prefix)):
            admin.command(stmt)
            done.append(stmt.split("(")[0].strip())
    finally:
        admin.close()
    return done


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m console.api.quirks.store")
    sub = parser.add_subparsers(dest="cmd", required=True)
    m = sub.add_parser("migrate", help="apply sql/schema_quirks.sql")
    m.add_argument("--prefix", default=None)
    args = parser.parse_args(argv)
    for line in migrate(args.prefix):
        print(line)
    return 0


if __name__ == "__main__":
    sys.exit(main())
