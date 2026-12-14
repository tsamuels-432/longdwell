"""Project state: STATE, LOG, DECISIONS, QUESTIONS, gates and the staged workflow.

Reads never touch ClickHouse, so these pages work when the server is down.

Writes (decision of 2026-12-01, reversing the earlier read-only rule: the person at the console is
the one who runs the project, and does these from the Workflow page):

* tick or untick a gate item with an evidence note (I-16: a tick needs evidence a reader can check;
  an item that says you did something yourself ("Owner has ...") is confirmed by the person at the
  console, so a plain note is enough there, and one is written when none is typed);
* fill or clear a gate's sign-off line ("Approved to ...": words, name, date);
* record or clear a v2 rung approval row (read by scripts/budget_check.py);
* answer a [HUMAN] question in docs/QUESTIONS.md (the `Answer:` line and `status: answered`), or
  clear the answer again.

The server checks what the page checks, and a little more (QC: Control/Settings/Workflow): a sign-off
says yes in words (`APPROVAL_WORDS`), the name is a person's (`budget_check.is_owner_name`), dates
are real, not in the future and not before 2024 (`_iso_date`), rungs are approved in ladder order with
a dollar estimate above $0 and within the rung's cumulative ceiling, and an answer is not a
placeholder (`ANSWER_PLACEHOLDERS`).

Every write names the sha256 of the file it read, takes a restore point first
(`console.api.configedit.snapshot`, so any of them can be undone), is recorded in `ops.audit_log`
with the actor `<display name> (console)` before the file is replaced, and is refused if that row
cannot be written. The whole edit holds an OS-level lock (fcntl) shared by every console process,
and the file's sha is checked again immediately before the atomic rename, so a hand edit saved
meanwhile is never overwritten (QC R-S-04). Each write changes only the lines it names.
"""

from __future__ import annotations

import contextlib
import fcntl
import os
import re
import threading
import time
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel, ConfigDict, Field, StrictBool

from console.api import audit, db, gitinfo, mddocs, prefs
from console.api.deps import Settings
from console.api.settings import ConsoleSettings
from core import config as cfg

router = APIRouter(prefix="/api/project", tags=["project"])

# The staged workflow. Order and names are fixed by the contract; budgets come
# from configs/budget.yaml, goals and task lists are parsed out of KICKOFF.md section 6 when that file is present.
STAGES: list[dict[str, Any]] = [
    {"id": "s0", "label": "Stage 0", "name": "Bootstrap", "gate": "s0", "section": "6.1", "budget_keys": [],
     "tags": [], "note": "no model spend"},
    {"id": "v0", "label": "v0", "name": "Plumbing", "gate": "v0", "section": "6.2", "budget_keys": ["v0"],
     "tags": ["v0-done"], "note": ""},
    {"id": "v1", "label": "v1", "name": "Shakedown", "gate": "v1", "section": "6.3", "budget_keys": ["v1"],
     "tags": ["env-v1-frozen", "v1-done"], "note": "freeze the environment"},
    {"id": "v2", "label": "v2", "name": "Main run", "gate": "v2", "section": "6.4",
     "budget_keys": ["v2-r1", "v2-r3", "v2-r5", "v2-r10"], "tags": ["prereg-v2", "v2-done"],
     "note": "epochs ladder r1, r3, r5, r10; cumulative ceilings; your approval per rung"},
    {"id": "v3", "label": "v3", "name": "Funnel", "gate": "v3", "section": "6.5", "budget_keys": ["v3"],
     "tags": ["funnel-frozen", "v3-done"], "note": "freeze the funnel, then score v2 once"},
    {"id": "v4", "label": "v4", "name": "Novel traps", "gate": "v4", "section": "6.6", "budget_keys": ["v4"],
     "tags": ["v4-done"], "note": ""},
    {"id": "v5", "label": "v5", "name": "Part two", "gate": "v5", "section": "6.7", "budget_keys": ["v5"],
     "tags": ["v5-done"], "note": "scoped after v4"},
]


def stage_id_for(version_text: str) -> str:
    """Map the STATE.md version field (`Stage 0 (Bootstrap)`, `v1`, `v2-r3`) to a stage id."""
    text = version_text.strip().lower()
    if text.startswith("stage 0") or text.startswith("s0"):
        return "s0"
    m = re.match(r"v(\d)", text)
    return f"v{m.group(1)}" if m else ""


def _read(path) -> str:
    return path.read_text(encoding="utf-8") if path.exists() else ""


def read_state(settings: ConsoleSettings) -> dict[str, Any]:
    state = mddocs.parse_state(_read(settings.docs / "STATE.md"))
    state["stage_id"] = stage_id_for(state["version"])
    return state


def read_gates(settings: ConsoleSettings) -> list[dict[str, Any]]:
    out = []
    for path in sorted(settings.gates.glob("*.md")):
        if mddocs.GATE_ID_RE.match(path.stem):
            out.append(mddocs.parse_gate(path.stem, path.read_bytes()))
    order = {s["gate"]: i for i, s in enumerate(STAGES)}
    return sorted(out, key=lambda g: order.get(g["id"], 99))


