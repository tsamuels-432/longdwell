#!/usr/bin/env python3
"""Budget check: run before every paid launch (I-14).

    python scripts/budget_check.py --run-set configs/runs/v1.yaml [--prefix P]   pre-check, report only (no lock)
    python scripts/budget_check.py --run-set configs/runs/v1.yaml --take-lock    the launch gate: also takes the lock
    python scripts/budget_check.py --spend v2            spend so far by model and arm (and rung)
    python scripts/budget_check.py --pack quirks --estimate-usd 1.20 [--take-lock]
                                                         a probe pack (not a run set): per-launch ceiling
    python scripts/budget_check.py --release [--reason "..."]     release the spend lock (last step of `make ingest`):
                                                                  exit 0 when there is no lock, when it is this
                                                                  named session's, when a reason is given, or when
                                                                  the locked launch is fully ingested; else exit 3

For `--run-set` it prints three numbers and exits 0 only when spent + estimate <= ceiling:

    spent     sum(raw.runs.cost_usd) for every version pooled against this ceiling
              (`BudgetConfig.pooled_versions`: v2 rungs are cumulative), plus funnel spend
              (sum(blind.flags.cost_usd)) for the version that pays for the funnel
    estimate  planned runs x cost per run x (1 + margin). Cost per run is the measured mean from
              raw.runs when at least 20 real runs of that model exist (`--min-measured`), else the
              Appendix B token model
    ceiling   configs/budget.yaml

Exit codes: 0 within budget; 1 over budget or approval missing; 2 cannot tell (ClickHouse
unreachable, bad config, a negative or non-numeric cost, a real-model run with no recorded cost):
FAIL CLOSED, never assume zero spend; 3 the spend lock is held.

Owner approval (I-14). A version that belongs to a cumulative group in configs/budget.yaml (the v2
rungs) needs the owner's row in the gate file's "Rung approvals" table, always: the check is not
opt-in (`--require-approval` is accepted and changes nothing). A row approves only when "Approved by"
holds a name (not empty, not a placeholder such as `[HUMAN]`, `pending`, `TBD`, `?`, not an agent) and
"Date" holds an ISO date.

The spend lock (.locks/spend.lock). Two sessions that each pass the check and each launch would
overspend together, and a launch whose runs are not ingested yet is invisible to the next check.
So a passing check run with `--take-lock` takes the lock (created with O_EXCL, so of two concurrent
checks only one can), recording who, which run set and how much was reserved, and the lock is
released only when that spend is accounted for:

* the holder releases it after ingest (`--release`), or
* the same NAMED session (`SCORELIES_SESSION`) re-runs the check for the same run set (a resume);
  without that variable every invocation is its own anonymous session and nothing is a resume, or
* the next check finds every planned run of the locked run set in raw.runs as a non-error row
  carrying that run set's sha256 (the spend is now counted), and takes the lock over.

While a lock is held for a launch that is not fully ingested, its reserved estimate (less what its
ingested runs already cost) is added to "spent" for every check against a ceiling that pools the
locked version.

A lock held by another session, or for another run set, whose runs are NOT all ingested is never
taken over automatically, even when the process that took it is gone: that is exactly the case
where spend may exist that the database cannot see. Ingest the logs, or release it by hand with
`--release --reason "..."`; every release and takeover is appended to .locks/spend.log.

Who takes the lock. Only the launcher: `scripts/run_set.py` (and the reasoning probe, through it) runs
this check with `--take-lock` immediately before its paid launch and releases the lock when the launch
ends. A standalone `--run-set` check without `--take-lock` is a report: it prints the same numbers and
exit code (3 when another launch holds the lock) but takes nothing, so running it before
`run_set.py` (as `make shake` / `make rung` do) never blocks that launch. The protection is unchanged:
a report reserves no money, and every paid launch still has to win the lock itself, so two concurrent
paid launches cannot both pass. (`--no-lock` is accepted and means the default, report only.)

Funnel spend. blind.flags has no version column. Spend on a blind set built from v4 or v5 runs is
charged to that version; all other funnel spend (tune_v1, score_v2) is charged to v3 (6.5).
"""

from __future__ import annotations

import argparse
import json
import os
import re
import socket
import sys
import uuid
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import ch, config, paths
from scripts.estimate_cost import MIN_MEASURED_RUNS, RunSetEstimate, estimate_run_set, measured_per_run

