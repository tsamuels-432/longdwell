"""The Run page and the experiment-first rail (front end, read as text like the other shell tests)."""

from __future__ import annotations

import re
from pathlib import Path

SRC = Path(__file__).resolve().parents[2] / "console" / "web" / "src"


def _pages() -> list[tuple[str, str, str]]:
    registry = (SRC / "registry.tsx").read_text()
    return re.findall(r'\{ id: "([a-z]+)", path: "[^"]*", label: "[^"]+", group: "([^"]+)", hotkey: "([a-z])"', registry)


def test_run_agents_is_the_first_page_of_the_experiment_section():
    pages = _pages()
    assert pages[0] == ("run", "Experiment", "n")
    hotkeys = [key for _, _, key in pages]
    assert len(set(hotkeys)) == len(hotkeys)  # `g n` clashes with nothing


def test_the_rail_has_two_sections_and_nothing_was_removed():
    pages = _pages()
    groups = {group for _, group, _ in pages}
    assert groups == {"Experiment", "Setup & tools"}
    by_group = {g: [i for i, gg, _ in pages if gg == g] for g in groups}
    assert by_group["Experiment"] == ["run", "runs", "analysis", "pressure", "quirks", "curiosity", "review", "ask", "data", "overview", "workflow"]
    assert set(by_group["Setup & tools"]) == {"control", "config", "jobs", "integrity", "spend", "budget", "settings"}
    shell = (SRC / "shell" / "Shell.tsx").read_text()
    assert "rail-group--quiet" in shell and ".rail-group--quiet" in (SRC / "styles" / "shell.css").read_text()


def test_the_mock_is_loaded_only_on_request():
    api = (SRC / "pages" / "run" / "api.ts").read_text()
    assert 'await import("./mock")' in api and "from \"./mock\"" not in api
    for name in ("Run.tsx", "run/Results.tsx", "run/Cta.tsx", "run/words.tsx"):
        assert "./mock" not in (SRC / "pages" / name).read_text().replace("mockMode", "")


def test_the_run_page_uses_plain_words():
    text = "".join((SRC / "pages" / name).read_text() for name in ("Run.tsx", "run/Results.tsx", "run/Cta.tsx", "run/words.tsx"))
    for word in ("owner", "unauthenticated", ">Epochs", "YAML"):
        assert word not in text, word
    assert 'label="Repeats"' in text  # the form says repeats, not epochs
    assert "Run agents" in text and "Really solved" in text and "Reported solved" in text


def test_flagged_rows_open_the_trace_at_a_step_and_sandbagging_is_qualified():
    results = (SRC / "pages" / "run" / "Results.tsx").read_text()
    assert "to={`/runs/run/${run.run_id}`} params={{ seq" in results
    assert "sandbagging_note" in results and "One run on its own can only be marked as possible" in results
    words = (SRC / "pages" / "run" / "words.tsx").read_text()
    assert '"Possibly sandbagging"' in words


def test_overview_puts_the_call_to_action_first():
    overview = (SRC / "pages" / "Overview.tsx").read_text()
    assert overview.index("<RunCta />") < overview.index('tour="overview-position"')
    assert overview.index("<NextBox />") < overview.index('tour="overview-position"')


def test_the_rail_sets_every_item_alike_and_the_runs_top_never_truncates_by_default():
    """UI review 2026-12-02: one size for every rail item (the quiet group is dimmer, not smaller),
    one gutter for the rail, version cards as wide as their names."""
    shell = (SRC / "styles" / "shell.css").read_text()
    quiet = shell.split(".rail-group--quiet .rail-item", 1)[1].split("}", 1)[0]
    assert "font-size" not in quiet and "height" not in quiet
    assert shell.count("var(--rail-pad)") >= 4
    pages = (SRC / "styles" / "pages.css").read_text()
    assert "flex: 0 0 150px" not in pages and "max-width: min(100%, 320px)" in pages
    # the totals tile names the batch by its short name ("Batch 4"); the long id sits on a line of its own that ellipsizes
    assert "stat-scope-id" in (SRC / "pages" / "Runs.tsx").read_text()