def _kickoff_sections(text: str) -> dict[str, dict[str, Any]]:
    """Goal, budget line and task table for each `### 6.n` section of KICKOFF.md."""
    out: dict[str, dict[str, Any]] = {}
    for m in re.finditer(r"^### (6\.\d+) (.+?)$(.*?)(?=^### |^## |\Z)", text, re.M | re.S):
        body = m.group(3)
        goal = re.search(r"\*\*Goal\.\*\*\s*(.+?)(?:\n\s*\n|\Z)", body, re.S)
        budget = re.search(r"\*\*Budget\.\*\*\s*(.+?)(?:\n\s*\n|\Z)", body, re.S)
        tasks = [
            {"id": t.group(1), "text": t.group(2).strip(), "html": mddocs.render_inline(t.group(2).strip())}
            for t in re.finditer(r"^\|[ \t]*((?:S0|V\d)-[A-Za-z0-9()-]+)[ \t]*\|[ \t]*(.+?)[ \t]*\|[ \t]*$", body, re.M)
        ]
        out[m.group(1)] = {
            "heading": m.group(2).strip(),
            "goal": " ".join(goal.group(1).split()) if goal else "",
            "goal_html": mddocs.render_inline(" ".join(goal.group(1).split())) if goal else "",
            "budget_text": " ".join(budget.group(1).split()) if budget else "",
            "tasks": tasks,
        }
    return out


@router.get("/state")
def get_state(settings: Settings) -> dict[str, Any]:
    return read_state(settings)


@router.get("/log")
def get_log(settings: Settings) -> dict[str, Any]:
    return mddocs.parse_log(_read(settings.docs / "LOG.md"))


@router.get("/decisions")
def get_decisions(settings: Settings) -> dict[str, Any]:
    return mddocs.parse_decisions(_read(settings.docs / "DECISIONS.md"))


@router.get("/questions")
def get_questions(settings: Settings) -> dict[str, Any]:
    path = settings.docs / "QUESTIONS.md"
    return mddocs.parse_questions(path.read_bytes() if path.exists() else b"")


@router.get("/gates")
def get_gates(settings: Settings) -> dict[str, Any]:
    return {"gates": read_gates(settings)}


@router.get("/gates/{gate_id}")
def get_gate(gate_id: str, settings: Settings) -> dict[str, Any]:
    try:
        path = mddocs.gate_path(settings.gates, gate_id)
    except mddocs.EditError as exc:
        raise HTTPException(status_code=exc.status, detail=str(exc)) from exc
    return mddocs.parse_gate(gate_id, path.read_bytes())


# What a gate's evidence links may open: text records under docs/ and gates/, nothing else in the repo.
FILE_ROOTS = ("docs", "gates")
FILE_SUFFIXES = {".md", ".txt", ".yaml", ".yml", ".json", ".csv", ".log", ".mmd"}
FILE_MAX_BYTES = 2_000_000


