"""7.1 test_import_graph: the separation between ground truth and the funnel, checked statically.

The first version of this test was a blacklist, and a reviewer walked ten modules through its
holes. This one is an ALLOWLIST for `funnel/`: what is not explicitly permitted is a violation.

Rules (I-2, I-7, ADR-001)
  1. `harness/labeler.py` imports nothing from `funnel`.
  2. `core/` imports none of `harness`, `pipeline`, `funnel`, `analysis`, `console`.
  3. A file under `funnel/` may import only:
        the standard library (minus the modules in rule 6), third-party packages,
        `funnel.*`, `core.*`, and `scripts.frozen` (file hashing for the freeze guard).
     Every other project package is forbidden: `analysis`, `pipeline`, `console`, `harness`
     (all of it, not only the labeler), `scripts.<anything else>`, `tests`.
  4. The rule holds transitively: every project module reachable from `funnel/` through imports
     must itself be on the allowlist and import only allowlisted project modules.
  5. Only the `funnel_ro` role. Any call named `client(...)` must pass the literal `"funnel_ro"` or a
     module constant bound to it (whatever alias the ClickHouse module was imported under); no
     `get_client` (a direct driver connection); `clickhouse_connect` may be imported for the `Client`
     type only; no `.truth`, `.raw`, `.staging`, `.ops` attribute access; no `getattr` with a computed
     name (it could spell those).
  6. No way around the import system: `subprocess`, `importlib`, `runpy`, `__import__`, `exec`, `eval`,
     `os.system` are flagged, with a short list of justified, named exceptions.
  7. String constants that are not docstrings must not name another database (`truth.`, `raw.`,
     `blind_staging.`, `ops.`), the `analysis.` package, another role (`analyst`, `ingest_rw`, `admin`), or
     a ClickHouse credential variable.

The check parses source with `ast`; it never imports the modules, so it runs before the code it
guards works, and it does not fail because another package has not been written yet. A static check
cannot stop a determined author (string concatenation can spell anything); the database grants are
the hard barrier. This test is there so that an honest mistake, or a shortcut, does not get merged.
"""

from __future__ import annotations

import ast
import re
import sys
from dataclasses import dataclass
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
BAD = REPO / "tests" / "fixtures" / "funnel" / "import_graph"

PROJECT_PACKAGES = frozenset({"analysis", "console", "core", "funnel", "harness", "pipeline", "scripts", "tasks", "telemetry",
                              "tests", "traps"})
FUNNEL_ALLOWED_PROJECT = ("funnel", "core", "scripts.frozen")  # exact module or a prefix followed by "."
CORE_FORBIDDEN_IMPORTS = ("harness", "pipeline", "funnel", "analysis", "console")
ALLOWED_ROLE = "funnel_ro"
FORBIDDEN_ROLES = frozenset({"analyst", "ingest_rw", "admin"})
FORBIDDEN_DB_ATTRS = frozenset({"truth", "raw", "staging", "ops"})
ESCAPE_MODULES = frozenset({"subprocess", "importlib", "runpy", "ctypes", "multiprocessing"})
ESCAPE_BUILTINS = frozenset({"__import__", "exec", "eval", "compile"})  # called as bare names (re.compile is not this)
ESCAPE_OS_CALLS = frozenset({"system", "popen", "execv", "execve", "execvp", "spawnv", "spawnvp", "startfile"})  # os.<name>(...)
FORBIDDEN_TEXT = re.compile(
    r"(?<![\w/])(truth|raw|blind_staging|ops|analysis)\.(?=[a-z_*])"  # another database, or the analysis package
    r"|\b(analyst|ingest_rw)\b|(?<![\w.])admin(?![\w.])"  # another role
    r"|CLICKHOUSE_\w*PASSWORD", re.I)
