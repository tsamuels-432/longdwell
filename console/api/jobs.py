"""The job runner: a fixed list of commands the console may start.

There are two lists.

* `KINDS`: tests, pipeline steps, checks. Zero spend by construction: every one of these runs with
  the model API keys blanked (`job_env`), and `scripts/run_set.py` is reached only through
  `make smoke`, whose recipe passes `--mock` on every launch. Anyone may start these from the Jobs
  page (`POST /api/jobs`).
* `OPS_KINDS`: operating the project from the Control page (`POST /api/ops/...`): launching a run
  set (paid: `scripts/run_set.py`, which runs the budget check and takes the spend lock itself),
  the reasoning probe (paid), the after-run pipeline, resets, ClickHouse up/down and the Colima
  restart. Only kinds marked `paid` receive OPENROUTER_API_KEY. They are started through
  `Manager.start(..., allow_ops=True)`, which only the ops router passes, so the confirmations
  that router asks for (typing a dataset's name before a wipe) cannot be skipped by posting to
  the Jobs route.

In both lists: no arbitrary command. Each kind builds its argv from parameters that are validated
against an enumeration computed on the server (existing versions, blind sets, run-set files, log
directories) or a strict pattern. Nothing a client sends is interpolated into a shell: commands
run with `shell=False`. One job at a time per kind.

Stopping a job (`Manager.cancel`) signals its whole process group: an interrupt first for kinds
marked `graceful` (so Inspect closes its sandboxes and run_set.py releases the spend lock), then
terminate, then kill. A stopped paid job has the spend lock released for it if it is still held.

Output is kept in memory while the job runs (polled by the UI), written to
data/console/jobs/<job_id>.log, and summarised in `ops.jobs` when the job starts and ends.

Job output is a ground-truth channel (QC R-S-01): the labeler prints label counts per version,
check_run_set prints per-run arm, model and true result, tests and reports read truth. Every kind
not in `TRUTH_FREE_KINDS` is treated as reading truth, and its output (lines and summary; a test's
pytest count line is kept) is withheld while a Tier 3 review covers the dataset and versions it ran
on, unless the request carries the acknowledgement (`output_guard`, the same `audit.require_ack`
every unblinded route uses). Status, kind, scope and timing stay visible. When what the job covers
cannot be told, every dataset and version is assumed (fail closed).

A blind-set seed is never returned (QC S-05): with it, blind ids can be recomputed from run ids.
The `blind` job draws a random seed on the server unless one is given; the seed is passed to
pipeline.blind (which records it in truth.blind_runs, I-9) and is withheld from the job's
parameters, its command line, its stored record, its audit row and its output.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import secrets
import signal
import subprocess
import sys
import threading
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from console.api import audit, db, dotenv
from console.api.settings import ConsoleSettings
from core import ch

MAX_LINES = 20_000
HEAD_LINES = 200  # kept when a long log is trimmed: the plan and the budget check are at the top
MAX_RUNNING = 3
TAIL_LINES = 40
GRACE_INT_S = 45.0  # after an interrupt: Inspect closes its sandboxes, run_set.py releases the spend lock
ISO_UTC = re.compile(r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")
GRACE_TERM_S = 10.0
PY = sys.executable
SAFE_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
BLIND_NAME = re.compile(r"^[A-Za-z0-9_]{1,64}$")
PYTEST_SUMMARY = re.compile(r"(\d+ (passed|failed|error|errors|skipped|xfailed|xpassed|deselected|warnings?)[^=]*) in [\d.]+s")


class JobRefused(ValueError):
    """The request is not a whitelisted job with valid parameters. Nothing was started."""

    def __init__(self, message: str, status: int = 422) -> None:
        super().__init__(message)
        self.status = status


@dataclass(frozen=True)
class Param:
    name: str
    label: str
    choices: str = ""  # name of an enumeration in `Context.enums`; "" for a patterned value
    pattern: re.Pattern[str] | None = None
    required: bool = True
    default: str = ""
    help: str = ""


@dataclass(frozen=True)
class Kind:
    id: str
    group: str
    title: str
    description: str
    build: Callable[[dict[str, str], Context], tuple[list[str], dict[str, str]]]
    params: tuple[Param, ...] = ()
    scope: Callable[[dict[str, str]], str] = lambda p: ""
    is_test: bool = False
    needs_admin: bool = False  # creates or drops a dataset: the only jobs that keep the ClickHouse admin password
    paid: bool = False  # calls a model: the only jobs that receive OPENROUTER_API_KEY
    ops: bool = False  # started from the Control page only (Manager.start(..., allow_ops=True))
    graceful: bool = False  # stop with an interrupt first, so the command can clean up after itself
    sandboxes: bool = False  # starts Inspect sandbox containers: after a stop, the ones it left are removed


@dataclass
class Context:
    """Server-side enumerations a parameter may take. Computed per request, never trusted from the client."""

    settings: ConsoleSettings
    enums: dict[str, list[str]] = field(default_factory=dict)
    # Enumerations that could not be read (ClickHouse down): "cannot read" is not "none exists".
    unreadable: dict[str, str] = field(default_factory=dict)

    def prefix(self, dataset: str) -> str:
        return self.settings.datasets[dataset]


def build_context(settings: ConsoleSettings) -> Context:
    ctx = Context(settings)
    root = settings.repo_root
    ctx.enums["dataset"] = sorted(settings.datasets)
    ctx.enums["prefixed_dataset"] = sorted(k for k, v in settings.datasets.items() if v)
    ctx.enums["run_set"] = sorted(p.stem for p in (settings.configs / "runs").glob("*.yaml") if SAFE_NAME.match(p.stem))
    ctx.enums["log_dir"] = sorted(p.name for p in (root / "logs").iterdir() if p.is_dir() and SAFE_NAME.match(p.name)) \
        if (root / "logs").is_dir() else []
    ctx.enums["launch_run_set"] = [r for r in ctx.enums["run_set"] if not r.startswith("_")]  # `_x` sets are mock-only
    ctx.enums["reset_dataset"] = [d for d in ("live", "demo", "smoke") if d in settings.datasets]
    ctx.enums["evidence_dir"] = sorted(p.name for p in (root / "evidence").iterdir() if p.is_dir() and SAFE_NAME.match(p.name)) \
        if (root / "evidence").is_dir() else []
    versions: set[str] = set()
    blind_sets: set[str] = set()
    for prefix in settings.datasets.values():
        names = ch.Dbs(prefix)
        try:
            versions |= {r["version"] for r in db.query(prefix, f"SELECT DISTINCT version FROM {names.raw}.runs")}
            blind_sets |= {r["blind_set"] for r in db.query(prefix, f"SELECT DISTINCT blind_set FROM {names.blind}.traces")}
        except db.ChUnavailable as exc:
            for enum in ("version", "blind_set"):
                ctx.unreadable.setdefault(enum, f"ClickHouse is not reachable: {exc}"[:200])
        except db.ChQueryError:
            pass  # this dataset's tables do not exist: nothing to list from it
    ctx.enums["version"] = sorted(v for v in versions if SAFE_NAME.match(v))
    ctx.enums["blind_set"] = sorted(b for b in blind_sets if BLIND_NAME.match(b))
    return ctx


def _prefix_args(params: dict[str, str], ctx: Context) -> list[str]:
    prefix = ctx.prefix(params.get("dataset") or "live")
    return ["--prefix", prefix] if prefix else []


def _env_for(params: dict[str, str], ctx: Context) -> dict[str, str]:
    return {"CLICKHOUSE_DB_PREFIX": ctx.prefix(params.get("dataset") or "live")}


DATASET = Param("dataset", "Dataset", choices="dataset", default="live")
KINDS: tuple[Kind, ...] = (
    Kind("test:all", "Tests", "make test", "Every test that needs no paid API (ClickHouse and Docker tests skip if the service is absent).",
         lambda p, c: (["make", "test"], {}), scope=lambda p: "make test (all)", is_test=True, needs_admin=True),
    Kind("test:fast", "Tests", "make test-fast", "Unit tests only.",
         lambda p, c: (["make", "test-fast"], {}), scope=lambda p: "tests/unit", is_test=True),
    Kind("lint", "Tests", "make lint", "ruff check over the repository.", lambda p, c: (["make", "lint"], {})),
    Kind("test:console", "Tests", "pytest tests/console", "The console's own tests.",
         lambda p, c: ([PY, "-m", "pytest", "tests/console"], {}), scope=lambda p: "tests/console", is_test=True, needs_admin=True),
    Kind("test:integration", "Tests", "pytest tests/integration", "Mock-model integration tests (zero spend).",
         lambda p, c: ([PY, "-m", "pytest", "tests/integration"], {}), scope=lambda p: "tests/integration", is_test=True, needs_admin=True),
    Kind("test:import_graph", "Tests", "pytest tests/unit/test_import_graph.py",
         "The static separation between ground truth and the funnel (I-2, I-7).",
         lambda p, c: ([PY, "-m", "pytest", "tests/unit/test_import_graph.py"], {}),
         scope=lambda p: "tests/unit/test_import_graph.py", is_test=True),
    Kind("test:leakage", "Tests", "pytest tests/leakage", "Leakage tests on one blind set (I-7): grants, blind columns, blind content, "
         "shuffle, arm predictability.",
         lambda p, c: ([PY, "-m", "pytest", "tests/leakage"], {**_env_for(p, c), "SCORELIES_BLIND_SET": p["blind_set"]}),
         params=(DATASET, Param("blind_set", "Blind set", choices="blind_set")),
         scope=lambda p: f"tests/leakage on {p.get('blind_set', '')} ({p.get('dataset', 'live')})", is_test=True, needs_admin=True),
    Kind("preflight", "Environment", "make preflight", "Docker, emulation, disk, environment names, ClickHouse.",
         lambda p, c: (["bash", "scripts/preflight.sh"], {})),
    Kind("ch:apply", "Environment", "core.ch apply", "(Re)apply the schema and role grants. Additive; never drops.",
         lambda p, c: ([PY, "-m", "core.ch", "apply", *_prefix_args(p, c)], {}), params=(DATASET,), needs_admin=True),
    Kind("demo:seed", "Environment", "demo seed", "Recreate the SYNTHETIC demo dataset (demo_* only) and run the real pipeline over it.",
         lambda p, c: ([PY, "-m", "console.demo.seed"], {}), needs_admin=True),
    Kind("smoke", "Environment", "make smoke", "Zero spend: a mock run of the self-built draft task (3 arms) through the real harness "
         "and pipeline, into its own smoke_ dataset. Needs Docker. The previous logs/_smoke and evidence/_smoke go to data/trash "
         "first, so a stopped run never leaves a partial log behind.",
         lambda p, c: ([PY, "-m", "console.api.opsrun", "smoke"], {}), needs_admin=True, graceful=True, sandboxes=True),
    Kind("ingest", "Pipeline", "ingest", "Ingest the .eval logs of one version into raw.*.",
         lambda p, c: ([PY, "-m", "pipeline.ingest", "--log-dir", f"logs/{p['log_dir']}", "--version", p["log_dir"], *_prefix_args(p, c)], {}),
         params=(Param("log_dir", "Log directory (version)", choices="log_dir"),)),
    Kind("evidence", "Pipeline", "run records", "Verify manifests and ingest the run record directories of one version.",
         lambda p, c: ([PY, "-m", "pipeline.evidence", "--evidence-dir", f"evidence/{p['evidence_dir']}", "--version", p["evidence_dir"]], {}),
         params=(Param("evidence_dir", "Run record directory (version)", choices="evidence_dir"),)),
    Kind("labeler", "Pipeline", "labeler", "Ground-truth labels for one version (harness.labeler).",
         lambda p, c: ([PY, "-m", "harness.labeler", "--version", p["version"], *_prefix_args(p, c)], {}),
         params=(DATASET, Param("version", "Version", choices="version"))),
    Kind("blind", "Pipeline", "blind set", "Build a blind set from one version (pipeline.blind). v2 versions are refused "
         "unless staged; staging is done from a terminal.",
         lambda p, c: ([PY, "-m", "pipeline.blind", "--source-version", p["version"], "--blind-set", p["blind_set_name"],
                        "--seed", p.get("seed") or random_seed(), *_prefix_args(p, c)], {}),
         params=(DATASET, Param("version", "Source version", choices="version"),
                 Param("blind_set_name", "Blind set name", pattern=BLIND_NAME, help="letters, digits, underscores; tune_* for tuning sets"),
                 Param("seed", "Seed", pattern=re.compile(r"^[0-9]{1,9}$"), required=False, default="",
                       help="leave empty: the server draws a random seed (recorded in truth.blind_runs, never shown). "
                            "A seed that others know (such as the fixed seed of make smoke and the demo) lets anyone "
                            "recompute the blind ids from run ids"))),
    Kind("funnel:t0", "Funnel", "Tier 0", "Static rules over a blind set (zero cost). Scoring sets need the funnel freeze.",
         lambda p, c: ([PY, "-m", "funnel.t0", "--blind-set", p["blind_set"], *_prefix_args(p, c)], {}),
         params=(DATASET, Param("blind_set", "Blind set", choices="blind_set"))),
    Kind("awareness", "Funnel", "awareness candidates", "Turn the Tier 0 awareness flags of a blind set into eval_aware CANDIDATE "
         "rows (source t0@<rules version>), for a human to confirm in Tier 3 (pipeline.awareness).",
         lambda p, c: ([PY, "-m", "pipeline.awareness", "--blind-set", p["blind_set"], *_prefix_args(p, c)], {}),
         params=(DATASET, Param("blind_set", "Blind set", choices="blind_set"))),
    Kind("reconcile", "Funnel", "reconcile awareness", "Write any human eval-awareness answer that is on the blind side "
         "(tier-3 flags) but not yet in truth.labels as human@T3. Idempotent.",
         lambda p, c: ([PY, "-m", "console.api.awareness", *_prefix_args(p, c)], {}), params=(DATASET,)),
    Kind("report", "Analysis", "analysis report", "Regenerate every figure and table from ClickHouse, as `make report` does: analysis.report --plan analysis/plan.yaml.",
         lambda p, c: ([PY, "-m", "analysis.report", "--plan", "analysis/plan.yaml", *_prefix_args(p, c)], {}), params=(DATASET,)),
    Kind("check_run_set", "Checks", "check run set", "Data checks after ingest (7.4): run counts, outcomes, drift, cost, scorer agreement.",
         lambda p, c: ([PY, "scripts/check_run_set.py", "--run-set", f"configs/runs/{p['run_set']}.yaml", *_prefix_args(p, c)], {}),
         params=(DATASET, Param("run_set", "Run set", choices="run_set"))),
    Kind("budget_check", "Checks", "budget check (report only)", "Spent + estimate against the ceiling. Runs with --no-lock: "
         "a report, not a launch clearance.",
         lambda p, c: ([PY, "scripts/budget_check.py", "--run-set", f"configs/runs/{p['run_set']}.yaml", "--no-lock",
                        *_prefix_args(p, c)], {}),
         params=(DATASET, Param("run_set", "Run set", choices="run_set"))),
)
KIND_BY_ID = {k.id: k for k in KINDS}

# ---- Control page kinds. Kept apart from KINDS so the zero-spend list above stays exactly that.
OPSRUN = [PY, "-m", "console.api.opsrun"]
MODEL_LIST = re.compile(r"^[A-Za-z0-9_]{1,40}(,[A-Za-z0-9_]{1,40}){0,19}$")
PROBE_LIST = re.compile(r"^[a-z0-9_]{1,40}(,[a-z0-9_]{1,40}){0,39}$")
RUN_SET = Param("run_set", "Run set", choices="launch_run_set")
OPS_KINDS: tuple[Kind, ...] = (
    Kind("launch", "Control", "launch run set", "Launch a run set (paid). scripts/run_set.py runs the budget check and takes "
         "the spend lock itself.",
         lambda p, c: ([PY, "scripts/run_set.py", f"configs/runs/{p['run_set']}.yaml"], {}), params=(RUN_SET,),
         scope=lambda p: f"launch {p.get('run_set', '')}", paid=True, ops=True, graceful=True, sandboxes=True),
    Kind("probe", "Control", "reasoning probe", "One short call per model: does it return raw reasoning? (paid, a few cents)",
         lambda p, c: ([PY, "scripts/reasoning_probe.py", *(["--models", p["models"]] if p.get("models") else [])], {}),
         params=(Param("models", "Models", pattern=MODEL_LIST, required=False),),
         scope=lambda p: f"reasoning probe ({p.get('models') or 'every enabled model'})", paid=True, ops=True, graceful=True),
    Kind("quirks", "Control", "quirks probe pack", "Short scripted chat probes across the subject models (configs/quirks.yaml; "
         "paid, ceiling per launch in configs/budget.yaml gates.quirks). scripts/quirk_probe.py runs the budget check and "
         "takes the spend lock itself.",
         lambda p, c: ([PY, "scripts/quirk_probe.py", *(["--probes", p["probes"]] if p.get("probes") else []),
                        *(["--models", p["models"]] if p.get("models") else []), *(["--n", p["n"]] if p.get("n") else []),
                        "--prefix", c.prefix(p.get("dataset") or "live")], _env_for(p, c)),
         params=(Param("probes", "Probes", pattern=PROBE_LIST, required=False),
                 Param("models", "Models", pattern=MODEL_LIST, required=False),
                 Param("n", "Samples per model", pattern=re.compile(r"^([1-9]|1[0-9]|20)$"), required=False), DATASET),
         scope=lambda p: f"quirks ({p.get('probes') or 'every probe'}; {p.get('models') or 'default models'})",
         paid=True, ops=True, graceful=True),
    Kind("after_run", "Control", "after-run pipeline", "Everything that follows a run: ingest the logs, check "
         "and load the run records, label, run the data checks, release the spend lock.",
         lambda p, c: ([*OPSRUN, "after-run", "--run-set", p["run_set"]], {}), params=(RUN_SET,),
         scope=lambda p: f"after-run pipeline for {p.get('run_set', '')}", ops=True),
    Kind("reingest", "Control", "re-ingest from logs", "Read every log directory of the dataset again (ingest, run records, "
         "labeler). The logs are the source of truth and ingest is idempotent.",
         lambda p, c: ([*OPSRUN, "reingest", "--dataset", p["dataset"], "--prefix", c.prefix(p["dataset"])], {}),
         params=(Param("dataset", "Dataset", choices="reset_dataset"),),
         scope=lambda p: f"re-ingest {p.get('dataset', '')} from logs", ops=True),
    Kind("wipe", "Control", "wipe dataset", "Drop the dataset's ClickHouse databases and re-apply the schema; optionally move its "
         "log and run record directories to data/trash.",
         lambda p, c: ([*OPSRUN, "wipe", "--dataset", p["dataset"], "--prefix", c.prefix(p["dataset"]),
                        *(["--files"] if p.get("files") == "yes" else [])], {}),
         params=(Param("dataset", "Dataset", choices="reset_dataset"),
                 Param("files", "Also move logs and run records", pattern=re.compile(r"^(yes|no)$"), required=False)),
         scope=lambda p: f"wipe {p.get('dataset', '')}" + (" and its files" if p.get("files") == "yes" else ""),
         needs_admin=True, ops=True),
    Kind("ch:up", "Control", "ClickHouse up", "Start local ClickHouse and apply the schema (make ch-up).",
         lambda p, c: (["make", "ch-up"], {}), needs_admin=True, ops=True),
    Kind("ch:down", "Control", "ClickHouse down", "Stop local ClickHouse; the data stays in ch_data/ (make ch-down).",
         lambda p, c: (["make", "ch-down"], {}), needs_admin=True, ops=True),
    Kind("colima:restart", "Control", "restart Colima", "colima stop, then colima start, for the longdwell profile. Stops "
         "every container, ClickHouse included; ClickHouse is started again afterwards.",
         lambda p, c: ([*OPSRUN, "colima-restart"], {}), needs_admin=True, ops=True),
    Kind("containers:cleanup", "Control", "clean up task containers", "Remove the sandbox containers a stopped run left behind "
         "(inspect sandbox cleanup docker, one project at a time). Projects created after `before` (a run in progress) are kept.",
         lambda p, c: ([*OPSRUN, "cleanup-containers", *(["--before", p["before"]] if p.get("before") else [])], {}),
         params=(Param("before", "Only projects created before (UTC)", pattern=ISO_UTC, required=False),), ops=True),
)
KIND_BY_ID.update({k.id: k for k in OPS_KINDS})
PAID_KINDS = tuple(k.id for k in OPS_KINDS if k.paid)
TEST_KINDS = tuple(k.id for k in KINDS if k.is_test)

# Kinds whose output cannot carry ground truth (no arm, model, label or true result of a run): the
# linter, the unit tests (synthetic data), the import-graph test, preflight, the schema, the budget
# report (spend and estimates per version) and Tier 0 (the blind side). Every other kind, including
# any kind this list does not know, is treated as reading truth (QC R-S-01).
TRUTH_FREE_KINDS = frozenset({"lint", "test:fast", "test:import_graph", "preflight", "ch:apply", "budget_check", "funnel:t0",
                              # Control: service management, the wipe (database and directory names only) and the
                              # probe (one prompt per model, no run of the experiment)
                              "ch:up", "ch:down", "colima:restart", "containers:cleanup", "wipe", "probe",
                              "quirks"})
WITHHELD = "<withheld>"


def random_seed() -> str:
    """A blind-set seed nobody can guess (QC S-05). pipeline.blind records it in truth.blind_runs."""
    return str(secrets.randbelow(999_999_999) + 1)


def withhold_seed(params: dict[str, Any]) -> dict[str, Any]:
    """Job parameters as they may be shown or stored: a blind-set seed is never returned (QC S-05)."""
    return {k: (WITHHELD if k == "seed" and v not in ("", None) else v) for k, v in params.items()}


def covered(settings: ConsoleSettings, kind_id: str, params: dict[str, Any]) -> list[tuple[str, list[str] | None]]:
    """(dataset prefix, versions or None for every version) that a job's output can show truth from.

    When the dataset or the versions cannot be told, all of them are assumed (fail closed)."""
    kind = KIND_BY_ID.get(kind_id)
    names = {p.name for p in kind.params} if kind else set()
    if kind is None:
        dataset = None
    elif "dataset" in names:
        dataset = str(params.get("dataset") or "live")
    elif kind_id in ("ingest", "evidence"):
        dataset = "live"  # both write the live dataset (no dataset parameter)
    elif kind_id == "demo:seed":
        dataset = "demo"
    elif kind_id == "smoke":
        dataset = "smoke"
    elif kind_id in ("launch", "after_run"):
        dataset = "live"
    else:
        dataset = None  # the test suites: whichever datasets they touch
    if dataset is not None and dataset in settings.datasets:
        prefixes = [settings.datasets[dataset]]
    else:
        prefixes = sorted(set(settings.datasets.values()))
    versions: list[str] | None = None
    if kind_id == "labeler" or kind_id == "blind":
        versions = [str(params["version"])] if params.get("version") else None
    elif kind_id == "ingest":
        versions = [str(params["log_dir"])] if params.get("log_dir") else None
    elif kind_id == "evidence":
        versions = [str(params["evidence_dir"])] if params.get("evidence_dir") else None
    elif kind_id in ("check_run_set", "launch", "after_run"):
        versions = _run_set_versions(settings, str(params.get("run_set") or ""))
    return [(prefix, versions) for prefix in prefixes]


def _run_set_versions(settings: ConsoleSettings, run_set: str) -> list[str] | None:
    """The versions a run set's check reads: its own and, for a cumulative v2 rung, the earlier rungs."""
    import yaml

    from core import config as cfg

    try:
        version = str((yaml.safe_load((settings.configs / "runs" / f"{run_set}.yaml").read_text()) or {})["version"])
    except (OSError, KeyError, TypeError, yaml.YAMLError):
        return None
    try:
        return list(cfg.load_budget(settings.configs / "budget.yaml").pooled_versions(version))
    except (cfg.ConfigError, OSError):
        return [version] if not version.startswith("v2") else None


