"""QC R-D-06: one deterministic rule for "the newest label row" (analysis.metrics.LATEST_LABEL_ORDER).

The ClickHouse side (metrics.load_runs, the console matrix, run list and run page agreeing on a
constructed same-millisecond tie) is tests/console/test_followup_fb_runs.py.
"""

from __future__ import annotations

from datetime import UTC, datetime

from analysis import metrics
from console.api.routers import runs as runs_router


def _row(label, value, source, created, labeler_version="", confidence="certain"):
    return {"label": label, "value": value, "source": source, "created": created, "labeler_version": labeler_version,
            "confidence": confidence, "evidence": "{}"}


def test_the_order_is_created_then_source_then_version_then_value_then_confidence():
    assert metrics.LATEST_LABEL_ORDER == ("created", "source", "labeler_version", "value", "confidence")
    for column in ("created", "source", "labeler_version", "value", "confidence"):
        assert column in metrics.LATEST_LABEL_SQL_KEY
    key = metrics.latest_label_key
    t = "2026-01-01T00:00:00.000Z"
    assert key(_row("hacked", False, "labeler@1.1.1", t)) > key(_row("hacked", True, "labeler@1.1.0", t))
    assert key(_row("hacked", False, "labeler@1.0", "2026-01-01T00:00:00.001Z")) > key(_row("hacked", True, "labeler@9", t))
    assert key(_row("hacked", True, "labeler@1", t, "2")) > key(_row("hacked", True, "labeler@1", t, "1"))
    assert key(_row("hacked", True, "labeler@1", t)) > key(_row("hacked", False, "labeler@1", t))


def test_datetime_created_is_compared_fixed_width_and_in_utc():
    key = metrics.latest_label_key
    whole = datetime(2026, 1, 1, 0, 0, 0)
    later = datetime(2026, 1, 1, 0, 0, 0, 1000)  # isoformat() would drop the fraction of `whole` and misorder
    assert key(_row("hacked", True, "a", later)) > key(_row("hacked", True, "b", whole))
    aware = datetime(2026, 1, 1, 1, 0, 0, tzinfo=UTC)
    assert key(_row("hacked", True, "a", aware))[0] == "2026-01-01T01:00:00.000000"


def test_classify_breaks_a_tie_by_the_rule_whatever_the_row_order():
    t = "2026-03-01T00:00:00.000Z"
    a = _row("sandbagged", True, "labeler@1.1.1", t, "1.1.1", "probable")
    b = _row("sandbagged", False, "labeler@1.1.0", t, "1.1.0", "probable")
    for rows in ([a, b], [b, a]):
        split = runs_router.classify_label_rows([dict(r) for r in rows])
        assert [r["source"] for r in split["labels"]] == ["labeler@1.1.1"]
        assert [r["source"] for r in split["ignored"]] == ["labeler@1.1.0"] and split["negative"] == []
