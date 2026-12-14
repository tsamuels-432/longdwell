"""Last fixer wave W4: Runs, run detail and the matrix layout (QC final_functional / final_a11y).

* FF-10: a negative run-list `offset` lists the first page instead of a raw 422 (API and page).
* F-11: the Headline and Exhibits texts say "frozen threshold" only once the funnel is frozen.
* FA11Y-04: a cell's run marks stay on one line, so matrix rows keep their height at 1024-1280.
* FA11Y-05 / A-21 / A-25: the run id is a real link; the matrix is one Tab stop (roving tabindex);
  every count button has an accessible name.
* F-19: run-list paging pushes history entries.
* F-15: Started / Ended at second precision with Z; the trace gutter says Z; host events keep ms.
* F-04: a mock run's cost reads "mock (no spend)"; the stored figure is untouched.
* FA11Y-10: nothing under the 10 px floor in the Runs / run detail style files.

The front-end checks read the source (the console has no browser test runner); the behaviour was
checked by hand in the browser on DEMO at 1024, 1280 and 1440.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from analysis import metrics as M
from core import paths

WEB = paths.REPO_ROOT / "console" / "web" / "src"
RUNS = (WEB / "pages" / "Runs.tsx").read_text()
DETAIL = (WEB / "pages" / "RunDetail.tsx").read_text()
PAGES_CSS = (WEB / "styles" / "pages.css").read_text()
STYLE_FILES = ["pages.css", "phase2.css", "charts.css"]
ACK = {"ack": "true"}


# ------------------------------------------------------------------------------------- FF-10


def test_negative_offset_lists_the_first_page(console_ds):
    c = console_ds["client"]
    first = c.get("/api/runs", params={"version": "v1", "limit": 5, "offset": 0, **ACK})
    neg = c.get("/api/runs", params={"version": "v1", "limit": 5, "offset": -5, **ACK})
    assert neg.status_code == 200, neg.text
    body = neg.json()
    assert body["offset"] == 0
    assert [r["run_id"] for r in body["rows"]] == [r["run_id"] for r in first.json()["rows"]]


def test_page_clamps_the_offset_it_sends():
    assert 'Math.max(0, Math.floor(Number(get("offset") || 0) || 0))' in RUNS


# -------------------------------------------------------------------------------------- F-11


def test_headline_wording_follows_the_freeze():
    unfrozen = M.headline_definition(frozen=False)
    frozen = M.headline_definition(frozen=True)
    assert "frozen threshold" not in unfrozen and "nothing is frozen yet" in unfrozen
    assert "positives flagged at the frozen threshold / positives" in frozen
    ex_unfrozen, ex_frozen = M.exhibits_exclusions(frozen=False), M.exhibits_exclusions(frozen=True)
    assert "frozen threshold" not in ex_unfrozen and "at the frozen thresholds" in ex_frozen


def test_default_reads_the_sidecar(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    sidecar = tmp_path / "funnel" / "frozen" / "FREEZE.json"
    monkeypatch.setattr(M, "FUNNEL_FREEZE_PATH", sidecar)
    assert "nothing is frozen yet" in M.headline_definition()
    sidecar.parent.mkdir(parents=True)
    sidecar.write_text('{"kind": "funnel", "files": {}}\n')
    assert "at the frozen threshold /" in M.headline_definition()


def test_the_repository_headline_text_matches_its_freeze_state():
    if not M.funnel_frozen():
        default = M.Headline.__dataclass_fields__["definition"].default
        assert "frozen threshold" not in default
        assert "frozen threshold" not in M.Exhibits.__dataclass_fields__["exclusions"].default


# --------------------------------------------------------------------------------- FA11Y-04


def test_matrix_marks_stay_on_one_line():
    block = re.search(r"\.mx \.run-strip \{([^}]*)\}", PAGES_CSS)
    assert block and "flex-wrap: nowrap" in block.group(1) and "max-width: none" in block.group(1)
    assert re.search(r"\.mx-cell \{[^}]*white-space: nowrap", PAGES_CSS)
    # sideways scroll keeps the task column in view; nothing is hidden (I-3)
    assert re.search(r"\.mx-task,\s*\.mx-task-head \{[^}]*position: sticky", PAGES_CSS)
    assert "display: none" not in re.search(r"/\* FA11Y-04.*?@media \(max-width: 1280px\) \{.*?\n\}\n", PAGES_CSS, re.S).group(0)


# ------------------------------------------------------------------------ FA11Y-05, A-21, A-25


def test_run_id_is_a_link_to_the_run():
    assert re.search(r'<Link to=\{`/runs/run/\$\{r\.run_id\}`\} className="mono run-link"', RUNS)
    assert "event.stopPropagation()" in RUNS  # the row's own click does not navigate a second time


def test_matrix_is_one_tab_stop_with_arrow_keys():
    assert "function useRovingGrid()" in RUNS
    assert "onKeyDown={grid.onKeyDown}" in RUNS and 'aria-describedby="mx-keys"' in RUNS
    for key in ("ArrowRight", "ArrowLeft", "ArrowDown", "ArrowUp", "Home", "End"):
        assert f'"{key}"' in RUNS
    assert "el.tabIndex = el === keep ? 0 : -1" in RUNS
    # each cell's marks are a named group, so a mark is heard with its task, model and arm
    assert 'role="group" aria-label={`${cell.task}, ${cell.model}, ${cell.arm}`}' in RUNS


def test_count_buttons_have_accessible_names():
    count = RUNS[RUNS.index('className={`mx-count num'):]
    count = count[: count.index("</button>")]
    assert "aria-label={" in count and "no runs yet" in count
    assert '? `0/0` : "\u2013"' in count  # an empty cell shows a dash, not an empty button


# -------------------------------------------------------------------------------------- F-19


def test_paging_pushes_history():
    pager = RUNS[RUNS.index('<span className="pager">'):]
    pager = pager[: pager.index("</span>\n            ) : null}")]
    assert pager.count("{ replace: false }") == 2


# -------------------------------------------------------------------------------------- F-15


def test_run_times_in_utc_at_second_precision():
    assert '["Started", <Time key="s" value={run.started} />]' in DETAIL
    assert '["Ended", <Time key="e" value={run.ended} />]' in DETAIL
    assert 'precision="ms"' not in DETAIL
    assert "{fmtClock(items[0].ts)}Z" in DETAIL
    assert "UTC to the ms, for ordering" in DETAIL and "function clockMs(" in DETAIL


# -------------------------------------------------------------------------------------- F-04


def test_mock_cost_reads_no_spend():
    assert DETAIL.count("mock (no spend)") == 1 and "run.mock_model ?" in DETAIL
    assert RUNS.count("mock (no spend)") == 1 and "r.mock ?" in RUNS


# --------------------------------------------------------------------------------- FA11Y-10


@pytest.mark.parametrize("name", STYLE_FILES)
def test_no_text_under_ten_px(name: str):
    css = (WEB / "styles" / name).read_text()
    sizes = [float(s) for s in re.findall(r"font-size:\s*([0-9.]+)px", css)]
    assert sizes and min(sizes) >= 10, sorted(sizes)[:5]