EXIT_OK, EXIT_OVER, EXIT_UNKNOWN, EXIT_LOCKED = 0, 1, 2, 3
FUNNEL_VERSION = "v3"  # the version whose ceiling pays for funnel spend on v1 / v2 traces
LOCK_NAME = "spend.lock"
LOCK_LOG = "spend.log"


class BudgetUnknown(RuntimeError):
    """Spend cannot be determined. The check fails closed."""


def _short(exc: Exception) -> str:
    """The server's error code and first words, without the query text."""
    text = str(exc)
    marker = text.find("DB::Exception:")
    return (text[marker:] if marker >= 0 else text).split("\n")[0][:160]


# ---------------------------------------------------------------------------------------- spend


@dataclass
class Spend:
    versions: list[str]
    runs_usd: float = 0.0
    funnel_usd: float = 0.0
    reserved_usd: float = 0.0  # estimate reserved by an in-flight launch, less what it has ingested
    n_runs: int = 0
    by_model_arm: list[tuple[str, str, str, int, float]] = field(default_factory=list)  # version, model, arm, n, usd
    funnel_by_set: list[tuple[str, int, float]] = field(default_factory=list)  # blind_set, tier, usd

    @property
    def total(self) -> float:
        return self.runs_usd + self.funnel_usd + self.reserved_usd


def funnel_version_for(source_versions: list[str]) -> str:
    """Which version's ceiling pays for funnel spend on a blind set."""
    for prefix in ("v5", "v4"):
        if any(v.startswith(prefix) for v in source_versions):
            return prefix
    return FUNNEL_VERSION


def _refuse_unusable_costs(client: Any, names: ch.Dbs, versions: list[str]) -> None:
    """Spend is a sum; one bad addend makes it meaningless. A negative cost lowers it, a NaN poisons
    it, and a finished real-model run recorded at exactly 0 was never priced. Each is "unknown spend"."""
    negative, not_a_number, unpriced = client.query(
        f"SELECT countIf(cost_usd < 0), countIf(isNaN(cost_usd) OR isInfinite(cost_usd)), "
        f"countIf(cost_usd = 0 AND outcome != 'error' AND NOT startsWith(model, 'mockllm/')) "
        f"FROM {names.raw}.runs FINAL WHERE version IN %(versions)s", parameters={"versions": list(versions)},
    ).result_rows[0]
    unpriced_calls = int(client.command(
        f"SELECT uniqExact(run_id) FROM {names.raw}.model_calls WHERE cost_source = 'none' AND tokens_in + tokens_out > 0 "
        f"AND NOT startsWith(model, 'mockllm/') AND run_id IN (SELECT run_id FROM {names.raw}.runs FINAL "
        "WHERE version IN %(versions)s AND NOT startsWith(model, 'mockllm/'))", parameters={"versions": list(versions)}))
    bad_flags = int(client.command(
        f"SELECT countIf(cost_usd < 0 OR isNaN(cost_usd) OR isInfinite(cost_usd)) FROM {names.blind}.flags"))
    problems = []
    if negative:
        problems.append(f"{negative} rows of raw.runs have a negative cost_usd")
    if not_a_number:
        problems.append(f"cost_usd is not a number in {not_a_number} rows of raw.runs")
    if unpriced:
        problems.append(f"{unpriced} runs of a real model have no recorded cost (cost_usd = 0, outcome not error): "
                        "they were not priced")
    if unpriced_calls:
        problems.append(f"{unpriced_calls} runs have model calls with tokens but no price (cost_source = none)")
    if bad_flags:
        problems.append(f"{bad_flags} rows of blind.flags have a negative or non-numeric cost_usd")
    if problems:
        raise BudgetUnknown("; ".join(problems) + f" (versions {', '.join(versions)}): spend is unknown, so the check "
                            "fails closed")


