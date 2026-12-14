"""Last fixer wave W3: Jobs confirm step focus (FA11Y-02), the Budget decision's approval list (FF-06)
and the plan meters' semantics (A-19)."""

from __future__ import annotations

import re

from console.api.routers.budget import _decision
from core import paths

PAGES = paths.REPO_ROOT / "console" / "web" / "src" / "pages"


def _check(name: str, *, within: bool, approval: str | None, runs: int = 10) -> dict:
    return {"name": name, "error": None, "check": {
        "planned_runs": runs, "within_budget": within, "approval_problem": approval, "over_by_usd": 0.0 if within else 5.0,
        "projected_usd": 35.0, "ceiling_usd": 30.0, "models": []}}


def test_every_rung_without_an_approval_row_is_listed():
    """FF-06: v2-r1, refused on budget AND missing its row, was left out of "need the owner's row"."""
    checks = [
        _check("v1", within=True, approval=None),
        _check("v2-r1", within=False, approval="rung 'r1' is not approved"),
        _check("v2-r3", within=True, approval="rung 'r3' is not approved"),
        _check("v2-r5", within=True, approval="rung 'r5' is not approved"),
        _check("v2-r10", within=True, approval="rung 'r10' is not approved"),
        _check("v2-r9", within=True, approval="no row", runs=0),  # nothing planned: nothing to approve
        {"name": "v3", "error": "spend unknown", "check": None},
    ]
    d = _decision(checks, [], [])
    assert d["approval_missing"] == ["v2-r1", "v2-r3", "v2-r5", "v2-r10"]
    assert [r["name"] for r in d["budget_refusals"]] == ["v2-r1"]
    assert d["open"]


def test_the_decision_text_does_not_say_also():
    page = (PAGES / "Budget.tsx").read_text()
    assert "also {approval.length" not in page
    assert '"needs" : "need"} your approval row' in page  # researcher QC #13: the page addresses you


def test_plan_meters_are_a_list_and_not_tab_stops():
    page = (PAGES / "Budget.tsx").read_text()
    meters = page[page.index("function PlanMeters"):page.index("export default function Budget")]
    assert 'role="table"' not in meters and 'role="row"' not in meters
    assert 'role="list"' in meters and 'role="listitem"' in meters
    assert "tabIndex" not in meters
    assert 'className="sr-only"' in meters and 'className="plan-meter-track" aria-hidden="true"' in meters


def test_jobs_confirm_step_takes_and_returns_focus():
    page = (PAGES / "Jobs.tsx").read_text()
    row = page[page.index("function KindRow"):page.index("function LaunchPanel")]
    # focus moves to the confirm step's first action when it opens, and back to Run… on Cancel / Escape
    assert "if (confirming) confirmFirst.current?.focus();" in row
    assert "runButton.current?.focus();" in row and 'e.key === "Escape"' in row
    assert "onClick={cancelConfirm}" in row
    # the Run button keeps focus while confirming or busy: aria-disabled, not disabled
    assert "aria-disabled={busy || running || confirming || undefined}" in row
    assert not re.search(r"(?<!aria-)disabled=\{busy", row)
    # a labelled group (focus does the announcing, not role=alert); the warning describes the first action
    assert 'role="alert"' not in row and 'role="group"' in row and "aria-describedby={`${confirmId}-why`}" in row
