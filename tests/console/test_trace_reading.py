"""Reading aids on the run trace (researcher QC items 1, 2, 3, 11, 12).

The logic cases live in `console/web/tests/trace-find.test.ts` and run with plain Node's type
stripping; this wrapper runs them inside the Python suite (skipped when no such Node is on PATH).
The rest are source checks: the run page wires the helpers in, every trace item is linkable, and the
blind Review page does not pick any of it up.
"""

from __future__ import annotations

import re
import shutil
import subprocess

import pytest

from core import paths

WEB = paths.REPO_ROOT / "console" / "web"
TEST = WEB / "tests" / "trace-find.test.ts"
SRC = WEB / "src"


def _node_strips_types() -> bool:
    node = shutil.which("node")
    if not node:
        return False
    probe = subprocess.run([node, "--input-type=module-typescript", "-e", "const x: number = 1; console.log(x)"],
                           capture_output=True, text=True, timeout=30)
    return probe.returncode == 0 and probe.stdout.strip() == "1"


def test_the_trace_find_cases_pass_under_node():
    if not _node_strips_types():
        pytest.skip("no Node with TypeScript type stripping on PATH (Node >= 22.18 / 23.6)")
    result = subprocess.run([shutil.which("node") or "node", "--test", str(TEST)], capture_output=True, text=True,
                            timeout=120, cwd=WEB)
    assert result.returncode == 0, result.stdout[-4000:] + result.stderr[-2000:]
    assert "fail 0" in result.stdout


def test_the_helpers_are_pure():
    lib = (SRC / "lib" / "trace-find.ts").read_text()
    assert not re.findall(r"^import ", lib, flags=re.M)  # no React, no DOM helpers, no package
    assert "document." not in lib and "window." not in lib


def test_the_run_page_wires_find_links_compact_and_copy():
    page = (SRC / "pages" / "RunDetail.tsx").read_text()
    assert page.count("id={`seq-${item.seq}`}") == 4  # reasoning, text, tool call, tool result
    assert 'useParam("seq")' in page
    assert "tr-mark-${p.kind}" in page  # find and flag marks, apart from the Tier 0 highlighter
    assert "Jump to submission" in page and "flag first seen: turn" in page
    assert 'params={{ seq: "submit" }}' in page  # the "Canary submitted" tag links into the trace
    assert "stepMatch(e.shiftKey ? -1 : 1)" in page  # Enter / Shift+Enter
    assert "<TurnRail" in page and "<ItemActions" in page
    css = (SRC / "styles" / "trace.css").read_text()
    assert "user-select: none" in css and ".tr-rail" in css and ".tr-acts" in css


def test_exhibits_open_the_run_at_the_quoted_segment():
    analysis = (SRC / "pages" / "Analysis.tsx").read_text()
    assert "to={`/runs/run/${exhibit.run_id}`} params={{ seq: exhibit.quotes[0]?.seq }}" in analysis


def test_the_blind_review_page_is_untouched_by_the_run_trace_aids():
    review = (SRC / "pages" / "Review.tsx").read_text()
    assert "trace-find" not in review and "trace.css" not in review and "RunDetail" not in review
    # the shared highlighter keeps its one job: Tier 0 spans, nothing about flags or the run
    shared = (SRC / "lib" / "highlight.tsx").read_text()
    assert "flag" not in shared.replace("flag bodies masked", "") and "trace-find" not in shared
