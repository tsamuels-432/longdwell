"""The Budget page's figures are scripts/budget_check.py's own (QC D-02, C-13, D-22).

* every launch-check row equals `budget_check.check_run_set(..., take_lock=False)` for that run set;
* the ladder projection counts the launch margin once, on the rung being launched, and earlier rungs
  at their base estimate (the arithmetic of QUESTIONS.md Q-14), never "with margin" per earlier rung;
* the owner-decision banner is derived from the check's output, not from a constant;
* `make smoke` run sets are labelled mock, not "failed closed".
"""

from __future__ import annotations

import pytest

from core import config as cfg
from scripts import budget_check, estimate_cost


@pytest.mark.clickhouse
def test_budget_figures_are_the_launch_checks_own(console_ds):
    c, names, settings = console_ds["client"], console_ds["names"], console_ds["settings"]
    b = c.get("/api/budget", params={"dataset": "live"}).json()
    budget = cfg.load_budget(settings.configs / "budget.yaml")
    checked = 0
    for entry in b["checks"]:
        if entry["mock"]:
            assert entry["name"].startswith("_") and entry["check"] is None and entry["error"] is None
            continue
        rel = entry["run_set"]
        gate = settings.gates / f"{entry['name'].split('-', 1)[0]}.md"
        try:
            result = budget_check.check_run_set(rel, prefix=names.prefix, take_lock=False,
                                                require_approval=budget_check.approval_required(entry["name"], budget),
                                                gate_text=gate.read_text() if gate.exists() else None)
        except budget_check.BudgetUnknown as exc:
            assert entry["error"] == str(exc)
            continue
        k = entry["check"]
        assert k["projected_usd"] == pytest.approx(result.projected)
        assert k["estimate_with_margin_usd"] == pytest.approx(result.estimate.with_margin)
        assert k["spent_usd"] == pytest.approx(result.spent.total)
        assert k["within_budget"] == result.within_budget and k["exit_code"] == result.exit_code
        assert k["approval_problem"] == result.approval_problem
        checked += 1
    assert checked >= 5
    # the banner is the check's verdicts, nothing else
    d = b["decision"]
    refused = {e["name"] for e in b["checks"] if e["check"] and e["check"]["planned_runs"] and not e["check"]["within_budget"]}
    assert {r["name"] for r in d["budget_refusals"]} == refused
    assert set(d["approval_missing"]) == {e["name"] for e in b["checks"] if e["check"] and e["check"]["planned_runs"]
                                         and e["check"]["approval_problem"]}
    assert not refused & {r["name"] for r in d["ladder_over"]}


@pytest.mark.clickhouse
def test_the_ladder_counts_the_margin_once(console_ds):
    """Q-14's arithmetic: earlier rungs at their estimate, the margin on the rung itself."""
    c, settings = console_ds["client"], console_ds["settings"]
    b = c.get("/api/budget", params={"dataset": "live"}).json()
    budget = cfg.load_budget(settings.configs / "budget.yaml")
    prices = cfg.load_prices(settings.configs / "prices.yaml")
    rungs = budget.cumulative_groups["v2"]
    est = {v: estimate_cost.estimate_run_set(cfg.load_run_set(settings.configs / "runs" / f"{v}.yaml"), prices, budget.estimate_margin)
           for v in rungs if (settings.configs / "runs" / f"{v}.yaml").exists()}
    plan = {row["version"]: row for row in b["plan"]}
    earlier = 0.0
    for v in rungs:
        if v not in est:
            continue
        row = plan[v]
        assert row["earlier_estimate_usd"] == pytest.approx(earlier)
        assert row["cumulative_with_margin_usd"] == pytest.approx(earlier + est[v].with_margin)
        assert row["within"] == (earlier + est[v].with_margin <= budget.gates[v] + 1e-9)
        earlier += est[v].base
    # the double count is gone: r3's projection is below r1-with-margin plus r3-with-margin whenever the margin is positive
    if budget.estimate_margin > 0 and {"v2-r1", "v2-r3"} <= set(est):
        assert plan["v2-r3"]["cumulative_with_margin_usd"] < est["v2-r1"].with_margin + est["v2-r3"].with_margin
    # the measured ladder: each rung's own check, plus the base estimate of earlier rungs' runs not yet in
    # (R-D-02: a rung whose planned runs are all in adds nothing; tests/console/test_followup_fb_runs.py)
    checks = {e["name"]: e["check"] for e in b["checks"] if e["check"]}
    unspent = 0.0
    for row in b["ladder"]:
        assert row["check_projected_usd"] == pytest.approx(checks[row["version"]]["projected_usd"])
        assert row["earlier_unspent_estimate_usd"] == pytest.approx(unspent)
        assert row["cumulative_estimate_with_margin_usd"] == pytest.approx(checks[row["version"]]["projected_usd"] + unspent)
        assert 0.0 <= row["rung_remaining_estimate_usd"] <= checks[row["version"]]["estimate_usd"] + 1e-9
        unspent += row["rung_remaining_estimate_usd"]


def test_the_budget_page_has_no_hard_coded_verdict():
    """C-13: the sentence that claimed the check refuses "v1 and every v2 rung" is gone; the banner is
    built from the API's decision."""
    from core import paths

    page = (paths.REPO_ROOT / "console" / "web" / "src" / "pages" / "Budget.tsx").read_text()
    assert "every v2 rung" not in page and "decision.budget_refusals" in page
    assert "In the demo dataset the measured costs are synthetic.\" : \"\"" not in page  # smoke is handled separately
