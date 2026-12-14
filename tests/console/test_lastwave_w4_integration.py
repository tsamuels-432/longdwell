"""Last fixer wave W4, final integration: the CSS and markup the other waves handed off.

* FA11Y-07 (W1): page tabs at 900 px and below scroll sideways only; the active underline is inside the tab.
* A-18 tail (W1): the tooltip's pointer-events is set inline by ui/Tooltip.tsx, not by ui.css.
* W1: `.review-start-title` is gone (the review set title is an H1 now).
* W3: a button with aria-disabled="true" looks disabled (primary included) with a not-allowed
  cursor; the busy cursor only with aria-busy="true".
* A-19 (W3): spend meter rows are not Tab stops; each is a list item with one screen-reader sentence.
* FA11Y-03 (W3): Budget plan meters fold under the track at phone width.
"""

from __future__ import annotations

import re

from core import paths

WEB = paths.REPO_ROOT / "console" / "web" / "src"
UI = (WEB / "styles" / "ui.css").read_text()
PHASE2 = (WEB / "styles" / "phase2.css").read_text()
CHARTS_CSS = (WEB / "styles" / "charts.css").read_text()
CHARTS = (WEB / "charts" / "index.tsx").read_text()


def _media(css: str, query: str) -> str:
    """The concatenated bodies of every `@media <query>` block (brace-matched)."""
    out = []
    for m in re.finditer(re.escape(f"@media {query}") + r"\s*\{", css):
        depth, i = 1, m.end()
        while depth:
            depth += {"{": 1, "}": -1}.get(css[i], 0)
            i += 1
        out.append(css[m.end():i - 1])
    return "\n".join(out)


def test_tabs_scroll_sideways_only_at_narrow_widths():
    narrow = _media(UI, "(max-width: 900px)")
    tabs = re.search(r"\.tabs \{([^}]*)\}", narrow)
    assert tabs and "overflow-x: auto" in tabs.group(1) and "overflow-y: hidden" in tabs.group(1)
    assert re.search(r"\.tab\.is-on::after \{[^}]*bottom: 0", narrow)


def test_tooltip_pointer_events_left_to_the_component():
    tip = re.search(r"\n\.tip \{([^}]*)\}", UI)
    assert tip and "pointer-events: none" not in tip.group(1)
    assert 'pointerEvents: "auto"' in (WEB / "ui" / "Tooltip.tsx").read_text()


def test_unused_review_start_title_removed():
    assert ".review-start-title" not in PHASE2


def test_aria_disabled_buttons_look_disabled():
    assert re.search(r'\.btn:disabled,\s*\.btn\[aria-disabled="true"\] \{[^}]*cursor: not-allowed', UI)
    assert re.search(r'\.btn\[aria-disabled="true"\]\[aria-busy="true"\] \{[^}]*cursor: progress', UI)
    assert re.search(r'\.btn--primary:disabled,\s*\.btn--primary\[aria-disabled="true"\] \{[^}]*background: transparent', UI)
    assert '.btn:hover:not(:disabled, [aria-disabled="true"])' in UI
    assert '.btn[aria-disabled="true"] {' not in PHASE2  # one rule, in ui.css


def test_spend_meter_rows_are_not_tab_stops():
    start = CHARTS.index("export function SpendMeters")
    meters = CHARTS[start:CHARTS.index("// ---", start)]
    assert "tabIndex" not in meters
    assert 'role="list"' in meters and 'role="listitem"' in meters and 'role="row"' not in meters
    assert '<span className="sr-only">' in meters
    for part in ("meter-label", "meter-track", "meter-value num", "meter-pct num"):
        assert re.search(rf'className="{part}" aria-hidden="true"', meters), part
    assert ".meter:focus-visible" not in CHARTS_CSS


def test_budget_plan_meters_fold_at_phone_width():
    phone = _media(PHASE2, "(max-width: 480px)")
    assert re.search(r"\.plan-meter \{[^}]*grid-template-columns: 56px minmax\(0, 1fr\)", phone)
    assert re.search(r"\.plan-meter-value,\s*\.plan-meter-verdict \{[^}]*white-space: normal", phone)