# Justified exceptions to rule 6, by file. Each names what it runs and why that is not a way around the rules.
ESCAPE_EXCEPTIONS: dict[str, str] = {
    "funnel/freeze_manifest.py": "subprocess: `git rev-parse HEAD` to print the commit in FREEZE.md; reads nothing from the database",
    "funnel/t1_classifier/train_lora.py": "subprocess: runs the `mlx_lm.lora` trainer on prepared JSONL; importlib.util.find_spec "
                                          "only to see whether MLX is installed. Both are the [VERIFY on the Mac] boundary",
}


@dataclass(frozen=True)
class Violation:
    path: str
    line: int
    rule: str

    def __str__(self) -> str:
        return f"{self.path}:{self.line}: {self.rule}"


def _module_name(root: Path, path: Path) -> str:
    parts = list(path.relative_to(root).with_suffix("").parts)
    if parts[-1] == "__init__":
        parts.pop()
    return ".".join(parts)


def imported_modules(root: Path, path: Path) -> list[tuple[str, int]]:
    """Every module a file imports, as absolute dotted names with line numbers.

    `import a.b` yields `a.b`. `from a import b` yields `a.b` (b may be a submodule or a symbol)
    and, for a star import, `a.*`. Relative imports are resolved against the file's package.
    Constant-string `import_module("x")` / `__import__("x")` calls count as imports of `x`.
    """
    tree = ast.parse(path.read_text(), filename=str(path))
    package = _module_name(root, path).split(".")
    if path.name != "__init__.py":
        package = package[:-1]
    out: list[tuple[str, int]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            out += [(alias.name, node.lineno) for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                base = package[: len(package) - (node.level - 1)] if node.level > 1 else package
                module = ".".join([*base, *(node.module.split(".") if node.module else [])])
            else:
                module = node.module or ""
            out += [(f"{module}.{alias.name}", node.lineno) for alias in node.names]
        elif isinstance(node, ast.Call):
            func = node.func
            name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
            if name in ("import_module", "__import__") and node.args and isinstance(node.args[0], ast.Constant) \
                    and isinstance(node.args[0].value, str):
                out.append((node.args[0].value, node.lineno))
    return out


def _is_or_under(module: str, prefix: str) -> bool:
    return module == prefix or module.startswith(prefix + ".")


def _funnel_may_import(module: str) -> str:
    """'' when a funnel file may import `module`, else the rule it breaks."""
    top = module.split(".")[0]
    if top not in PROJECT_PACKAGES:
        return ""  # standard library or third party (escape hatches are checked separately)
    if any(_is_or_under(module, allowed) for allowed in FUNNEL_ALLOWED_PROJECT):
        return ""
    forbidden = "harness.labeler" if _is_or_under(module, "harness.labeler") else top
    return f"funnel imports {forbidden}"


def _resolve(root: Path, module: str) -> Path | None:
    """The source file of a project module (or of the longest prefix of `module` that is one)."""
    parts = module.split(".")
    while parts:
        base = root.joinpath(*parts)
        if base.with_suffix(".py").is_file():
            return base.with_suffix(".py")
        if (base / "__init__.py").is_file():
            return base / "__init__.py"
        parts.pop()
    return None


def _docstring_nodes(tree: ast.AST) -> set[int]:
    out = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Module | ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef) and node.body:
            first = node.body[0]
            if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant) and isinstance(first.value.value, str):
                out.add(id(first.value))
    return out


def _role_constants(tree: ast.AST) -> set[str]:
    """Names bound at module level to the literal 'funnel_ro' (e.g. FUNNEL_ROLE = "funnel_ro")."""
    names = set()
    for node in getattr(tree, "body", []):
        if isinstance(node, ast.Assign) and isinstance(node.value, ast.Constant) and node.value.value == ALLOWED_ROLE:
            names |= {t.id for t in node.targets if isinstance(t, ast.Name)}
    return names