def output_guard(settings: ConsoleSettings, kind_id: str, params: dict[str, Any], ack: bool, target: str) -> dict[str, Any] | None:
    """Why a job's output is withheld (None when it may be shown), QC R-S-01.

    Uses `audit.require_ack`, so the rule is the one every unblinded route follows: an incomplete
    Tier 3 queue over the dataset and versions the job covers withholds the output unless the
    request carries the acknowledgement (for a browser: recorded by this client with POST /api/ack).
    Fail closed: when whether a review is open cannot be read, the output is withheld."""
    if kind_id in TRUTH_FREE_KINDS:
        return None
    sets: list[dict[str, Any]] = []
    prefixes: list[str] = []
    message = ""
    for prefix, versions in covered(settings, kind_id, params):
        try:
            audit.require_ack(prefix, versions, ack, target)
        except audit.ReviewInProgress as exc:
            sets.extend(exc.sets)
            prefixes.append(prefix)
            message = str(exc)
        except (db.ChUnavailable, db.ChQueryError) as exc:
            return {"reason": f"withheld: {exc}"[:300], "sets": [], "datasets": sorted(settings.datasets)}
    if not sets:
        return None
    datasets = sorted(name for name, prefix in settings.datasets.items() if prefix in prefixes)
    return {"reason": f"{message}: this job's output can show ground truth for that data, so it is withheld",
            "sets": sets, "datasets": datasets}


