"""Follow-up FB on the Budget page (QC R-D-02, R-D-05).

* An earlier rung adds to the ladder only the base estimate of its planned runs not yet ingested;
  a rung whose runs are all in adds nothing (its measured spend is already in the pooled spend).
* With nothing spent (the live dataset today) the ladder is exactly QUESTIONS.md Q-14: r3 over by
  $6.89, r5 by $3.89, r10 by $23.48, and the launch check refuses v1 (over $2.33) and v2-r1 ($4.20).
* The launch-check caption says what `scripts/budget_check.py` reads (pooled version names).
"""

from __future__ import annotations

import pytest

from console.api.routers import budget as budget_router
from core import paths


def test_remaining_estimate_counts_only_planned_runs_not_yet_in():
    check = {"models": [{"model": "a", "runs": 10, "per_run_usd": 0.5}, {"model": "b", "runs": 4, "per_run_usd": 2.0}]}
    assert budget_router.remaining_estimate(check, {}) == pytest.approx(13.0)  # nothing in: the whole base estimate
    assert budget_router.remaining_estimate(check, {"a": 4, "b": 1}) == pytest.approx(3.0 + 6.0)
    assert budget_router.remaining_estimate(check, {"a": 10, "b": 4}) == 0.0  # run in full: nothing
    assert budget_router.remaining_estimate(check, {"a": 12, "b": 9, "c": 3}) == 0.0  # extra runs never go negative


@pytest.mark.clickhouse
def test_with_nothing_spent_the_ladder_is_q14_exactly(live):
    client, _root, _names = live
    b = client.get("/api/budget", params={"dataset": "live"}).json()
    ladder = {row["version"]: row for row in b["ladder"]}
    over = {r["name"]: r["over_by_usd"] for r in b["decision"]["ladder_over"]}
    assert over == pytest.approx({"v2-r3": 6.8933, "v2-r5": 3.8894, "v2-r10": 23.4784}, abs=5e-4)
    assert ladder["v2-r3"]["cumulative_estimate_with_margin_usd"] == pytest.approx(96.8933, abs=5e-4)
    assert ladder["v2-r5"]["cumulative_estimate_with_margin_usd"] == pytest.approx(153.8894, abs=5e-4)
    assert ladder["v2-r10"]["cumulative_estimate_with_margin_usd"] == pytest.approx(313.4784, abs=5e-4)
    refusals = {r["name"]: r["over_by_usd"] for r in b["decision"]["budget_refusals"]}
    assert refusals == pytest.approx({"v1": 2.3326, "v2-r1": 4.1976}, abs=5e-4)
    # nothing ingested: each earlier rung adds its whole base estimate
    checks = {e["name"]: e["check"] for e in b["checks"] if e["check"]}
    for row in b["ladder"]:
        assert row["rung_remaining_estimate_usd"] == pytest.approx(checks[row["version"]]["estimate_usd"])


def test_the_launch_check_caption_says_what_the_script_reads():
    page = (paths.REPO_ROOT / "console" / "web" / "src" / "pages" / "Budget.tsx").read_text()
    assert "exact version name." not in page
    assert "pooled batch ids" in page and "every earlier rung" in page