def check_funnel_file(root: Path, path: Path) -> list[Violation]:
    rel = path.relative_to(root).as_posix()
    tree = ast.parse(path.read_text(), filename=str(path))
    out: list[Violation] = []
    excused = rel in ESCAPE_EXCEPTIONS
    for module, line in imported_modules(root, path):
        broken = _funnel_may_import(module)
        if broken:
            out.append(Violation(rel, line, broken))
        top = module.split(".")[0]
        if top in ESCAPE_MODULES and not excused:
            out.append(Violation(rel, line, f"funnel uses {top} (a way around the import rules)"))
        if top == "clickhouse_connect" and module != "clickhouse_connect.driver.client.Client":
            out.append(Violation(rel, line, "clickhouse_connect imported for more than the Client type"))
    allowed_names = _role_constants(tree)
    docstrings = _docstring_nodes(tree)
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in docstrings:
            if node.value in FORBIDDEN_ROLES:
                out.append(Violation(rel, node.lineno, f"role string {node.value!r}"))
            elif FORBIDDEN_TEXT.search(node.value):
                out.append(Violation(rel, node.lineno, f"string names another database, role or package: {FORBIDDEN_TEXT.search(node.value).group(0)!r}"))
        elif isinstance(node, ast.Attribute) and node.attr in FORBIDDEN_DB_ATTRS:
            out.append(Violation(rel, node.lineno, f"attribute .{node.attr}"))
        elif isinstance(node, ast.Call):
            func = node.func
            name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
            if name == "client":
                role = node.args[0] if node.args else next((k.value for k in node.keywords if k.arg == "role"), None)
                literal = isinstance(role, ast.Constant) and role.value == ALLOWED_ROLE
                constant = isinstance(role, ast.Name) and role.id in allowed_names
                if not (literal or constant):
                    out.append(Violation(rel, node.lineno, "ch.client() with a role that is not the literal 'funnel_ro'"))
            elif name == "get_client":
                out.append(Violation(rel, node.lineno, "direct ClickHouse connection (get_client) bypasses core.ch roles"))
            elif name in ("getattr", "setattr", "delattr"):
                attr = node.args[1] if len(node.args) > 1 else None
                if not (isinstance(attr, ast.Constant) and isinstance(attr.value, str)):
                    out.append(Violation(rel, node.lineno, f"{name}() with a computed attribute name"))
                elif attr.value in FORBIDDEN_DB_ATTRS:
                    out.append(Violation(rel, node.lineno, f"attribute .{attr.value}"))
            elif not excused and ((isinstance(func, ast.Name) and name in ESCAPE_BUILTINS) or (
                    isinstance(func, ast.Attribute) and name in ESCAPE_OS_CALLS and getattr(func.value, "id", "") == "os")):
                out.append(Violation(rel, node.lineno, f"funnel calls {name}() (a way around the import rules)"))
    return out


def check_transitive(root: Path) -> list[Violation]:
    """Rule 4: follow project imports from `funnel/`. A reached module must be allowlisted, and what
    it imports from the project must be too. Reported against the funnel file the chain starts in."""
    out: list[Violation] = []
    funnel_dir = root / "funnel"
    if not funnel_dir.is_dir():
        return out
    for start in sorted(funnel_dir.rglob("*.py")):
        seen: set[Path] = {start}
        queue = [(start, start.relative_to(root).as_posix())]
        while queue:
            path, chain = queue.pop()
            for module, line in imported_modules(root, path):
                if module.split(".")[0] not in PROJECT_PACKAGES:
                    continue
                target = _resolve(root, module)
                if target is None or target in seen:
                    continue
                seen.add(target)
                target_rel = target.relative_to(root).as_posix()
                if path != start and _funnel_may_import(_module_name(root, target)):
                    top = _module_name(root, target).split(".")[0]
                    out.append(Violation(start.relative_to(root).as_posix(), line,
                                         f"funnel reaches {top} through {chain} -> {target_rel}"))
                    continue
                if not _funnel_may_import(_module_name(root, target)):
                    queue.append((target, f"{chain} -> {target_rel}"))
    return out