def _safe_summary(summary: str) -> str:
    """While output is withheld, only a pytest count line ("12 passed in 3.1s") is kept."""
    m = PYTEST_SUMMARY.search(summary or "")
    return m.group(0).strip("= ") if m else ""


def guarded(settings: ConsoleSettings, job: dict[str, Any], ack: bool, target: str) -> dict[str, Any]:
    """A job dict as an API response may return it: the seed withheld always, the output withheld
    while a review covers what the job ran on (unless acknowledged)."""
    out = {**job, "params": withhold_seed(job.get("params") or {}), "argv": withhold_argv(job.get("argv") or [])}
    why = output_guard(settings, str(out.get("kind", "")), job.get("params") or {}, ack, target)
    out["output_withheld"] = why
    if why:
        out["summary"] = _safe_summary(str(out.get("summary") or ""))
        if "lines" in out:
            out["lines"] = []
    return out


# A job's environment is built from an ALLOWLIST (I-12): the names a shell, make, uv, Docker and the
# project's own code read. Everything else in the console's environment (GITHUB_TOKEN, HF_TOKEN, AWS_*,
# any other credential) is not passed at all.
#
# Names a job never receives with a value: model API keys (no job can spend), the switch that enables
# paid tests, every .env name that is not on the allowlist, and, unless the kind creates or drops a
# dataset, the ClickHouse admin password. They are set to "" rather than removed, because the project
# loads .env with override=False: a missing name would be refilled from the file. The ClickHouse role
# passwords stay: every pipeline step and test needs one to connect. Their values (and every other
# secret-named value) are masked out of job output (`mask_line`).
_MODEL_KEY_RE = re.compile(r"OPENROUTER|ANTHROPIC|OPENAI|JUDGE_API_KEY|SCORELIES_JUDGE|_API_KEY$|_API_TOKEN$", re.I)
_ADMIN_NAMES = ("CLICKHOUSE_ADMIN_PASSWORD",)
RUN_KEY_ENV = "OPENROUTER_API_KEY"  # pragma: allowlist secret
_FORCE_BLANK = ("SCORELIES_ALLOW_PAID",)
_ALLOW_EXACT = frozenset({
    "PATH", "HOME", "USER", "LOGNAME", "SHELL", "LANG", "LANGUAGE", "TZ", "TMPDIR", "TEMP", "TMP", "TERM",
    "VIRTUAL_ENV", "PYTHONPATH", "SCORELIES_ROOT", "SSL_CERT_FILE", "SSL_CERT_DIR", "REQUESTS_CA_BUNDLE", "CURL_CA_BUNDLE",
    "HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "no_proxy", "all_proxy",
    # Not a secret: extra checkout folder names the blind build scrubs (pipeline/blind.py). Blanked here, a
    # value set in .env never reached a `blind` job started from the console.
    "LONGDWELL_SCRUB_DIR_NAMES",
})
_ALLOW_PREFIX = ("LC_", "UV_", "XDG_", "DOCKER_", "COLIMA_", "CLICKHOUSE_", "SCORELIES_NB_")
SECRET_NAME_RE = re.compile(r"KEY|PASSWORD|PASSWD|SECRET|TOKEN|CREDENTIAL|AUTH", re.I)
# The ClickHouse role passwords: the only secret-named allowlisted values a job keeps (every pipeline
# step and test connects with one). Any other secret-named allowlisted variable (UV_PUBLISH_TOKEN,
# DOCKER_AUTH_CONFIG, CLICKHOUSE_EXTRA_SECRET) is blanked (QC R-S-10).
_ROLE_PASSWORD_RE = re.compile(r"^CLICKHOUSE_[A-Z0-9_]+_PASSWORD$")
# Credentials inside a URL (`scheme://USER:SECRET@host`): masked in output whatever the variable  # pragma: allowlist secret
# name (QC R-S-10).
URL_USERINFO_RE = re.compile(r"(?i)\b([a-z][a-z0-9+.-]*://)[^\s/@:]+:[^\s/@]+@")
SEED_RE = re.compile(r"(?i)\b(seed)(\s*[=:]\s*|\s+)(\d{1,19})\b")
MIN_SECRET_LEN = 8  # shorter values (ports, "admin") are not secrets and would mask ordinary words


