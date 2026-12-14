"""Editing the project's configs from the console, with restore points.

Two things live here:

* **Restore points.** `snapshot(settings, label)` copies everything the console can write (all of
  `configs/`, `gates/*.md` and `docs/QUESTIONS.md`) to `data/restore_points/<UTC time>-<label>/`
  with a manifest of sha256 sums. Every save below takes one first, and so does a restore, so any
  change, a restore included, can be undone. Other console code that writes those files can call
  `snapshot` before it writes. Automatic points are thinned as they age (`thin`); points you label
  yourself are kept until you delete them.

* **Config edits.** A change is a list of small operations on a YAML file ("set this key", "delete
  that key") or a whole new text. The file is edited with a round-trip YAML parser, so comments,
  ordering and quoting survive. Before anything is written the candidate is checked with the same
  loaders the harness uses (`core.config`); an invalid candidate is refused with the loader's message.

Every write is recorded in `ops.audit_log` (actor "console") when ClickHouse is reachable, and
always in `data/restore_points/journal.jsonl`.
"""

from __future__ import annotations

import datetime as dt
import difflib
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
from pathlib import Path
from typing import Any

import pydantic
import yaml as pyyaml
from ruamel.yaml import YAML
from ruamel.yaml.comments import CommentedMap, CommentedSeq
from ruamel.yaml.scalarstring import DoubleQuotedScalarString, SingleQuotedScalarString

from console.api import audit, db
from console.api.assistant import config as assistant_config
from console.api.settings import ConsoleSettings
from core import config as cfg

ACTOR = "console"
STATIC_FILES = ("models.yaml", "arms.yaml", "limits.yaml", "budget.yaml", "prices.yaml", "assistant.yaml")
ASSISTANT_HEADER = "# The Ask page's AI assistant. Edited from the console's Config page or by hand.\n"
RUN_SET_NAME = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.-]{0,40}$")
POINT_ID = re.compile(r"^\d{8}T\d{6}Z-[a-z0-9][a-z0-9-]{0,60}$")
_lock = threading.RLock()


class EditError(ValueError):
    """The change is refused. `status` is the HTTP status the router answers with."""

    def __init__(self, message: str, status: int = 400, fields: list[list[str | int]] | None = None) -> None:
        super().__init__(message)
        self.status = status
        self.fields = fields or []  # paths (as in an edit) of the values the message is about


# ------------------------------------------------------------------------------------ files


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def restore_root(settings: ConsoleSettings) -> Path:
    return settings.repo_root / "data" / "restore_points"


def tracked_files(settings: ConsoleSettings, scope: str = "all") -> list[str]:
    """Repo-relative paths of every file a restore point holds, sorted."""
    root = settings.repo_root
    out = [p.relative_to(root).as_posix() for p in sorted(settings.configs.rglob("*"))
           if p.is_file() and not any(part.startswith(".") for part in p.relative_to(root).parts)]
    if scope == "all":
        out += [p.relative_to(root).as_posix() for p in sorted(settings.gates.glob("*.md"))]
        questions = settings.docs / "QUESTIONS.md"
        if questions.is_file():
            out.append(questions.relative_to(root).as_posix())
    return out


def config_rel(file: str) -> str:
    """`models.yaml` or `runs/<name>.yaml` -> the same, checked. Anything else is refused."""
    if file in STATIC_FILES:
        return file
    m = re.fullmatch(r"runs/([^/]+)\.yaml", file)
    if m and RUN_SET_NAME.match(m.group(1)):
        return file
    raise EditError(f"{file!r} is not a config file this page edits", 404)


def _atomic_write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp{os.getpid()}")
    tmp.write_bytes(data)
    os.replace(tmp, path)


# ---------------------------------------------------------------------------- restore points