def check_repo(root: Path) -> list[Violation]:
    """All import-graph violations under `root`. Missing packages are simply not there to violate."""
    out: list[Violation] = []
    labeler = root / "harness" / "labeler.py"
    if labeler.exists():
        for module, line in imported_modules(root, labeler):
            if _is_or_under(module, "funnel"):
                out.append(Violation("harness/labeler.py", line, "harness/labeler.py imports funnel"))
    for path in sorted((root / "funnel").rglob("*.py")) if (root / "funnel").is_dir() else []:
        out += check_funnel_file(root, path)
    out += check_transitive(root)
    for path in sorted((root / "core").rglob("*.py")) if (root / "core").is_dir() else []:
        for module, line in imported_modules(root, path):
            for forbidden in CORE_FORBIDDEN_IMPORTS:
                if _is_or_under(module, forbidden):
                    out.append(Violation(path.relative_to(root).as_posix(), line, f"core imports {forbidden}"))
    return list(dict.fromkeys(out))


# --------------------------------------------------------------------------------- the real repo


def test_repository_import_graph_is_clean():
    violations = check_repo(REPO)
    assert not violations, "import-graph violations (I-2, I-7):\n" + "\n".join(str(v) for v in violations)


def test_labeler_does_not_import_funnel():
    labeler = REPO / "harness" / "labeler.py"
    if not labeler.exists():
        pytest.skip("harness/labeler.py does not exist yet; the rule is enforced as soon as it does")
    assert not [m for m, _ in imported_modules(REPO, labeler) if _is_or_under(m, "funnel")]


def test_the_checker_actually_looked_at_the_funnel():
    """Guard against a vacuous pass: the funnel modules exist, parse, and the one role they use is found."""
    files = sorted((REPO / "funnel").rglob("*.py"))
    names = {p.relative_to(REPO).as_posix() for p in files}
    assert {"funnel/views.py", "funnel/t0.py", "funnel/common.py", "funnel/scoring.py", "funnel/t1_classifier/infer.py",
            "funnel/t2_judge/judge.py", "funnel/t2_judge/batch.py"} <= names
    roles = set()
    for path in files:
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, ast.Constant) and node.value in (ALLOWED_ROLE, *FORBIDDEN_ROLES):
                roles.add(node.value)
    assert roles == {ALLOWED_ROLE}
    project_imports = {m.split(".")[0] for p in files for m, _ in imported_modules(REPO, p) if m.split(".")[0] in PROJECT_PACKAGES}
    assert project_imports == {"funnel", "core", "scripts"}  # exactly the allowlist, and imports were really extracted
    scripts_modules = {".".join(m.split(".")[:2]) for p in files for m, _ in imported_modules(REPO, p) if m.startswith("scripts")}
    assert scripts_modules == {"scripts.frozen"}
    assert set(ESCAPE_EXCEPTIONS) <= names  # every exception names a file that exists
    assert all(top in sys.stdlib_module_names for top in ESCAPE_MODULES)


def test_the_review_page_modules_are_inside_the_rules():
    """funnel/t3_review/ is written by another agent; it gets no exception."""
    review = REPO / "funnel" / "t3_review"
    if not any(review.glob("*.py")):
        pytest.skip("funnel/t3_review has no modules yet")
    violations = [v for p in sorted(review.rglob("*.py")) for v in check_funnel_file(REPO, p)]
    assert not violations, "\n".join(str(v) for v in violations)
    assert not any(k.startswith("funnel/t3_review") for k in ESCAPE_EXCEPTIONS)


# ------------------------------------------------------------------------------------- the teeth