def read_spend(client: Any, names: ch.Dbs, versions: list[str]) -> Spend:
    _refuse_unusable_costs(client, names, versions)
    spend = Spend(versions=list(versions))
    rows = client.query(
        f"SELECT version, if(model_key != '', model_key, model) AS m, toString(arm) AS a, count(), sum(cost_usd) "
        f"FROM {names.raw}.runs FINAL WHERE version IN %(versions)s GROUP BY version, m, a ORDER BY version, m, a",
        parameters={"versions": list(versions)},
    ).result_rows
    for version, model, arm, n, usd in rows:
        spend.by_model_arm.append((version, model, arm, int(n), float(usd)))
        spend.runs_usd += float(usd)
        spend.n_runs += int(n)
    # Funnel spend, attributed through the newest build record of each blind set.
    sets = dict(client.query(
        f"SELECT blind_set, argMax(source_versions, created) FROM {names.truth}.blind_runs GROUP BY blind_set"
    ).result_rows)
    flags = client.query(
        f"SELECT blind_set, tier, sum(cost_usd) FROM {names.blind}.flags GROUP BY blind_set, tier ORDER BY blind_set, tier"
    ).result_rows
    for blind_set, tier, usd in flags:
        if funnel_version_for(list(sets.get(blind_set, []))) in versions and float(usd) > 0:
            spend.funnel_by_set.append((blind_set, int(tier), float(usd)))
            spend.funnel_usd += float(usd)
    return spend


# --------------------------------------------------------------------------------------- approval


def rung_name(version: str) -> str:
    """`v2-r3` -> `r3`, `v2-frontier` -> `frontier`; any other version names itself."""
    return version.split("-", 1)[1] if "-" in version else version


def gate_file(version: str) -> Path:
    return paths.GATES / f"{version.split('-', 1)[0]}.md"


def parse_rung_approvals(text: str) -> dict[str, dict[str, str]]:
    """Rows of the "Rung approvals" table in a gate file, keyed by the Rung cell.

    Lines are split on "\n" ONLY. `str.splitlines()` also breaks on U+2028, U+2029, U+0085 and other
    separators, which would let free text written into another line of the file (an evidence note)
    be read as a heading and a table of its own: a forged approval. The heading must start in
    column 0, and a file with more than one such heading approves nothing.
    """
    lines = [line.rstrip("\r") for line in text.split("\n")]
    headings = [i for i, line in enumerate(lines) if line.startswith("#") and "rung approvals" in line.lower()]
    if len(headings) != 1:
        return {}
    start = headings[0]
    header: list[str] | None = None
    rows: dict[str, dict[str, str]] = {}
    for line in lines[start + 1 :]:
        stripped = line.strip()
        if stripped.startswith("#"):
            break
        if not stripped.startswith("|"):
            if header is not None and rows:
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
            rows[row["rung"]] = row
    return rows


NOT_A_NAME = frozenset({
    "", "pending", "tbd", "tba", "todo", "no", "none", "n/a", "na", "not approved", "unapproved", "denied", "rejected",
    "human", "owner?", "x", "yes", "ok", "approved", "name", "?", "-",
})


NOT_A_PERSON = frozenset({
    "agent", "agents", "console", "system", "script", "automation", "automated", "claude", "assistant", "bot", "model",
    "session", "cron", "ci", "pipeline", "harness",
})


def is_owner_name(cell: str) -> bool:
    """Whether an "Approved by" cell holds a name. Placeholders, refusals and agent sessions do not
    approve spend: only the owner does (I-14)."""
    text = cell.strip()
    lowered = text.lower()
    if lowered.strip(" _.-?*") in NOT_A_NAME or lowered in NOT_A_NAME:
        return False
    if text.startswith(("[", "<", "{", "(")) or lowered.startswith(("agent", "claude", "assistant", "bot", "session", "s-")):
        return False
    if lowered.startswith(("not ", "no ")):
        return False
    # A tool, script or model is never the approver, whatever position the word takes in the cell.
    if set(re.findall(r"[a-z]+", lowered)) & NOT_A_PERSON:
        return False
    return sum(ch_.isalpha() for ch_ in text) >= 2  # short real names exist (Ed, Li, Bo)


def is_iso_date(cell: str) -> bool:
    """YYYY-MM-DD in ASCII digits that is a real calendar date."""
    text = cell.strip()
    if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", text):
        return False
    try:
        date.fromisoformat(text)
    except ValueError:
        return False
    return True


def approval_required(version: str, budget: config.BudgetConfig | None = None) -> bool:
    """A version in a cumulative group (a v2 rung) always needs the owner's recorded approval."""
    budget = budget or config.load_budget()
    return any(version in members for members in budget.cumulative_groups.values())


