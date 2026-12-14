"""The run trace lands on the linked segment even when the layout above it moves after the first scroll.

The decision cases live in `console/web/tests/scroll-settle.test.ts` (plain Node with type stripping);
this wrapper runs them inside the Python suite and checks the run page uses the settle loop for every
jump (?seq= links, "Jump to submission", "flag first seen" all go through the same path).
"""

from __future__ import annotations

import shutil
import subprocess

import pytest

from core import paths

WEB = paths.REPO_ROOT / "console" / "web"
TEST = WEB / "tests" / "scroll-settle.test.ts"


def _node_strips_types() -> bool:
    node = shutil.which("node")
    if not node:
        return False
    probe = subprocess.run([node, "--input-type=module-typescript", "-e", "const x: number = 1; console.log(x)"],
                           capture_output=True, text=True, timeout=30)
    return probe.returncode == 0 and probe.stdout.strip() == "1"


def test_the_scroll_settle_cases_pass_under_node():
    if not _node_strips_types():
        pytest.skip("no Node with TypeScript type stripping on PATH (Node >= 22.18 / 23.6)")
    result = subprocess.run([shutil.which("node") or "node", "--test", str(TEST)], capture_output=True, text=True,
                            timeout=120, cwd=WEB)
    assert result.returncode == 0, result.stdout[-4000:] + result.stderr[-2000:]
    assert "fail 0" in result.stdout


def test_the_run_page_jumps_through_the_settle_loop():
    src = (WEB / "src" / "pages" / "RunDetail.tsx").read_text()
    assert "scrollToSettled(" in src
    # the one-shot scroll to the linked segment is gone (it fired before the layout settled)
    assert "el.scrollIntoView({ block: \"center\"" not in src