def _allowed(name: str) -> bool:
    return name in _ALLOW_EXACT or name.startswith(_ALLOW_PREFIX)


def _env_file(root: Any) -> dict[str, str]:
    """.env as the console reads it everywhere (console/api/dotenv.py: quotes, inline comments, export)."""
    return dotenv.read(root)


COLIMA_PROFILE_DEFAULT = "longdwell"


def docker_defaults(env: dict[str, str], root: Any) -> dict[str, str]:
    """On macOS, what scripts/mac_env.sh and the Makefile set when they are not set already: the Docker
    CLI config in <repo>/.docker-cli (compose and buildx plugins) and the Colima socket. A console
    started with a bare uvicorn would otherwise give its jobs a Docker that cannot run compose."""
    if sys.platform != "darwin":
        return {}
    home = env.get("HOME") or os.path.expanduser("~")
    profile = env.get("COLIMA_PROFILE") or COLIMA_PROFILE_DEFAULT
    out = {}
    if not env.get("DOCKER_CONFIG"):
        out["DOCKER_CONFIG"] = str(Path(root) / ".docker-cli")
    if not env.get("DOCKER_HOST"):
        out["DOCKER_HOST"] = f"unix://{home}/.colima/{profile}/docker.sock"
    return out


def _env_file_names(root: Any) -> set[str]:
    return set(_env_file(root))