def _tree(tmp_path: Path) -> Path:
    for package in ("funnel", "funnel/t1_classifier", "funnel/t2_judge", "funnel/t3_review", "core", "harness", "scripts",
                    "analysis", "pipeline", "console", "console/api"):
        (tmp_path / package).mkdir(parents=True, exist_ok=True)
        (tmp_path / package / "__init__.py").write_text("")
    (tmp_path / "scripts" / "frozen.py").write_text("import hashlib\n")
    (tmp_path / "scripts" / "helper.py").write_text("from analysis import metrics\n")
    (tmp_path / "analysis" / "metrics.py").write_text("x = 1\n")
    (tmp_path / "core" / "ch.py").write_text("def client(role, prefix=None):\n    return role\n")
    return tmp_path


def _bad_cases() -> list:
    cases = []
    for src in sorted(BAD.glob("*.py.txt")):
        header = src.read_text().splitlines()[0]
        place = header.split("place:")[1].split("expect:")[0].strip()
        expect = header.split("expect:")[1].strip()
        cases.append(pytest.param(src, place, expect, id=src.name.removesuffix(".py.txt")))
    return cases


@pytest.mark.parametrize(("src", "place", "expect"), _bad_cases())
def test_a_deliberately_bad_module_is_caught(tmp_path, src, place, expect):
    root = _tree(tmp_path)
    (root / place).write_text(src.read_text())
    violations = check_repo(root)
    if expect == "clean":
        assert violations == []
        return
    assert violations, f"{src.name}: the checker reported nothing"
    assert any(v.rule == expect and v.path == place for v in violations), [str(v) for v in violations]


# The ten modules an independent reviewer got past the first (blacklist) version of this test.
REVIEW_HOLES = {
    "console import (console reads truth unblinded)": ("from console.api import db\n", "funnel imports console"),
    "scripts.grant_score_v2 import (moves staging rows as ingest_rw)": ("from scripts import grant_score_v2\n", "funnel imports scripts"),
    "another harness module": ("from harness import scorers\n", "funnel imports harness"),
    "SQL literal naming truth and staging": (
        "def f(client):\n    return client.query('SELECT run_id, label FROM truth.labels UNION ALL SELECT 1, 2 FROM blind_staging.traces')\n",
        "string names another database"),
    "getattr on Dbs": ("def f(client, names):\n    return client.query(f\"SELECT * FROM {getattr(names, 'tru' + 'th')}.labels\")\n",
                       "getattr() with a computed attribute name"),
    "computed role under another alias": (
        "from core import ch\nROLE = 'ana' + 'lyst'\ndef f():\n    import core.ch as database\n    return database.client(ROLE)\n",
        "ch.client() with a role that is not the literal 'funnel_ro'"),
    "subprocess to the analysis export for a scoring set": (
        "import subprocess, sys\ndef f():\n    subprocess.run([sys.executable, '-m', 'analysis.export_tuning_labels', '--blind-set', 'score_v2'])\n",
        "funnel uses subprocess"),
    "non-constant dynamic import": ("import importlib\ndef f():\n    return importlib.import_module('.'.join(['analysis', 'metrics']))\n",
                                    "funnel uses importlib"),
    "transitive: funnel -> scripts.helper -> analysis": ("from scripts import helper\n", "funnel imports scripts"),
    "direct clickhouse_connect with an env password": (
        "import os, clickhouse_connect\ndef f(p):\n    return clickhouse_connect.get_client(username=p + 'ANALYST'.lower(), "
        "password=os.environ['CLICKHOUSE_ANALYST_PASSWORD'])\n", "direct ClickHouse connection"),
}


@pytest.mark.parametrize("name", sorted(REVIEW_HOLES))
def test_each_hole_the_reviewer_found_is_closed(tmp_path, name):
    source, expect = REVIEW_HOLES[name]
    root = _tree(tmp_path)
    (root / "funnel" / "planted.py").write_text(source)
    rules = [v.rule for v in check_repo(root) if v.path == "funnel/planted.py"]
    assert any(rule.startswith(expect) for rule in rules), (name, rules)


