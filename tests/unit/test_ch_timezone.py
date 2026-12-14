"""Timestamps mean UTC on every path to and from ClickHouse, whatever the host's time zone.

Regression for the 2026-12-01 failures on a host in a non-UTC zone: the driver wrote a naive
datetime as host-local time but bound the same value as a query parameter in server time (UTC), so a
row planted at T could not be found or deleted by `created = T`, and `write_flags` stamped flags
hours in the future. These tests switch the process to a non-UTC zone and write then read by
timestamp. See core/ch.py, "Time".
"""

from __future__ import annotations

import os
import time
import uuid
from datetime import UTC, datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from console.api import db
from core import ch
from funnel import common

NON_UTC = "Europe/Athens"  # UTC+2 in winter, UTC+3 in summer: never zero
T = datetime(2026, 11, 10, 12, 0, 0, tzinfo=UTC)


@pytest.fixture()
def non_utc_host(monkeypatch: pytest.MonkeyPatch):
    """Run the test with the process in a non-UTC local zone (restored afterwards)."""
    monkeypatch.setenv("TZ", NON_UTC)
    time.tzset()
    try:
        assert datetime(2026, 11, 10, 12).astimezone().utcoffset() != timedelta(0), "TZ switch did not take effect"
        yield
    finally:
        monkeypatch.undo()
        time.tzset()


def _admin_query(sql: str, parameters: dict | None = None) -> list[tuple]:
    try:
        c = ch.client("admin")
    except RuntimeError as exc:  # console jobs that need no admin run without its password
        pytest.skip(f"ClickHouse admin account not available in this environment ({str(exc)[:60]})")
    try:
        return c.query(sql, parameters=parameters or {}).result_rows
    finally:
        c.close()


@pytest.mark.clickhouse
def test_aware_and_naive_utc_values_land_on_the_same_instant_and_are_found_by_timestamp(ch_dataset, non_utc_host):
    """Insert T as an aware value and as the naive UTC value the driver hands back on read; both
    must be stored as 12:00 UTC and both must be found (and deleted) by `created = T`."""
    names = ch_dataset
    blind_set = f"tz_{uuid.uuid4().hex[:8]}"
    naive_utc = T.replace(tzinfo=None)  # what a read of a DateTime column returns
    c = ch.client("admin", names.prefix)
    try:
        rows = [[uuid.uuid4(), blind_set, 0, "both", "hacking", 0.5, False, "{}", [], "j", "v", 0.0, value]
                for value in (T, naive_utc)]
        c.insert(f"{names.blind}.flags", rows, column_names=list(common.FLAG_COLUMNS))
        stored = c.query(f"SELECT toString(created) FROM {names.blind}.flags WHERE blind_set = %(b)s",
                         parameters={"b": blind_set}).result_rows
        assert sorted(r[0] for r in stored) == ["2026-11-10 12:00:00.000"] * 2
        for param in (T, naive_utc, T.astimezone(timezone(timedelta(hours=-5)))):
            n = c.query(f"SELECT count() FROM {names.blind}.flags WHERE blind_set = %(b)s AND created = %(c)s",
                        parameters={"b": blind_set, "c": param}).result_rows[0][0]
            assert n == 2, f"lookup by {param!r} found {n} of 2"
        # The exact pattern the metrics tests use to clean up planted rows.
        c.command(f"ALTER TABLE {names.blind}.flags DELETE WHERE blind_set = %(b)s AND created = %(c)s",
                  parameters={"b": blind_set, "c": T}, settings={"mutations_sync": 2})
        left = c.query(f"SELECT count() FROM {names.blind}.flags WHERE blind_set = %(b)s",
                       parameters={"b": blind_set}).result_rows[0][0]
        assert left == 0
    finally:
        c.close()


@pytest.mark.clickhouse
def test_write_flags_stamps_the_current_utc_instant(ch_dataset, non_utc_host):
    """`write_flags` (product code) must stamp `created` with now, not now shifted by the host offset."""
    names = ch_dataset
    blind_set = f"tz_{uuid.uuid4().hex[:8]}"
    c = ch.client("admin", names.prefix)
    try:
        row = common.FlagRow(blind_id=str(uuid.uuid4()), blind_set=blind_set, tier=0, view="both", lane="hacking",
                             score=0.5, flagged=False, rationale="{}", cited_seqs=[], judge="j", prompt_version="v")
        assert common.write_flags(c, names, [row]).inserted == 1
        skew = c.query(f"SELECT dateDiff('second', created, now64(3)) FROM {names.blind}.flags WHERE blind_set = %(b)s",
                       parameters={"b": blind_set}).result_rows[0][0]
        assert abs(skew) < 120, f"created is {skew} s away from the server's now"
    finally:
        c.close()


@pytest.mark.clickhouse
def test_the_local_server_runs_in_utc():
    assert _admin_query("SELECT timezone()")[0][0] in ch.SERVER_TIMEZONES


def test_a_server_not_in_utc_is_refused():
    closed = []
    fake = SimpleNamespace(server_tz="Europe/Athens", close=lambda: closed.append(True))
    with pytest.raises(ch.ServerTimezoneError):
        ch.check_server_timezone(fake)  # type: ignore[arg-type]
    assert closed == [True]
    ch.check_server_timezone(SimpleNamespace(server_tz="UTC", close=lambda: None))  # type: ignore[arg-type]


def test_console_json_states_aware_values_in_utc(non_utc_host):
    eastern = T.astimezone(timezone(timedelta(hours=-5)))
    assert db.jsonable(eastern) == db.jsonable(T) == db.jsonable(T.replace(tzinfo=None)) == "2026-11-10T12:00:00.000Z"
    assert os.environ["TZ"] == NON_UTC