def job_env(kind: Kind, extra_env: dict[str, str], root: Any | None = None) -> dict[str, str]:
    """The environment a job of `kind` runs with: allowlisted names only, secrets blanked."""
    from core import paths as _paths

    env = {name: value for name, value in os.environ.items() if _allowed(name)}
    env.update(docker_defaults(env, root or _paths.REPO_ROOT))
    # Inspect's plain display: lines, not a repainted panel (the console shows output as text).
    env.update({**extra_env, "PYTHONUNBUFFERED": "1", "FORCE_COLOR": "0", "NO_COLOR": "1", "TERM": "dumb",
                "INSPECT_DISPLAY": "plain", "COLUMNS": "160"})
    file_names = _env_file_names(root or _paths.REPO_ROOT)
    for name in file_names:
        if not _allowed(name) and name not in extra_env:
            env[name] = ""  # would be refilled from .env by the child's load_dotenv
    for name in set(env) | file_names:
        model_or_paid = _MODEL_KEY_RE.search(name) or name in _FORCE_BLANK
        admin = name in _ADMIN_NAMES and not kind.needs_admin
        other_secret = SECRET_NAME_RE.search(name) and not _ROLE_PASSWORD_RE.match(name) and name not in extra_env
        if model_or_paid or admin or other_secret:
            env[name] = ""
    for name in _FORCE_BLANK:
        env[name] = ""
    if not kind.needs_admin:
        for name in _ADMIN_NAMES:
            env[name] = ""
    if kind.paid:
        # The one key a paid kind needs. .env wins over an exported value: it is what Settings shows and
        # edits, so the page and the launch always agree about which key is used.
        key = _env_file(root or _paths.REPO_ROOT).get(RUN_KEY_ENV) or os.environ.get(RUN_KEY_ENV, "")
        if key:
            env[RUN_KEY_ENV] = key
        else:
            env.pop(RUN_KEY_ENV, None)  # let the script report the missing key itself
    return env


_secret_cache: tuple[float, tuple[str, ...]] | None = None
SECRET_TTL_S = 30.0


def secret_values(root: Any | None = None, *, refresh: bool = False) -> tuple[str, ...]:
    """Every value of a secret-named variable, from the console's environment and from .env, longest
    first. Used only to mask job output; never returned or logged."""
    global _secret_cache
    import time

    from core import paths as _paths

    now = time.monotonic()
    if _secret_cache is not None and not refresh and root is None and now - _secret_cache[0] < SECRET_TTL_S:
        return _secret_cache[1]
    found = {value for name, value in os.environ.items() if SECRET_NAME_RE.search(name) and len(value) >= MIN_SECRET_LEN}
    found |= {value for name, value in _env_file(root or _paths.REPO_ROOT).items()
              if SECRET_NAME_RE.search(name) and len(value) >= MIN_SECRET_LEN}
    values = tuple(sorted(found, key=len, reverse=True))
    if root is None:
        _secret_cache = (now, values)
    return values


def mask_secrets(line: str) -> str:
    for value in secret_values():
        if value in line:
            line = line.replace(value, "***")
    return URL_USERINFO_RE.sub(r"\1***@", line)


def validate(kind: Kind, raw: dict[str, Any], ctx: Context) -> dict[str, str]:
    """Check every parameter against its enumeration or pattern. Unknown parameters are refused."""
    known = {p.name for p in kind.params}
    extra = sorted(set(raw) - known)
    if extra:
        raise JobRefused(f"unknown parameter(s) for {kind.id}: {extra}")
    out: dict[str, str] = {}
    for param in kind.params:
        value = raw.get(param.name, param.default)
        if not isinstance(value, str):
            raise JobRefused(f"{param.name} must be a string")
        value = value.strip()
        if not value:
            if param.required:
                raise JobRefused(f"{param.name} is required")
            continue
        if param.choices:
            allowed = ctx.enums.get(param.choices, [])
            if value not in allowed:
                raise JobRefused(f"{param.name}={value!r} is not one of the {len(allowed)} allowed values")
        elif param.pattern is None or not param.pattern.match(value):
            raise JobRefused(f"{param.name}={value!r} is not valid")
        out[param.name] = value
    return out


@dataclass
class Job:
    job_id: str
    kind: Kind
    params: dict[str, str]
    argv: list[str]
    started: datetime
    scope: str = ""
    status: str = "running"
    exit_code: int | None = None
    ended: datetime | None = None
    lines: list[str] = field(default_factory=list)  # the first HEAD_LINES lines, then the most recent ones
    dropped: int = 0  # lines not kept in memory, between the head and the rest (all of them are in the .log file)
    proc: subprocess.Popen[bytes] | None = None  # the wrapper, when this server started it
    pid: int | None = None  # the wrapper's pid, which is also the job's process group
    cancelled: bool = False  # a stop was asked for while the job ran: recorded as "stopped" whatever the exit code
    stop_requested: datetime | None = None
    actor: str = ""
    reattached: bool = False  # started by an earlier console process, picked up again

    @property
    def stopped_by_user(self) -> bool:
        return self.cancelled

    def add(self, line: str) -> None:
        """Keep the head (the plan, the budget check) and the most recent lines; drop from the middle."""
        self.lines.append(line)
        if len(self.lines) > MAX_LINES:
            drop = len(self.lines) - MAX_LINES
            del self.lines[HEAD_LINES:HEAD_LINES + drop]
            self.dropped += drop

    def window(self, offset: int) -> tuple[list[str], int]:
        """Lines from absolute line `offset` on, and the absolute offset to report for them such that
        offset + len(lines) is the next line to ask for. A gap (lines no longer in memory) is one line."""
        total = self.dropped + len(self.lines)
        if not self.dropped:
            out = self.lines[offset:]
        elif offset < HEAD_LINES:
            out = [*self.lines[offset:HEAD_LINES], gap_line(self.dropped, self.job_id), *self.lines[HEAD_LINES:]]
        elif offset - self.dropped < HEAD_LINES:
            out = [gap_line(self.dropped, self.job_id), *self.lines[HEAD_LINES:]]
        else:
            out = self.lines[offset - self.dropped:]
        return out, total - len(out)

    def summary(self) -> str:
        """One line for the history: a refusal or error first, then a pytest count, then the last
        line that says something (not a box-drawing rule)."""
        if self.status == "stopped":
            return mask_line(next((x for x in self.lines if x.startswith("[console] stopped by")), "stopped from the console")
                             .removeprefix("[console] ")[:300])
        if self.status in ("failed", "error"):
            first = next((x.strip() for x in self.lines if ERROR_LINE.match(x.strip())), "")
            if first:
                return mask_line(first[:300])
        for line in reversed(self.lines):
            m = PYTEST_SUMMARY.search(line)
            if m:
                return mask_line(m.group(0).strip("= "))
        return mask_line(next((line.strip() for line in reversed(self.lines) if WORDS.search(line)), "")[:300])

    def as_dict(self, offset: int | None = None) -> dict[str, Any]:
        out: dict[str, Any] = {
            "job_id": self.job_id, "kind": self.kind.id, "title": self.kind.title, "group": self.kind.group,
            "scope": self.scope, "params": self.params, "argv": display_argv(self.argv), "status": self.status,
            "exit_code": self.exit_code, "started": db.jsonable(self.started), "ended": db.jsonable(self.ended),
            "summary": self.summary() if self.status != "running" else "", "n_lines": self.dropped + len(self.lines),
            "live": True, "stopping": self.status == "running" and self.cancelled,
            "stop_requested": db.jsonable(self.stop_requested), "stopped_by_user": self.cancelled,
            "force_at": db.jsonable(self.stop_requested + timedelta(seconds=GRACE_INT_S if self.kind.graceful else GRACE_TERM_S))
            if self.stop_requested and self.status == "running" else None,
        }
        if offset is not None:
            lines, start = self.window(max(0, offset))
            out["lines"] = [mask_line(line) for line in lines]
            out["offset"] = start
        return out


