"""Read and edit the project's markdown records: gates, questions, state, log, decisions.

Reading is structural parsing of the record formats (gate files, the questions file, state, log, decisions).

Writing is deliberately narrow: ticking or unticking a gate item with an evidence note is the only
edit. It rewrites exactly the line it names and leaves every other byte of the file as it was
(line endings included); the file is replaced atomically (temp file in the same directory, fsync,
rename), and only when the caller names the sha256 of the bytes it read.

Owner-only lines are never written here (owner decision of 2026-12-01, answering QC finding S-01):
a gate's sign-off line ("Approved to ..."), a v2 rung approval row and the `Answer:` line of a
[HUMAN] question. They are parsed for display, and the parser offers a template of the exact line
the owner pastes into the file by hand (I-14, I-16). Nothing in this module decides anything for
the owner.
"""

from __future__ import annotations

import functools
import hashlib
import os
import re
import subprocess
import tempfile
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from markdown_it import MarkdownIt

_md = MarkdownIt("commonmark", {"html": False, "linkify": False}).enable("table")

BLANK_RE = re.compile(r"^[_\s.$]*$")
GATE_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")
ITEM_RE = re.compile(r"^(?P<indent>\s*)- \[(?P<mark>[ xX])\] (?P<body>.*)$")
EVIDENCE_RE = re.compile(r"^(?P<text>.*?)(?P<sep>\s+)evidence:(?P<gap>[ \t]*)(?P<evidence>.*)$")
SIGNOFF_RE = re.compile(
    r"^(?P<label>.*?):(?P<g1>[ \t]*)(?P<approved>.*?)(?P<s1>[ \t]{2,})Name:(?P<g2>[ \t]*)(?P<name>.*?)"
    r"(?P<s2>[ \t]{2,})Date:(?P<g3>[ \t]*)(?P<date>.*?)$"
)
Q_HEAD_RE = re.compile(r"^## (?P<id>Q-\d+)\s+(?P<title>.*?)\s*\((?P<meta>[^()]*status:[^()]*)\)\s*$")
Q_STATUS_RE = re.compile(r"status:\s*([A-Za-z_-]+)")
Q_OPENED_RE = re.compile(r"opened\s+([0-9T:\-Z]+)")
ANSWER_RE = re.compile(r"^Answer:(?P<gap>[ \t]*)(?P<answer>.*?)$")
ANSWER_TAIL_RE = re.compile(r"\s*\(owner,\s*([^)]*)\)\s*$")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


class EditError(ValueError):
    """An edit was refused. `status` is the HTTP status the API should return."""

    def __init__(self, message: str, status: int = 400) -> None:
        super().__init__(message)
        self.status = status


# ------------------------------------------------------------------------------------- helpers


def render(markdown: str) -> str:
    """Markdown -> HTML with raw HTML disabled (the files are local, but the rule costs nothing)."""
    return _md.render(markdown)


def render_inline(markdown: str) -> str:
    return _md.renderInline(markdown)


_REPO_LINK_RE = re.compile(r'<a href="\.\./([^"#?]+)(?:#[^"]*)?"')


def gate_links(html: str) -> str:
    """A gate lives in gates/, so its evidence links read `../docs/...`. In the console that address
    is no page; point each at the read-only file route instead (`GET /api/project/file`), in a new tab."""
    return _REPO_LINK_RE.sub(lambda m: f'<a href="/api/project/file?path={m.group(1)}" target="_blank" rel="noopener"', html)


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def is_blank(value: str) -> bool:
    """True for an unfilled template slot such as `____` or `$__.__`."""
    return bool(BLANK_RE.match(value))


def split_lines(data: bytes) -> list[bytes]:
    """Lines with their endings kept, so b"".join(lines) == data always."""
    return data.splitlines(keepends=True)


def _body_and_eol(line: bytes) -> tuple[str, bytes]:
    stripped = line.rstrip(b"\r\n")
    # A file that is not UTF-8 still parses (so its checkboxes are counted); edits to it are refused.
    return stripped.decode("utf-8", errors="replace"), line[len(stripped):]


# Unicode categories that can break or disguise a line: controls (Cc), format characters such as
# zero-width and bidi marks (Cf), line and paragraph separators (Zl, Zp), surrogates (Cs).
_FORBIDDEN_CATEGORIES = {"Cc", "Cf", "Zl", "Zp", "Cs"}
# Markdown that would forge structure at the start of a line: a heading, a table row, a checkbox.
_STRUCTURE_RE = re.compile(r"^(?:#|\||[-*+]\s*\[|\d{1,3}[.)]\s*\[)")
_PIPES = ("|", "\uff5c", "\u2502", "\u01c0", "\u2223")
ISO_DATE_RE = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$", re.ASCII)
CONTENT_RE = re.compile(r"[A-Za-z0-9]{3,}")


def one_line(value: str, field: str, *, max_len: int = 2000, required: bool = False, table_cell: bool = False) -> str:
    """Owner-supplied text must stay on its line and must not forge structure.

    Refused: anything `str.splitlines()` would split (so no reader of the file, however it splits
    lines, can see more than one line), any control, format, separator or surrogate character, a
    value that begins like a heading, a table row or a checkbox, and, for a value written into a
    table cell, any pipe. The value is NFC-normalised.
    """
    try:
        value = unicodedata.normalize("NFC", value).strip()
    except (UnicodeError, TypeError) as exc:
        raise EditError(f"{field} is not valid text") from exc
    if required and not value:
        raise EditError(f"{field} is required")
    if len(value.splitlines()) > 1 or any(unicodedata.category(c) in _FORBIDDEN_CATEGORIES for c in value):
        raise EditError(f"{field} must be a single line of plain text (no line breaks, control or invisible characters)")
    if _STRUCTURE_RE.match(value):
        raise EditError(f"{field} must not begin like a heading, a table row or a checkbox")
    if table_cell and any(p in value for p in _PIPES):
        raise EditError(f"{field} is written into a table cell and cannot contain a pipe")
    if len(value) > max_len:
        raise EditError(f"{field} is longer than {max_len} characters")
    return value