@router.get("/file", response_class=PlainTextResponse)
def get_file(path: str, settings: Settings) -> PlainTextResponse:
    """One project record as plain text, read-only: where a gate's evidence link lands."""
    rel = Path(path)
    if rel.is_absolute() or ".." in rel.parts or not rel.parts or rel.parts[0] not in FILE_ROOTS \
            or any(part.startswith(".") for part in rel.parts) or rel.suffix.lower() not in FILE_SUFFIXES:
        raise HTTPException(status_code=404, detail="Only text records under docs/ and gates/ can be opened here.")
    root = settings.repo_root.resolve()
    target = (root / rel).resolve()
    if not target.is_relative_to(root / rel.parts[0]) or not target.is_file():
        raise HTTPException(status_code=404, detail=f"There is no file at {path}.")
    data = target.read_bytes()[:FILE_MAX_BYTES]
    return PlainTextResponse(data.decode("utf-8", errors="replace"), headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"})


@router.get("/workflow")
def get_workflow(settings: Settings) -> dict[str, Any]:
    """The stage ladder: every stage with its gate progress, budget ceilings and position."""
    state = read_state(settings)
    gates = {g["id"]: g for g in read_gates(settings)}
    sections = _kickoff_sections(_read(settings.kickoff))
    try:
        budget = cfg.load_budget(settings.configs / "budget.yaml").gates
    except cfg.ConfigError:
        budget = {}
    tags = set(gitinfo.tags(settings.repo_root))
    current = state["stage_id"]
    current_idx = next((i for i, s in enumerate(STAGES) if s["id"] == current), -1)
    stages = []
    for i, stage in enumerate(STAGES):
        gate = gates.get(stage["gate"])
        signed = bool(gate and gate["progress"]["signed"])
        status = "signed" if signed else ("current" if i == current_idx else ("upcoming" if i > current_idx else "open"))
        section = sections.get(stage["section"], {})
        stages.append({
            **{k: stage[k] for k in ("id", "label", "name", "gate", "note")},
            "status": status,
            "ceilings": [{"key": k, "usd": budget.get(k)} for k in stage["budget_keys"]],
            "tags": [{"name": t, "present": t in tags} for t in stage["tags"]],
            "progress": gate["progress"] if gate else None,
            "signoff_label": gate["signoff"]["label"] if gate and gate["signoff"] else "",
            "goal": section.get("goal", ""),
            "goal_html": section.get("goal_html", ""),
            "budget_text": section.get("budget_text", ""),
            "tasks": section.get("tasks", []),
            "kickoff_section": stage["section"],
        })
    return {"current": current, "stages": stages, "state": {k: state[k] for k in ("version", "stage", "gate", "updated", "session")}}


# -------------------------------------------------------------------------------------- writes


class GateItemEdit(BaseModel):
    """Strict: `"ticked": "yes"` or `1` is refused (QC S-02), unknown fields are refused, and
    `expected_sha` is required on every write (QC S-11)."""

    model_config = ConfigDict(extra="forbid", strict=True)

    ticked: StrictBool
    evidence: str | None = Field(default=None, max_length=4000, description="evidence note; required to tick")
    expected_sha: str = Field(pattern=r"^[0-9a-f]{64}$", description="sha256 of the file as last read")


# One writer at a time: read -> sha check -> audit -> atomic write is a single critical section, within
# this process (WRITE_LOCK) and across console processes (`gate_file_lock`, an fcntl lock on
# data/console/gates.lock), so two edits can never start from the same bytes and the audit log can
# never record an edit that the file then loses.
WRITE_LOCK = threading.RLock()
LOCK_TIMEOUT_S = 5.0


@contextlib.contextmanager
def gate_file_lock(settings: ConsoleSettings):
    """An exclusive OS-level lock shared by every console process on this repository (QC R-S-04).
    409 when another process holds it for longer than LOCK_TIMEOUT_S."""
    path = settings.repo_root / "data" / "console" / "gates.lock"
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        deadline = time.monotonic() + LOCK_TIMEOUT_S
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError as exc:
                if time.monotonic() >= deadline:
                    raise HTTPException(status_code=409, detail="another console process is editing a gate file; "
                                                                "nothing was written, try again") from exc
                time.sleep(0.05)
        try:
            yield
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        os.close(fd)


def _commit(settings: ConsoleSettings, action: str, edit: mddocs.Edit) -> dict[str, Any]:
    """Audit, then write. The audit row comes first so no edit can exist without its record."""
    rel = str(edit.path.resolve().relative_to(settings.repo_root.resolve()))
    detail = {**edit.summary, "sha_before": edit.sha_before, "sha_after": edit.sha_after, "lines": edit.changed_lines}
    if edit.after == edit.before:
        return {"changed": False, "file": rel, "sha256": edit.sha_before}
    actor = prefs.actor(settings)
    try:
        point = restore_point(settings, edit.path, f"before {action.replace('_', ' ')} in {rel}")
    except OSError as exc:
        raise HTTPException(status_code=500, detail="Nothing was changed: a restore point could not be saved first "
                                                    f"({type(exc).__name__}).") from exc
    detail["restore_point"] = point
    try:
        audit.write(settings.audit_prefix, action, rel, detail, actor=actor)
    except db.ChUnavailable as exc:
        raise HTTPException(status_code=503, detail="Nothing was changed: ClickHouse is not reachable, and every edit is "
                            "recorded in ops.audit_log first. Start it from Control, then try again.") from exc
    except db.ChQueryError as exc:
        raise HTTPException(status_code=503, detail=f"Nothing was changed: the edit could not be recorded in "
                                                    f"ops.audit_log ({exc.name}).") from exc
    try:
        # Re-checked immediately before the rename: a hand edit saved since the read is never overwritten.
        mddocs.atomic_write(edit.path, edit.after, expected_sha=edit.sha_before)
    except mddocs.EditError as exc:
        with contextlib.suppress(db.ChUnavailable, db.ChQueryError):
            audit.write(settings.audit_prefix, f"{action}_failed", rel, {"error": "file changed before the write", **detail},
                        actor=actor)
        raise HTTPException(status_code=exc.status, detail=str(exc)) from exc
    except OSError as exc:
        with contextlib.suppress(db.ChUnavailable, db.ChQueryError):
            audit.write(settings.audit_prefix, f"{action}_failed", rel, {"error": type(exc).__name__, **detail},
                        actor=actor)
        raise HTTPException(status_code=500, detail="the file could not be written") from exc
    return {"changed": True, "file": rel, "sha256": edit.sha_after, "lines": edit.changed_lines, "restore_point": point,
            "actor": actor}


def restore_point(settings: ConsoleSettings, path: Path, label: str) -> str:
    """Save a restore point before a write and return its name (relative to the repository).

    Uses the console's restore points (`configedit.snapshot`: configs, gates and QUESTIONS.md, listed
    and restorable from the Config page). If that is unavailable, a copy of the one file goes to
    data/restore_points/<UTC time>-<label>/files/<relative path> with the same kind of manifest."""
    root = settings.repo_root.resolve()
    try:
        from console.api import configedit

        return str(Path(configedit.snapshot(settings, label)).resolve().relative_to(root))
    except Exception:  # whatever went wrong there, the local copy below still protects this write
        pass
    from console.api import configedit as ce

    # The same layout a full restore point has (files/ and a manifest with id, created, sha256 sums),
    # marked partial: it holds this one file, so restoring it puts that file back and removes nothing.
    rel = path.resolve().relative_to(root)
    return str(ce.write_point(settings, label, {rel.as_posix(): path.read_bytes()}, partial=True).resolve().relative_to(root))


def other_lines_changed(gate_id: str, before: bytes, after: bytes) -> str | None:
    """A check behind the parser: a gate item edit must change that one line and nothing else. The
    sign-off, the rung approval rows (as this console parses them AND as scripts/budget_check.py
    parses them) must come out the same. Returns why it would not, or None."""
    from scripts import budget_check

    a, b = mddocs.parse_gate(gate_id, before), mddocs.parse_gate(gate_id, after)
    if a["signoff"] != b["signoff"] or a["progress"]["signed"] != b["progress"]["signed"] or a["notes"] != b["notes"]:
        return "it would also change the sign-off line"
    if [(r["line"], r["raw"]) for r in a["rungs"]] != [(r["line"], r["raw"]) for r in b["rungs"]]:
        return "it would also change a rung approval row"
    text_a, text_b = before.decode("utf-8", errors="replace"), after.decode("utf-8", errors="replace")
    if budget_check.parse_rung_approvals(text_a) != budget_check.parse_rung_approvals(text_b):
        return "it would also change what scripts/budget_check.py reads as a rung approval"
    lines_a, lines_b = mddocs.split_lines(before), mddocs.split_lines(after)
    if len(lines_a) != len(lines_b) or sum(x != y for x, y in zip(lines_a, lines_b, strict=True)) > 1:
        return "it would change more than the one item line"
    return None


EVIDENCE_HELP = ("To tick this, add a short pointer to where it is shown, so a reader can check it: a file in the repository "
                 "(tests/...py::test_name), a commit or tag, a test count such as \"84 passed\", a link, "
                 "a SQL query, a run id, or an ADR-NNN / Q-NN that exists.")


def _today() -> str:
    return datetime.now(UTC).date().isoformat()


# Dates written into a gate or QUESTIONS.md: not before the project existed, and not in the future.
# One day ahead of UTC is allowed, so a date typed in a time zone east of UTC (already tomorrow there)
# is not refused.
EARLIEST_DATE = date(2024, 1, 1)
FUTURE_SLACK = timedelta(days=1)


def _iso_date(value: str | None) -> str:
    text = (value or "").strip() or _today()
    try:
        if not mddocs.ISO_DATE_RE.match(text):
            raise ValueError
        when = date.fromisoformat(text)
    except ValueError as exc:
        raise mddocs.EditError("The date must be a real calendar date written YYYY-MM-DD.") from exc
    if when > datetime.now(UTC).date() + FUTURE_SLACK:
        raise mddocs.EditError(f"The date {text} is in the future. Use today's date ({_today()}) or an earlier one.")
    if when < EARLIEST_DATE:
        raise mddocs.EditError(f"The date {text} is before this project existed. Use today's date ({_today()}).")
    return text


# A sign-off says yes in words: the first word must be one of these, and nothing in it may say no.
APPROVAL_WORDS = frozenset({"yes", "y", "approved", "approve", "signed", "ok", "okay", "agreed", "agree", "accepted",
                            "accept", "confirmed", "done", "go", "lgtm"})
REFUSAL_WORDS = frozenset({"no", "not", "never", "nope", "rejected", "reject", "denied", "deny", "declined", "tbd", "tba",
                           "todo", "pending", "later", "maybe", "unsure", "unapproved", "hold", "wait", "blocked"})


def approval_problem(text: str) -> str | None:
    """Why the sign-off words do not read as an approval, or None."""
    words = re.findall(r"[a-z]+", text.lower())
    if not words or words[0] not in APPROVAL_WORDS or set(words) & REFUSAL_WORDS:
        return ("The sign-off must say yes: start it with a word such as yes, approved or signed "
                "(\"yes\" or \"yes, approved\"). To leave the gate open, do not sign it.")
    return None


# An answer that only stands in for one. "yes", "no" and "none" are real answers, so this list is
# narrower than mddocs.PLACEHOLDER_WORDS (which is for evidence).
ANSWER_PLACEHOLDERS = frozenset({"tbd", "tba", "todo", "to do", "to be decided", "to be done", "n/a", "na", "n.a.", "pending",
                                 "wip", "fixme", "xxx", "xx", "later", "soon", "placeholder", "answer", "answer here",
                                 "same", "same as above", "ditto", "see above", "see below", "asdf", "foo", "bar",
                                 "lorem ipsum", "test", "?", "??", "???", "-", "--", "...", "\u2026", "unknown", "dunno"})


def answer_placeholder(text: str) -> bool:
    bare = text.strip().lower().strip(" \t._-*?!()[]{}<>'\"`:")
    return not re.search(r"[A-Za-z0-9]", text) or bare in ANSWER_PLACEHOLDERS or text.strip().lower() in ANSWER_PLACEHOLDERS


@router.post("/gates/{gate_id}/items/{index}")
def post_gate_item(gate_id: str, index: int, body: GateItemEdit, settings: Settings) -> dict[str, Any]:
    with WRITE_LOCK, gate_file_lock(settings):
        try:
            path = mddocs.gate_path(settings.gates, gate_id)
            evidence = body.evidence
            gate = mddocs.parse_gate(gate_id, path.read_bytes())
            item = gate["items"][index] if 0 <= index < len(gate["items"]) else None
            if item and item["owner_only"] and body.ticked and not (evidence or "").strip():
                # The item says you did something yourself, and you are at the console: your word is the
                # evidence. A note is written when none is typed.
                evidence = item["evidence"] or f"confirmed by {prefs.display_name(settings)} from the console, {_today()}"
            try:
                edit = mddocs.edit_gate_item(path, index, ticked=body.ticked, evidence=evidence, expected_sha=body.expected_sha,
                                             repo_root=settings.repo_root, allow_owner_items=True)
            except mddocs.EditError as exc:
                # The same refusal, in friendlier words, when the only thing wrong is the evidence.
                weak = item and not item["owner_only"] and body.ticked and exc.status == 400 and mddocs.evidence_problem(
                    (evidence if evidence is not None else item["evidence"]) or "", settings.repo_root) == str(exc)
                if weak:
                    raise mddocs.EditError(EVIDENCE_HELP) from exc
                raise
        except mddocs.EditError as exc:
            raise HTTPException(status_code=exc.status, detail=str(exc)) from exc
        problem = other_lines_changed(gate_id, edit.before, edit.after)
        if problem:
            raise HTTPException(status_code=409, detail=f"Nothing was changed: {problem}. Reload the page and try again.")
        # The audit detail carries both the new and the previous evidence (QC S-11): replacing the
        # evidence of a ticked item leaves the old text in ops.audit_log.
        result = _commit(settings, "gate_item_tick" if body.ticked else "gate_item_untick", edit)
        return {**result, "gate": mddocs.parse_gate(gate_id, path.read_bytes())}


# ------------------------------------------------------- sign-off, rung approval, question answer

SHA = Field(pattern=r"^[0-9a-f]{64}$", description="sha256 of the file as last read")
BLANK_SLOT = "______"


class _Write(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    expected_sha: str = SHA


class SignoffBody(_Write):
    approved: str = Field(default="yes", max_length=200, description="the words after the sign-off label")
    name: str | None = Field(default=None, max_length=60, description="default: your display name")
    date: str | None = Field(default=None, max_length=10, description="YYYY-MM-DD; default: today (UTC)")
    clear: StrictBool = False


class RungBody(_Write):
    estimate: str | None = Field(default=None, max_length=20, description="$ amount; default: the budget check's estimate now")
    approved_by: str | None = Field(default=None, max_length=60)
    date: str | None = Field(default=None, max_length=10)
    clear: StrictBool = False


class AnswerBody(_Write):
    answer: str = Field(default="", max_length=2000)
    date: str | None = Field(default=None, max_length=10)
    clear: StrictBool = False  # put the question back to unanswered (`Answer: ____ (owner, date)`, status: open)


def _open(path: Path, expected_sha: str) -> bytes:
    data = path.read_bytes()
    mddocs._check_sha(data, expected_sha)
    mddocs._require_editable(data, path.name)
    return data


def _replace_lines(data: bytes, changes: dict[int, str]) -> bytes:
    """`data` with the 1-based lines in `changes` replaced; every other byte, line endings included, kept."""
    raw = mddocs.split_lines(data)
    for number, text in changes.items():
        _, eol = mddocs._body_and_eol(raw[number - 1])
        raw[number - 1] = text.encode() + eol
    return b"".join(raw)


def _slot(value: str, field: str) -> str:
    """A sign-off slot: one line, and nothing that would read as the next slot."""
    text = mddocs.one_line(value, field, max_len=200, required=True)
    if re.search(r"\s{2,}", text) or re.search(r"(?i)\b(name|date):", text) or mddocs.is_blank(text):
        raise mddocs.EditError(f"{field} cannot be blank or contain double spaces or the words Name: / Date:.")
    return text


def edit_signoff(path: Path, body: SignoffBody, name: str) -> mddocs.Edit:
    from scripts import budget_check

    data = _open(path, body.expected_sha)
    gate = mddocs.parse_gate(path.stem, data)
    signoff = gate["signoff"]
    if signoff is None:
        raise mddocs.EditError("This gate file has no sign-off line.", status=404)
    m = mddocs.SIGNOFF_RE.match(signoff["raw"])
    assert m is not None
    if body.clear:
        approved = who = when = BLANK_SLOT
    elif signoff["signed"]:
        raise mddocs.EditError(f"This gate is already signed ({signoff['name']}, {signoff['date']}). Clear the sign-off first "
                               "if you want to sign it again.", status=409)
    else:
        open_items = gate["progress"]["total"] - gate["progress"]["ticked"]
        if open_items or gate["unclassified"]:
            raise mddocs.EditError(
                (f"{open_items} of {gate['progress']['total']} items are not ticked yet. " if open_items else "") +
                (f"Lines {gate['unclassified']} look like checkboxes but are not in the usual form. " if gate["unclassified"] else "") +
                "A gate is signed once every item is ticked (I-16).", status=409)
        approved, who, when = _slot(body.approved, "The sign-off"), _slot(body.name or name, "The name"), _iso_date(body.date)
        problem = approval_problem(approved)
        if problem:
            raise mddocs.EditError(problem)
        if not budget_check.is_owner_name(who):
            raise mddocs.EditError("The name must be a person's name, not a placeholder, a tool or an agent. Use your own "
                                   "name (Settings holds your display name).")
    line = (f"{m.group('label')}:{m.group('g1') or ' '}{approved}{m.group('s1')}Name:{m.group('g2') or ' '}{who}"
            f"{m.group('s2')}Date:{m.group('g3') or ' '}{when}")
    after = _replace_lines(data, {signoff["line"]: line})
    parsed = mddocs.parse_gate(path.stem, after)
    if parsed["progress"]["signed"] == body.clear or len(mddocs.split_lines(after)) != len(mddocs.split_lines(data)):
        raise mddocs.EditError("That would not read back as a " + ("cleared" if body.clear else "signed") + " gate; nothing was changed.")
    return mddocs.Edit(path, data, after, [signoff["line"]] if after != data else [], {
        "gate": path.stem, "label": signoff["label"], "cleared": body.clear, "approved": "" if body.clear else approved,
        "name": "" if body.clear else who, "date": "" if body.clear else when,
        "previous": {k: signoff[k] for k in ("approved", "name", "date")}})


MAX_RUNG_ESTIMATE = 10_000.0  # a sanity bound; the rung's own cumulative ceiling is usually the tighter one


def edit_rung(path: Path, rung: str, body: RungBody, name: str, estimate: str | None, ceiling: float | None = None) -> mddocs.Edit:
    """`ceiling`: the rung's cumulative ceiling from configs/budget.yaml (what the launch is checked
    against); when None, the gate table's own "Cumulative ceiling" cell is used."""
    from scripts import budget_check

    data = _open(path, body.expected_sha)
    row = next((r for r in mddocs.rung_rows(data) if r["rung"] == rung), None)
    if row is None or not re.fullmatch(r"r\d{1,3}", rung):
        raise mddocs.EditError(f"There is no rung {rung!r} to approve in this gate.", status=404)
    header = row["header"]
    wanted = ("estimate at approval", "approved by", "date")
    if any(k not in header for k in wanted):
        raise mddocs.EditError("The rung approvals table does not have the usual columns; edit the file by hand.", status=409)
    if body.clear:
        values = dict.fromkeys(wanted, "")
    else:
        earlier = [r["rung"] for r in mddocs.rung_rows(data)[: mddocs.rung_rows(data).index(row)]
                   if re.fullmatch(r"r\d{1,3}", r["rung"]) and not r["approved"]]
        if earlier:
            raise mddocs.EditError(f"Rungs are approved in order: approve {', '.join(earlier)} before {rung}.", status=409)
        est = (body.estimate or estimate or "").strip()
        if not re.fullmatch(r"\$[0-9]{1,7}(\.[0-9]{1,2})?", est):
            raise mddocs.EditError("The estimate must be a dollar amount such as $34.20 (the Budget page shows the current one).")
        amount = float(est[1:])
        if ceiling is None:
            ceiling_m = re.fullmatch(r"\$([0-9]{1,7}(?:\.[0-9]{1,2})?)", (row["cells"].get("cumulative ceiling") or "").strip())
            ceiling = float(ceiling_m.group(1)) if ceiling_m else None
        if ceiling is not None and ceiling <= 0:
            ceiling = None  # a ceiling still to be set (frontier) bounds nothing here
        if amount <= 0:
            raise mddocs.EditError("The estimate must be more than $0: use the budget check's figure (the Budget page shows it).")
        if amount > MAX_RUNG_ESTIMATE or (ceiling is not None and amount > ceiling):
            limit = f"this rung's cumulative ceiling (${ceiling:g})" if ceiling is not None and ceiling < MAX_RUNG_ESTIMATE \
                else f"${MAX_RUNG_ESTIMATE:,.0f}"
            raise mddocs.EditError(f"An estimate of {est} is above {limit}. Check the figure, or raise the ceiling in Config first.")
        who = mddocs.one_line(body.approved_by or name, "The name", max_len=60, required=True, table_cell=True)
        if not budget_check.is_owner_name(who):
            raise mddocs.EditError("The budget check reads that name as a placeholder or a tool, not a person. Use your own "
                                   "name (Settings holds your display name).")
        values = {"estimate at approval": est, "approved by": who, "date": _iso_date(body.date)}
    indent = row["raw"][: len(row["raw"]) - len(row["raw"].lstrip())]
    cells = [c.strip() for c in row["raw"].strip().strip("|").split("|")]
    cells += [""] * (len(header) - len(cells))
    for key, value in values.items():
        cells[header.index(key)] = value
    after = _replace_lines(data, {row["line"]: indent + "| " + " | ".join(cells) + " |"})
    text = after.decode("utf-8")
    back = next((r for r in mddocs.rung_rows(after) if r["rung"] == rung), None)
    approvals = budget_check.parse_rung_approvals(text)
    others_before = {k: v for k, v in budget_check.parse_rung_approvals(data.decode("utf-8")).items() if k != rung}
    if back is None or back["approved"] == body.clear or {k: v for k, v in approvals.items() if k != rung} != others_before:
        raise mddocs.EditError("That would not read back as the one row changed; nothing was changed.")
    return mddocs.Edit(path, data, after, [row["line"]] if after != data else [], {
        "gate": path.stem, "rung": rung, "cleared": body.clear, **{k.replace(" ", "_"): v for k, v in values.items()},
        "previous": {k: row["cells"].get(k, "") for k in wanted}})


def edit_answer(path: Path, qid: str, body: AnswerBody) -> mddocs.Edit:
    data = _open(path, body.expected_sha)
    q = next((x for x in mddocs.parse_questions(data)["questions"] if x["id"] == qid), None)
    if q is None:
        raise mddocs.EditError(f"There is no question {qid} in docs/QUESTIONS.md.", status=404)
    if body.clear:
        return _clear_answer(path, data, q)
    answer = mddocs.one_line(body.answer, "The answer", required=True)
    if mddocs.is_blank(answer) or re.search(r"(?i)\(\s*owner\s*,", answer) or re.match(r"(?i)\s*status:", answer):
        raise mddocs.EditError("Write the answer as one line of plain text; the date is added for you.")
    if answer_placeholder(answer):
        raise mddocs.EditError(f"\u201c{answer}\u201d stands in for an answer rather than giving one. Write the answer itself, "
                               "or leave the question open.")
    when = _iso_date(body.date)
    # The file's own format, which the parser reads back: `Answer: <text> (owner, <date>)`.
    # The word "owner" stays because the format and the parser (mddocs.ANSWER_TAIL_RE) use it; the page
    # shows the answer and its date only.
    line = f"Answer: {answer} (owner, {when})"
    lines = [mddocs._body_and_eol(raw)[0] for raw in mddocs.split_lines(data)]
    changes = {q["line"]: mddocs.Q_STATUS_RE.sub("status: answered", lines[q["line"] - 1], count=1)}
    if q["answer_line"] is not None:
        changes[q["answer_line"]] = line
        after = _replace_lines(data, changes)
    else:
        # No `Answer:` line yet: add one after the question's last line of text.
        end = next((i for i in range(q["line"], len(lines)) if lines[i].startswith("## ")), len(lines))
        last = max(i for i in range(q["line"] - 1, end) if lines[i].strip())
        raw = mddocs.split_lines(_replace_lines(data, changes))
        eol = mddocs._body_and_eol(raw[last])[1] or b"\n"
        if not raw[last].endswith((b"\n", b"\r")):
            raw[last] += eol
        raw.insert(last + 1, line.encode() + eol)
        after = b"".join(raw)
    back = next((x for x in mddocs.parse_questions(after)["questions"] if x["id"] == qid), None)
    n_before, n_after = len(mddocs.parse_questions(data)["questions"]), len(mddocs.parse_questions(after)["questions"])
    if back is None or not back["answered"] or back["answer"] != answer or n_before != n_after:
        raise mddocs.EditError("That answer would not read back correctly from the file; nothing was changed. "
                               "Try it without unusual punctuation at the start or end.")
    return mddocs.Edit(path, data, after, sorted(changes) if after != data else [], {
        "question": qid, "answer": answer, "date": when, "previous_answer": q["answer"], "previous_status": q["status"]})


BLANK_ANSWER = "____ (owner, date)"  # the unanswered form every question in docs/QUESTIONS.md starts with


def _clear_answer(path: Path, data: bytes, q: dict[str, Any]) -> mddocs.Edit:
    """Put a question back to unanswered: its `Answer:` line to the blank template and its heading to
    `status: open`. Only those two lines change."""
    if not q["answered"] or q["answer_line"] is None:
        raise mddocs.EditError(f"{q['id']} has no answer to clear.", status=409)
    lines = [mddocs._body_and_eol(raw)[0] for raw in mddocs.split_lines(data)]
    gap = mddocs.ANSWER_RE.match(lines[q["answer_line"] - 1])
    changes = {q["line"]: mddocs.Q_STATUS_RE.sub("status: open", lines[q["line"] - 1], count=1),
               q["answer_line"]: f"Answer:{(gap.group('gap') if gap else '') or ' '}{BLANK_ANSWER}"}
    after = _replace_lines(data, changes)
    back = next((x for x in mddocs.parse_questions(after)["questions"] if x["id"] == q["id"]), None)
    if back is None or back["answered"] or len(mddocs.parse_questions(after)["questions"]) != len(mddocs.parse_questions(data)["questions"]):
        raise mddocs.EditError("That would not read back as an open question; nothing was changed.")
    return mddocs.Edit(path, data, after, sorted(changes) if after != data else [], {
        "question": q["id"], "cleared": True, "previous_answer": q["answer"], "previous_status": q["status"],
        "previous_date": q["answered_on"]})


def _ceiling_for(settings: ConsoleSettings, gate_id: str, rung: str) -> float | None:
    """The rung's cumulative ceiling in configs/budget.yaml (editable on Config), or None when unknown."""
    try:
        return float(cfg.load_budget(settings.configs / "budget.yaml").gates[f"{gate_id}-{rung}"])
    except (cfg.ConfigError, OSError, KeyError, ValueError):
        return None


def _estimate_for(settings: ConsoleSettings, rung: str) -> str | None:
    """The budget check's estimate (with margin) for a rung's run set, as "$12.34"; None when unknown."""
    from scripts import budget_check

    run_set = settings.configs / "runs" / f"v2-{rung}.yaml"
    if not run_set.is_file():
        return None
    try:
        result = budget_check.check_run_set(str(run_set), prefix=settings.datasets.get("live", ""), take_lock=False)
        return f"${result.estimate.with_margin:.2f}"
    except Exception:  # the estimate is a convenience: it can always be typed
        return None


def _write(settings: ConsoleSettings, action: str, make_edit) -> dict[str, Any]:
    with WRITE_LOCK, gate_file_lock(settings):
        try:
            edit = make_edit()
        except mddocs.EditError as exc:
            raise HTTPException(status_code=exc.status, detail=str(exc)) from exc
        return _commit(settings, action, edit)


@router.post("/gates/{gate_id}/signoff")
def post_signoff(gate_id: str, body: SignoffBody, settings: Settings) -> dict[str, Any]:
    """Sign a gate (every item must be ticked), or clear its sign-off."""
    def make() -> mddocs.Edit:
        return edit_signoff(mddocs.gate_path(settings.gates, gate_id), body, prefs.display_name(settings))

    result = _write(settings, "gate_signoff_clear" if body.clear else "gate_signoff", make)
    return {**result, "gate": mddocs.parse_gate(gate_id, mddocs.gate_path(settings.gates, gate_id).read_bytes())}


@router.post("/gates/{gate_id}/rungs/{rung}")
def post_rung(gate_id: str, rung: str, body: RungBody, settings: Settings) -> dict[str, Any]:
    """Record (or clear) a rung approval row: the estimate, your name and the date."""
    def make() -> mddocs.Edit:
        estimate = None if body.clear or body.estimate else _estimate_for(settings, rung)
        return edit_rung(mddocs.gate_path(settings.gates, gate_id), rung, body, prefs.display_name(settings), estimate,
                         _ceiling_for(settings, gate_id, rung))

    result = _write(settings, "rung_approval_clear" if body.clear else "rung_approval", make)
    return {**result, "gate": mddocs.parse_gate(gate_id, mddocs.gate_path(settings.gates, gate_id).read_bytes())}


@router.get("/gates/{gate_id}/rungs/{rung}/estimate")
def get_rung_estimate(gate_id: str, rung: str, settings: Settings) -> dict[str, Any]:
    return {"rung": rung, "estimate": _estimate_for(settings, rung) if re.fullmatch(r"r\d{1,3}", rung) else None}


@router.post("/questions/{qid}/answer")
def post_answer(qid: str, body: AnswerBody, settings: Settings) -> dict[str, Any]:
    """Answer a question: fills its `Answer:` line and marks the heading `status: answered`. With
    `clear`, puts both back to the unanswered form."""
    path = settings.docs / "QUESTIONS.md"

    def make() -> mddocs.Edit:
        if not re.fullmatch(r"Q-\d{1,4}", qid) or not path.is_file():
            raise mddocs.EditError(f"There is no question {qid}.", status=404)
        mddocs.refuse_symlink(path)
        return edit_answer(path, qid, body)

    result = _write(settings, "question_answer_clear" if body.clear else "question_answer", make)
    return {**result, "questions": mddocs.parse_questions(path.read_bytes())}