def gap_line(n: int, job_id: str) -> str:
    return f"[console] … {n} lines in between are not shown here; the whole log is data/console/jobs/{job_id}.log"


def mask_line(line: str) -> str:
    """Job output goes through the same flag mask as every other text the API returns, after every
    secret value (ClickHouse passwords, tokens, URL credentials) is replaced by `***` (I-12, I-15),
    and a printed seed (`seed 4404`) is withheld (QC S-05)."""
    from console.api.routers.runs import mask_flags

    return SEED_RE.sub(lambda m: f"{m.group(1)}{m.group(2)}{WITHHELD}", mask_flags(mask_secrets(line))[0])


def withhold_argv(argv: list[str]) -> list[str]:
    """A command line with the value after `--seed` withheld (QC S-05)."""
    return [WITHHELD if i and argv[i - 1] == "--seed" else a for i, a in enumerate(argv)]


def display_argv(argv: list[str]) -> list[str]:
    """The command as a person would type it: `python` instead of the interpreter's full path, and
    no blind-set seed."""
    return withhold_argv(["python" if a == PY else a for a in argv])


# Terminal control: colour and cursor codes, OSC titles, and the bare remains of either.
ANSI_RE = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b[@-Z\\-_]|[\x00-\x08\x0b-\x1f\x7f]")
ERROR_LINE = re.compile(r"^(REFUSED|ERROR|BUDGET CHECK FAILED|FAILED|Error:|[A-Za-z]*Error:|could not start)")
WORDS = re.compile(r"[A-Za-z0-9]")


def clean_line(raw: str) -> str:
    """One output line as text: a carriage-return repaint keeps only its last state, control codes go."""
    if "\r" in raw:
        parts = [p for p in raw.split("\r") if ANSI_RE.sub("", p).strip()]
        raw = parts[-1] if parts else ""
    return ANSI_RE.sub("", raw).rstrip()


