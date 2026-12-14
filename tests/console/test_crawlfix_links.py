"""Gate evidence links open the file they name (QC crawl, 2026-12-02: `../docs/...` was no page)."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from console.api import mddocs


def test_gate_links_point_at_the_file_route_and_leave_other_links_alone():
    html = mddocs.gate_links(mddocs.render_inline("[tests](../docs/evidence/v0_tests.txt), [a](../docs/a.md#part) and [site](https://example.com/x)"))
    assert 'href="/api/project/file?path=docs/evidence/v0_tests.txt" target="_blank" rel="noopener"' in html
    assert 'href="/api/project/file?path=docs/a.md" target="_blank"' in html
    assert 'href="https://example.com/x"' in html and "../" not in html


def test_parsed_gate_items_carry_the_rewritten_links():
    gate = mddocs.parse_gate("v0", b"# v0\n\n## Checklist\n\n- [x] Tests pass  evidence: [log](../docs/evidence/v0_tests.txt)\n")
    assert gate["items"][0]["evidence_html"].startswith('<a href="/api/project/file?path=docs/evidence/v0_tests.txt"')
    assert gate["items"][0]["evidence"] == "[log](../docs/evidence/v0_tests.txt)"  # the file's own text is untouched


def test_file_route_serves_text_records_under_docs_and_gates(offline_client: TestClient, project_copy: Path):
    (project_copy / "docs" / "evidence").mkdir(parents=True, exist_ok=True)
    (project_copy / "docs" / "evidence" / "note.txt").write_text("84 passed\n", encoding="utf-8")
    res = offline_client.get("/api/project/file", params={"path": "docs/evidence/note.txt"})
    assert res.status_code == 200 and res.text == "84 passed\n"
    assert res.headers["content-type"].startswith("text/plain")
    assert offline_client.get("/api/project/file", params={"path": "docs/STATE.md"}).status_code == 200
    assert offline_client.get("/api/project/file", params={"path": "gates/v0.md"}).status_code == 200


@pytest.mark.parametrize("path", [
    ".env", "docs/../.env", "../outside.txt", "/etc/passwd", "configs/budget.yaml", "KICKOFF.md", "docs/missing.md",
    "docs/.hidden.md", "docs/picture.png", "docs", "",
])
def test_file_route_refuses_everything_else(offline_client: TestClient, project_copy: Path, path: str):
    (project_copy / ".env").write_text("SECRET=1\n", encoding="utf-8")
    (project_copy / "docs" / ".hidden.md").write_text("x", encoding="utf-8")
    (project_copy / "docs" / "picture.png").write_bytes(b"\x89PNG")
    res = offline_client.get("/api/project/file", params={"path": path})
    assert res.status_code in (404, 422) and "SECRET" not in res.text


def test_file_route_does_not_follow_a_link_out_of_docs(offline_client: TestClient, project_copy: Path):
    (project_copy / ".env").write_text("SECRET=1\n", encoding="utf-8")
    (project_copy / "docs" / "leak.txt").symlink_to(project_copy / ".env")
    res = offline_client.get("/api/project/file", params={"path": "docs/leak.txt"})
    assert res.status_code == 404 and "SECRET" not in res.text


# ------------------------------------------------------------------ page wiring (source checks)

SRC = Path(__file__).resolve().parents[2] / "console" / "web" / "src"


def _src(*parts: str) -> str:
    return SRC.joinpath(*parts).read_text(encoding="utf-8")


def test_ask_links_carry_a_batch_and_a_question_and_never_send():
    cta, run, analysis, ask = _src("pages", "run", "Cta.tsx"), _src("pages", "RunDetail.tsx"), _src("pages", "Analysis.tsx"), _src("pages", "Ask.tsx")
    assert '<Link to="/ask" params={ask} data-next-ask="">' in cta and "q: askQuestion(askVersion" in cta
    assert 'data-ask-about="run"' in run and "q: `What happened in run ${run.run_id}" in run and "v: run.version, q:" in run
    assert 'data-ask-about="rates"' in analysis and "v: versions.length === 1 ? versions[0] : null" in analysis
    # Ask puts ?q= in the box and drops it from the address; only the Ask button sends
    assert "setInput(prefill);" in ask and "setParams({ q: null, c: null, pin: null });" in ask


def test_a_run_page_sets_the_top_bar_batch_to_its_own():
    assert 'if (ownVersion && new URLSearchParams(window.location.search).get("v") !== ownVersion) setParams({ v: ownVersion });' in _src("pages", "RunDetail.tsx")


def test_overview_and_budget_count_the_same_ceilings():
    overview = _src("pages", "Overview.tsx")
    assert 'line.key !== "v2-frontier"' not in overview and "return budget.lines.map((line) => {" in overview
    assert "{idle.length} of {rows.length} ceilings with no spend yet" in _src("charts", "index.tsx")


def test_scoring_is_not_offered_on_synthetic_data():
    pressure = _src("pages", "Pressure.tsx")
    off = pressure.index('if (dataset !== "live") {')
    assert off < pressure.index("data-pressure-score") and "data-pressure-off" in pressure
    assert "the demonstration data is synthetic" in pressure


def test_the_static_guide_is_called_page_guide():
    tour = _src("tour", "Tour.tsx")
    assert '<span className="tour-entry-long">Page guide</span>' in tour and 'title: "Page guide"' in tour
    assert "Explain this page</span>" not in tour and "Explain this page opens" not in _src("tour", "steps.ts")


def test_ask_spend_strip_waits_for_its_figures():
    ask = _src("pages", "Ask.tsx")
    assert '{totals ? usd(totals.today_usd) : "…"}' in ask and '{totals ? usd(totals.total_usd) : "…"}' in ask