# Words that stand in for evidence without being any (QC S-02). Compared after lower-casing and
# stripping punctuation, so "TBD.", "(todo)" and "N/A" are all caught, as is any run made only of them.
PLACEHOLDER_WORDS = frozenset({
    "tbd", "tba", "todo", "to do", "to be done", "n/a", "na", "none", "nil", "null", "pending", "wip", "fixme", "xxx",
    "xx", "x", "yes", "y", "ok", "okay", "done", "ticked", "checked", "complete", "completed", "see above", "see below",
    "above", "below", "later", "soon", "placeholder", "evidence", "evidence here", "test", "tested", "asdf", "foo",
    "bar", "lorem ipsum", "same", "same as above", "ditto", "?", "-", "...", "…", "na.", "n.a.",
})
_PLACEHOLDER_SPLIT_RE = re.compile(r"[\s,;/|+&]+")


def is_placeholder(value: str) -> bool:
    """True for text that only stands in for evidence: blank slots, dashes, dots, TBD, TODO, N/A, x ...."""
    text = unicodedata.normalize("NFKC", value or "").strip().lower()
    if is_blank(text) or not re.search(r"[a-z0-9]", text):
        return True
    bare = text.strip(" \t._-*?!()[]{}<>'\"`:")
    if bare in PLACEHOLDER_WORDS or text in PLACEHOLDER_WORDS:
        return True
    words = [w.strip("._-*?!()[]{}<>'\"`:") for w in _PLACEHOLDER_SPLIT_RE.split(text)]
    words = [w for w in words if w]
    return bool(words) and all(w in PLACEHOLDER_WORDS for w in words)


def has_content(value: str) -> bool:
    """Evidence must say something: not a template slot or a placeholder word, and at least one run of
    three letters or digits."""
    return not is_blank(value) and not is_placeholder(value) and bool(CONTENT_RE.search(value))


# ------------------------------------------------------------- evidence names something checkable
#
# QC S-02: words alone ("abc", "lol", "Not applicable", "will do", "pytest output") are not evidence.
# A tick needs at least ONE concrete reference that a reader can check:
#
#   * a path in the repository that exists (`tests/unit/test_x.py::test_y`,
#     `sql/queries/one_run.sql:3`);
#   * a commit (7 to 40 hex digits) or a tag that exists in the repository's git;
#   * a pytest count line (`84 passed`, `3 failed, 81 passed in 12.3s`);
#   * a URL (`https://...`);
#   * a SQL query (`SELECT ... FROM ...`);
#   * a run id (a UUID);
#   * an ADR or question id that exists in docs/DECISIONS.md / docs/QUESTIONS.md (`ADR-009`, `Q-14`).
#
# Evidence that says the work is not done (TBD, TODO, FIXME, "will do") is refused even next to a
# reference, and so is evidence that imitates an owner line (QC R-S-06).

INCOMPLETE_RE = re.compile(r"(?i)\b(?:tbd|tba|todo|fixme|will\s+do|to\s+be\s+done)\b")
OWNER_LINE_RE = re.compile(
    r"(?i)\bapproved\s+to\b|\bname\s*:.*\bdate\s*:|^\s*answer\s*:|\bstatus\s*:\s*answered\b|\(\s*owner\s*,")
