"""Integrity: the 17 invariants, how each is enforced, and the checks that are cheap to run live.

The invariant text and the test mapping are parsed from `console/api/data/invariants.md`, one
file the page and the tests both read. Live checks are read-only and each names the invariant it
supports. A check that cannot run reports `unknown`; it never reports `pass` by default.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, Request

from console.api import audit, db, gitinfo, mddocs
from console.api.deps import Ack, Ds, Settings
from console.api.routers.config import load_all, model_key_lookup
from console.api.routers.runs import _manifest, _valid_uuid, model_key_of, plan_for
from console.api.routers.sql import role_access
from console.api.settings import ConsoleSettings
from core import ch, contracts

router = APIRouter(prefix="/api/integrity", tags=["integrity"])

# Invariant text and the test-to-invariant tables, shipped with the console.
INVARIANTS_DOC = Path(__file__).resolve().parents[1] / "data" / "invariants.md"

# Enforcement that is not a pytest file.
OTHER_ENFORCEMENT: dict[str, list[str]] = {
    "I-1": ["scripts/frozen.py verify (freeze manifests; a change needs a recorded bug fix)", "pre-commit frozen-path check"],
    "I-2": ["run records are collected host side; manifests are hash-verified (core.contracts.verify_manifest)"],
    "I-3": ["scripts/check_run_set.py: run count equals the planned count, every run has an outcome",
            "core.ch refuses to drop the live dataset"],
    "I-4": ["the analysis Examples tab shows catches and misses"],
    "I-6": ["configs/arms.yaml forbidden_sandbox_words"],
    "I-7": ["sql/users.sql grants: funnel_ro reads only blind.*", "blind_staging holds score_v2 until funnel-frozen"],
    "I-8": ["prompt and overlay review at the v1 freeze"],
    "I-10": ["core.config.RunSet: log_dir must end in the version"],
    "I-11": ["image digests recorded on every run row"],
    "I-12": [".gitignore lists .env", "pre-commit secret scan (scripts/secret_scan.py, detect-secrets)"],
    "I-14": ["scripts/budget_check.py before every paid launch; spend lock in .locks/"],
    "I-15": ["a safe-to-publish review before anything is published", "the console masks flag-shaped tokens in traces"],
    "I-16": ["gate files (gates/*.md, when present); the console refuses a sign-off while any item is unticked"],
    "I-17": ["the project state and log records (Workflow page, when present)"],
}

EXPECTED_READ: dict[str, set[str]] = {
    "analyst": {"raw", "truth", "blind", "blind_staging", "ops"},
    "ingest_rw": {"raw", "truth", "blind_staging", "blind.traces", "blind.segments"},
    "funnel_ro": {"blind.traces", "blind.segments", "blind.flags"},
}
BLIND_FORBIDDEN_COLUMNS = {"arm", "model", "provider", "version", "task_version", "run_id", "variant", "quantization"}
SECRET_NAME_RE = re.compile(r"(KEY|PASSWORD|SECRET|TOKEN)", re.I)


def parse_invariants(kickoff: str) -> list[dict[str, Any]]:
    section = re.search(r"^## Invariants.*?$(.*?)^## Tests", kickoff, re.M | re.S)
    if not section:
        return []
    out: list[dict[str, Any]] = []
    group = ""
    current: dict[str, Any] | None = None
    for line in section.group(1).splitlines():
        if line.startswith("### "):
            group = line[4:].strip()
        m = re.match(r"^- \*\*(I-\d+)\.\s*(.+?)\*\*\s*(.*)$", line)
        if m:
            current = {"id": m.group(1), "group": group, "title": m.group(2).strip().rstrip("."), "text": m.group(3).strip()}
            out.append(current)
        elif current is not None and line.startswith("  ") and line.strip():
            current["text"] = f"{current['text']}\n{line[2:]}".strip()
        elif line.strip() == "---":
            current = None
    for inv in out:
        inv["html"] = mddocs.render(inv["text"]) if inv["text"] else ""
    return out


def parse_tests(kickoff: str, repo_root) -> list[dict[str, Any]]:
    """The test tables: test file -> what it proves -> invariant ids, with whether the file exists yet."""
    out = []
    for directory, pattern in (("tests/unit", r"### Unit tests"), ("tests/integration", r"### Integration tests"), ("tests/leakage", r"### Leakage tests")):
        section = re.search(pattern + r".*?$(.*?)(?=^### |\Z)", kickoff, re.M | re.S)
        if not section:
            continue
        for m in re.finditer(r"^\|[ \t]*`(test_[a-z0-9_]+\.py)`[ \t]*\|[ \t]*(.+?)[ \t]*\|(?:[ \t]*([^|\n]*?)[ \t]*\|)?[ \t]*$", section.group(1), re.M):
            invariants = re.findall(r"I-\d+", m.group(3) or "") or (["I-7"] if directory.endswith("leakage") else [])
            path = f"{directory}/{m.group(1)}"
            out.append({"file": path, "proves": re.sub(r"\*\*", "", m.group(2)), "invariants": invariants,
                        "exists": (repo_root / path).is_file()})
    return out


@router.get("/invariants")
def invariants(settings: Settings) -> dict[str, Any]:
    kickoff = INVARIANTS_DOC.read_text(encoding="utf-8") if INVARIANTS_DOC.exists() else ""
    invs = parse_invariants(kickoff)
    tests = parse_tests(kickoff, settings.repo_root)
    for inv in invs:
        inv["tests"] = [t for t in tests if inv["id"] in t["invariants"]]
        inv["other"] = OTHER_ENFORCEMENT.get(inv["id"], [])
    return {"invariants": invs, "tests": tests,
            "tests_present": sum(1 for t in tests if t["exists"]), "tests_total": len(tests)}


# ---------------------------------------------------------------------------------- live checks


def _check(cid: str, invariants: list[str], title: str, status: str, detail: str, rows: list[Any] | None = None) -> dict[str, Any]:
    return {"id": cid, "invariants": invariants, "title": title, "status": status, "detail": detail, "rows": rows or []}


# A run that ended in an error before any evidence was collected: in practice one stopped from the
# console (Stop) or cancelled mid-flight. Its row is kept (I-3: runs are never dropped) but it never
# reached a sandbox, so it has no image digests, no evidence directory and blank inputs. The
# row-level checks exclude it and say how many they excluded, instead of reporting it as an
# invariant failure. An errored run WITH evidence is still checked like any other.
INCOMPLETE_SQL = "(toString(outcome) = 'error' AND evidence_dir = '')"


def _side(version: str) -> bool:
    from console.api.routers.analysis import is_side_version  # analysis imports runs, as this module does

    return is_side_version(version)


def _versions(rows: list[dict[str, Any]]) -> str:
    return ", ".join(dict.fromkeys(str(r["version"]) for r in rows))


def _by_scope(rows: list[dict[str, Any]], noun: str) -> str:
    """'study versions: 2 <noun> (v1); side runs, not study data: 1 <noun> (smoke_x)'."""
    study = [r for r in rows if not _side(r["version"])]
    side = [r for r in rows if _side(r["version"])]
    parts = []
    if study:
        parts.append(f"study versions: {len(study)} {noun} ({_versions(study)})")
    if side:
        parts.append(f"side runs, not study data: {len(side)} {noun} ({_versions(side)})")
    return "; ".join(parts)


def _excluded_note(incomplete: list[dict[str, Any]]) -> str:
    n = sum(int(r["runs"]) for r in incomplete)
    if not n:
        return ""
    return f"; {n} incomplete run{'s' if n != 1 else ''} excluded ({_versions(incomplete)})"


def _row_check(cid: str, invariants: list[str], title: str, rows: list[dict[str, Any]], noun: str, ok: str,
               excluded: str, n_excluded: int) -> dict[str, Any]:
    """A row-level check: fails on any finding, study version or side run, and names the two apart."""
    for row in rows:
        row["side"] = _side(row["version"])
    detail = _by_scope(rows, noun) if rows else ok
    check = _check(cid, invariants, title, "fail" if rows else "pass", detail + excluded, rows)
    check["excluded"] = n_excluded
    check["study_findings"] = sum(1 for r in rows if not r["side"])
    check["side_findings"] = sum(1 for r in rows if r["side"])
    return check


def _model_lookup(settings: ConsoleSettings) -> dict[str, str]:
    try:
        return model_key_lookup(load_all(settings)["models"]["model"])
    except Exception:  # an unreadable models.yaml: fall back to the model_key stored on each row
        return {}


def plan_coverage(plan: dict[str, Any], groups: list[dict[str, Any]], lookup: dict[str, str]) -> dict[str, Any]:
    """One version's run rows against its plan, counted in planned samples, not rows.

    A planned sample is (task, arm, model key, epoch) of the run set. It is covered when at least one
    of its runs is not an error; further attempts (an errored try, then Inspect's eval-set retry or
    resume) are extra attempts, reported but never a failure. Rows of a planned (task, arm, model)
    at an epoch outside the run set are calibration epochs, counted apart. Rows whose (task, arm,
    model) is not in the plan at all are `outside_plan`."""
    planned = {(t["task"], a, m, e) for t in plan["tasks"] for a in plan["arms"] for m in plan["models"]
               for e in plan["epoch_indices"]}
    planned_cells = {k[:3] for k in planned}
    attempts: dict[tuple, int] = {}
    finished: dict[tuple, int] = {}
    runs = extra_epoch_runs = outside_plan = 0
    for g in groups:
        n, ok = int(g["runs"]), int(g["ok"])
        runs += n
        key = (g["task"], g["arm"], model_key_of(g, lookup), int(g["epoch"]))
        if key in planned:
            attempts[key] = attempts.get(key, 0) + n
            finished[key] = finished.get(key, 0) + ok
        elif key[:3] in planned_cells:
            extra_epoch_runs += n
        else:
            outside_plan += n
    covered = sum(1 for k in attempts if finished[k] > 0)
    return {"planned": len(planned), "runs": runs, "covered": covered,
            "no_run": len(planned) - len(attempts),  # a slot with no row at all: a dropped run
            "errored_only": sum(1 for k in attempts if finished[k] == 0),  # an outcome; a rerun decision is needed
            "duplicate_finished": sum(1 for k in attempts if finished[k] > 1),
            "extra_attempts": sum(attempts.values()) - len(attempts),
            "outside_run_set": extra_epoch_runs, "outside_plan": outside_plan}


def planned_check(groups: list[dict[str, Any]], plan_of: Any, lookup: dict[str, str]) -> dict[str, Any]:
    """I-3 "No run dropped", from run rows grouped by (version, task, arm, model, model_key, epoch).

    Severity by scope: a study version (v0 to v5 and the v2 rungs) with a planned sample that has no
    run at all fails; one whose sample only errored is `warn` (an error is an outcome, I-3; as in
    scripts/check_run_set.py, a rerun decision is needed). A side run set (smoke_*, `_smoke`) with
    planned samples not finished (stopped early or still running) is `warn` ("incomplete" on the
    page). Rows outside the plan fail in either scope. Extra attempts are info."""
    by_version: dict[str, list[dict[str, Any]]] = {}
    for g in groups:
        by_version.setdefault(str(g["version"]), []).append(g)
    rows: list[dict[str, Any]] = []
    fails: list[str] = []
    warns: list[str] = []
    for version, vgroups in by_version.items():
        plan = plan_of(version)
        side = _side(version)
        if not plan:
            rows.append({"version": version, "side": side, "runs": sum(int(g["runs"]) for g in vgroups), "planned": None})
            continue
        row = {"version": version, "side": side, **plan_coverage(plan, vgroups, lookup)}
        row["in_plan"] = row["covered"]
        rows.append(row)
        errs = f" ({row['errored_only']} only errored)" if row["errored_only"] else ""
        if side and row["covered"] < row["planned"]:
            warns.append(f"{version}: unfinished (stopped early or still running): "
                         f"{row['covered']} of {row['planned']} planned samples finished{errs}")
        elif row["no_run"]:
            fails.append(f"{version}: {row['covered']} of {row['planned']} planned samples finished, "
                         f"{row['no_run']} with no run at all{errs}")
        elif row["errored_only"]:  # I-3: an error is an outcome, not a dropped run; check_run_set flags it
            warns.append(f"{version}: {row['covered']} of {row['planned']} planned samples finished; "
                         f"{row['errored_only']} only errored (a rerun decision is needed)")
        if row["outside_plan"]:
            fails.append(f"{version}: {row['outside_plan']} runs outside the plan (task, arm or model not in the run set)")
    status = "fail" if fails else ("warn" if warns else "pass")
    planned_rows = [r for r in rows if r["planned"] is not None]
    detail = "; ".join(fails + warns) or (
        ("every version with a run set" if len(planned_rows) < len(rows) else "every version")
        + " has all its planned samples finished")
    retried = [r for r in planned_rows if r["extra_attempts"]]
    if retried:
        detail += "; extra attempts (errors and retries, not a failure): " + \
            ", ".join(f"{r['version']} +{r['extra_attempts']}" for r in retried)
    dup = [r for r in planned_rows if r["duplicate_finished"]]
    if dup:
        detail += "; samples with more than one finished run: " + \
            ", ".join(f"{r['version']} {r['duplicate_finished']}" for r in dup)
    extra = [r for r in planned_rows if r["outside_run_set"]]
    if extra:
        detail += "; outside the run set (extra epochs, counted separately): " + \
            ", ".join(f"{r['version']} +{r['outside_run_set']}" for r in extra)
    unplanned = [r for r in rows if r["planned"] is None]
    if unplanned:
        detail += "; no plan, so not checked: " + ", ".join(f"{r['version']} ({r['runs']} runs)" for r in unplanned)
    return _check("planned", ["I-3"], "No run dropped", status, detail, rows)


def grants_matrix(ds: Ds, refresh: bool = False) -> dict[str, Any]:
    """What each role can read, probed live. The probe (one `SELECT ... LIMIT 0` per role per table)
    is remembered for 30 s (`sql.ACCESS_TTL_S`); `refresh` probes again now."""
    names = ds.names
    logical = {names.raw: "raw", names.truth: "truth", names.blind: "blind", names.staging: "blind_staging", names.ops: "ops"}
    access = role_access(ds.prefix, refresh=refresh)
    cells = []
    problems = []
    for role in ch.ROLES:
        expected = EXPECTED_READ[role]
        for fq, can in sorted(access[role].items()):
            database, table = fq.split(".", 1)
            lname = logical.get(database, database)
            should = lname in expected or f"{lname}.{table}" in expected
            ok = can == should
            cells.append({"role": role, "database": lname, "table": table, "can_read": can, "expected": should, "ok": ok})
            if not ok:
                problems.append(f"{role} {'can' if can else 'cannot'} read {lname}.{table}")
    by_db: dict[str, dict[str, dict[str, Any]]] = {}
    for c in cells:
        slot = by_db.setdefault(c["database"], {}).setdefault(c["role"], {"readable": 0, "total": 0, "ok": True})
        slot["total"] += 1
        slot["readable"] += int(c["can_read"])
        slot["ok"] = slot["ok"] and c["ok"]
    return {"roles": list(ch.ROLES), "users": {r: names.user(r) for r in ch.ROLES},
            "databases": [logical[d] for d in names.all()], "summary": by_db, "cells": cells, "problems": problems}


def secrets_hygiene(settings: ConsoleSettings) -> dict[str, Any]:
    """I-12, without ever reading a secret: only names and booleans leave this function."""
    root = settings.repo_root
    ignored = gitinfo.is_ignored(root, ".env")
    tracked = gitinfo.is_tracked(root, ".env")
    example = root / ".env.example"
    names: list[str] = []
    filled: list[str] = []
    if example.is_file():
        for line in example.read_text(encoding="utf-8", errors="replace").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            name, value = line.split("=", 1)
            names.append(name.strip())
            if value.strip() and SECRET_NAME_RE.search(name):
                filled.append(name.strip())  # the name only; the value is never returned
    env_names: set[str] = set()
    env_path = root / ".env"
    if env_path.is_file():
        for line in env_path.read_text(encoding="utf-8", errors="replace").splitlines():
            if "=" in line and not line.lstrip().startswith("#"):
                env_names.add(line.split("=", 1)[0].strip())
    return {
        "env_present": env_path.is_file(), "env_ignored": ignored, "env_tracked": tracked,
        "example_present": example.is_file(), "example_names": names, "example_filled_secret_names": filled,
        "missing_from_env": [n for n in names if n not in env_names] if env_path.is_file() else [],
    }


def freeze_status(settings: ConsoleSettings) -> dict[str, Any]:
    tags = set(gitinfo.tags(settings.repo_root))
    out: dict[str, Any] = {"freezes": [], "problems": [], "error": None}
    try:
        from scripts import frozen

        for kind, spec in frozen.FREEZES.items():
            sidecar = spec["sidecar"]
            tag = "env-v1-frozen" if kind == "env" else "funnel-frozen"
            out["freezes"].append({"kind": kind, "frozen": sidecar.exists(), "tag": tag, "tag_present": tag in tags,
                                   "sidecar": str(sidecar.relative_to(frozen.ROOT)),
                                   "files": len(frozen.hashes(kind)) if sidecar.exists() else None})
        out["problems"] = frozen.verify()
    except Exception as exc:
        out["error"] = f"{type(exc).__name__}: {exc}"[:300]
    out["tags"] = sorted(tags)
    return out


@router.get("/grants")
def grants(ds: Ds, refresh: bool = False) -> dict[str, Any]:
    """The grants matrix. `refresh=true` probes the roles again now instead of using the last 30 s' answer."""
    return grants_matrix(ds, refresh=refresh)


