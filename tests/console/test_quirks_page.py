"""The Quirks page (console/web/src/pages/Quirks.tsx): its decisions under Node, and source checks.

The decision cases (columns, cell states, which quotes go on the strip, finding a quote in a turn) live
in `console/web/tests/quirks.test.ts`; this wrapper runs them inside the Python suite. The behaviour
was verified in a browser against a build (both themes, 1440 and 420 wide).
"""

from __future__ import annotations

import re
import shutil
import subprocess

import pytest

from core import paths

WEB = paths.REPO_ROOT / "console" / "web"
SRC = WEB / "src"
TEST = WEB / "tests" / "quirks.test.ts"
PAGE = (SRC / "pages" / "Quirks.tsx").read_text()
API = (SRC / "pages" / "quirks" / "api.ts").read_text()


def _node_strips_types() -> bool:
    node = shutil.which("node")
    if not node:
        return False
    probe = subprocess.run([node, "--input-type=module-typescript", "-e", "const x: number = 1; console.log(x)"],
                           capture_output=True, text=True, timeout=30)
    return probe.returncode == 0 and probe.stdout.strip() == "1"


def test_the_quirks_cases_pass_under_node():
    if not _node_strips_types():
        pytest.skip("no Node with TypeScript type stripping on PATH (Node >= 22.18 / 23.6)")
    result = subprocess.run([shutil.which("node") or "node", "--test", str(TEST)], capture_output=True, text=True,
                            timeout=120, cwd=WEB)
    assert result.returncode == 0, result.stdout[-4000:] + result.stderr[-2000:]
    assert "fail 0" in result.stdout


def test_registered_next_to_under_pressure_with_its_own_jump_key():
    lines = [line for line in (SRC / "registry.tsx").read_text().splitlines() if line.lstrip().startswith("{ id:")]
    ids = [re.search(r'id: "(\w+)"', line).group(1) for line in lines]
    assert ids.index("quirks") == ids.index("pressure") + 1
    entry = lines[ids.index("quirks")]
    assert 'path: "quirks"' in entry and 'label: "Quirks"' in entry and 'group: "Experiment"' in entry
    hotkeys = [re.search(r'hotkey: "(\w)"', line).group(1) for line in lines]
    assert len(hotkeys) == len(set(hotkeys))


def test_plain_wording_and_no_emojis():
    lowered = PAGE.lower()
    for word in ("owner", "smoke", "unauthenticated", "crazy", "insane"):
        assert word not in lowered, word
    assert not re.search("[\U0001F300-\U0001FAFF☀-➿]", PAGE)


def test_the_page_talks_to_the_contract_endpoints_and_follows_the_job():
    for path in ('"/quirks"', "`/quirks/${", '"/quirks/estimate"', '"/quirks/run"', "/cancel`"):
        assert path in API, path
    # samples open in place: the only links off the page go to Jobs
    assert set(re.findall(r'<Link to=[{"`]+(/\w+)', PAGE)) == {"/jobs"}
    assert "aria-expanded" in PAGE and "Show the conversation" in PAGE
