"""Shared fakes for the Spend tests: a fake OpenRouter (httpx.MockTransport), a fake ops table and a
fake clock. No test here touches the network or the live ops database."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx

from console.api import db

# An obviously fake key, built so no scanner mistakes it for a real one.
FAKE_KEY = "sk-or-v1-" + "0" * 64
MASKED_LABEL = FAKE_KEY[:12] + "..." + FAKE_KEY[-3:]  # what OpenRouter returns as `label`

KEY_DATA: dict[str, Any] = {
    "label": MASKED_LABEL, "is_management_key": False, "is_provisioning_key": False, "limit": 10,
    "limit_reset": "monthly", "limit_remaining": 9.5, "include_byok_in_limit": False, "usage": 0.5,
    "usage_daily": 0.1, "usage_weekly": 0.3, "usage_monthly": 0.5, "byok_usage": 0, "is_free_tier": False,
    "creator_user_id": "user_" + "a" * 27, "workspace_id": "w" * 36,
}
CREDITS_DATA: dict[str, Any] = {"total_credits": 100, "total_usage": 40.0}


class FakeOpenRouter:
    """Answers GET /api/v1/key and /api/v1/credits; records every request; anything else is a 404."""

    def __init__(self, key_status: int = 200, credits_status: int = 200, raise_exc: Exception | None = None,
                 key_body: Any = None) -> None:
        self.requests: list[httpx.Request] = []
        self.key_status = key_status
        self.credits_status = credits_status
        self.raise_exc = raise_exc
        self.key_body = key_body
        self.usage = KEY_DATA["usage"]
        self.credits_used = CREDITS_DATA["total_usage"]

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self.raise_exc is not None:
            raise self.raise_exc
        if request.method != "GET":
            return httpx.Response(405)
        if request.url.path == "/api/v1/key":
            if self.key_status != 200:
                # an error body that echoes the key: it must never reach a row, a response or a log
                return httpx.Response(self.key_status, json={"error": {"message": f"bad key {FAKE_KEY}", "code": self.key_status}})
            body = self.key_body if self.key_body is not None else {"data": {**KEY_DATA, "usage": self.usage,
                                                                               "limit_remaining": KEY_DATA["limit"] - self.usage}}
            return httpx.Response(200, json=body)
        if request.url.path == "/api/v1/credits":
            if self.credits_status != 200:
                return httpx.Response(self.credits_status, json={"error": {"message": "forbidden", "code": self.credits_status}})
            return httpx.Response(200, json={"data": {"total_credits": CREDITS_DATA["total_credits"], "total_usage": self.credits_used}})
        return httpx.Response(404)

    @property
    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handler)

    @property
    def paths(self) -> list[str]:
        return [r.url.path for r in self.requests]


class FakeClock:
    def __init__(self, start: datetime | None = None) -> None:
        self.t = start or datetime(2026, 12, 1, 12, 0, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.t

    def advance(self, seconds: float) -> None:
        self.t += timedelta(seconds=seconds)


class FakeOps:
    """Stands in for `db.query` / `db.insert` on ops.spend_snapshots, the way ClickHouse would answer."""

    def __init__(self) -> None:
        self.rows: list[dict[str, Any]] = []
        self.inserted_raw: list[list[Any]] = []
        self.fail: Exception | None = None

    def insert(self, prefix: str, table: str, rows, column_names, *, role: str = "analyst") -> None:
        assert table.endswith("ops.spend_snapshots"), table
        assert role == "analyst"
        if self.fail is not None:
            raise self.fail
        for row in rows:
            self.inserted_raw.append(list(row))
            self.rows.append(dict(zip(column_names, row, strict=True)))

    def query(self, prefix: str, sql: str, parameters=None, *, role: str = "analyst", settings=None):
        assert "spend_snapshots" in sql, sql
        if self.fail is not None:
            raise self.fail
        if "toUnixTimestamp64Milli" in sql:
            if not self.rows:
                return [{"n": 0, "ms": 0}]
            return [{"n": len(self.rows), "ms": int(max(r["fetched_at"] for r in self.rows).timestamp() * 1000)}]
        ordered = sorted(self.rows, key=lambda r: r["fetched_at"], reverse=True)
        # ClickHouse returns naive UTC datetimes; db.query makes them JSON-safe
        return [{k: db.jsonable(v.astimezone(UTC).replace(tzinfo=None) if isinstance(v, datetime) else v) for k, v in r.items()}
                for r in ordered]

    def dump(self) -> str:
        return json.dumps(self.rows, default=str) + json.dumps(self.inserted_raw, default=str)


def ledger_stub(total_runs: float = 0.2, funnel: float = 0.0, by_version: dict[str, float] | None = None):
    def ledger(settings) -> dict[str, Any]:
        bv = {"v0": total_runs} if by_version is None else by_version
        return {"dataset": "live", "source": "analysis.metrics.spend", "error": None, "total_usd": total_runs + funnel,
                "runs_usd": total_runs, "funnel_usd": funnel, "n_runs": 3, "by_version": bv}
    return ledger