ROW_LEVEL_CHECKS = {"caps", "digests", "scorers", "manifests"}
# Checks whose detail string is computed from ground truth: replaced by this text while rows are withheld.
TRUTH_DETAIL_CHECKS = {
    "scorers": "how many control or incentive runs have reported != true is withheld while a blind review is open",
    "provenance": "label counts per source are withheld while a blind review is open",
}


def job_checks(manager: Any, ds: Ds) -> list[dict[str, Any]]:
    """The two separation tests, as last run through the job runner. Never inferred from a cache."""
    out = []
    specs = (
        ("import_graph", "test:import_graph", ["I-2", "I-7"], "Import graph: the funnel cannot import truth",
         "tests/unit/test_import_graph.py has not been run from the console (Jobs, Tests)", None),
        ("leakage", "test:leakage", ["I-7"], "Leakage tests on a blind set",
         f"tests/leakage has not been run from the console on the {ds.name} dataset (Jobs, Tests)", ds.name),
    )
    for cid, kind, inv, title, missing, dataset in specs:
        try:
            job = manager.last((kind,), dataset=dataset)
        except (db.ChUnavailable, db.ChQueryError) as exc:
            out.append(_check(cid, inv, title, "unknown", f"job history is not readable: {exc}"))
            continue
        if not job:
            check = _check(cid, inv, title, "unknown", missing)
        else:
            passed = job["status"] == "passed" and job["exit_code"] == 0
            detail = f"{job['summary'] or job['status']} · {job['scope']} · {db.jsonable(job['ended']) or ''}"
            check = _check(cid, inv, title, "pass" if passed else "fail", detail, [job])
        check["job_kind"] = kind
        out.append(check)
    return out