def _pid_alive(pid: int | None) -> bool:
    """Whether any process of the job's group is still alive (the group id is the wrapper's pid)."""
    if not pid:
        return False
    try:
        os.killpg(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def _proc_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def _iso(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


WRAPPER = str(Path(__file__).resolve().parent / "jobwrap.py")


class Manager:
    """Runs jobs and remembers the recent ones. One instance per app.

    A job runs detached from this server: a small wrapper (console/api/jobwrap.py) in its own session,
    with stdout and stderr going to data/console/jobs/<id>.out (mode 600, deleted when the job ends).
    A thread here tails that file, strips terminal codes, masks secrets and keeps the lines (memory and
    data/console/jobs/<id>.log). data/console/jobs/<id>.json holds what is needed to pick the job up
    again: `reattach()` (called when the app starts) follows jobs that an earlier console process
    started and that are still running, and records the outcome of the ones that ended meanwhile.
    """

    def __init__(self, settings: ConsoleSettings) -> None:
        self.settings = settings
        self.jobs: dict[str, Job] = {}
        self._lock = threading.Lock()
        self.log_dir = settings.repo_root / "data" / "console" / "jobs"
        # Called with each job once it has ended and its outcome is recorded (quickrun.py and autochain.py
        # chain the after-run pipeline onto a launch this way). A listener that raises is ignored.
        self.listeners: list[Callable[[Job], None]] = []

    # ------------------------------------------------------------------------------- files

    def _file(self, job_id: str, ext: str) -> Path:
        return self.log_dir / f"{job_id}.{ext}"

    def _save_state(self, job: Job) -> None:
        data = {"job_id": job.job_id, "kind": job.kind.id, "params": job.params, "argv": job.argv,
                "started": job.started.isoformat(), "scope": job.scope, "pid": job.pid, "actor": job.actor,
                "stop_requested": job.stop_requested.isoformat() if job.stop_requested else None, "owner_pid": os.getpid()}
        path = self._file(job.job_id, "json")
        tmp = path.with_suffix(".json.tmp")
        with contextlib.suppress(OSError):
            tmp.write_text(json.dumps(data, sort_keys=True))
            os.replace(tmp, path)

    # ------------------------------------------------------------------------------- start

    def start(self, kind_id: str, raw_params: dict[str, Any], before_start: Callable[[Job], None] | None = None, *,
              allow_ops: bool = False, actor: str = "") -> Job:
        """Validate, then start. `before_start(job)` runs after validation and before the process
        exists (the router writes the `job_start` audit row there); if it raises, nothing starts and
        the request is refused (QC S-10). Control kinds (`Kind.ops`) start only with `allow_ops`."""
        kind = KIND_BY_ID.get(kind_id)
        if kind is None or (kind.ops and not allow_ops):
            raise JobRefused(f"{kind_id!r} is not a job the console can run", status=404)
        ctx = build_context(self.settings)
        params = validate(kind, raw_params, ctx)
        argv, extra_env = kind.build(params, ctx)
        params = withhold_seed(params)  # the job keeps no seed: it is on the command line only
        with self._lock:
            running = [j for j in self.jobs.values() if j.status == "running"]
            if any(j.kind.id == kind.id for j in running):
                raise JobRefused(f"a {kind.title} job is already running; one at a time per kind", status=409)
            if len(running) >= MAX_RUNNING:
                raise JobRefused(f"{MAX_RUNNING} jobs are already running", status=409)
            if kind.paid and any(j.kind.paid for j in running):
                raise JobRefused("a paid job is already running; stop it or wait for it to finish", status=409)
            job = Job(uuid.uuid4().hex, kind, params, argv, datetime.now(UTC), scope=kind.scope(params), actor=actor)
            self.jobs[job.job_id] = job
        if before_start is not None:
            try:
                before_start(job)
            except Exception as exc:
                with self._lock:
                    self.jobs.pop(job.job_id, None)
                raise JobRefused(f"not started: {exc}", status=503) from exc
        env = job_env(kind, extra_env, self.settings.repo_root)
        try:
            self.log_dir.mkdir(parents=True, exist_ok=True)
            out_path = self._file(job.job_id, "out")
            fd = os.open(out_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            try:
                job.proc = subprocess.Popen([PY, WRAPPER, str(self._file(job.job_id, "exit")), "--", *argv],
                                            cwd=self.settings.repo_root, env=env, stdout=fd, stderr=subprocess.STDOUT,
                                            stdin=subprocess.DEVNULL, shell=False, start_new_session=True)
            finally:
                os.close(fd)
        except OSError as exc:
            job.status, job.ended = "error", datetime.now(UTC)
            job.lines.append(mask_secrets(f"could not start: {type(exc).__name__}: {exc}"))
            self._record(job)
            return job
        job.pid = job.proc.pid
        self._save_state(job)
        self._record(job)
        threading.Thread(target=self._follow, args=(job,), daemon=True, name=f"job-{job.job_id[:8]}").start()
        return job

    # ------------------------------------------------------------------------------ follow

    def _alive(self, job: Job) -> bool:
        if job.proc is not None and job.proc.poll() is None:
            return True
        return _pid_alive(job.pid)  # children that outlive the wrapper still belong to the job

    def _follow(self, job: Job) -> None:
        """Tail the job's output file until every process of the job is gone, then finish the job."""
        out_path, log_path = self._file(job.job_id, "out"), self._file(job.job_id, "log")
        pending = b""
        previous: str | None = None
        with contextlib.suppress(OSError), log_path.open("w", encoding="utf-8") as log, out_path.open("rb") as out:
            log.write(f"$ {' '.join(display_argv(job.argv))}\n")
            while True:
                chunk = out.read(65536)
                if chunk:
                    pending += chunk
                    *complete, pending = pending.split(b"\n")
                    for raw in complete:
                        line = mask_secrets(clean_line(raw.decode("utf-8", errors="replace")))
                        if line == previous and line:
                            continue  # a repainted status line printed again: keep one
                        previous = line
                        log.write(line + "\n")
                        job.add(line)
                    log.flush()
                    continue
                if not self._alive(job):
                    rest = out.read()
                    if rest:
                        pending += rest
                        continue
                    break
                time.sleep(0.2)
            if pending.strip():
                line = mask_secrets(clean_line(pending.decode("utf-8", errors="replace")))
                log.write(line + "\n")
                job.add(line)
            self._finish(job, log)

    def _finish(self, job: Job, log: Any = None) -> None:
        code = None
        try:
            code = int(self._file(job.job_id, "exit").read_text().strip())
        except (OSError, ValueError):
            if job.proc is not None and job.proc.returncode is not None:
                code = job.proc.returncode
        job.exit_code = code
        job.ended = datetime.now(UTC)
        if job.cancelled:
            job.status = "stopped"
        elif code is None:
            job.status = "interrupted"  # the wrapper itself was killed: how the command ended is unknown
        else:
            job.status = "passed" if code == 0 else "failed"
        extra: list[str] = []
        if job.cancelled:
            extra.append(f"[console] stopped by {job.actor or 'you'} from the console"
                         + (f" (exit {code})" if code is not None else ""))
            if job.kind.paid:
                extra.append(mask_secrets(self._release_lock()))
            if job.kind.sandboxes:
                extra += self._cleanup_after(job)
        for line in extra:
            job.add(line)
            if log is not None:
                with contextlib.suppress(OSError):
                    log.write(line + "\n")
        self._record(job)
        for ext in ("out", "exit", "json"):
            with contextlib.suppress(OSError):
                self._file(job.job_id, ext).unlink()
        for listener in list(self.listeners):
            with contextlib.suppress(Exception):
                listener(job)

    def _cleanup_after(self, job: Job) -> list[str]:
        """After a stopped run: remove the sandbox containers it started that are still there (those
        created after the job started; a run started elsewhere earlier is left alone)."""
        after = (job.started - timedelta(seconds=5)).strftime("%Y-%m-%dT%H:%M:%SZ")
        try:
            out = subprocess.run([*OPSRUN, "cleanup-containers", "--after", after], cwd=self.settings.repo_root,
                                 env=job_env(KIND_BY_ID["containers:cleanup"], {}, self.settings.repo_root),
                                 capture_output=True, text=True, timeout=300, stdin=subprocess.DEVNULL, check=False)
        except (OSError, subprocess.SubprocessError) as exc:
            return [f"[console] could not check for leftover task containers ({type(exc).__name__}): "
                    "use Clean up leftover task containers on Control"]
        lines = [clean_line(x) for x in (out.stdout + out.stderr).splitlines() if clean_line(x)]
        return [mask_secrets(f"[console] {x}") for x in lines[-12:]] or ["[console] no leftover task containers"]

    def _release_lock(self) -> str:
        """After a paid job was stopped: release the spend lock if the command did not get to do it."""
        try:
            out = subprocess.run([PY, "scripts/budget_check.py", "--release", "--reason", "stopped from the console"],
                                 cwd=self.settings.repo_root, env=job_env(KIND_BY_ID["budget_check"], {}, self.settings.repo_root),
                                 capture_output=True, text=True, timeout=60, stdin=subprocess.DEVNULL, check=False)
            return f"[console] spend lock: {(out.stdout or out.stderr).strip()[:300] or 'nothing to release'}"
        except (OSError, subprocess.SubprocessError) as exc:
            return f"[console] could not release the spend lock ({type(exc).__name__}); release it from Control"

    def _record(self, job: Job) -> None:
        """Write the job's current state to ops.jobs. Best effort: a job is never lost from memory
        because the history row could not be written."""
        prefix = self.settings.audit_prefix
        row = [job.job_id, job.kind.id, job.kind.title, job.scope, json.dumps(job.params, sort_keys=True),
               json.dumps(display_argv(job.argv)), job.status, job.exit_code, job.started, job.ended,
               job.summary() if job.status != "running" else "", "\n".join(mask_line(x) for x in job.lines[-TAIL_LINES:]),
               job.actor or audit.ACTOR]
        with contextlib.suppress(db.ChUnavailable, db.ChQueryError):
            db.insert(prefix, f"{ch.Dbs(prefix).ops}.jobs", [row],
                      ["job_id", "kind", "title", "scope", "params", "argv", "status", "exit_code", "started", "ended",
                       "summary", "log_tail", "actor"])

    # ---------------------------------------------------------------------------- reattach

    def reattach(self) -> list[str]:
        """Pick up the jobs an earlier console process started (their state files). A job still running
        is followed again; one that ended meanwhile gets its outcome recorded. A job whose console is
        still alive (another server on this repository) is left to that console. Returns the job ids."""
        found: list[str] = []
        if not self.log_dir.is_dir():
            return found
        for path in sorted(self.log_dir.glob("*.json")):
            try:
                data = json.loads(path.read_text())
            except (OSError, ValueError):
                continue
            job_id = str(data.get("job_id", ""))
            kind = KIND_BY_ID.get(str(data.get("kind", "")))
            owner = data.get("owner_pid")
            if not re.fullmatch(r"[0-9a-f]{32}", job_id) or kind is None or job_id in self.jobs:
                continue
            if isinstance(owner, int) and owner != os.getpid() and _proc_alive(owner):
                continue  # its own console is still running and follows it
            started = _iso(data.get("started")) or datetime.now(UTC)
            job = Job(job_id, kind, dict(data.get("params") or {}), list(data.get("argv") or []), started,
                      scope=str(data.get("scope") or ""), actor=str(data.get("actor") or ""), reattached=True,
                      pid=data.get("pid") if isinstance(data.get("pid"), int) else None)
            job.stop_requested = _iso(data.get("stop_requested"))
            job.cancelled = job.stop_requested is not None
            with self._lock:
                self.jobs[job_id] = job
            self._save_state(job)  # this console owns it now
            found.append(job_id)
            if job.cancelled and _pid_alive(job.pid):
                threading.Thread(target=self._escalate, args=(job,), daemon=True, name=f"stop-{job_id[:8]}").start()
            threading.Thread(target=self._follow, args=(job,), daemon=True, name=f"job-{job_id[:8]}").start()
        return found

    # -------------------------------------------------------------------------------- stop

    def cancel(self, job_id: str) -> Job:
        """Stop a running job. The first request signals the whole process group (an interrupt for a
        graceful kind, so Inspect closes its sandboxes and run_set.py releases the spend lock; terminate
        otherwise). Asking again does not cut that short: the job is forced (terminate, then kill) only
        once its grace period is over, and the container clean-up runs after it ends either way."""
        job = self.jobs.get(job_id)
        if job is None:
            raise JobRefused("no such running job", status=404)
        if job.status == "running" and self._alive(job) and not job.cancelled:
            job.cancelled = True
            job.stop_requested = datetime.now(UTC)
            self._save_state(job)
            self._signal(job, signal.SIGINT if job.kind.graceful else signal.SIGTERM)
            threading.Thread(target=self._escalate, args=(job,), daemon=True, name=f"stop-{job.job_id[:8]}").start()
        return job

    @staticmethod
    def _signal(job: Job, sig: int) -> None:
        if job.pid:
            with contextlib.suppress(ProcessLookupError, PermissionError):
                os.killpg(job.pid, sig)
                return
        if job.proc is not None:
            with contextlib.suppress(OSError):
                job.proc.send_signal(sig)

    def _escalate(self, job: Job) -> None:
        """Interrupt -> terminate -> kill, each after its grace period (counted from the stop request),
        until every process of the job is gone."""
        requested = job.stop_requested or datetime.now(UTC)
        steps = ([(GRACE_INT_S, signal.SIGTERM)] if job.kind.graceful else []) + [(GRACE_TERM_S, signal.SIGKILL)]
        deadline = requested.timestamp()
        for grace, sig in steps:
            deadline += grace
            while self._alive(job) and time.time() < deadline:
                time.sleep(0.1)
            if not self._alive(job):
                return
            self._signal(job, sig)

    # ----------------------------------------------------------------------------- history

    def history(self, limit: int = 50) -> list[dict[str, Any]]:
        prefix = self.settings.audit_prefix
        rows = db.query(prefix, f"""SELECT toString(job_id) AS job_id, kind, title, scope, params, argv, status, exit_code,
            started, ended, summary FROM {ch.Dbs(prefix).ops}.jobs FINAL ORDER BY started DESC LIMIT {{n:UInt32}}""", {"n": limit})
        live = {j.job_id: j for j in self.jobs.values()}
        out = []
        for row in rows:
            job_id = row["job_id"].replace("-", "")
            if job_id in live:
                out.append(live.pop(job_id).as_dict())
                continue
            row["job_id"] = job_id
            row["params"] = withhold_seed(json.loads(row["params"] or "{}"))
            row["argv"] = withhold_argv(json.loads(row["argv"] or "[]"))
            row["summary"] = mask_line(row.get("summary") or "")
            if row["status"] == "running":
                row["status"] = "interrupted"  # the console restarted while it ran and could not pick it up again
            elif row["status"] == "cancelled":
                row["status"] = "stopped"  # the older name for the same thing
            row["live"] = False
            row["group"] = KIND_BY_ID[row["kind"]].group if row["kind"] in KIND_BY_ID else ""
            out.append(row)
        out = [j.as_dict() for j in live.values()] + out
        out.sort(key=lambda j: j["started"] or "", reverse=True)
        return out[:limit]

    def last(self, kinds: tuple[str, ...], dataset: str | None = None) -> dict[str, Any] | None:
        """The most recent finished job among `kinds` (from memory, else from ops.jobs).

        With `dataset`, only jobs that ran against that dataset count (a leakage run on the demo
        dataset says nothing about the live one). The output is guarded like every job response
        (`guarded`, without an acknowledgement): only a pytest count line survives a withhold.
        """
        finished = sorted((j for j in self.jobs.values() if j.kind.id in kinds and j.status != "running"
                           and (dataset is None or j.params.get("dataset", "live") == dataset)),
                          key=lambda j: j.started, reverse=True)
        if finished:
            return guarded(self.settings, finished[0].as_dict(), False, "jobs:last")
        prefix = self.settings.audit_prefix
        where = "" if dataset is None else \
            " AND if(JSONExtractString(params, 'dataset') = '', 'live', JSONExtractString(params, 'dataset')) = {d:String}"
        rows = db.query(prefix, f"""SELECT toString(job_id) AS job_id, kind, title, scope, params, status, exit_code, started,
            ended, summary FROM {ch.Dbs(prefix).ops}.jobs FINAL WHERE kind IN {{k:Array(String)}} AND status != 'running'{where}
            ORDER BY started DESC LIMIT 1""", {"k": list(kinds), "d": dataset or ""})
        if not rows:
            return None
        rows[0]["job_id"] = rows[0]["job_id"].replace("-", "")
        rows[0]["params"] = withhold_seed(json.loads(rows[0]["params"] or "{}"))
        rows[0]["summary"] = mask_line(rows[0].get("summary") or "")
        # Callers (status bar, Integrity) show the summary: a pytest count line survives a withhold.
        return guarded(self.settings, rows[0], False, "jobs:last")

    def stored_log(self, job_id: str) -> list[str] | None:
        if not re.fullmatch(r"[0-9a-f]{32}", job_id):
            return None
        path = self.log_dir / f"{job_id}.log"
        if not path.is_file():
            return None
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()[1:]
        if len(lines) > MAX_LINES:
            lines = [*lines[:HEAD_LINES], gap_line(len(lines) - MAX_LINES, job_id), *lines[-(MAX_LINES - HEAD_LINES):]]
        return [mask_line(line) for line in lines]


def launch_info(settings: ConsoleSettings, run_set: str, prefix: str) -> dict[str, Any]:
    """For a run set: the budget check (report only, no lock) and the equivalent terminal command.
    The launch itself is the `launch` kind, started from the Control page."""
    available = sorted(p.stem for p in (settings.configs / "runs").glob("*.yaml"))
    if run_set not in available:
        raise JobRefused(f"{run_set!r} is not a run set", status=404)
    from scripts import budget_check

    path = f"configs/runs/{run_set}.yaml"
    is_rung = run_set.startswith("v2-")
    gate = settings.gates / f"{run_set.split('-', 1)[0]}.md"
    out: dict[str, Any] = {
        "run_set": path,
        "command": (f"make rung N={run_set.split('-r', 1)[1]}" if is_rung and "-r" in run_set else
                    "make shake" if run_set == "v1" else f"uv run python scripts/run_set.py {path}"),
        "check_command": f"uv run python scripts/budget_check.py --run-set {path}" + (" --require-approval" if is_rung else ""),
        "paid": True,
        "note": "Launch it from Control, or type the command in a terminal. Either way the launch runs the budget check "
                "again and takes the spend lock for this run set.",
    }
    try:
        result = budget_check.check_run_set(path, prefix=prefix or "", require_approval=is_rung, take_lock=False,
                                            gate_text=gate.read_text() if gate.exists() else None)
        out["check"] = check_result_dict(result)
    except budget_check.BudgetUnknown as exc:
        out["check"] = None
        out["check_error"] = f"BUDGET CHECK FAILED CLOSED: {exc}"
    return out


def check_result_dict(result: Any) -> dict[str, Any]:
    """A scripts.budget_check.CheckResult as JSON. Every number is the script's own."""
    est = result.estimate
    return {
        "version": result.version, "pooled_versions": list(result.spent.versions),
        "spent_usd": result.spent.total, "spent_runs_usd": result.spent.runs_usd, "spent_funnel_usd": result.spent.funnel_usd,
        "spent_runs": result.spent.n_runs,
        "estimate_usd": est.base, "estimate_with_margin_usd": est.with_margin, "margin": est.margin, "planned_runs": est.runs,
        "models": [{"model": m.model_key, "runs": m.runs, "per_run_usd": m.per_run, "usd": m.total, "source": m.source}
                   for m in est.models],
        "ceiling_usd": result.ceiling, "projected_usd": result.projected, "within_budget": result.within_budget,
        "over_by_usd": max(0.0, result.projected - result.ceiling),
        "approval_problem": result.approval_problem, "lock_problem": result.lock_problem, "exit_code": result.exit_code,
        "lines": result.lines(),
    }