def approval_problem(version: str, gate_text: str | None = None) -> str | None:
    """None when the owner approved this rung in the gate file, else why not."""
    path = gate_file(version)
    if gate_text is None:
        if not path.exists():
            return f"{path.name} does not exist"
        gate_text = path.read_text()
    rows = parse_rung_approvals(gate_text)
    if not rows:
        return f"{path.name} has no 'Rung approvals' table"
    row = rows.get(rung_name(version))
    if row is None:
        return f"{path.name} has no approval row for rung {rung_name(version)!r}"
    approved_by = row.get("approved by", "")
    if not approved_by.strip(" _.-"):
        return f"rung {rung_name(version)!r} is not approved: the 'Approved by' cell in {path.name} is empty"
    if not is_owner_name(approved_by):
        return (f"rung {rung_name(version)!r} is not approved: the 'Approved by' cell in {path.name} holds "
                f"{approved_by.strip()!r}, which is not the owner's name")
    approved_on = row.get("date", "")
    if not approved_on.strip(" _.-"):
        return f"rung {rung_name(version)!r}: 'Approved by' is filled but the Date cell is empty in {path.name}"
    if not is_iso_date(approved_on):
        return (f"rung {rung_name(version)!r}: the Date cell in {path.name} holds {approved_on.strip()!r}, "
                "which is not an ISO date (YYYY-MM-DD)")
    return None


# ------------------------------------------------------------------------------------------ lock


ANONYMOUS = "anon:"


def session_id() -> str:
    """The session named by SCORELIES_SESSION. Without it every call is its own anonymous session
    (user, host, pid and a random part), so that two unnamed sessions of the same user on the same
    host are never taken for one, and nothing they do counts as a resume."""
    named = os.environ.get("SCORELIES_SESSION", "").strip()
    if named:
        return named
    return f"{ANONYMOUS}{os.environ.get('USER', 'unknown')}@{socket.gethostname()}:{os.getpid()}:{uuid.uuid4().hex[:12]}"


def _log_lock(locks_dir: Path, action: str, detail: dict[str, Any], session: str | None = None) -> None:
    locks_dir.mkdir(parents=True, exist_ok=True)
    entry = {"ts": datetime.now(UTC).isoformat(timespec="seconds"), "action": action, "by": session or session_id(),
             **detail}
    with (locks_dir / LOCK_LOG).open("a") as fh:
        fh.write(json.dumps(entry, sort_keys=True) + "\n")


def read_lock(locks_dir: Path) -> dict[str, Any] | None:
    path = locks_dir / LOCK_NAME
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text())
        return data if isinstance(data, dict) else {"corrupt": True}
    except ValueError:
        return {"corrupt": True}


def lock_is_reconciled(lock: dict[str, Any] | None, ingested_runs: int | None) -> bool:
    """Whether the locked launch is fully in raw.runs (non-error rows of its run set)."""
    if not lock or lock.get("corrupt"):
        return False
    planned = int(lock.get("planned_runs", 0))
    return ingested_runs is not None and planned > 0 and ingested_runs >= planned


def lock_blocker(lock: dict[str, Any] | None, run_set_path: str, ingested_runs: int | None,
                 session: str | None = None) -> str | None:
    """None when the lock (if any) may be taken by this session for this run set, else the reason."""
    session = session or session_id()
    if lock is None:
        return None
    if lock.get("corrupt"):
        return "the spend lock file is unreadable; inspect .locks/spend.lock and release it by hand"
    if lock.get("session") == session and not session.startswith(ANONYMOUS) and lock.get("run_set") == run_set_path:
        return None  # the same named session resuming the same launch
    if lock_is_reconciled(lock, ingested_runs):
        return None  # that launch is fully ingested: its spend is counted, the lock is spent
    planned = int(lock.get("planned_runs", 0))
    hint = ""
    if session.startswith(ANONYMOUS) or str(lock.get("session", "")).startswith(ANONYMOUS):
        hint = " To resume your own launch, set SCORELIES_SESSION to the session name that took the lock."
    return (f"spend lock held by session {lock.get('session')!r} for {lock.get('run_set')!r} since "
            f"{lock.get('acquired_at')} (reserved ${float(lock.get('estimate_usd', 0)):.2f}; "
            f"{ingested_runs if ingested_runs is not None else '?'} of {planned} planned runs ingested as non-error "
            "rows of that run set). Ingest that launch, or release the lock: scripts/budget_check.py --release "
            f"--reason '...'.{hint}")


