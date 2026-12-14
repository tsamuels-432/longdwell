"""Last fixer wave W3: what the Workflow page's forms accept (QC FF-05, F-21, A-20, A-15).

These checks were written for a copy-and-paste helper (the console could not write a sign-off, a rung
approval or an answer); since the decision of 2026-12-01 the same checks guard the forms that write
those lines through the API. Before "Save" is offered they refuse what the file's readers would
refuse: a rung approval row is read by `scripts.budget_check.parse_rung_approvals`, `is_owner_name`
and `is_iso_date`. The validators live in `pages/Workflow.tsx` between `paste-check:begin` and
`paste-check:end` (plain TypeScript); this test runs that block under Node's type stripping and
compares it with the Python originals, case by case. It skips when no such Node is on PATH.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess

import pytest

from core import paths
from scripts import budget_check

WEB = paths.REPO_ROOT / "console" / "web"
WORKFLOW = WEB / "src" / "pages" / "Workflow.tsx"

NAMES = [
    "Alex", "Ed", "Li", "Bo", "Alex Example", "Zoë Ångström", "O'Neil", "Anne-Marie", "J", "x", "?", "-", "", "  ",
    "TBD", "tbd.", "pending", "Pending", "approved", "yes", "n/a", "N/A", "owner?", "name", "human",
    "Claude", "claude", "Claude agent", "Alex (via claude)", "the agent", "agent", "Agents", "assistant", "bot",
    "Bot Builder", "session s-12", "s-12", "console", "CI", "ci pipeline", "Alex CI", "script", "Model T",
    "[owner]", "<name>", "{name}", "(Alex)", "not approved", "Not yet", "no", "No way", "Nobody", "Notley",
    "Alex | agent", "Alex Smith Jr.", "Alex2", "12", "T3d", "Søren", "李雷",
]
DATES = [
    "2026-12-01", "2026-02-29", "2028-02-29", "2026-13-01", "2026-00-10", "2026-04-31", "0000-01-01", "0001-01-01",
    "9999-12-31", "2026-1-01", "26-12-01", "tomorrow", "", "2026/12/01", "2026-12-01T00:00", "\uff12\uff10\uff12\uff16-12-01",
    "2026-12-01 ", " 2026-12-01",
]


def _node() -> str | None:
    node = shutil.which("node")
    if not node:
        return None
    probe = subprocess.run([node, "--input-type=module-typescript", "-e", "const x: number = 1; console.log(x)"],
                           capture_output=True, text=True, timeout=30)
    return node if probe.returncode == 0 and probe.stdout.strip() == "1" else None


def _block() -> str:
    source = WORKFLOW.read_text()
    m = re.search(r"// paste-check:begin.*?\n(.*?)// paste-check:end", source, re.S)
    assert m, "the paste-check block markers are missing from Workflow.tsx"
    block = m.group(1)
    assert "import " not in block and "</" not in block  # plain TypeScript: no imports, no JSX
    return block


def _run(tmp_path, cases: dict) -> dict:
    node = _node()
    if not node:
        pytest.skip("no Node with TypeScript type stripping on PATH (Node >= 22.18 / 23.6)")
    script = tmp_path / "paste_check.ts"
    script.write_text(_block() + """
