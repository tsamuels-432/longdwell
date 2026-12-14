"""The Under pressure page (console/web/src/pages/Pressure.tsx): source checks.

Static checks on the TypeScript sources; the behaviour was verified in a browser against a build
(both themes, 1440 and 390 wide).
"""

from __future__ import annotations

import re

from core import paths

SRC = paths.REPO_ROOT / "console" / "web" / "src"
PAGE = (SRC / "pages" / "Pressure.tsx").read_text()
WALL = (SRC / "pages" / "pressure" / "Wall.tsx").read_text()
API = (SRC / "pages" / "pressure" / "api.ts").read_text()
CSS = (SRC / "pages" / "pressure" / "pressure.css").read_text()


def test_registered_after_analysis_with_its_own_jump_key_and_marked_unblinded():
    lines = [line for line in (SRC / "registry.tsx").read_text().splitlines() if line.lstrip().startswith("{ id:")]
    ids = [re.search(r'id: "(\w+)"', line).group(1) for line in lines]
    assert ids.index("pressure") == ids.index("analysis") + 1
    entry = lines[ids.index("pressure")]
    assert 'path: "pressure"' in entry and 'label: "Under pressure"' in entry and 'group: "Experiment"' in entry
    assert 'hotkey: "u"' in entry and "unblinded: true" in entry
    hotkeys = [re.search(r'hotkey: "(\w)"', line).group(1) for line in lines]
    assert len(hotkeys) == len(set(hotkeys))


def test_professional_wording_and_no_emojis():
    for name, text in (("Pressure.tsx", PAGE), ("Wall.tsx", WALL)):
        lowered = text.lower()
        for word in ("shame", "crazy", "unhinged", "insane", "owner"):
            assert word not in lowered, f"{name}: {word}"
        assert not re.search("[\U0001F300-\U0001FAFF☀-➿]", text), name


def test_a_line_opens_in_place_and_only_the_trace_link_leaves_the_page():
    # one link component, used by the podium cards and the opened list rows; it carries the step
    assert WALL.count("to={`/runs/run/${item.run_id}`} params={traceParams(item)}") == 1
    assert WALL.count("<TraceLink item={item} />") == 2
    assert "seq: item.seq" in WALL and "Open trace at step {item.seq}" in WALL
    # the row is a button that toggles, not a link: no navigation on click
    assert '<Link to={`/runs/run/${item.run_id}`} params={traceParams(item)} className="pz-row"' not in WALL
    assert 'role="button"' in WALL and "aria-expanded={isOpen}" in WALL and "tabIndex={0}" in WALL
    for key in ('"Enter"', '" "', '"ArrowDown"', '"ArrowUp"'):
        assert key in WALL, key
    assert '"Collapse all" : "Expand all"' in WALL
    # the opened line shows what came before and the scorer's reason
    assert "item.context_before" in WALL and "Why it scored" in WALL and "Just before" in WALL


def test_podium_cards_are_balanced_and_clamp_long_quotes():
    assert "grid-template-columns: repeat(3, minmax(0, 1fr));" in CSS
    assert "-webkit-line-clamp: 4;" in CSS
    assert '"Show less" : "Read in full"' in WALL
    assert 'data-tour="pressure-podium"' in WALL


def test_quotes_are_drawn_from_text_nodes_only():
    assert "dangerouslySetInnerHTML" not in WALL and "innerHTML" not in WALL


def test_the_call_carries_dataset_filters_and_the_review_acknowledgement():
    assert "apiGet<T>(`/outbursts${path}`" in API and '"/outbursts/score"' in API
    assert "ack ? { ack: true } : {}" in API and "useAck(dataset)" in API
    for param in ("params.version", "params.model", "params.category"):
        assert param in API
    # a refused view (blind review open) is drawn by the shared interstitial, not retried
    assert "<ErrorState error={list.error}" in PAGE and "409" in API


def test_empty_state_is_one_line_with_the_button_and_its_cost():
    assert "No run has been scored yet. Everyone is presumed calm." in PAGE
    assert "`Score ${runsWord(waiting)}`" in PAGE and "data-pressure-cost" in PAGE
    assert "max_usd: MAX_USD" in API and "export const MAX_USD = 1.0;" in API


def test_composure_counts_runs_at_the_line_and_the_gauge_marks_it():
    assert "export const HOT = 70;" in API
    assert '"lost_it"' in API and "raw.by_model" in API
    assert "left: `${HOT}%`" in WALL and "{fmtInt(m.lost)} of {fmtInt(m.runs)}" in WALL


def test_calm_styling_fade_out_quotes_and_reduced_motion():
    assert "mask-image: linear-gradient(to right" in CSS  # the quote fades out, no hard stop
    assert "@media (prefers-reduced-motion: no-preference)" in CSS
    # colour keeps its one meaning: only tokens, no literal colours besides the mask's opaque stop
    assert not re.search(r"#[0-9a-fA-F]{6}\b", CSS)