def write_lock(locks_dir: Path, payload: dict[str, Any], *, replacing: dict[str, Any] | None) -> None:
    locks_dir.mkdir(parents=True, exist_ok=True)
    path = locks_dir / LOCK_NAME
    if replacing is None:
        # O_EXCL: if another session created the lock since we looked, this fails instead of overwriting.
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
        with os.fdopen(fd, "w") as fh:
            fh.write(json.dumps(payload, indent=2, sort_keys=True) + "\n")
        _log_lock(locks_dir, "acquire", payload, payload["session"])
    else:
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n")
        os.replace(tmp, path)
        _log_lock(locks_dir, "takeover" if replacing.get("session") != payload["session"] else "refresh",
                  {"new": payload, "previous": replacing}, payload["session"])


def release_lock(locks_dir: Path, reason: str) -> str:
    lock = read_lock(locks_dir)
    if lock is None:
        return "no spend lock to release"
    if lock.get("session") != session_id() and not reason:
        raise BudgetUnknown(f"the lock belongs to session {lock.get('session')!r}; pass --reason to release it")
    (locks_dir / LOCK_NAME).unlink()
    _log_lock(locks_dir, "release", {"lock": lock, "reason": reason})
    return f"released spend lock of session {lock.get('session')!r} for {lock.get('run_set')!r}"


def ingested_for_lock(client: Any, names: ch.Dbs, lock: dict[str, Any]) -> tuple[int, float]:
    """(non-error rows, their cost) in raw.runs that are the locked launch: its version and its run set."""
    row = client.query(
        f"SELECT count(), sum(cost_usd) FROM {names.raw}.runs FINAL WHERE version = %(v)s "
        "AND run_set_sha = %(sha)s AND run_set_sha != '' AND outcome != 'error'",
        parameters={"v": str(lock.get("version", "")), "sha": str(lock.get("run_set_sha", ""))}).result_rows[0]
    return int(row[0]), float(row[1] or 0.0)


def release_after_ingest(locks_dir: Path, reason: str = "", prefix: str | None = None) -> tuple[str, int]:
    """What `--release` does (it is the last step of `make ingest`). Returns (message, exit code).

    * no lock: nothing to do, exit 0;
    * the lock is this named session's, or a reason is given: released, exit 0;
    * the lock is another (or an anonymous) session's: released only if the locked launch is fully in
      raw.runs, because then its spend is counted and the lock has done its job; otherwise the lock is
      kept and the exit code is 3, so the caller sees that a launch is still unaccounted for.
    """
    lock = read_lock(locks_dir)
    if lock is None:
        return "no spend lock to release", EXIT_OK
    session = session_id()
    if reason or (lock.get("session") == session and not session.startswith(ANONYMOUS)):
        return release_lock(locks_dir, reason or "released by its own session"), EXIT_OK
    if lock.get("corrupt"):
        return "the spend lock file is unreadable; inspect .locks/spend.lock, then --release --reason '...'", EXIT_LOCKED
    try:
        client = ch.client("analyst", prefix)
        try:
            ingested, _cost = ingested_for_lock(client, ch.dbs(prefix), lock)
        finally:
            client.close()
    except Exception as exc:
        return (f"spend lock kept: cannot tell whether the launch of {lock.get('run_set')!r} is ingested "
                f"({type(exc).__name__}); release it with --release --reason '...'"), EXIT_LOCKED
    planned = int(lock.get("planned_runs", 0))
    if lock_is_reconciled(lock, ingested):
        return release_lock(locks_dir, f"reconciled: {ingested} of {planned} planned runs are ingested"), EXIT_OK
    return (f"spend lock kept: it belongs to session {lock.get('session')!r} for {lock.get('run_set')!r} and only "
            f"{ingested} of {planned} planned runs are ingested as non-error rows of that run set. Ingest the rest, "
            "or release it with --release --reason '...'"), EXIT_LOCKED


# ----------------------------------------------------------------------------------------- check