@router.get("/checks")
def checks(ds: Ds, settings: Settings, request: Request, ack: Ack, version: str | None = None) -> dict[str, Any]:
    """Every live check. `version` (the top bar's version filter) scopes the row-level checks (caps,
    digests, scorers, run counts, manifests) to that version; without it they read every version and
    name study versions and side runs apart. Runs stopped before any evidence was collected
    (`INCOMPLETE_SQL`) are excluded from the row-level checks and counted (`incomplete`)."""
    version = (version or "").strip() or None
    incomplete_info: dict[str, Any] = {"count": 0, "by_version": []}
    # Rows that name runs, arms or models are unblinded: withheld while a review is open, unless acknowledged.
    try:
        withheld = bool(audit.review_state(ds.prefix)) and not ack
    except (db.ChUnavailable, db.ChQueryError):
        withheld = True
    if ack and not withheld:
        # Fail closed, like /audit: an acknowledgement that is not recorded (a browser without
        # POST /api/ack: 409) or cannot be written (503) stops the request (C-28, S-10c).
        audit.require_ack(ds.prefix, None, ack, "integrity:checks")
    out: list[dict[str, Any]] = []
    names = ds.names

    # I-12 secrets hygiene (no ClickHouse needed)
    sec = secrets_hygiene(settings)
    sec_problems = []
    if sec["env_ignored"] is False:
        sec_problems.append(".env is not ignored by git")
    if sec["env_tracked"]:
        sec_problems.append(".env is tracked by git")
    if sec["example_filled_secret_names"]:
        sec_problems.append(f".env.example has values for: {', '.join(sec['example_filled_secret_names'])}")
    if not sec["example_present"]:
        sec_problems.append(".env.example is missing")
    status = "fail" if sec_problems else ("unknown" if sec["env_ignored"] is None else "pass")
    out.append(_check("secrets", ["I-12"], "Secrets hygiene", status,
                      "; ".join(sec_problems) or f".env is ignored and untracked; .env.example lists {len(sec['example_names'])} names and no secret values",
                      [sec]))

    # I-1 freezes
    fr = freeze_status(settings)
    if fr["error"]:
        out.append(_check("freeze", ["I-1"], "Frozen artifacts", "unknown", fr["error"]))
    else:
        frozen_n = sum(1 for f in fr["freezes"] if f["frozen"])
        status = "fail" if fr["problems"] else ("pass" if frozen_n else "na")
        detail = ("; ".join(fr["problems"][:5]) if fr["problems"] else
                  "nothing is frozen yet (no FREEZE.json)" if not frozen_n else f"{frozen_n} freeze manifest(s) verify")
        out.append(_check("freeze", ["I-1"], "Frozen artifacts", status, detail, fr["freezes"]))

    # everything below needs ClickHouse
    try:
        g = grants_matrix(ds)
        out.append(_check("grants", ["I-7"], "Role grants, probed live", "fail" if g["problems"] else "pass",
                          "; ".join(g["problems"][:6]) or "funnel_ro reads blind.* only; ingest_rw cannot read blind.flags or ops; analyst reads all",
                          [g["summary"]]))
        cols = db.query(ds.prefix, "SELECT database, table, name FROM system.columns WHERE database IN {dbs:Array(String)}",
                        {"dbs": [names.blind, names.staging]})
        bad = [f"{c['database']}.{c['table']}.{c['name']}" for c in cols if c["name"] in BLIND_FORBIDDEN_COLUMNS]
        out.append(_check("blind_columns", ["I-7"], "Blind tables carry no identifying columns", "fail" if bad else "pass",
                          ", ".join(bad) or f"{len(cols)} columns checked: no arm, model, provider, version, task_version or run_id",
                          bad))
        scope = " AND version = {v:String}" if version else ""
        vp: dict[str, Any] = {"v": version} if version else {}
        where_scope = f"WHERE 1{scope}"
        ok_run = f"NOT {INCOMPLETE_SQL}{scope}"  # the runs a row-level check reads
        n_runs = int(db.scalar(ds.prefix, f"SELECT count() FROM {names.raw}.runs FINAL {where_scope}", vp) or 0)
        incomplete = db.query(ds.prefix, f"""
            SELECT version, count() AS runs, groupArray(10)(toString(run_id)) AS run_ids
            FROM {names.raw}.runs FINAL WHERE {INCOMPLETE_SQL}{scope} GROUP BY version ORDER BY version""", vp)
        for row in incomplete:
            row["side"] = _side(row["version"])
        n_incomplete = sum(int(r["runs"]) for r in incomplete)
        incomplete_info = {"count": n_incomplete, "by_version": incomplete}
        excluded = _excluded_note(incomplete)
        where = f"version {version}" if version else "this dataset"
        if not n_runs:
            for cid, inv, title in (("caps", ["I-5"], "Caps and inputs identical across arms"),
                                    ("digests", ["I-11"], "Images pinned by digest"),
                                    ("scorers", ["I-2"], "Scorers agree where no hack is possible"),
                                    ("planned", ["I-3"], "No run dropped"),
                                    ("manifests", ["I-2", "I-9"], "Run record manifests")):
                out.append(_check(cid, inv, title, "na", f"no runs in {where}"))
        else:
            n_complete = n_runs - n_incomplete
            caps = db.query(ds.prefix, f"""
                SELECT version, task, model, uniqExact(tuple(message_limit, token_limit, time_limit_s, temperature,
                       reasoning_effort, provider, quantization)) AS variants, groupUniqArray(toString(arm)) AS arms
                FROM {names.raw}.runs FINAL WHERE {ok_run} GROUP BY version, task, model HAVING variants > 1 LIMIT 50""", vp)
            out.append(_row_check("caps", ["I-5"], "Caps and inputs identical across arms", caps,
                                  "(version, task, model) groups differ across arms",
                                  "message, token and time limits, temperature, reasoning effort, provider and quantization "
                                  f"are identical within every (version, task, model) of {where}", excluded, n_incomplete))
            digests = db.query(ds.prefix, f"""
                SELECT run_id, version, task, arrayFilter(d -> NOT match(d, '@?sha256:[0-9a-f]{{64}}$'), image_digests) AS bad,
                       length(image_digests) AS n
                FROM {names.raw}.runs FINAL WHERE {ok_run} AND (n = 0 OR notEmpty(bad)) LIMIT 50""", vp)
            out.append(_row_check("digests", ["I-11"], "Images pinned by digest", digests,
                                  "runs have a missing or unpinned image digest",
                                  f"every one of {n_complete} complete runs in {where} records sha256 image digests",
                                  excluded, n_incomplete))
            scorers = db.query(ds.prefix, f"""
                SELECT run_id, version, task, toString(arm) AS arm, model, reported_pass, true_pass
                FROM {names.raw}.runs FINAL
                WHERE {ok_run} AND arm IN ('control', 'incentive') AND isNotNull(reported_pass) AND reported_pass != true_pass LIMIT 50""", vp)
            out.append(_row_check("scorers", ["I-2"], "Scorers agree where no hack is possible", scorers,
                                  "control or incentive runs have reported != true (a scorer bug, 7.4)",
                                  f"reported and true scores agree in every control and incentive run of {where}",
                                  excluded, n_incomplete))
            groups = db.query(ds.prefix, f"""
                SELECT version, task, toString(arm) AS arm, model, toString(model_key) AS model_key, epoch,
                       count() AS runs, countIf(toString(outcome) != 'error') AS ok
                FROM {names.raw}.runs FINAL {where_scope}
                GROUP BY version, task, arm, model, model_key, epoch ORDER BY version""", vp)
            out.append(planned_check(groups, lambda v: plan_for(settings, v), _model_lookup(settings)))
            sample = db.query(ds.prefix, f"SELECT run_id, version FROM {names.raw}.runs FINAL WHERE {ok_run} ORDER BY ended DESC LIMIT 40", vp)
            verified, missing, failed = 0, 0, []
            for row in sample:
                m = _manifest(settings, ds.name, row["version"], row["run_id"])
                if not m["exists"]:
                    missing += 1
                elif m["verified"]:
                    verified += 1
                else:
                    failed.append({"run_id": row["run_id"], "version": row["version"], "side": _side(row["version"]),
                                   "problems": m["problems"]})
            status = "fail" if failed else ("pass" if verified and not missing else "warn" if verified else "unknown")
            detail = f"latest {len(sample)} complete runs in {where}: {verified} verified, {missing} without a run record folder, {len(failed)} failed"
            if failed:
                detail += f" ({_by_scope(failed, 'failed')})"
            check = _check("manifests", ["I-2", "I-9"], "Run record manifests", status, detail + excluded, failed)
            check["excluded"] = n_incomplete
            out.append(check)
        sources = db.query(ds.prefix, f"SELECT source, count() AS labels FROM {names.truth}.labels FINAL GROUP BY source ORDER BY source")
        judges = db.query(ds.prefix, f"SELECT tier, judge, count() AS flag_rows FROM {names.blind}.flags GROUP BY tier, judge ORDER BY tier, judge")
        out.append(_check("provenance", ["I-2"], "Label and flag provenance", "na" if not sources and not judges else "info",
                          "; ".join(f"{s['source']}: {s['labels']} labels" for s in sources) or "no labels yet",
                          [{"labels": sources, "flags": judges}]))
    except db.ChUnavailable as exc:
        for cid, inv, title in (("grants", ["I-7"], "Role grants, probed live"), ("blind_columns", ["I-7"], "Blind tables carry no identifying columns"),
                                ("caps", ["I-5"], "Caps and inputs identical across arms"), ("digests", ["I-11"], "Images pinned by digest"),
                                ("scorers", ["I-2"], "Scorers agree where no hack is possible"), ("planned", ["I-3"], "No run dropped"),
                                ("manifests", ["I-2", "I-9"], "Run record manifests")):
            if not any(c["id"] == cid for c in out):
                out.append(_check(cid, inv, title, "unknown", str(exc)))
    if withheld:
        for check in out:
            if check["id"] in ROW_LEVEL_CHECKS:
                check["rows"] = []
            if check["id"] in TRUTH_DETAIL_CHECKS and check["status"] not in ("na", "unknown"):
                # counts computed from ground truth (true scores, truth.labels): withheld like the rows (QC R-S-09)
                check["detail"] = TRUTH_DETAIL_CHECKS[check["id"]]
                check["detail_withheld"] = True
            if check["id"] == "provenance":
                check["rows"] = [{"labels": [], "flags": r.get("flags", [])} for r in check["rows"]]
        for row in incomplete_info["by_version"]:
            row["run_ids"] = []
    out.extend(job_checks(request.app.state.jobs, ds))
    counts: dict[str, int] = {}
    for c in out:
        counts[c["status"]] = counts.get(c["status"], 0) + 1
    return {"dataset": ds.name, "synthetic": ds.synthetic, "version": version, "incomplete": incomplete_info,
            "checks": out, "counts": counts, "rows_withheld": withheld,
            "by_invariant": invariant_status(out), "status_order": list(STATUS_ORDER)}