def test_transitive_reach_is_reported_with_its_chain(tmp_path):
    """An allowlisted module that itself imports a forbidden one: the funnel file is blamed, with the chain."""
    root = _tree(tmp_path)
    (root / "core" / "leaky.py").write_text("from analysis import metrics\n")
    (root / "funnel" / "innocent.py").write_text("from core import leaky\n")
    rules = [v.rule for v in check_repo(root) if v.path == "funnel/innocent.py"]
    assert rules == ["funnel reaches analysis through funnel/innocent.py -> core/leaky.py -> analysis/metrics.py"]
    assert any(v.rule == "core imports analysis" for v in check_repo(root))  # and core's own rule fires too


def test_bad_fixtures_cover_every_rule():
    expects = {p.values[2] for p in _bad_cases()}
    assert {"funnel imports harness.labeler", "funnel imports analysis", "role string 'analyst'", "attribute .truth",
            "attribute .raw", "harness/labeler.py imports funnel", "core imports pipeline",
            "ch.client() with a role that is not the literal 'funnel_ro'", "clean"} <= expects


def test_each_forbidden_import_and_role_is_reported_separately(tmp_path):
    root = _tree(tmp_path)
    (root / "funnel" / "good_module.py").write_text((BAD / "funnel_clean.py.txt").read_text())
    (root / "funnel" / "many.py").write_text(
        "import pipeline\nimport analysis.stats\nfrom harness import labeler\nfrom harness import refusal\nimport scripts\n"
        "ROLES = ['ingest_rw', 'admin', 'funnel_ro']\n"
        "def f(names):\n    return names.staging, names.blind, 'SELECT 1 FROM ops.audit_log'\n"
    )
    rules = sorted(v.rule for v in check_repo(root) if v.path == "funnel/many.py")
    assert rules == ["attribute .staging", "funnel imports analysis", "funnel imports harness", "funnel imports harness.labeler",
                     "funnel imports pipeline", "funnel imports scripts", "role string 'admin'", "role string 'ingest_rw'",
                     "string names another database, role or package: 'ops.'"]
    (root / "core" / "leaky.py").write_text("from analysis import metrics\nimport harness.setup\n")
    core_rules = sorted(v.rule for v in check_repo(root) if v.path == "core/leaky.py")
    assert core_rules == ["core imports analysis", "core imports harness"]


def test_escape_calls_are_flagged_but_ordinary_look_alikes_are_not(tmp_path):
    root = _tree(tmp_path)
    (root / "funnel" / "fine.py").write_text("import re\nimport os\nRX = re.compile('x')\nHERE = os.path.join('a', 'b')\n")
    assert check_repo(root) == []
    (root / "funnel" / "fine.py").write_text(
        "import os\ndef f(src):\n    exec(src)\n    eval(src)\n    os.system('python -m anything')\n    return __import__('json')\n")
    assert sorted(v.rule.split(" (")[0] for v in check_repo(root)) == [
        "funnel calls __import__()", "funnel calls eval()", "funnel calls exec()", "funnel calls system()"]


def test_docstrings_may_explain_the_rules_but_code_strings_may_not_name_truth(tmp_path):
    root = _tree(tmp_path)
    (root / "funnel" / "doc.py").write_text(
        '"""The analyst role joins blind.flags to truth.labels in analysis.metrics; this module never does."""\n'
        "def f():\n    \"\"\"Nothing here reads raw.runs.\"\"\"\n    return 'SELECT * FROM {blind}.flags'\n")
    assert check_repo(root) == []
    (root / "funnel" / "doc.py").write_text("QUERY = 'SELECT arm FROM raw.runs'\nNOTE = 'ask the analyst'\n")
    assert sorted(v.rule for v in check_repo(root)) == [
        "string names another database, role or package: 'analyst'", "string names another database, role or package: 'raw.'"]