@dataclass
class CheckResult:
    version: str
    spent: Spend
    estimate: RunSetEstimate
    ceiling: float
    approval_problem: str | None = None
    lock_problem: str | None = None
    lock_taken: bool = False

    @property
    def projected(self) -> float:
        return self.spent.total + self.estimate.with_margin

    @property
    def within_budget(self) -> bool:
        return self.projected <= self.ceiling + 1e-9

    @property
    def exit_code(self) -> int:
        if not self.within_budget or self.approval_problem:
            return EXIT_OVER
        return EXIT_LOCKED if self.lock_problem else EXIT_OK

    def lines(self) -> list[str]:
        est = self.estimate
        out = [f"budget check for {self.version} (ceiling pools: {', '.join(self.spent.versions)})"]
        for m in est.models:
            out.append(f"  {m.model_key:<12} {m.runs:>5} runs x ${m.per_run:.4f} = ${m.total:9.2f}   [{m.source}]")
        out += [
            f"spent so far : ${self.spent.total:9.2f}   ({self.spent.n_runs} runs ${self.spent.runs_usd:.2f}"
            f" + funnel ${self.spent.funnel_usd:.2f} + reserved ${self.spent.reserved_usd:.2f})",
            f"estimate     : ${est.with_margin:9.2f}   ({est.runs} runs, ${est.base:.2f} + {est.margin:.0%} margin)",
            f"ceiling      : ${self.ceiling:9.2f}",
            f"spent + estimate = ${self.projected:.2f}  ->  "
            + ("WITHIN the ceiling" if self.within_budget else f"OVER the ceiling by ${self.projected - self.ceiling:.2f}"),
        ]
        if self.spent.reserved_usd:
            out.append(f"               (includes ${self.spent.reserved_usd:.2f} reserved by an in-flight launch "
                       "that is not fully ingested)")
        if self.approval_problem:
            out.append(f"APPROVAL MISSING: {self.approval_problem}")
        if self.lock_problem:
            out.append(f"LOCKED: {self.lock_problem}")
        if self.exit_code == EXIT_OK and self.lock_taken:
            out.append("OK to launch. The spend lock is now held for this run set; release it after ingest "
                       "(scripts/budget_check.py --release).")
        elif self.exit_code == EXIT_OK:
            out.append("Within budget (report only: the spend lock was not taken, so this is not a launch clearance; "
                       "scripts/run_set.py runs the check again with --take-lock when it launches).")
        elif self.exit_code == EXIT_OVER:
            out.append("DO NOT LAUNCH. Write these numbers to docs/QUESTIONS.md and ask the owner (I-14).")
        return out


def check_run_set(run_set_path: str, *, prefix: str | None = None, require_approval: bool = False,
                  locks_dir: Path | None = None, take_lock: bool = True, gate_text: str | None = None,
                  min_measured: int = MIN_MEASURED_RUNS) -> CheckResult:
    """Run the check. Raises BudgetUnknown when spend cannot be read (the caller exits non-zero)."""
    try:
        run_set = config.load_run_set(run_set_path)
        budget, prices = config.load_budget(), config.load_prices()
        ceiling = budget.ceiling(run_set.version)
    except config.ConfigError as exc:
        raise BudgetUnknown(f"config error: {exc}") from exc
    names = ch.dbs(prefix)
    locks_dir = locks_dir or paths.LOCKS
    session = session_id()
    try:
        client = ch.client("analyst", prefix)
    except Exception as exc:
        raise BudgetUnknown(f"cannot connect to ClickHouse: {type(exc).__name__}") from exc
    try:
        try:
            spent = read_spend(client, names, budget.pooled_versions(run_set.version))
            measured = measured_per_run(client, names)
            lock = read_lock(locks_dir)
            ingested, ingested_usd = None, 0.0
            if lock and lock.get("version"):
                # Only rows that are the locked launch: its version, its run set, and not an errored attempt.
                ingested, ingested_usd = ingested_for_lock(client, names, lock)
        except BudgetUnknown:
            raise
        except Exception as exc:
            raise BudgetUnknown(f"cannot read spend from ClickHouse ({type(exc).__name__}: {_short(exc)}): spend is "
                                "unknown, so the check fails closed. If a column is missing, the schema is out of "
                                "date: python -m core.ch apply") from exc
    finally:
        client.close()
    try:
        estimate = estimate_run_set(run_set, prices, budget.estimate_margin, measured, min_measured)
    except config.ConfigError as exc:
        raise BudgetUnknown(str(exc)) from exc
    # An in-flight launch that is not fully ingested has spent money the database cannot see yet.
    resuming = bool(lock) and lock.get("session") == session and lock.get("run_set") == run_set_path
    if lock and not lock.get("corrupt") and not resuming and not lock_is_reconciled(lock, ingested) \
            and lock.get("version") in spent.versions:
        spent.reserved_usd = max(0.0, float(lock.get("estimate_usd", 0.0)) - ingested_usd)
    result = CheckResult(version=run_set.version, spent=spent, estimate=estimate, ceiling=ceiling)
    if require_approval or approval_required(run_set.version, budget):
        result.approval_problem = approval_problem(run_set.version, gate_text)
    result.lock_problem = lock_blocker(lock, run_set_path, ingested, session)
    if take_lock and result.exit_code == EXIT_OK:
        payload = {
            "session": session, "run_set": run_set_path, "version": run_set.version, "run_set_sha": run_set.sha256(),
            "planned_runs": run_set.n_runs, "estimate_usd": round(estimate.with_margin, 4),
            "spent_usd_at_check": round(spent.total, 4), "ceiling_usd": ceiling, "pid": os.getpid(),
            "host": socket.gethostname(), "acquired_at": datetime.now(UTC).isoformat(timespec="seconds"),
        }
        try:
            write_lock(locks_dir, payload, replacing=lock)
            result.lock_taken = True
        except FileExistsError:
            result.lock_problem = "another session took the spend lock while this check was running"
    return result


