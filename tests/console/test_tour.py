"""The guided tour (console/web/src/tour): engine logic and the script.

The cases live in `console/web/tests/tour.test.ts` (TypeScript, the module's own language) and run
with plain Node's type stripping, no package install: step resolution, missing targets, placement,
routes, first-visit persistence, and checks on the shipped script (valid, every registry page has a
chapter, every anchor it points at exists). This wrapper runs them inside the Python suite; it skips
when no Node with type stripping is on PATH. The browser walk is `console/web/scripts/tour-walk.cjs`.
"""

from __future__ import annotations

import re
import shutil
import subprocess

import pytest

from core import paths

WEB = paths.REPO_ROOT / "console" / "web"
TEST = WEB / "tests" / "tour.test.ts"
TOUR = WEB / "src" / "tour"


def _node_strips_types() -> bool:
    node = shutil.which("node")
    if not node:
        return False
    probe = subprocess.run([node, "--input-type=module-typescript", "-e", "const x: number = 1; console.log(x)"],
                           capture_output=True, text=True, timeout=30)
    return probe.returncode == 0 and probe.stdout.strip() == "1"


def test_the_tour_cases_pass_under_node():
    if not _node_strips_types():
        pytest.skip("no Node with TypeScript type stripping on PATH (Node >= 22.18 / 23.6)")
    result = subprocess.run([shutil.which("node") or "node", "--test", str(TEST)], capture_output=True, text=True,
                            timeout=120, cwd=WEB)
    assert result.returncode == 0, result.stdout[-4000:] + result.stderr[-2000:]
    assert "# fail 0" in result.stdout or "fail 0" in result.stdout


def test_the_engine_is_pure_and_the_tour_adds_no_dependency():
    engine = (TOUR / "engine.ts").read_text()
    imports = re.findall(r'^import .* from "([^"]+)";$', engine, flags=re.M)
    assert imports == ["./types"], imports  # no React, no DOM helpers, no package
    assert "document." not in engine and "window." not in engine
    steps = (TOUR / "steps.ts").read_text()
    assert re.findall(r'^import .* from "([^"]+)";$', steps, flags=re.M) == ["./types"]  # the script is data
    package = (WEB / "package.json").read_text()
    for name in ("driver.js", "shepherd", "intro.js", "reactour", "joyride"):
        assert name not in package


def test_the_shell_mounts_the_tour_and_offers_it():
    shell = (WEB / "src" / "shell" / "Shell.tsx").read_text()
    assert "<TourMount />" in shell and "<TourButtons " in shell
    assert "Take the tour" in shell  # in the shortcut list (the ? key)
    palette = (WEB / "src" / "shell" / "CommandPalette.tsx").read_text()
    assert "tourCommands()" in palette
    card = (TOUR / "Tour.tsx").read_text()
    assert 'role="dialog"' in card and "aria-labelledby" in card
    assert 'aria-modal="false"' in card  # the page stays usable: most steps end with something to try
    assert "navigator.webdriver" in card  # test browsers are not met by the tour on every fresh profile


def test_explain_this_page_stays_put_and_the_tour_cleans_up_after_itself():
    card = (TOUR / "Tour.tsx").read_text()
    store = (TOUR / "store.ts").read_text()
    # Explain is a range of steps on one page: Next, Back and the arrow keys cannot leave it
    assert "explainRange(STEPS, at)" in store and "move(STEPS, state.index, 1, state.range)" in store
    assert "step.index >= range.end" in card
    # a reload keeps the scope, and `?tour=` leaves the address once read
    assert "saveScope(session()" in store and "readScope(session)" in card
    assert "withoutTourParam(window.location.search)" in card
    # a filter the tour switched on is switched off again; a wrong address and no page get their own words
    assert "setParams(updates)" in card
    assert "Nothing at this address" in card and "Nothing to explain here" in card
    assert "You are on another page" in card
    # the dialog keeps a name while the chapter list replaces the title
    assert 'aria-label={menu ? "Guided tour: chapters" : undefined}' in card
    # the tour never answers the blind-review question itself: it explains it and offers Next
    assert "grantAck" not in card and "The page is asking first" in card


def test_the_ask_page_leaves_the_focus_with_the_tour():
    ask = (WEB / "src" / "pages" / "Ask.tsx").read_text()
    assert 'document.querySelector("[data-tour-open]")' in ask
    assert 'data-tour-open=""' in (TOUR / "Tour.tsx").read_text()


def test_the_config_sections_are_anchored_for_the_tour():
    pages = WEB / "src" / "pages"
    text = "".join((pages / "config" / name).read_text() for name in
                   ("ModelsTab.tsx", "MoneyTab.tsx", "RunSetsTab.tsx", "RestoreTab.tsx", "AssistantTab.tsx"))
    for name in ("config-models", "config-prices", "config-budget", "config-caps", "config-runsets", "config-restore",
                 "config-files", "config-assistant"):
        assert f'tour="{name}"' in text, name

