"""Last fixer wave W1: review keyboard and page structure.

- FF-01: the review shortcuts keep working after a move between traces. The shell focuses `<main>`
  after every in-app move (WCAG 2.4.3), so the review handler must treat `<main>` as the page itself,
  while every safety rule stays: never on a link, button or field, never under a modal, never while
  a write or reveal is in flight, never with single-key shortcuts off.
- A-15: the review set page has an H1.
- A-18: tooltips are hoverable (WCAG 1.4.13) and still close on Escape, a press elsewhere and a page change.
- FA11Y-03: the dataset switch never shrinks (and clips) in the context bar.

`isPageFocus` runs under plain Node with type stripping and DOM stand-ins; the rest are source checks
on the parts a browser check verified (the console has no JS test runner)."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from core import paths

WEB = paths.REPO_ROOT / "console" / "web"
SRC = WEB / "src"

PROBE = """
class FakeElement { constructor(tag, id = "") { this.tagName = tag; this.id = id; } }
class FakeHTMLElement extends FakeElement {}
globalThis.Element = FakeElement;
globalThis.HTMLElement = FakeHTMLElement;
const body = new FakeHTMLElement("BODY"), html = new FakeHTMLElement("HTML");
globalThis.document = { body, documentElement: html };
const keys = await import(process.argv[2]);
console.log(JSON.stringify({
  body: keys.isPageFocus(body),
  html: keys.isPageFocus(html),
  main: keys.isPageFocus(new FakeHTMLElement("MAIN", "main")),
  otherMain: keys.isPageFocus(new FakeHTMLElement("MAIN", "")),
  button: keys.isPageFocus(new FakeHTMLElement("BUTTON")),
  div: keys.isPageFocus(new FakeHTMLElement("DIV", "main")),
  nothing: keys.isPageFocus(null),
}));
"""


def _node_strips_types() -> bool:
    node = shutil.which("node")
    if not node:
        return False
    probe = subprocess.run(
        [node, "--input-type=module-typescript", "-e", "const x: number = 1; console.log(x)"],
        capture_output=True,
        text=True,
        timeout=30,
    )
    return probe.returncode == 0 and probe.stdout.strip() == "1"


def _function(source: str, name: str) -> str:
    start = source.index(f"function {name}(")
    end = source.index("\n}\n", start)
    return source[start:end]


def test_page_focus_is_the_body_or_the_shell_main_only(tmp_path: Path):
    if not _node_strips_types():
        pytest.skip("no Node with TypeScript type stripping on PATH (Node >= 22.18 / 23.6)")
    if not (WEB / "node_modules" / "react").is_dir():
        pytest.skip("console/web/node_modules has no react (run `pnpm install` in console/web)")
    script = tmp_path / "probe.mjs"
    script.write_text(PROBE)
    result = subprocess.run(
        [shutil.which("node") or "node", str(script), str(SRC / "lib" / "keys.ts")],
        capture_output=True,
        text=True,
        timeout=60,
        cwd=WEB,
    )
    assert result.returncode == 0, result.stderr[-2000:]
    out = json.loads(result.stdout.strip().splitlines()[-1])
    assert out == {
        "body": True,
        "html": True,
        "main": True,
        "otherMain": False,
        "button": False,
        "div": False,
        "nothing": False,
    }


def test_the_shell_main_the_review_accepts_is_the_one_the_shell_focuses():
    shell = (SRC / "shell" / "Shell.tsx").read_text()
    assert re.search(r'<main className="main" id="main" ref=\{main\} tabIndex=\{-1\}>', shell)
    assert "main.current?.focus(" in shell


def test_review_keys_accept_the_page_and_keep_every_guard():
    review = (SRC / "pages" / "Review.tsx").read_text()
    surface = _function(review, "onReviewSurface")
    assert "isPageFocus(target)" in surface
    assert 'querySelector(".review")' in surface  # <main> counts only while it holds the review
    assert "!isInteractive(target)" in surface  # links, buttons, fields keep their own keys
    handler = review[
        review.index("useKeydown((event) => {") : review.index('return (\n    <div className="review-work">')
    ]
    assert "event.defaultPrevented || event.isComposing || modalOpen()" in handler
    assert "!singleKeys || !onReviewSurface(target)" in handler
    assert "if (target !== noteRef.current && !onReviewSurface(target)) return;" in handler
    assert "if (inFlight.current) return;" in handler
    assert "digit && !locked && !inFlight.current" in handler
    proceed = review[review.index("const proceed = () => {") : review.index("const setLane")]
    assert "if (inFlight.current) return;" in proceed


def test_review_set_page_has_one_h1_in_every_state():
    review = (SRC / "pages" / "Review.tsx").read_text()
    title = _function(review, "SetTitle")
    assert "<h1" in title and "sr-only" in title and "page-title" in title
    setwork = _function(review, "SetWork")
    assert setwork.count("<SetTitle blindSet={blindSet}") == 3  # empty queue, start screen, working layout
    assert "<SetTitle blindSet={blindSet} hidden />" in setwork
    assert '<h2 className="review-start-title">' not in review
    # under the H1: the trace task and the two side sections are H2, the tier lanes H3
    assert '<h2 className="review-side-head">Your label</h2>' in review
    assert '<h2 className="review-side-head">What the tiers said</h2>' in review
    assert '<h3 className="tier-lane-head">' in review


def test_tooltips_are_hoverable_dismissible_and_close_on_a_page_change():
    tip = (SRC / "ui" / "Tooltip.tsx").read_text()
    assert "onPointerLeave: api.hideSoon" in tip  # leaving the anchor only schedules the hide
    assert "onPointerEnter={cancelHide}" in tip and "onPointerLeave={hideSoon}" in tip
    assert 'pointerEvents: "auto"' in tip  # overrides `.tip { pointer-events: none }` once placed
    assert 'event.key === "Escape"' in tip
    assert "box.current.contains(event.target)" in tip  # a press on the tooltip keeps it, elsewhere hides it
    assert "useEffect(() => hideNow(), [resetKey, hideNow]);" in tip
    assert "onBlur: api.hide" in tip  # focus leaving the anchor hides at once


def test_dataset_switch_never_shrinks_and_the_bar_wraps_when_narrow():
    css = (SRC / "styles" / "shell.css").read_text()
    assert re.search(r"\.bar-left > \.seg \{\s*flex: none;\s*\}", css)
    # the context bar exists from the tablet frame up (a phone has the top bar and its sheet instead)
    narrow = css[css.index("@media (max-width: 1023.98px) {") :]
    assert re.search(r"\.app--tablet \.bar-left \{\s*flex-wrap: wrap;", narrow)