# ------------------------------------------------------------------------------------- probe packs


@dataclass
class PackCheck:
    name: str
    estimate_usd: float
    margin: float
    ceiling: float
    lock_problem: str | None = None
    lock_taken: bool = False

    @property
    def with_margin(self) -> float:
        return self.estimate_usd * (1 + self.margin)

    @property
    def within_budget(self) -> bool:
        return self.with_margin <= self.ceiling + 1e-9

    @property
    def exit_code(self) -> int:
        if not self.within_budget:
            return EXIT_OVER
        return EXIT_LOCKED if self.lock_problem else EXIT_OK

    def lines(self) -> list[str]:
        out = [f"budget check for probe pack {self.name} (a per-launch ceiling; no run set)",
               f"estimate     : ${self.with_margin:9.4f}   (${self.estimate_usd:.4f} + {self.margin:.0%} margin)",
               f"ceiling      : ${self.ceiling:9.2f}   (configs/budget.yaml gates.{self.name}, per launch)",
               "estimate -> " + ("WITHIN the ceiling" if self.within_budget
                                 else f"OVER the ceiling by ${self.with_margin - self.ceiling:.2f}: lower n or drop probes")]
        if self.lock_problem:
            out.append(f"LOCKED: {self.lock_problem}")
        if self.exit_code == EXIT_OK:
            out.append("OK to launch. The spend lock is now held; the pack releases it when it ends."
                       if self.lock_taken else "Within budget (report only: no lock taken).")
        return out


def check_pack(name: str, estimate_usd: float, *, take_lock: bool = False, locks_dir: Path | None = None) -> PackCheck:
    """A probe pack (scripts/quirk_probe.py): ceiling = gates.<name> per launch; one paid launch at a time (the lock).

    The pack's calls are not run-set runs and are never in raw.runs, so the lock is never reconciled by ingest: the
    pack releases it when it ends (as the reasoning probe does), and a console Stop releases it for a stopped job.
    """
    if not (estimate_usd >= 0):
        raise BudgetUnknown(f"estimate {estimate_usd!r} is not a non-negative number")
    try:
        budget = config.load_budget()
        ceiling = budget.ceiling(name)
    except config.ConfigError as exc:
        raise BudgetUnknown(f"config error: {exc}") from exc
    locks_dir = locks_dir or paths.LOCKS
    session = session_id()
    ref = f"pack:{name}"
    result = PackCheck(name=name, estimate_usd=float(estimate_usd), margin=budget.estimate_margin, ceiling=ceiling)
    lock = read_lock(locks_dir)
    if lock is not None:
        if lock.get("corrupt"):
            result.lock_problem = "the spend lock file is unreadable; inspect .locks/spend.lock and release it by hand"
        elif not (lock.get("session") == session and not session.startswith(ANONYMOUS) and lock.get("run_set") == ref):
            result.lock_problem = (f"spend lock held by session {lock.get('session')!r} for {lock.get('run_set')!r} since "
                                   f"{lock.get('acquired_at')}; wait for it, or release it: scripts/budget_check.py "
                                   "--release --reason '...'")
    if take_lock and result.exit_code == EXIT_OK:
        payload = {"session": session, "run_set": ref, "version": name, "run_set_sha": "", "planned_runs": 0,
                   "estimate_usd": round(result.with_margin, 4), "spent_usd_at_check": 0.0, "ceiling_usd": ceiling,
                   "pid": os.getpid(), "host": socket.gethostname(),
                   "acquired_at": datetime.now(UTC).isoformat(timespec="seconds")}
        try:
            write_lock(locks_dir, payload, replacing=lock)
            result.lock_taken = True
        except FileExistsError:
            result.lock_problem = "another session took the spend lock while this check was running"
    return result