def _slug(label: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", label.lower()).strip("-")[:48] or "restore-point"


def _manifest(point: Path) -> dict[str, Any] | None:
    """A restore point's manifest, or None when the folder is not a restore point this code can use
    (no manifest, a manifest missing what a restore needs, or no `files/` copy)."""
    try:
        m = json.loads((point / "manifest.json").read_text())
    except (OSError, ValueError):
        return None
    if not isinstance(m, dict) or not isinstance(m.get("created"), str) or not isinstance(m.get("label"), str):
        return None
    files = m.get("files")
    if not isinstance(files, list) or not (point / "files").is_dir():
        return None
    if not all(isinstance(f, dict) and isinstance(f.get("path"), str) and isinstance(f.get("sha256"), str) for f in files):
        return None
    if _when(m["created"]) is None:
        return None
    m["id"] = point.name
    return m


def _when(created: str) -> dt.datetime | None:
    try:
        when = dt.datetime.fromisoformat(created.replace("Z", "+00:00"))
    except ValueError:
        return None
    return when if when.tzinfo else when.replace(tzinfo=dt.UTC)


def _scan(settings: ConsoleSettings) -> tuple[list[dict[str, Any]], list[str]]:
    """(usable restore points, newest first; names of folders that look like one but cannot be read)."""
    root = restore_root(settings)
    if not root.is_dir():
        return [], []
    good, bad = [], []
    for point in root.iterdir():
        if not point.is_dir() or not POINT_ID.match(point.name):
            continue
        manifest = _manifest(point)
        if manifest:
            good.append(manifest)
        else:
            bad.append(point.name)
    good.sort(key=lambda m: (_when(m["created"]), m["id"]), reverse=True)
    return good, sorted(bad, reverse=True)


def _points(settings: ConsoleSettings) -> list[dict[str, Any]]:
    return _scan(settings)[0]


def _current_hashes(settings: ConsoleSettings, scope: str = "all") -> dict[str, str]:
    return {rel: sha256((settings.repo_root / rel).read_bytes()) for rel in tracked_files(settings, scope)}


def _stamp(when: dt.datetime) -> str:
    return when.strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def write_point(settings: ConsoleSettings, label: str, files: dict[str, bytes], *, kind: str = "auto",
                partial: bool = False) -> Path:
    """Write one restore point holding `files` (repo-relative path -> bytes) and return its directory.
    `partial`: the point holds only some of the tracked files, so restoring it puts those back and
    removes nothing."""
    with _lock:
        root = restore_root(settings)
        root.mkdir(parents=True, exist_ok=True)
        now = dt.datetime.now(dt.UTC)
        newest = next(iter(_points(settings)), None)
        if newest and (last := _when(newest["created"])) and now <= last:  # keep the order true to the order of writes
            now = last + dt.timedelta(microseconds=1)
        base = f"{now.strftime('%Y%m%dT%H%M%SZ')}-{_slug(label)}"
        name, n = base, 1
        while (root / name).exists():  # several points in one second: same time, numbered
            n += 1
            name = f"{base}-{n}"
        point = root / name
        listed = []
        for rel, data in files.items():
            target = point / "files" / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
            listed.append({"path": rel, "sha256": sha256(data), "bytes": len(data)})
        (point / "files").mkdir(parents=True, exist_ok=True)
        manifest = {"id": point.name, "created": _stamp(now), "label": label.strip() or "restore point", "kind": kind,
                    "files": listed}
        if partial:
            manifest["partial"] = True
        (point / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
        return point


def snapshot(settings: ConsoleSettings, label: str, *, kind: str = "auto", reuse_identical: bool | None = None) -> Path:
    """Take a restore point of configs/, gates/*.md and docs/QUESTIONS.md; return its directory.

    Call this before writing any of those files. `label` says what is about to happen ("before
    saving models.yaml"). An automatic point (`kind="auto"`) is not duplicated: when the newest
    point already holds exactly the current files, that one is returned. Older automatic points are
    thinned on the way (see `thin`).
    """
    with _lock:
        hashes = _current_hashes(settings)
        reuse = kind == "auto" if reuse_identical is None else reuse_identical
        if reuse:
            newest = next(iter(_points(settings)), None)
            if newest and not newest.get("partial") and {f["path"]: f["sha256"] for f in newest["files"]} == hashes:
                return restore_root(settings) / newest["id"]
        point = write_point(settings, label, {rel: (settings.repo_root / rel).read_bytes() for rel in hashes}, kind=kind)
        thin(settings)
        return point


DAY = dt.timedelta(hours=24)
WEEK = dt.timedelta(days=7)


def thin(settings: ConsoleSettings, now: dt.datetime | None = None) -> list[str]:
    """Delete automatic restore points that have aged out and return their ids. Every point of the
    last 24 hours is kept; from then to a week old, the newest of each hour; older than that, the
    newest of each day. Points you labelled yourself (kind "manual") and the newest point are never
    removed."""
    with _lock:
        now = now or dt.datetime.now(dt.UTC)
        points = _points(settings)
        seen: set[str] = set()
        gone = []
        for m in points[1:]:
            when = _when(m["created"])
            if m.get("kind", "auto") == "manual" or when is None or now - when < DAY:
                continue
            bucket = when.strftime("%Y%m%d%H" if now - when < WEEK else "%Y%m%d")
            if bucket in seen:
                shutil.rmtree(restore_root(settings) / m["id"], ignore_errors=True)
                gone.append(m["id"])
            seen.add(bucket)
        return gone


def delete_point(settings: ConsoleSettings, point_id: str) -> dict[str, Any]:
    """Delete one restore point (any kind, an unreadable one included)."""
    if not POINT_ID.match(point_id):
        raise EditError("no such restore point", 404)
    with _lock:
        point = restore_root(settings) / point_id
        if not point.is_dir():
            raise EditError("no such restore point", 404)
        label = (_manifest(point) or {}).get("label")
        shutil.rmtree(point)
        audited = record(settings, "restore_point_delete", point_id, {"label": label})
        return {"deleted": point_id, "audited": audited}


def _point(settings: ConsoleSettings, point_id: str) -> tuple[Path, dict[str, Any]]:
    if not POINT_ID.match(point_id):
        raise EditError("no such restore point", 404)
    point = restore_root(settings) / point_id
    manifest = _manifest(point)
    if manifest is None:
        raise EditError("no such restore point", 404)
    return point, manifest


def _changes(settings: ConsoleSettings, manifest: dict[str, Any], current: dict[str, str] | None = None) -> list[dict[str, str]]:
    """Files that differ between a restore point and now. `status` reads from the point to now:
    modified, added (exists now, not in the point), removed (in the point, gone now)."""
    current = _current_hashes(settings) if current is None else current
    then = {f["path"]: f["sha256"] for f in manifest["files"]}
    out = [{"path": p, "status": "modified"} for p in then if p in current and current[p] != then[p]]
    out += [{"path": p, "status": "removed"} for p in then if p not in current]
    if not manifest.get("partial"):
        out += [{"path": p, "status": "added"} for p in current if p not in then]
    return sorted(out, key=lambda c: c["path"])


def list_points(settings: ConsoleSettings) -> dict[str, Any]:
    """`points`: every usable restore point, newest first. `unreadable`: folders in
    data/restore_points that look like a point but cannot be used (they can still be deleted)."""
    current = _current_hashes(settings)
    good, bad = _scan(settings)
    return {"points": [{"id": m["id"], "created": m["created"], "label": m["label"], "kind": m.get("kind", "auto"),
                        "partial": bool(m.get("partial")), "n_files": len(m["files"]),
                        "changed": _changes(settings, m, current)} for m in good],
            "unreadable": bad}


def _udiff(before: str, after: str, path: str, a: str, b: str) -> str:
    return "".join(difflib.unified_diff(before.splitlines(keepends=True), after.splitlines(keepends=True),
                                        fromfile=f"{a}/{path}", tofile=f"{b}/{path}", n=2))


def diff_point(settings: ConsoleSettings, point_id: str) -> dict[str, Any]:
    """Unified diffs from the restore point to the files as they are now."""
    point, manifest = _point(settings, point_id)
    out = []
    for change in _changes(settings, manifest):
        rel = change["path"]
        try:
            before = (point / "files" / rel).read_text(errors="replace") if change["status"] != "added" else ""
            after = (settings.repo_root / rel).read_text(errors="replace") if change["status"] != "removed" else ""
        except OSError:
            out.append({**change, "diff": f"{rel}: this file is missing from the restore point, so there is nothing to compare\n"})
            continue
        out.append({**change, "diff": _udiff(before, after, rel, "restore-point", "now")})
    return {"id": manifest["id"], "created": manifest["created"], "label": manifest["label"], "files": out}


def restore(settings: ConsoleSettings, point_id: str, scope: str = "configs") -> dict[str, Any]:
    """Put the files back as they were at a restore point. The current state is saved as a new
    restore point first, so a restore can itself be undone. `scope`: "configs" (only configs/) or
    "all" (also gates/*.md and docs/QUESTIONS.md)."""
    if scope not in ("configs", "all"):
        raise EditError("scope must be 'configs' or 'all'")
    with _lock:
        point, manifest = _point(settings, point_id)
        wanted = [f for f in manifest["files"] if scope == "all" or f["path"].startswith("configs/")]
        held: dict[str, bytes] = {}
        for f in wanted:  # refuse a damaged restore point before touching anything
            source = point / "files" / f["path"]
            if not source.is_file() or sha256(source.read_bytes()) != f["sha256"]:
                raise EditError(f"restore point {point_id} is damaged: {f['path']} does not match its sha256", 409)
            held[f["path"]] = source.read_bytes()
        what = "undoing a restore" if manifest["label"].startswith(("before restoring", "before undoing")) else f"restoring {manifest['label']}"
        before = snapshot(settings, f"before {what}", kind="auto")
        keep = {f["path"] for f in wanted}
        written, removed = [], []
        for f in wanted:
            target = settings.repo_root / f["path"]
            data = held[f["path"]]
            if not target.is_file() or target.read_bytes() != data:
                _atomic_write(target, data)
                written.append(f["path"])
        for rel in [] if manifest.get("partial") else tracked_files(settings, scope):
            if rel not in keep:
                (settings.repo_root / rel).unlink()
                removed.append(rel)
        cfg.load_project.cache_clear()
        audited = record(settings, "restore_point_restore", point_id,
                         {"scope": scope, "written": written, "removed": removed, "undo_with": before.name})
        return {"restored": point_id, "scope": scope, "written": written, "removed": removed,
                "restore_point": before.name, "audited": audited}


def git_diff(settings: ConsoleSettings) -> dict[str, Any]:
    """`git diff HEAD -- configs`, plus config files git does not track yet."""
    def git(*args: str) -> str:
        done = subprocess.run(["git", "-C", str(settings.repo_root), *args], capture_output=True, text=True, timeout=10, check=True)
        return done.stdout

    try:
        head = git("rev-parse", "--short", "HEAD").strip()
        diff = git("diff", "HEAD", "--", "configs")
        untracked = [line for line in git("ls-files", "--others", "--exclude-standard", "--", "configs").splitlines() if line]
    except (OSError, subprocess.SubprocessError):
        return {"available": False, "head": None, "diff": "", "untracked": []}
    return {"available": True, "head": head, "diff": diff, "untracked": untracked}


# ------------------------------------------------------------------------------------- audit


def record(settings: ConsoleSettings, action: str, target: str, detail: dict[str, Any]) -> bool:
    """One row in ops.audit_log (actor "console"); returns whether it was written. The local journal
    gets the row either way, so a change made while ClickHouse is down still leaves a record."""
    row = {"at": dt.datetime.now(dt.UTC).strftime("%Y-%m-%dT%H:%M:%SZ"), "actor": ACTOR, "action": action,
           "target": target, "detail": detail}
    try:
        audit.write(settings.audit_prefix, action, target, detail, actor=ACTOR)
        row["audit_log"] = True
    except (db.ChUnavailable, db.ChQueryError):
        row["audit_log"] = False
    try:
        root = restore_root(settings)
        root.mkdir(parents=True, exist_ok=True)
        with (root / "journal.jsonl").open("a") as fh:
            fh.write(json.dumps(row, sort_keys=True) + "\n")
    except OSError:
        pass
    return bool(row["audit_log"])


# ------------------------------------------------------------------------- round-trip editing


def _yaml() -> YAML:
    y = YAML(typ="rt")
    y.preserve_quotes = True
    y.width = 4096
    y.indent(mapping=2, sequence=4, offset=2)
    y.representer.add_representer(type(None), lambda r, _: r.represent_scalar("tag:yaml.org,2002:null", "null"))
    y.representer.add_representer(float, _represent_float)
    return y


def _represent_float(representer: Any, value: float) -> Any:
    """A new float is written plainly: `0.00001`, never `1e-05` (which PyYAML reads back as text)."""
    text = repr(value)
    if "e" in text and value == value and abs(value) != float("inf"):
        text = f"{value:.15f}".rstrip("0")
        text += "0" if text.endswith(".") else ""
    elif text in ("nan", "inf", "-inf"):
        text = {"nan": ".nan", "inf": ".inf", "-inf": "-.inf"}[text]
    return representer.represent_scalar("tag:yaml.org,2002:float", text)


def yaml_problem(exc: BaseException) -> str:
    """A YAML parser's complaint as one plain line: "line 12: duplicate key 'models'"."""
    mark = getattr(exc, "problem_mark", None) or getattr(exc, "context_mark", None)
    problem = getattr(exc, "problem", None) or next((ln.strip() for ln in str(exc).splitlines() if ln.strip()), "not valid YAML")
    dup = re.search(r'found duplicate key "([^"]+)"', problem)
    if dup:
        problem = f"duplicate key '{dup.group(1)}'"
    return f"line {mark.line + 1}: {problem}" if mark is not None else problem


def _parse(text: str, file: str) -> Any:
    try:
        return _yaml().load(text)
    except Exception as exc:
        raise EditError(f"{file}: {yaml_problem(exc)}. Fix it as text under Arms and files.") from exc


def _dump(doc: Any, original: str = "") -> str:
    buf = io.StringIO()
    _yaml().dump(doc, buf)
    if not original:
        return buf.getvalue()

    # The parser does not keep hand-aligned spacing inside a line (`ds_pro:    {input: ...}`). A line
    # the edit did not touch (it also comes out of an unedited round trip) and that differs from an
    # original line only in such spacing is written as the original was. An edited line keeps the
    # original's spacing after its key, so a column of values stays a column.
    def key(line: str) -> tuple[int, str]:
        return len(line) - len(line.lstrip(" ")), " ".join(line.split())

    plain = io.StringIO()
    _yaml().dump(_yaml().load(original), plain)
    untouched = set(plain.getvalue().splitlines(keepends=True))
    known: dict[tuple[int, str], str | None] = {}
    lead: dict[str, str | None] = {}
    head = re.compile(r"^( *[^\s:#'\"\[{][^:#]*:)( +)(?=\S)")
    for line in original.splitlines(keepends=True):
        known[key(line)] = line if key(line) not in known else None
        m = head.match(line)
        if m:
            lead[m.group(1)] = m.group(2) if m.group(1) not in lead else None
    out = []
    for line in buf.getvalue().splitlines(keepends=True):
        if line in untouched:
            out.append(known.get(key(line)) or line)
            continue
        m = head.match(line)
        gap = lead.get(m.group(1)) if m else None
        out.append(m.group(1) + gap + line[m.end():] if m and gap else line)
    return "".join(out)


def _is_dq(value: Any) -> bool:
    return isinstance(value, DoubleQuotedScalarString)


def _style(parent: Any) -> tuple[bool, bool]:
    """(flow maps, double-quoted strings) as the existing children of `parent` are written."""
    children = list(parent.values()) if isinstance(parent, dict) else list(parent) if isinstance(parent, list) else []
    maps = [c for c in children if isinstance(c, CommentedMap)]
    flow = bool(maps) and all(m.fa.flow_style() for m in maps)
    scalars = children + [v for m in maps for v in m.values()]
    scalars += [x for v in scalars if isinstance(v, list) for x in v]
    return flow, any(_is_dq(s) for s in scalars)


def _node(value: Any, old: Any = None, *, flow: bool = False, dq: bool = False) -> Any:
    """A JSON value as a YAML node written the way its neighbours are."""
    if isinstance(value, dict):
        out = CommentedMap()
        for k, v in value.items():
            out[str(k)] = _node(v, flow=flow, dq=dq)
        if flow:
            out.fa.set_flow_style()
        return out
    if isinstance(value, list):
        seq = CommentedSeq([_node(v, flow=True, dq=dq or any(_is_dq(x) for x in (old if isinstance(old, list) else []))) for v in value])
        seq.fa.set_flow_style()
        return seq
    if isinstance(value, str):
        value = value.strip()
        if isinstance(old, SingleQuotedScalarString):
            return SingleQuotedScalarString(value)
        if _is_dq(old) or (dq and not isinstance(old, str)):
            return DoubleQuotedScalarString(value)
        return value
    if isinstance(value, int) and not isinstance(value, bool) and isinstance(old, float):
        return float(value)
    return value


def apply_ops(text: str, ops: list[dict[str, Any]], file: str = "config") -> str:
    """Apply `{"path": [...], "value": v}` (set; the last key may be new) and
    `{"path": [...], "delete": true}` operations to a YAML text, keeping its comments and layout."""
    doc = _parse(text, file)
    if doc is None:
        doc = CommentedMap()
    for op in ops:
        path = op.get("path") or []
        if not path:
            raise EditError("an edit needs a path")
        parent = doc
        for key in path[:-1]:
            try:
                parent = parent[key]
            except (KeyError, IndexError, TypeError) as exc:
                raise EditError(f"{file}: there is no {'.'.join(map(str, path[:-1]))}") from exc
        key = path[-1]
        if not isinstance(parent, dict | list):
            raise EditError(f"{file}: {'.'.join(map(str, path[:-1]))} is not a mapping or a list")
        if op.get("delete"):
            try:
                del parent[key]
            except (KeyError, IndexError, TypeError) as exc:
                if op.get("missing_ok"):
                    continue
                raise EditError(f"{file}: there is no {'.'.join(map(str, path))}") from exc
            continue
        if "value" not in op:
            raise EditError("an edit needs a value or delete")
        try:
            old = parent[key]
        except (KeyError, IndexError, TypeError):
            old = None
        flow, dq = _style(parent)
        try:
            parent[key] = _node(op["value"], old, flow=flow, dq=dq)
        except (IndexError, TypeError) as exc:
            raise EditError(f"{file}: cannot set {'.'.join(map(str, path))}") from exc
    return _dump(doc, text)


# -------------------------------------------------------------------------------- validation

_CONTAINERS = ("subjects", "judges", "models", "gates", "overrides", "arms")


def _num(value: Any) -> str:
    return f"{value:g}" if isinstance(value, int | float) else str(value)


def _say(err: dict[str, Any]) -> str:
    """One pydantic error as a plain sentence part: "must be at least 0"."""
    kind, ctx = err.get("type", ""), err.get("ctx") or {}
    table = {
        "greater_than_equal": lambda: f"must be at least {_num(ctx.get('ge'))}",
        "greater_than": lambda: f"must be more than {_num(ctx.get('gt'))}",
        "less_than_equal": lambda: f"must be at most {_num(ctx.get('le'))}",
        "less_than": lambda: f"must be less than {_num(ctx.get('lt'))}",
        "missing": lambda: "is missing",
        "extra_forbidden": lambda: "is not a setting this file knows",
        "float_parsing": lambda: "must be a number",
        "float_type": lambda: "must be a number",
        "int_parsing": lambda: "must be a whole number",
        "int_type": lambda: "must be a whole number",
        "int_from_float": lambda: "must be a whole number",
        "string_type": lambda: "must be text",
        "bool_parsing": lambda: "must be true or false",
        "bool_type": lambda: "must be true or false",
        "list_type": lambda: "must be a list",
        "dict_type": lambda: "must be a mapping (key: value)",
        "model_type": lambda: "must be a mapping (key: value)",
        "literal_error": lambda: f"must be {ctx.get('expected', 'one of the allowed values')}",
        "too_short": lambda: f"needs at least {ctx.get('min_length')} {'entry' if ctx.get('min_length') == 1 else 'entries'}",
        "too_long": lambda: f"can hold at most {ctx.get('max_length')}",
        "string_too_short": lambda: f"needs at least {ctx.get('min_length')} characters",
        "string_too_long": lambda: f"can be at most {ctx.get('max_length')} characters",
        "string_pattern_mismatch": lambda: "has characters that are not allowed there",
    }
    if kind in table:
        return table[kind]()
    msg = str(err.get("msg", "is not valid")).removeprefix("Value error, ").removeprefix("Assertion failed, ")
    return _plain(msg)


def _plain(message: str) -> str:
    """Loader wording that reads oddly on a page where you are the one editing."""
    return (message.replace(": the owner must specify it", ": give it a model id first")
            .replace(": the owner must confirm it", ": give it a model id first"))


def humanize(exc: pydantic.ValidationError) -> tuple[str, list[list[str | int]]]:
    """A pydantic error as plain text ("gpt_oss temperature must be at least 0; ...") and the paths
    of the values it is about."""
    parts, fields = [], []
    for err in exc.errors():
        loc = [x for x in err.get("loc", ()) if isinstance(x, str | int)]
        shown = loc[1:] if len(loc) >= 3 and loc[0] in _CONTAINERS else loc
        text = _say(err)
        parts.append(f"{' '.join(map(str, shown))} {text}" if shown and err.get("type") != "value_error" else text)
        if loc:
            fields.append(loc)
    return "; ".join(dict.fromkeys(parts)), fields


def _explain(exc: BaseException, configs: Path, name: str) -> tuple[str, list[list[str | int]]]:
    """A loader's exception as (message naming the file, paths it is about)."""
    cause = exc if isinstance(exc, pydantic.ValidationError) else exc.__cause__
    if isinstance(cause, pydantic.ValidationError):
        text, fields = humanize(cause)
        return f"configs/{name}: {text}", fields
    if isinstance(cause, pyyaml.YAMLError):
        return f"configs/{name}: {yaml_problem(cause)}", []
    return _plain(_clean(str(exc), configs)), []


def _load_assistant(path: Path) -> Any:
    if not path.is_file():
        return assistant_config.AssistantConfig()
    try:
        raw = pyyaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except pyyaml.YAMLError as exc:
        raise cfg.ConfigError(f"{path}: not valid YAML") from exc
    if not isinstance(raw, dict):
        raise cfg.ConfigError(f"{path}: expected a mapping at the top level")
    return assistant_config.AssistantConfig(**raw)


def _load_dir(configs: Path) -> dict[str, Any]:
    """Every config under `configs`, each loaded on its own with the harness's loaders."""
    loaders = {"models.yaml": cfg.load_models, "arms.yaml": cfg.load_arms, "limits.yaml": cfg.load_limits,
               "budget.yaml": cfg.load_budget, "prices.yaml": cfg.load_prices, "assistant.yaml": _load_assistant}
    models: dict[str, Any] = {}
    errors: dict[str, str] = {}
    fields: dict[str, list[list[str | int]]] = {}
    for name, loader in loaders.items():
        try:
            models[name] = loader(configs / name)
        except (cfg.ConfigError, ValueError) as exc:
            errors[name], fields[name] = _explain(exc, configs, name)
    cross: set[str] = set()
    if all(n in models for n in ("models.yaml", "prices.yaml", "limits.yaml")):
        cross = cross_problems(models["models.yaml"], models["prices.yaml"], models["limits.yaml"])
    empty: dict[str, str] = {}
    for path in sorted((configs / "runs").glob("*.yaml")):
        rel = f"runs/{path.name}"
        missing = [n for n in ("models.yaml", "arms.yaml", "limits.yaml") if n not in models]
        if missing:
            errors[rel] = f"cannot be checked while {', '.join(missing)} {'is' if len(missing) == 1 else 'are'} invalid"
            continue
        try:
            rs = cfg.load_run_set(path, models=models["models.yaml"], arms=models["arms.yaml"], limits=models["limits.yaml"])
            if rs.version != path.stem:
                raise cfg.ConfigError(f"version {rs.version!r} must match the file name {path.stem!r}")
            models[rel] = rs
            nothing = [word for word, values in (("tasks", rs.tasks), ("arms", rs.arms), ("models", rs.models)) if not values]
            if nothing:
                empty[rel] = f"it has no {' and no '.join(nothing)}, so there is nothing to run"
        except (cfg.ConfigError, ValueError) as exc:
            errors[rel], fields[rel] = _explain(exc, configs, rel)
    return {"models": models, "errors": errors, "fields": fields, "cross": cross, "empty": empty}


def cross_problems(models: cfg.ModelsConfig, prices: cfg.PricesConfig, limits: cfg.LimitsConfig) -> set[str]:
    """What does not fit between the files (what `core.config.cross_check` looks for, one line each)."""
    out = {f"{k} is switched on but has no price in prices.yaml" for k, v in models.subjects.items()
           if v.enabled and k not in prices.models}
    out |= {f"limits.yaml has an override for {m}, which is not a model in models.yaml" for m in limits.overrides
            if m not in models.subjects}
    return out


def _clean(message: str, configs: Path) -> str:
    """Loader messages name the file by its full path; a temp-dir path means nothing to a reader."""
    return message.replace(f"{configs}/", "configs/").replace(str(configs), "configs")


def validate(settings: ConsoleSettings, changes: dict[str, str | None]) -> list[str]:
    """Check a candidate (`changes`: config-relative file -> new text, or None to delete) with the
    harness's loaders. Raises EditError when a changed file is invalid, a changed run set would have
    nothing to run, or the change adds a problem between the files; returns warnings (run sets the
    change leaves unusable)."""
    before = _load_dir(settings.configs)
    with tempfile.TemporaryDirectory(prefix="configedit-") as tmp:
        cand = Path(tmp) / "configs"
        shutil.copytree(settings.configs, cand)
        for rel, text in changes.items():
            target = cand / rel
            if text is None:
                target.unlink(missing_ok=True)
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(text)
        after = _load_dir(cand)
    for rel, text in changes.items():
        if text is not None and rel in after["errors"]:
            raise EditError(f"Not saved: {after['errors'][rel]}", fields=after["fields"].get(rel))
        if text is not None and rel in after["empty"]:
            raise EditError(f"Not saved: run set {rel[5:-5]} needs at least one task, one arm and one model; {after['empty'][rel]}.")
    added = after["cross"] - before["cross"]
    if added:
        raise EditError(f"Not saved: {'; '.join(sorted(added))}.")
    warnings = []
    for rel, err in after["errors"].items():
        if not rel.startswith("runs/") or rel in changes or before["errors"].get(rel) == err:
            continue
        why = err.removeprefix(f"configs/{rel}: ")
        warnings.append(f"Run set {rel[5:-5]} cannot be launched until this is changed back: {why}" if rel not in before["errors"]
                        else f"Run set {rel[5:-5]} could not be launched before this change either; now: {why}")
    return warnings


# ------------------------------------------------------------------------------------- saves


def _read(settings: ConsoleSettings, rel: str) -> str:
    path = settings.configs / rel
    if not path.is_file():
        if rel == "assistant.yaml":  # optional: the assistant runs on its defaults until the file exists
            return ASSISTANT_HEADER
        raise EditError(f"configs/{rel} does not exist", 404)
    return path.read_text()


def _check_sha(text: str, expected: str | None, rel: str) -> None:
    if expected and sha256(text.encode()) != expected:
        raise EditError(f"configs/{rel} changed elsewhere since this page loaded it.", 409)


def commit(settings: ConsoleSettings, changes: dict[str, str | None], *, action: str, label: str,
           detail: dict[str, Any] | None = None) -> dict[str, Any]:
    """Validate, take a restore point, write, record. `changes` as in `validate`."""
    with _lock:
        current = {rel: (settings.configs / rel).read_text() if (settings.configs / rel).is_file() else None for rel in changes}
        changes = {rel: text for rel, text in changes.items() if text != current[rel]}
        if not changes:
            return {"saved": False, "files": {}, "warnings": [], "restore_point": None, "audited": False}
        warnings = validate(settings, changes)
        point = snapshot(settings, label, kind="auto")
        files: dict[str, Any] = {}
        for rel, text in changes.items():
            target = settings.configs / rel
            before = current[rel]
            if text is None:
                target.unlink()
            else:
                _atomic_write(target, text.encode())
            files[f"configs/{rel}"] = {"sha256_before": sha256(before.encode()) if before is not None else None,
                                       "sha256_after": sha256(text.encode()) if text is not None else None}
        cfg.load_project.cache_clear()
        audited = record(settings, action, ", ".join(files), {**(detail or {}), "files": files, "restore_point": point.name})
        return {"saved": True, "files": files, "warnings": warnings, "restore_point": point.name, "audited": audited}


def save_ops(settings: ConsoleSettings, file: str, ops: list[dict[str, Any]], expected_sha: str | None = None) -> dict[str, Any]:
    return save_batch(settings, [{"file": file, "ops": ops, "expected_sha": expected_sha}])


def save_batch(settings: ConsoleSettings, edits: list[dict[str, Any]]) -> dict[str, Any]:
    """Edits to several files (`{"file", "ops", "expected_sha"}` each), saved together or not at all."""
    with _lock:
        changes: dict[str, str | None] = {}
        for edit in edits:
            rel = config_rel(edit["file"])
            text = changes[rel] if isinstance(changes.get(rel), str) else _read(settings, rel)
            if rel not in changes:
                _check_sha(text, edit.get("expected_sha"), rel)
            changes[rel] = apply_ops(text, edit["ops"], f"configs/{rel}")
        names = ", ".join(changes)
        return commit(settings, changes, action="config_edit", label=f"before editing {names}",
                      detail={"ops": {e["file"]: e["ops"] for e in edits}} if len(edits) > 1 else {"ops": edits[0]["ops"]})


def save_text(settings: ConsoleSettings, file: str, text: str, expected_sha: str | None = None) -> dict[str, Any]:
    rel = config_rel(file)
    with _lock:
        old = _read(settings, rel)
        _check_sha(old, expected_sha, rel)
        text = text.replace("\r\n", "\n").replace("\r", "\n")
        if not text.endswith("\n"):
            text += "\n"
        _parse(text, f"configs/{rel}")  # what the field editor could not read back is refused here
        return commit(settings, {rel: text}, action="config_edit", label=f"before editing {rel}", detail={"whole_file": True})


def text_diff(file: str, before: str, after: str) -> dict[str, Any]:
    """A unified diff of two versions of one config's text (what changed elsewhere, shown before a save)."""
    rel = config_rel(file)
    return {"diff": _udiff(before, after, f"configs/{rel}", "then", "now")}


RUN_SET_FIELDS = ("tasks", "arms", "models", "epochs", "epoch_start", "seeds", "max_samples", "max_connections", "note")
NEW_RUN_SET = {"epochs": 1, "epoch_start": 1, "seeds": {"flag": 1101, "canary": 2202, "order": 3303}, "max_samples": 4,
               "max_connections": 8}


def create_run_set(settings: ConsoleSettings, name: str, *, copy_from: str | None = None,
                   fields: dict[str, Any] | None = None, ceiling_usd: float | None = None) -> dict[str, Any]:
    """A new `configs/runs/<name>.yaml`: a copy of another run set, or a fresh one from `fields`.
    `ceiling_usd` adds a budget ceiling for it when budget.yaml has none."""
    if not RUN_SET_NAME.match(name):
        raise EditError("A run set name may hold letters, digits, '.', '-' and '_' (at most 41 characters).")
    fields = {k: v for k, v in (fields or {}).items() if k in RUN_SET_FIELDS and v is not None}
    today = dt.datetime.now(dt.UTC).strftime("%Y-%m-%d")
    with _lock:
        rel = f"runs/{name}.yaml"
        if (settings.configs / rel).exists():
            raise EditError(f"A run set named {name} already exists.", 409)
        if copy_from:
            source = _read(settings, config_rel(f"runs/{copy_from}.yaml"))
            body = re.sub(r"\A(?:[ \t]*#.*\n|[ \t]*\n)+", "", source)  # the source's header describes the source
            text = f"# Created from the console on {today} as a copy of {copy_from}.\n" + body
            ops = [{"path": ["version"], "value": name}, {"path": ["log_dir"], "value": f"logs/{name}"}]
        else:
            missing = [k for k in ("tasks", "arms", "models") if not fields.get(k)]
            if missing:
                raise EditError(f"A new run set needs {', '.join(missing)}.")
            text = f"# Created from the console on {today}.\nversion: {name}\nlog_dir: logs/{name}\n"
            ops = [{"path": [k], "value": {**NEW_RUN_SET, **fields}[k]} for k in RUN_SET_FIELDS if k in {**NEW_RUN_SET, **fields}]
            fields = {}
        ops += [{"path": [k], "value": v} for k, v in fields.items()]
        changes: dict[str, str | None] = {rel: apply_ops(text, ops, f"configs/{rel}")}
        if ceiling_usd is not None:
            budget = _read(settings, "budget.yaml")
            if name not in (pyyaml.safe_load(budget) or {}).get("gates", {}):
                changes["budget.yaml"] = apply_ops(budget, [{"path": ["gates", name], "value": ceiling_usd}], "configs/budget.yaml")
        return commit(settings, changes, action="run_set_create", label=f"before creating run set {name}",
                      detail={"name": name, "copy_from": copy_from, "ceiling_usd": ceiling_usd})


def budget_entries(budget_text: str, name: str) -> dict[str, Any]:
    """Where budget.yaml mentions a version: its ceiling, and the cumulative groups that list it."""
    data = pyyaml.safe_load(budget_text) or {}
    gates = data.get("gates") or {}
    groups = [g for g, members in (data.get("cumulative_groups") or {}).items() if name in (members or [])]
    return {"ceiling_usd": gates.get(name), "has_ceiling": name in gates, "groups": groups}


def delete_run_set(settings: ConsoleSettings, name: str, *, remove_budget: bool = False) -> dict[str, Any]:
    """Delete `configs/runs/<name>.yaml`. `remove_budget` also takes its ceiling out of budget.yaml and
    its name out of any cumulative group, in the same save."""
    rel = config_rel(f"runs/{name}.yaml")
    with _lock:
        _read(settings, rel)
        changes: dict[str, str | None] = {rel: None}
        if remove_budget:
            budget = _read(settings, "budget.yaml")
            found = budget_entries(budget, name)
            data = pyyaml.safe_load(budget) or {}
            ops: list[dict[str, Any]] = [{"path": ["cumulative_groups", g], "value": [m for m in data["cumulative_groups"][g] if m != name]}
                                         for g in found["groups"]]
            if found["has_ceiling"]:
                ops.append({"path": ["gates", name], "delete": True})
            if ops:
                changes["budget.yaml"] = apply_ops(budget, ops, "configs/budget.yaml")
        return commit(settings, changes, action="run_set_delete", label=f"before deleting run set {name}",
                      detail={"name": name, "remove_budget": remove_budget})


def manual_point(settings: ConsoleSettings, label: str) -> dict[str, Any]:
    if len(label) > 80:
        raise EditError("A label can be at most 80 characters.")
    point = snapshot(settings, label or "manual restore point", kind="manual")
    audited = record(settings, "restore_point_create", point.name, {"label": label})
    return {"id": point.name, "audited": audited}


# ------------------------------------------------------------------------------------- state


def state(settings: ConsoleSettings) -> dict[str, Any]:
    """Every editable config as text and as parsed data, whether it loads, and which run sets use
    which models."""
    loaded = _load_dir(settings.configs)
    names = [*STATIC_FILES, *(f"runs/{p.name}" for p in sorted((settings.configs / "runs").glob("*.yaml")))]
    files: dict[str, Any] = {}
    usage: dict[str, list[str]] = {}
    for rel in names:
        path = settings.configs / rel
        text = path.read_text() if path.is_file() else ASSISTANT_HEADER if rel == "assistant.yaml" else ""
        try:
            data = pyyaml.safe_load(text)
        except pyyaml.YAMLError:
            data = None
        files[rel] = {"file": f"configs/{rel}", "sha256": sha256(text.encode()), "text": text, "data": data,
                      "valid": rel not in loaded["errors"], "error": loaded["errors"].get(rel),
                      "empty": loaded["empty"].get(rel)}
        if rel.startswith("runs/") and isinstance(data, dict):
            for model in data.get("models") or []:
                usage.setdefault(str(model), []).append(rel[5:-5])
    good, bad = _scan(settings)
    return {"files": files, "usage": usage,
            "cross_check_error": "; ".join(sorted(loaded["cross"])) or None,
            "tasks": {**cfg.TASK_TIERS, **cfg.ALTERNATE_TASKS},
            "smoke_run_sets": [rel[5:-5] for rel in names if rel.startswith("runs/") and cfg.is_smoke_version(rel[5:-5])],
            "assistant_defaults": assistant_config.AssistantConfig().model_dump(),
            "restore_points": len(good), "unreadable_points": len(bad)}