PYTEST_COUNT_RE = re.compile(r"\b\d+\s+(?:passed|failed|errors?|skipped|xfailed|xpassed)\b", re.I)
URL_RE = re.compile(r"\bhttps?://[A-Za-z0-9.-]+\.[A-Za-z]{2,}\S*", re.I)
SQL_RE = re.compile(r"(?is)\bselect\b.+?\bfrom\s+[A-Za-z_]")
UUID_RE = re.compile(r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b", re.I)
SHA_TOKEN_RE = re.compile(r"^(?=[0-9a-f]*[0-9])(?=[0-9a-f]*[a-f])[0-9a-f]{7,40}$")
TAG_TOKEN_RE = re.compile(r"^[a-z0-9]+(?:[-.][a-z0-9]+)+$")
DOC_ID_RE = re.compile(r"\b(ADR-\d{3}|Q-\d{2,3})\b")
_TOKEN_TRIM = " \t`'\"()[]{}<>,;!?"
EVIDENCE_RULE = ("evidence must name something a reader can check: a repository path that exists (docs/evidence/..., "
                 "tests/...py::test_name, sql/queries/...), a commit or tag in git, a pytest count line (\"84 passed\"), "
                 "a URL, a SQL query (SELECT ... FROM ...), a run id, or an existing ADR-NNN / Q-NN")


@functools.lru_cache(maxsize=512)
def _git_has(root: str, ref: str) -> bool:
    try:
        out = subprocess.run(["git", "-C", root, "rev-parse", "-q", "--verify", ref], capture_output=True, timeout=5,
                             check=False, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        return False
    return out.returncode == 0


def _path_exists(root: Path, token: str) -> bool:
    token = token.rstrip(".:")
    for sep in ("::", "#"):
        token = token.split(sep, 1)[0]
    token = re.sub(r":\d+(?:-\d+)?$", "", token)
    if not token or token.startswith(("/", "~")) or ".." in Path(token).parts or "\x00" in token:
        return False
    if "/" not in token and not re.search(r"\.[A-Za-z0-9]{1,6}$", token):
        return False  # a bare word is not a path
    try:
        base = root.resolve()
        target = (base / token).resolve()
        return target.is_relative_to(base) and target.exists()
    except (OSError, ValueError):
        return False


def evidence_reference(value: str, root: Path) -> str:
    """The first concrete reference found in `value` ('' when there is none). See the rule above."""
    if PYTEST_COUNT_RE.search(value):
        return "pytest count"
    if URL_RE.search(value):
        return "url"
    if SQL_RE.search(value):
        return "sql query"
    if UUID_RE.search(value):
        return "run id"
    for doc_id in DOC_ID_RE.findall(value):
        doc = root / "docs" / ("DECISIONS.md" if doc_id.startswith("ADR") else "QUESTIONS.md")
        try:
            if re.search(rf"^## {re.escape(doc_id)}\b", doc.read_text(encoding="utf-8", errors="replace"), re.M):
                return "doc id"
        except OSError:
            continue
    tokens = [t.strip(_TOKEN_TRIM) for t in value.split()]
    for token in tokens:
        if _path_exists(root, token):
            return "path"
    git_root = str(root.resolve())
    checks = 0
    for token in tokens:
        if checks >= 8:
            break
        if SHA_TOKEN_RE.match(token.lower()):
            checks += 1
            if _git_has(git_root, f"{token.lower()}^{{commit}}"):
                return "commit"
        elif TAG_TOKEN_RE.match(token):
            checks += 1
            if _git_has(git_root, f"refs/tags/{token}"):
                return "tag"
    return ""


def evidence_problem(value: str, root: Path) -> str:
    """Why `value` is not acceptable evidence for a tick ('' when it is)."""
    if not has_content(value):
        return ("evidence is required to tick a gate item (I-16), and it must say something; not a placeholder such as "
                "TBD, TODO, N/A, -, ____ or ...")
    if INCOMPLETE_RE.search(value):
        return "the evidence says the work is not done (TBD, TODO, FIXME, will do); tick the item when it is"
    if OWNER_LINE_RE.search(value) or SIGNOFF_RE.match(value):
        return ("evidence must not look like a sign-off, a rung approval or an answer line: those have their own forms "
                "on the Workflow page")
    if not evidence_reference(value, root):
        return EVIDENCE_RULE
    return ""


# ------------------------------------------------------------ items only the owner can confirm
#
# QC R-S-05: an item whose text asserts an owner action ("Owner has filled .env", "Owner approval
# recorded for each rung", "... reviewed by the owner", "the owner accepts the shortfall") is not
# tickable from the console. It is shown read-only with the line the owner pastes by hand.

OWNER_ACTOR_RE = re.compile(
    r"(?i)^\W*owner\b"
    r"|\bowner(?:'s)?\s+(?:has|have|had|is|was|accepts?|accepted|approves?|approved|approval|decides?|decided|signs?|"
    r"signed|confirms?|confirmed|reviews?|reviewed|agrees?|agreed|fills?|filled|sees|saw|seen)\b"
    r"|\b(?:reviewed|approved|accepted|signed|confirmed|decided|filled)\s+by\s+(?:the\s+)?owner\b")


def owner_only_item(text: str) -> bool:
    """True when a gate item's text names the owner as the one who acts (I-16)."""
    return bool(OWNER_ACTOR_RE.search(text))


MANUAL = ("To change an item, clear the sign-off first (Workflow, \u201cClear the sign-off\u201d), then tick or untick it and sign again.")


def refuse_symlink(path: Path) -> None:
    """Refuse a symlinked file or directory BEFORE resolving it (lstat, never stat)."""
    try:
        if path.is_symlink() or path.parent.is_symlink():
            raise EditError("the target is a symbolic link; the console only edits plain files", status=404)
    except OSError as exc:
        raise EditError("the target cannot be examined", status=404) from exc


def atomic_write(path: Path, data: bytes, *, expected_sha: str | None = None) -> None:
    """Replace `path` with `data` in one rename; readers never see a half-written file.

    With `expected_sha`, the file is read again immediately before the rename and the write is
    refused (EditError 409, nothing replaced) if it no longer has that sha256: an edit made by hand
    since the caller read the file is never silently overwritten (QC R-S-04)."""
    mode = path.stat().st_mode & 0o777
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp, mode)
        if expected_sha is not None and sha256(path.read_bytes()) != expected_sha:
            raise EditError("the file changed while this edit was being recorded (a hand edit?); nothing was written. "
                            "Reload and try again", status=409)
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


SHA_RE = re.compile(r"^[0-9a-f]{64}$")


def _check_sha(data: bytes, expected_sha: str | None) -> None:
    """Every write names the bytes it was computed from (QC S-11): without it two concurrent edits
    could each start from a file the other has already replaced."""
    if not expected_sha or not SHA_RE.match(expected_sha):
        raise EditError("expected_sha (the sha256 of the file as last read) is required for every edit", status=428)
    if expected_sha != sha256(data):
        raise EditError("the file changed since it was read; reload and try again", status=409)


@dataclass(frozen=True)
class Edit:
    """A computed edit: the new file bytes plus what changed, ready to audit and write."""

    path: Path
    before: bytes
    after: bytes
    changed_lines: list[int]  # 1-based
    summary: dict[str, Any]

    @property
    def sha_before(self) -> str:
        return sha256(self.before)

    @property
    def sha_after(self) -> str:
        return sha256(self.after)


# --------------------------------------------------------------------------------------- gates


def gate_path(gates_dir: Path, gate_id: str) -> Path:
    """Resolve a gate id to its file. Refuses anything that is not a plain `gates/<id>.md`."""
    if not GATE_ID_RE.match(gate_id):
        raise EditError("invalid gate id", status=404)
    refuse_symlink(gates_dir / f"{gate_id}.md")
    root = gates_dir.resolve()
    path = (root / f"{gate_id}.md").resolve()
    if path.parent != root or not path.is_file() or path.is_symlink():
        raise EditError(f"no gate file for {gate_id!r}", status=404)
    return path


def _parse_item(body: str) -> tuple[str, str | None, bool]:
    """(text, evidence or None when the item has no evidence slot, evidence_is_blank)."""
    m = EVIDENCE_RE.match(body)
    if not m:
        return body.strip(), None, True
    evidence = m.group("evidence").strip()
    return m.group("text").strip(), ("" if is_blank(evidence) else evidence), is_blank(evidence)


CHECKBOXISH_RE = re.compile(r"^\s*(?:[-*+]|\d{1,3}[.)])\s*\[[^\]\n]{0,3}\]")


def _is_utf8(data: bytes) -> bool:
    try:
        data.decode("utf-8")
    except UnicodeDecodeError:
        return False
    return True


def _require_editable(data: bytes, name: str) -> None:
    if not _is_utf8(data):
        raise EditError(f"{name} is not valid UTF-8; fix the file by hand before editing it here", status=422)


def parse_gate(gate_id: str, data: bytes) -> dict[str, Any]:
    lines = [_body_and_eol(raw)[0] for raw in split_lines(data)]
    title = ""
    budget_line = ""
    rules = ""
    section = ""
    items: list[dict[str, Any]] = []
    tables: list[dict[str, Any]] = []
    signoff: dict[str, Any] | None = None
    notes: dict[str, Any] | None = None
    i = 0
    while i < len(lines):
        line = lines[i]
        if line.startswith("# ") and not title:
            title = line[2:].strip()
        elif line.startswith("## "):
            section = line[3:].strip()
        elif line.startswith("Budget ceiling:"):
            budget_line = line.strip()
        elif line.startswith("Rules:"):
            rules = line[len("Rules:"):].strip()
        elif m := ITEM_RE.match(line):
            text, evidence, _ = _parse_item(m.group("body"))
            owner_only = owner_only_item(text)
            items.append({
                "index": len(items),
                "line": i + 1,
                "section": section,
                "kind": "acceptance" if section.lower().startswith("acceptance") else "checklist",
                "ticked": m.group("mark") in "xX",
                "text": text,
                "text_html": gate_links(render_inline(text)),
                "evidence": evidence or "",
                "evidence_html": gate_links(render_inline(evidence)) if evidence else "",
                "has_evidence_slot": evidence is not None,
                # Asserts an owner action (QC R-S-05): read-only here; `raw` and `template` feed the
                # "line to paste" helper. The console never writes this line.
                "owner_only": owner_only,
                **({"raw": line, "template": item_template(m)} if owner_only else {}),
            })
        elif line.startswith("|") and section and not section.lower().startswith("owner sign"):
            block = []
            start = i
            while i < len(lines) and lines[i].startswith("|"):
                block.append(lines[i])
                i += 1
            rows = [[c.strip() for c in row.strip().strip("|").split("|")] for row in block]
            if len(rows) >= 2:
                tables.append({"section": section, "line": start + 1, "header": rows[0],
                               "rows": [[gate_links(render_inline(c)) for c in r] for r in rows[2:]]})
            continue
        elif section.lower().startswith("owner sign"):
            sm = SIGNOFF_RE.match(line)
            if sm and signoff is None:
                approved, name, date = (sm.group(k).strip() for k in ("approved", "name", "date"))
                signoff = {
                    "line": i + 1,
                    "label": sm.group("label").strip().strip('"'),
                    "approved": "" if is_blank(approved) else approved,
                    "name": "" if is_blank(name) else name,
                    "date": "" if is_blank(date) else date,
                    # For display only: the line as it is, and the same line with the owner's three slots
                    # as tokens. The console never writes it; the owner pastes the filled line by hand.
                    "raw": line,
                    "template": signoff_template(sm),
                }
                signoff["signed"] = bool(signoff["approved"] and signoff["name"] and signoff["date"])
            elif line.startswith("Notes:") and notes is None:
                notes = {"line": i + 1, "text": line[len("Notes:"):].strip()}
        i += 1
    ceiling = None
    spent = None
    if budget_line:
        cm = re.search(r"Budget ceiling:\s*(.*?)\s{2,}Spent:", budget_line)
        ceiling = cm.group(1).strip() if cm else budget_line.split(":", 1)[1].strip()
        sm2 = re.search(r"Spent:\s*(\S+)", budget_line)
        spent = None if not sm2 or is_blank(sm2.group(1)) else sm2.group(1)
    n_ticked = sum(1 for it in items if it["ticked"])
    return {
        "id": gate_id,
        "title": re.sub(r"^Gate:\s*", "", title),
        "file": f"gates/{gate_id}.md",
        "sha256": sha256(data),
        "budget_ceiling_text": ceiling,
        "spent_text": spent,
        "rules": rules,
        "items": items,
        "tables": tables,
        "signoff": signoff,
        # Lines that look like a checkbox but are not in the one form the parser edits (`- [ ] text`).
        # A gate with any of these is never signed: the parser must not miss an item.
        "unclassified": [n + 1 for n, text in enumerate(lines) if CHECKBOXISH_RE.match(text) and not ITEM_RE.match(text)],
        "encoding_ok": _is_utf8(data),
        "notes": notes["text"] if notes else "",
        "rungs": rung_rows(data),
        "progress": {
            "ticked": n_ticked,
            "total": len(items),
            "acceptance_ticked": sum(1 for it in items if it["ticked"] and it["kind"] == "acceptance"),
            "acceptance_total": sum(1 for it in items if it["kind"] == "acceptance"),
            "signed": bool(signoff and signoff["signed"]),
        },
    }


def item_template(m: re.Match[str]) -> str:
    """An item line ticked, with its evidence as a token, for the owner to paste by hand."""
    em = EVIDENCE_RE.match(m.group("body"))
    if em:
        body = f"{em.group('text')}{em.group('sep')}evidence:{em.group('gap') or ' '}{TOKENS['evidence']}"
    else:
        body = f"{m.group('body').rstrip()}   evidence: {TOKENS['evidence']}"
    return f"{m.group('indent')}- [x] {body}"


def edit_gate_item(path: Path, index: int, *, ticked: bool, evidence: str | None, expected_sha: str,
                   repo_root: Path | None = None, allow_owner_items: bool = False) -> Edit:
    """Tick or untick item `index` (0-based over the whole file) and set its evidence note.

    Ticking requires evidence that says something (I-16: never tick a gate item without evidence);
    placeholder text (TBD, TODO, N/A, -, ____, ..., x) never ticks an item and is never written as
    evidence. Unticking keeps the evidence text unless a new one is given. Replacing the evidence of a
    ticked item is allowed, and the summary carries the previous text so the audit row keeps both.
    A signed gate cannot be changed. `expected_sha` is required (QC S-11).

    Evidence must name something checkable (`evidence_problem`, QC S-02), resolved against
    `repo_root` (default: the parent of the gates directory). An item that asserts an owner action
    is not changed at all (QC R-S-05).
    """
    root = repo_root or path.parent.parent
    if type(ticked) is not bool:  # the API model is strict too; this guards every other caller
        raise EditError("ticked must be true or false")
    data = path.read_bytes()
    _check_sha(data, expected_sha)
    _require_editable(data, path.name)
    gate = parse_gate(path.stem, data)
    if gate["signoff"] and gate["signoff"]["signed"]:
        raise EditError(f"this gate is signed; its items can no longer be changed. {MANUAL}", status=409)
    if index < 0 or index >= len(gate["items"]):
        raise EditError("no such gate item", status=404)
    item = gate["items"][index]
    if item["owner_only"] and not allow_owner_items:
        raise EditError("this item asserts something only the owner can confirm, so the console does not tick or untick "
                        "it; the owner edits it in the gate file by hand (I-16). The Workflow page shows the line to paste.",
                        status=409)
    raw_lines = split_lines(data)
    body, eol = _body_and_eol(raw_lines[item["line"] - 1])
    m = ITEM_RE.match(body)
    assert m is not None
    em = EVIDENCE_RE.match(m.group("body"))
    new_evidence = one_line(evidence, "evidence") if evidence is not None else item["evidence"]
    if ticked:
        # An item the owner confirms (allow_owner_items: the console, where the owner is the one acting)
        # needs a note that says something, not a checkable reference: their word is the evidence.
        problem = ("" if has_content(new_evidence or "") else "a note is required to tick this item") \
            if item["owner_only"] else evidence_problem(new_evidence or "", root)
        if problem:
            raise EditError(problem)
    if evidence is not None and new_evidence and not has_content(new_evidence):
        raise EditError("that evidence is a placeholder, not evidence (I-16); leave it empty instead")
    if evidence is not None and new_evidence and (OWNER_LINE_RE.search(new_evidence) or SIGNOFF_RE.match(new_evidence)):
        raise EditError("evidence must not look like a sign-off, a rung approval or an answer line")
    mark = "x" if ticked else " "
    if em:
        shown = new_evidence or "____"
        gap = em.group("gap") or " "
        new_body = f"{em.group('text')}{em.group('sep')}evidence:{gap}{shown}"
    elif new_evidence:
        new_body = f"{m.group('body').rstrip()}   evidence: {new_evidence}"
    else:
        new_body = m.group("body")
    new_line = f"{m.group('indent')}- [{mark}] {new_body}".encode() + eol
    after = b"".join([*raw_lines[: item["line"] - 1], new_line, *raw_lines[item["line"]:]])
    return Edit(path, data, after, [item["line"]] if after != data else [], {
        "gate": path.stem, "item": index, "text": item["text"], "ticked": ticked,
        "was_ticked": item["ticked"], "evidence": new_evidence, "previous_evidence": item["evidence"],
        "evidence_replaced": bool(item["evidence"]) and new_evidence != item["evidence"],
    })


# ------------------------------------------------------------------ owner-only lines: display only

# Tokens in a template that the owner's own words replace. The front end substitutes them locally
# for a copy-to-clipboard helper; nothing is ever sent back to the API.
TOKENS = {"approved": "{approved}", "name": "{name}", "date": "{date}", "estimate": "{estimate}",
          "approved_by": "{approved_by}", "answer": "{answer}", "evidence": "{evidence}"}


def signoff_template(m: re.Match[str]) -> str:
    """The sign-off line with its three owner slots as tokens, spacing kept, so the parser (and the
    I-16 check) reads the filled line exactly as it reads the template."""
    return (f"{m.group('label')}:{m.group('g1') or ' '}{TOKENS['approved']}{m.group('s1')}Name:{m.group('g2') or ' '}"
            f"{TOKENS['name']}{m.group('s2')}Date:{m.group('g3') or ' '}{TOKENS['date']}")


def rung_template(body: str, header: list[str]) -> str | None:
    """A rung approval row with its owner cells as tokens; None when the table lacks those columns."""
    wanted = {"estimate at approval": TOKENS["estimate"], "approved by": TOKENS["approved_by"], "date": TOKENS["date"]}
    if any(k not in header for k in wanted):
        return None
    indent = body[: len(body) - len(body.lstrip())]
    cells = [c.strip() for c in body.strip().strip("|").split("|")]
    if len(cells) < len(header):
        cells += [""] * (len(header) - len(cells))
    for name, token in wanted.items():
        cells[header.index(name)] = token
    return indent + "| " + " | ".join(cells) + " |"


def rung_rows(data: bytes) -> list[dict[str, Any]]:
    """Rows of a gate's "Rung approvals" table with their line numbers and cell names."""
    lines = [_body_and_eol(raw)[0] for raw in split_lines(data)]
    start = next((i for i, line in enumerate(lines) if line.lstrip().startswith("#") and "rung approvals" in line.lower()), None)
    if start is None:
        return []
    header: list[str] | None = None
    out: list[dict[str, Any]] = []
    for i in range(start + 1, len(lines)):
        stripped = lines[i].strip()
        if stripped.startswith("#"):
            break
        if not stripped.startswith("|"):
            if header is not None and out:
                break
            continue
        cells = [c.strip() for c in stripped.strip("|").split("|")]
        if header is None:
            header = [c.lower() for c in cells]
            continue
        if all(set(c) <= set("-: ") for c in cells):
            continue
        row = dict(zip(header, cells, strict=False))
        if row.get("rung"):
            out.append({"line": i + 1, "rung": row["rung"], "cells": row, "header": header,
                        "approved": bool(row.get("approved by", "").strip(" _.-")) and bool(row.get("date", "").strip(" _.-")),
                        "raw": lines[i], "template": rung_template(lines[i], header)})
    return out


# ----------------------------------------------------------------------------------- questions

_Q_FIELDS = ("Context", "Options", "Blocking", "Default", "Answer")


# What a question blocks, in project order. The first pattern that matches names the group, so a
# question that blocks two things is listed under the earlier one.
BLOCK_GROUPS: tuple[tuple[str, str], ...] = (
    ("v0", r"\bV0-|\bv0\b(?! and)"),
    ("v1 shakedown", r"V1-R3|shakedown"),
    ("v1 freeze", r"env-v1-frozen|end of v1"),
    ("v1", r"\bV1-"),
    ("pre-registration", r"V2-S0|pre-registration|prereg"),
    ("v2", r"\bV2-|\bv2-"),
    ("v3", r"\bV3-"),
    ("v4", r"\bV4-|carved_stream"),
)


LIST_ITEM_RE = re.compile(r"^\s*(?:[-*]|\d{1,2}[.)])\s+\S")

# The file's own guide ("What each question blocks, soonest first") names a stage for every open
# question, including the ones with no `Blocking:` line. Its headings are prose, so
# they are matched loosely; the group names and ranks are BLOCK_GROUPS'.
HINT_GROUPS: tuple[tuple[str, str], ...] = (
    ("v0", r"\bv0\b"),
    ("v1 shakedown", r"shakedown"),
    ("v1 freeze", r"v1 freeze|env-v1-frozen"),
    ("pre-registration", r"pre-registration|prereg"),
    ("v2", r"\bv2\b"),
    ("v3", r"\bv3\b"),
    ("v4", r"\bv4\b"),
)
GUIDE_LINE_RE = re.compile(r"^\s*[-*]\s+\*\*(?P<head>[^*]+?):?\*\*:?\s*(?P<rest>.*)$")
NOT_STATED = "not stated"


def guide_hints(preamble: list[str]) -> dict[str, str]:
    """Question id -> the guide heading that lists it (`Before v3 scoring`)."""
    out: dict[str, str] = {}
    for line in preamble:
        m = GUIDE_LINE_RE.match(line)
        if not m:
            continue
        for qid in re.findall(r"\bQ-\d+\b", m.group("rest")):
            out.setdefault(qid, m.group("head").strip().rstrip(":"))
    return out


def hint_group(hint: str) -> tuple[str, int]:
    ranks = {name: rank for rank, (name, _) in enumerate(BLOCK_GROUPS)}
    for name, pattern in HINT_GROUPS:
        if re.search(pattern, hint, re.I):
            return name, ranks.get(name, len(BLOCK_GROUPS))
    return NOT_STATED, len(BLOCK_GROUPS) + 1


def blocks_group(blocking: str) -> tuple[str, int]:
    """(group, rank) for a question's `Blocking:` text; ("", 99) when it blocks nothing."""
    if not blocking.strip() or blocking.strip().lower().startswith(("nothing", "none")):
        return "", 99
    for rank, (name, pattern) in enumerate(BLOCK_GROUPS):
        if re.search(pattern, blocking):
            return name, rank
    return "other", len(BLOCK_GROUPS)


def parse_questions(data: bytes) -> dict[str, Any]:
    lines = [_body_and_eol(raw)[0] for raw in split_lines(data)]
    questions: list[dict[str, Any]] = []
    current: dict[str, Any] | None = None
    last_field: str | None = None
    preamble: list[str] = []
    for i, line in enumerate(lines):
        head = Q_HEAD_RE.match(line)
        if head:
            meta = head.group("meta")
            status = Q_STATUS_RE.search(meta)
            opened = Q_OPENED_RE.search(meta)
            current = {
                "id": head.group("id"), "title": head.group("title").strip(), "line": i + 1,
                "title_html": render_inline(head.group("title").strip()),
                "status": status.group(1) if status else "open",
                "opened": opened.group(1) if opened else "",
                "body_lines": [],
                "context": "", "options": "", "blocking": "", "not_blocking": "", "default": "",
                "default_label": "", "answer": "", "answered_on": "", "answer_line": None,
            }
            questions.append(current)
            last_field = None
            continue
        if line.startswith("## "):
            current, last_field = None, None
            continue
        if current is None:
            if not questions and not line.startswith("# ") and (line.strip() or preamble):
                preamble.append(line)
            continue
        # A field line is `Name:` or `Name (qualifier):`; a sentence that merely starts with the
        # word ("Answering this early ...") is body text. `Answer` takes no qualifier.
        key = next((k for k in _Q_FIELDS if re.match(rf"^{k}\b[^:.\n]{{0,60}}:" if k != "Answer" else r"^Answer:", line)), None)
        if key is None and (line.lstrip().startswith("|") or LIST_ITEM_RE.match(line) or (last_field is None and line.strip())
                            or (line.startswith("  ") and line.strip() and current["body_lines"] and current["body_lines"][-1].strip())):
            # A table, a list or a paragraph that belongs to no field: kept as the question's body,
            # in order, and rendered as block markdown (a question may carry a table).
            current["body_lines"].append(line)
            last_field = None
            continue
        if key is None and not line.strip() and current["body_lines"]:
            current["body_lines"].append("")
        if key and ":" in line:
            label, value = line.split(":", 1)
            value = value.strip()
            if key == "Answer":
                current["answer_line"] = i + 1
                tail = ANSWER_TAIL_RE.search(value)
                text = ANSWER_TAIL_RE.sub("", value).strip()
                if not is_blank(text):
                    current["answer"] = text
                    current["answered_on"] = tail.group(1).strip() if tail and tail.group(1).strip() != "date" else ""
                last_field = None
            elif key == "Blocking":
                parts = re.split(r"\s{2,}Not blocking:\s*", value, maxsplit=1)
                current["blocking"] = parts[0].strip()
                current["not_blocking"] = parts[1].strip() if len(parts) > 1 else ""
                last_field = "blocking"
            elif key == "Default":
                current["default"] = value
                current["default_label"] = label.strip()
                last_field = "default"
            else:
                current[key.lower()] = value
                last_field = key.lower()
        elif line.strip() and last_field:
            current[last_field] = f"{current[last_field]} {line.strip()}".strip()
        elif not line.strip():
            last_field = None
    hints = guide_hints(preamble)
    for q in questions:
        body = "\n".join(q.pop("body_lines")).strip()
        q["body_html"] = _md.render(body) if body else ""
        q["blocking_stated"] = bool(q["blocking"].strip())
        q["blocking_hint"] = hints.get(q["id"], "")
        hinted = hint_group(q["blocking_hint"]) if q["blocking_hint"] else None
        if q["blocking_stated"]:
            # The file's guide ("What each question blocks, soonest first") decides the group when it names
            # the question; the question's own `Blocking:` line is the fallback.
            own = blocks_group(q["blocking"])
            q["blocks_group"], q["block_rank"] = hinted if hinted and hinted[0] != NOT_STATED and own[0] else own
        else:
            # No `Blocking:` line (QC D-15): the question is still listed, never silently dropped. What
            # it blocks is "not stated"; the file's own guide, when it names the question, sets the group.
            q["blocking"] = NOT_STATED + (f" in the question; the file's guide lists it under \u201c{q['blocking_hint']}\u201d"
                                          if q["blocking_hint"] else "")
            q["blocks_group"], q["block_rank"] = hint_group(q["blocking_hint"]) if q["blocking_hint"] else (NOT_STATED, len(BLOCK_GROUPS) + 1)
        # Answered means the owner's answer is there: the heading says so, or the line carries a real
        # date. A template line such as "Answer: fill the blanks ... ____ (owner, date)" is not one.
        q["answered"] = bool(q["answer"]) and (q["status"] == "answered" or bool(ISO_DATE_RE.match(q["answered_on"])))
        for f in ("context", "options", "blocking", "not_blocking", "default", "answer"):
            q[f"{f}_html"] = render_inline(q[f]) if q[f] else ""
        # Display only: the lines the owner edits by hand to answer, and the same lines filled with
        # tokens. The console never writes an answer (owner decision 2026-12-01, QC S-01).
        if q["answer_line"] is not None:
            q["answer_raw"] = lines[q["answer_line"] - 1]
            gap = ANSWER_RE.match(q["answer_raw"])
            q["answer_template"] = f"Answer:{(gap.group('gap') if gap else '') or ' '}{TOKENS['answer']} (owner, {TOKENS['date']})"
        else:
            q["answer_raw"], q["answer_template"] = "", f"Answer: {TOKENS['answer']} (owner, {TOKENS['date']})"
        q["heading_raw"] = lines[q["line"] - 1]
        q["heading_answered"] = Q_STATUS_RE.sub("status: answered", q["heading_raw"], count=1)
    return {"file": "docs/QUESTIONS.md", "sha256": sha256(data), "preamble": " ".join(p.strip() for p in preamble if p.strip()),
            "preamble_html": render("\n".join(preamble)) if preamble else "", "questions": questions}


# ------------------------------------------------------------------------- state, log, decisions


def _kv_line(line: str) -> dict[str, str]:
    """`Version: v1        Stage: V1-S4 (x)        Gate: gates/v1.md` -> dict."""
    out: dict[str, str] = {}
    for part in re.split(r"\s{2,}", line.strip()):
        if ":" in part:
            k, v = part.split(":", 1)
            out[k.strip().lower().replace(" ", "_")] = v.strip()
    return out


def parse_state(text: str) -> dict[str, Any]:
    head = re.search(r"^# STATE\s*\(updated:\s*(?P<updated>\S+)\s+by session\s+(?P<session>[^)]+)\)", text, re.M)
    fields: dict[str, str] = {}
    sections: dict[str, list[str]] = {}
    section: str | None = None
    for line in text.splitlines():
        if line.startswith("## "):
            section = line[3:].strip()
            sections[section] = []
        elif section is None and re.match(r"^[A-Z][A-Za-z ]+:", line):
            fields.update(_kv_line(line))
        elif section is not None and line.strip():
            # A bullet that wraps onto an indented line (no bullet of its own) continues the item
            # above it (QC D-17); only a new bullet, or an unindented line, starts a new item.
            if sections[section] and line[:1].isspace() and not re.match(r"^\s*[-*]\s+", line):
                sections[section][-1] = f"{sections[section][-1]} {line.strip()}"
            else:
                sections[section].append(re.sub(r"^\s*[-*]\s+", "", line).strip())

    def pick(prefix: str) -> list[str]:
        return next((v for k, v in sections.items() if k.lower().startswith(prefix)), [])

    # The Gate line can name several files ("gates/s0.md signed; gates/v0.md 10/12 ticked"): the current
    # gate is the one of the current stage (the Version line), not the first one named (tour QC #1).
    gate_ids = re.findall(r"gates/([a-z0-9_-]+)\.md", fields.get("gate", ""))
    version = fields.get("version", "").strip().lower()
    stage = re.match(r"v(\d)", version)
    stage_id = "s0" if version.startswith(("stage 0", "s0")) else (f"v{stage.group(1)}" if stage else "")
    gate_id = stage_id or (gate_ids[0] if gate_ids else "")
    lists = {"in_progress": pick("in progress"), "blocked": pick("blocked"), "next_action": pick("next action"),
             "do_not": pick("do not")}
    return {
        "file": "docs/STATE.md",
        "updated": head.group("updated") if head else "",
        "session": head.group("session").strip() if head else "",
        "version": fields.get("version", ""),
        "stage": fields.get("stage", ""),
        "gate": fields.get("gate", ""),
        "gate_id": gate_id,
        "last_tag": fields.get("last_tag", ""),
        "spend": fields.get("spend", ""),
        **lists,
        # The same items as inline HTML (markdown-it, raw HTML off), for pages that render them.
        **{f"{k}_html": [render_inline(item) for item in v] for k, v in lists.items()},
        "html": render(text),
    }


LOG_HEAD_RE = re.compile(r"^## (?P<session>S-\d+)\s+(?P<start>\S+)(?:\s+to\s+(?P<end>\S+))?\s*(?:version\s+(?P<version>.+))?$")


def parse_log(text: str) -> dict[str, Any]:
    entries: list[dict[str, Any]] = []
    current: dict[str, Any] | None = None
    body: list[str] = []

    def close() -> None:
        if current is not None:
            current["html"] = render("\n".join(body))
            entries.append(current)

    for line in text.splitlines():
        m = LOG_HEAD_RE.match(line)
        if m:
            close()
            current = {"session": m.group("session"), "start": m.group("start"), "end": m.group("end") or "",
                       "version": (m.group("version") or "").strip(), "fields": []}
            body = []
        elif current is not None:
            body.append(line)
            fm = re.match(r"^([A-Z][A-Za-z ]{1,20}):\s*(.*)$", line)
            if fm:
                current["fields"].append({"key": fm.group(1), "value": fm.group(2), "html": render_inline(fm.group(2))})
            elif line.strip() and current["fields"]:
                last = current["fields"][-1]
                last["value"] = f"{last['value']} {line.strip()}"
                last["html"] = render_inline(last["value"])
    close()
    return {"file": "docs/LOG.md", "entries": entries}


ADR_HEAD_RE = re.compile(r"^## (?P<id>ADR-\d+|BUG:)\s*(?P<title>.*?)\s*(?:\((?P<meta>[^()]*)\))?\s*$")


def parse_decisions(text: str) -> dict[str, Any]:
    adrs: list[dict[str, Any]] = []
    current: dict[str, Any] | None = None
    body: list[str] = []

    def close() -> None:
        if current is not None:
            current["html"] = render("\n".join(body).strip())
            adrs.append(current)

    for line in text.splitlines():
        m = ADR_HEAD_RE.match(line)
        if m:
            close()
            meta = [p.strip() for p in (m.group("meta") or "").split(",") if p.strip()]
            is_bug = m.group("id") == "BUG:"
            current = {
                "id": f"BUG-{len([a for a in adrs if a['bug']]) + 1}" if is_bug else m.group("id"),
                "bug": is_bug,
                "title": m.group("title"),
                "date": meta[0] if meta else "",
                "status": ", ".join(meta[1:]) if len(meta) > 1 else "",
            }
            body = []
        elif current is not None:
            body.append(line)
    close()
    return {"file": "docs/DECISIONS.md", "adrs": adrs}