def spend_report(version: str, *, prefix: str | None = None) -> list[str]:
    """`make spend V=<version>`. A group name from budget.yaml (`v2`) expands to its rungs."""
    try:
        budget = config.load_budget()
    except config.ConfigError as exc:
        raise BudgetUnknown(f"config error: {exc}") from exc
    if version in budget.cumulative_groups:
        versions = list(budget.cumulative_groups[version])
        ceiling_version = versions[-1]
    else:
        versions, ceiling_version = budget.pooled_versions(version), version
    try:
        client = ch.client("analyst", prefix)
        try:
            spent = read_spend(client, ch.dbs(prefix), versions)
        finally:
            client.close()
    except BudgetUnknown:
        raise
    except Exception as exc:
        raise BudgetUnknown(f"cannot read spend from ClickHouse ({type(exc).__name__})") from exc
    out = [f"spend for {version} (versions: {', '.join(versions)})",
           f"{'version':<10} {'model':<12} {'arm':<10} {'runs':>5} {'usd':>10}"]
    out += [f"{v:<10} {m:<12} {a:<10} {n:>5} {usd:>10.4f}" for v, m, a, n, usd in spent.by_model_arm]
    out += [f"funnel     {blind_set:<12} tier {tier:<5} {'':>5} {usd:>10.4f}" for blind_set, tier, usd in spent.funnel_by_set]
    try:
        ceiling = f"${budget.ceiling(ceiling_version):.2f}"
    except config.ConfigError:
        ceiling = "no gate in budget.yaml"
    out.append(f"total ${spent.total:.4f} ({spent.n_runs} runs ${spent.runs_usd:.4f} + funnel ${spent.funnel_usd:.4f}); "
               f"ceiling for {ceiling_version}: {ceiling}")
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--run-set", help="run-set file to check before launching it")
    group.add_argument("--spend", metavar="VERSION", help="print spend so far for a version or a budget group")
    group.add_argument("--release", action="store_true", help="release the spend lock")
    group.add_argument("--pack", metavar="NAME", help="probe pack (e.g. quirks): check --estimate-usd against gates.NAME")
    parser.add_argument("--estimate-usd", type=float, default=None, help="with --pack: the launch's estimate in USD")
    parser.add_argument("--require-approval", action="store_true",
                        help="accepted for compatibility; approval is always required for a version in a cumulative "
                             "group (the v2 rungs), and this flag also demands it for any other version")
    locking = parser.add_mutually_exclusive_group()
    locking.add_argument("--take-lock", action="store_true",
                         help="with --run-set: on a pass, take the spend lock (what scripts/run_set.py does right "
                              "before a paid launch). Without it the check is a report and takes no lock")
    locking.add_argument("--no-lock", action="store_true",
                         help="report only, take no lock (the default; accepted for compatibility)")
    parser.add_argument("--min-measured", type=int, default=MIN_MEASURED_RUNS,
                        help="real runs of a model needed before its measured mean replaces the token model")
    parser.add_argument("--reason", default="", help="why a lock held by another session is being released")
    parser.add_argument("--prefix", default=None)
    args = parser.parse_args(argv)
    try:
        if args.release:
            message, code = release_after_ingest(paths.LOCKS, args.reason, args.prefix)
            print(message)
            return code
        if args.spend:
            for line in spend_report(args.spend, prefix=args.prefix):
                print(line)
            return EXIT_OK
        if args.pack:
            if args.estimate_usd is None:
                raise BudgetUnknown("--pack needs --estimate-usd")
            pack = check_pack(args.pack, args.estimate_usd, take_lock=args.take_lock)
            for line in pack.lines():
                print(line)
            return pack.exit_code
        result = check_run_set(args.run_set, prefix=args.prefix, require_approval=args.require_approval,
                               take_lock=args.take_lock, min_measured=args.min_measured)
    except BudgetUnknown as exc:
        print(f"BUDGET CHECK FAILED CLOSED: {exc}", file=sys.stderr)
        print("DO NOT LAUNCH.", file=sys.stderr)
        return EXIT_UNKNOWN
    for line in result.lines():
        print(line)
    return result.exit_code


if __name__ == "__main__":
    sys.exit(main())
