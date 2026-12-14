"""QC R-D-01: the SQL workbench rewrites only FROM / JOIN database names on a dataset switch.

The cases live in `console/web/tests/sqlretarget.test.ts` (TypeScript, the module's own language)
and run with plain Node's type stripping, no package install. This wrapper runs them inside the
Python suite; it skips when no Node with type stripping is on PATH.
"""

from __future__ import annotations

import shutil
import subprocess

import pytest

from core import paths

WEB = paths.REPO_ROOT / "console" / "web"
TEST = WEB / "tests" / "sqlretarget.test.ts"


def _node_strips_types() -> bool:
    node = shutil.which("node")
    if not node:
        return False
    probe = subprocess.run([node, "--input-type=module-typescript", "-e", "const x: number = 1; console.log(x)"],
                           capture_output=True, text=True, timeout=30)
    return probe.returncode == 0 and probe.stdout.strip() == "1"


def test_the_retarget_cases_pass_under_node():
    if not _node_strips_types():
        pytest.skip("no Node with TypeScript type stripping on PATH (Node >= 22.18 / 23.6)")
    result = subprocess.run([shutil.which("node") or "node", "--test", str(TEST)], capture_output=True, text=True,
                            timeout=120, cwd=WEB)
    assert result.returncode == 0, result.stdout[-4000:] + result.stderr[-2000:]
    assert "# fail 0" in result.stdout or "fail 0" in result.stdout


def test_the_page_uses_the_tokenizer_not_a_text_wide_regex():
    page = (WEB / "src" / "pages" / "Data.tsx").read_text()
    assert "retargetSql(" in page and "describeRetarget(" in page
    assert "sql.replace(new RegExp" not in page  # the old rewrite of every `raw.` in the text