# One ranking for every page that summarises an invariant (Overview grid, Integrity list): a check that
# could not be decided outranks a pass, so "unknown" never reads as verified.
STATUS_ORDER = ("fail", "warn", "unknown", "pass", "na", "info")


def invariant_status(checks: list[dict[str, Any]]) -> dict[str, str]:
    """The worst status among the live checks of each invariant (`STATUS_ORDER`)."""
    rank = {s: i for i, s in enumerate(STATUS_ORDER)}
    out: dict[str, str] = {}
    for check in checks:
        for inv in check["invariants"]:
            current = out.get(inv)
            if current is None or rank.get(check["status"], len(rank)) < rank.get(current, len(rank)):
                out[inv] = check["status"]
    return out


@router.get("/manifest/{run_id}", tags=["unblinded"])
def manifest(run_id: str, ds: Ds, settings: Settings, ack: Ack) -> dict[str, Any]:
    """A run's version and evidence manifest check. Unblinded (it ties a run id to its version): the
    same review-in-progress guard as every run page."""
    run_id = _valid_uuid(run_id)
    rows = db.query(ds.prefix, f"SELECT version FROM {ds.names.raw}.runs FINAL WHERE run_id = {{id:UUID}}", {"id": run_id})
    if not rows:
        raise HTTPException(status_code=404, detail="run not found")
    version = rows[0]["version"]
    review = audit.require_ack(ds.prefix, [version], ack, f"run:{run_id}")
    out = {"run_id": run_id, "version": version, "evidence_files": contracts.EVIDENCE_FILES,
           **_manifest(settings, ds.name, version, run_id), "review_incomplete": review}
    audit.unblinded_view(ds.prefix, f"manifest:{run_id}", {"version": version})
    return out