const cases = JSON.parse(process.argv[2] ?? "{}");
const out: Record<string, (string | null)[]> = {
  names: cases.names.map((v: string) => ownerNameProblem(v)),
  dates: cases.dates.map((v: string) => isoDateProblem(v)),
  estimates: cases.estimates.map((v: string) => estimateProblem(v)),
  cells: cases.cells.map((v: string) => tableCellProblem(v)),
  plain: cases.plain.map((v: string) => plainLineProblem(v)),
  answers: cases.answers.map((v: string) => answerProblem(v)),
  notAName: [...NOT_A_NAME].sort(),
  notAPerson: [...NOT_A_PERSON].sort(),
};
console.log(JSON.stringify(out));
""")
    result = subprocess.run([node, str(script), json.dumps(cases)], capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stderr[-3000:]
    return json.loads(result.stdout)


@pytest.fixture(scope="module")
def checked(tmp_path_factory):
    cases = {
        "names": NAMES, "dates": DATES,
        "estimates": ["$68.40", "$90", "$0.00", "68.40", "$68.4", "$68.401", "$ 68", "about $70", "$1,000", ""],
        "cells": ["Alex", "Alex | agent", "Alex \uff5c x", "a\u2502b", "plain"],
        "plain": ["one line", "two\nlines", "tab\there", "zero\u200bwidth", "ls\u2028sep", "nel\u0085x", "café"],
        "answers": ["v4 only", "yes (owner, 2026-12-01)", "fine (Owner , today)", "# heading", "status: answered",
                    "use `reasoning`", "a | b"],
    }
    return cases, _run(tmp_path_factory.mktemp("w3"), cases)


def test_the_name_rule_is_budget_checks_own(checked):
    cases, out = checked
    assert out["notAName"] == sorted(budget_check.NOT_A_NAME)
    assert out["notAPerson"] == sorted(budget_check.NOT_A_PERSON)
    disagree = [(n, budget_check.is_owner_name(n), js) for n, js in zip(cases["names"], out["names"], strict=True)
                if budget_check.is_owner_name(n) != (js is None)]
    assert not disagree, disagree


def test_the_date_rule_is_budget_checks_own(checked):
    cases, out = checked
    disagree = [(d, budget_check.is_iso_date(d), js) for d, js in zip(cases["dates"], out["dates"], strict=True)
                if budget_check.is_iso_date(d) != (js is None)]
    assert not disagree, disagree


def test_the_reported_case_is_refused(checked):
    """FF-05's repro: name `Claude | agent`, date `tomorrow`, estimate `$68.40`."""
    cases, out = checked
    assert out["names"][cases["names"].index("Claude agent")] is not None
    assert out["cells"][cases["cells"].index("Alex | agent")] is not None
    assert out["dates"][cases["dates"].index("tomorrow")] is not None
    assert out["estimates"][cases["estimates"].index("$68.40")] is None
    assert out["estimates"][cases["estimates"].index("about $70")] is not None


def test_cells_lines_and_answers(checked):
    cases, out = checked
    assert [p is None for p in out["cells"]] == [True, False, False, False, True]
    assert [p is None for p in out["plain"]] == [True, False, False, False, False, False, True]
    ok = dict(zip(cases["answers"], [p is None for p in out["answers"]], strict=True))
    assert ok["v4 only"] and ok["use `reasoning`"] and ok["a | b"]
    assert not ok["yes (owner, 2026-12-01)"] and not ok["fine (Owner , today)"]
    assert not ok["# heading"] and not ok["status: answered"]


def test_a_composed_rung_row_parses_back(checked):
    """A row built from accepted values is read by parse_rung_approvals exactly as typed."""
    gate = ("## Rung approvals (owner fills one row)\n\n| Rung | Cumulative ceiling | Estimate at approval | Approved by | Date |\n"
            "|---|---|---|---|---|\n| r3 | $90 | $68.40 | Alex Example | 2026-12-01 |\n")
    row = budget_check.parse_rung_approvals(gate)["r3"]
    assert row["approved by"] == "Alex Example" and row["date"] == "2026-12-01" and row["estimate at approval"] == "$68.40"
    assert budget_check.approval_problem("v2-r3", gate) is None


def test_save_is_held_back_until_valid():
    """The forms that write a sign-off, a rung approval or an answer (they replaced the copy-and-paste
    helper when those writes came back to the console) do not submit while a field is missing or invalid."""
    source = WORKFLOW.read_text()
    form = source[source.index("function LineForm"):source.index("// ---------------------------------------------------------------------------------------- gates")]
    assert "aria-disabled={blocked || busy || undefined}" in form and "if (blocked || busy) return;" in form
    # one POST per submit: a ref-guarded write (a double click sends one request)
    assert "aria-invalid" in form and "useOnceWrite" in form and "inFlight.current" in source and "useProjectWrite" in source
    assert "function OwnerLine" not in source and "Line to paste" not in source
    # the rung fields carry budget_check's rules
    assert "check: all(tableCellProblem, ownerNameProblem)" in source
    assert "check: all(tableCellProblem, recentDateProblem)" in source
    assert "check: all(tableCellProblem, estimateProblem)" in source
    assert "check: all(filledProblem, answerProblem, answerPlaceholderProblem)" in source
    # every write names the file it read
    assert source.count("expected_sha: gate.sha256") >= 3 and "extra={{ expected_sha: sha }}" in source


def test_copy_edits_names_and_headings():
    source = WORKFLOW.read_text()
    # F-21: singular and plural
    assert '${open === 1 ? "item is" : "items are"} unticked' in source
    assert "items are unticked`" not in source
    # A-20: every form button names what it is for
    assert 'aria-label={`${helper ? "Hide the answer form" : "Answer"} for ${q.id}`}' in source
    assert 'for rung ${rung.rung}`}' in source
    # A-15: a question title is an H2 under the page's H1
    assert '<h2 className="question-title">' in source and '<h3 className="question-title">' not in source
    # plain words: the page speaks to the person using it
    assert not re.search(r"owner only|only the owner|by the owner|the owner's|unauthenticated", source, re.I)