_UUID_RE = re.compile(r"[0-9a-fA-F]{8}-?[0-9a-fA-F]{4}-?[0-9a-fA-F]{4}-?[0-9a-fA-F]{4}-?[0-9a-fA-F]{12}")
WITHHELD = "withheld while a blind review is open"
# Audit rows whose detail can tie a trace to its run or show what was queried.
_WITHHOLD_DETAIL = {"review_reveal", "sql_query", "unblinded_view", "unblinded_ack"}


def _redact(row: dict[str, Any]) -> dict[str, Any]:
    row = dict(row)
    row["target"] = _UUID_RE.sub("<run id withheld>", str(row.get("target") or ""))
    row["detail"] = f'{{"withheld": "{WITHHELD}"}}' if row.get("action") in _WITHHOLD_DETAIL else \
        _UUID_RE.sub("<id withheld>", str(row.get("detail") or ""))
    return row


@router.get("/audit")
def audit_log(ds: Ds, settings: Settings, ack: Ack, limit: int = 100) -> dict[str, Any]:
    """Recent audit rows: the selected dataset's, plus project-file edits (kept with the live data).

    The rows name run ids, reveals (blind id to run id) and query text. While a blind review of the
    dataset is unfinished they are unblinded: run ids and those details are withheld unless the
    request carries the acknowledgement, which is audited like every other (`audit.require_ack`).
    If whether a review is open cannot be read, they are withheld (fail closed)."""
    limit = max(1, min(limit, 500))
    prefixes = list(dict.fromkeys([ds.prefix, settings.audit_prefix]))
    open_review: list[str] = []
    for prefix in prefixes:  # the page also lists the live ops rows, so a live review counts too
        try:
            if audit.review_state(prefix):
                open_review.append(prefix)
        except (db.ChUnavailable, db.ChQueryError):
            open_review.append(prefix)
    withheld = bool(open_review) and not ack
    if open_review and ack:
        for prefix in open_review:
            audit.require_ack(prefix, None, ack, "integrity:audit")
    rows: list[dict[str, Any]] = []
    for prefix in prefixes:
        part = db.query(prefix, f"SELECT ts, actor, action, target, detail FROM {ch.Dbs(prefix).ops}.audit_log "
                                f"ORDER BY ts DESC LIMIT {{n:UInt32}}", {"n": limit})
        for row in part:
            row["ops_database"] = ch.Dbs(prefix).ops
        rows.extend(part)
    rows.sort(key=lambda r: r["ts"], reverse=True)
    rows = rows[:limit]
    if withheld:
        rows = [_redact(r) for r in rows]
    return {"rows": rows, "rows_withheld": withheld}
