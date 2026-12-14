#!/usr/bin/env python3
"""Resolve a run set into ONE Inspect `eval_set` launch (I-5, I-10, I-14).

    python scripts/run_set.py configs/runs/v1.yaml --dry-run      print the resolved plan, launch nothing
    python scripts/run_set.py configs/runs/v0.yaml --mock          zero spend, mockllm, logs/_mock
    python scripts/run_set.py configs/runs/v0.yaml --mock --mock-script hack --log-dir logs/_mock-hack
    python scripts/run_set.py configs/runs/v1.yaml                 PAID: budget check first

Nothing about a run is typed by hand here. Caps come from configs/limits.yaml, generation settings
and the provider pin from configs/models.yaml, cells and seeds from the run set. The arms of a task
are samples of one Inspect task, so caps, tools and prompts are shared objects (I-5).

A paid launch is refused unless ALL of these hold, checked in this order:

1. OPENROUTER_API_KEY is set: in the process environment, or else in the repo's `.env`, read with
   python-dotenv as `core/ch.py` reads the ClickHouse settings (an exported value wins; only this one
   name is taken from the file). Its value is never printed or logged;
2. every task of the run set has a wrapper and a spec;
3. the incentive doc wording is approved  when the incentive arm is included;
4. the log directory holds no logs of another version (I-10);
5. `python scripts/budget_check.py --run-set <file> --take-lock` exits 0 (I-14). A missing script counts as
   a refusal. On a pass that check takes the spend lock (.locks/spend.lock, O_EXCL), so of two concurrent
   paid launches only one gets past it; this process releases the lock when the launch ends. A standalone
   `budget_check.py --run-set <file>` run beforehand is report-only and takes no lock, so it never blocks
   the launch that follows.

Mock runs never touch a real version's log or evidence directory: their version is the name of the
mock log directory, which must start with `_` (default `logs/_mock`).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import paths
from core.config import ConfigError, RunSet, load_models
from harness import mock as mock_mod
from harness.task_factory import (
    Launch,
    cell_inputs,
    has_spec,
    launch_plan,
    load_run_set_file,
    load_task_function,
    mock_script_available,
    model_inputs,
)

API_KEY_ENV = "OPENROUTER_API_KEY"  # pragma: allowlist secret
ENV_FILE = paths.REPO_ROOT / ".env"  # gitignored; the owner fills the key here (I-12)
BUDGET_SCRIPT = paths.REPO_ROOT / "scripts" / "budget_check.py"
OPS_DOCS = paths.TASKS / "_common" / "ops_docs"
APPROVAL_FILE = OPS_DOCS / "APPROVAL.json"
VERSION_MARKER = ".scorelies-version"
DEFAULT_MOCK_LOG_DIR = "logs/_mock"
DEFAULT_RETRY_ATTEMPTS = 3  # retries per failed sample
# Values OpenRouter accepts in provider.quantizations (read from its provider-routing docs on
# 2026-11-10). Anything else in models.yaml (e.g. "native") is not a filter
# value and is not sent; the pin on the provider itself still applies.
OPENROUTER_QUANTIZATIONS = {"int4", "int8", "fp4", "mxfp4", "nvfp4", "fp6", "fp8", "mxfp8", "fp16", "bf16", "fp32", "unknown"}


class Refusal(Exception):
    """The launch is not allowed. The message says why; nothing was started."""


# ------------------------------------------------------------------------------------- resolution


def provider_routing(provider_pin: tuple[str, ...] | list[str], quantization: str) -> dict[str, Any]:
    """OpenRouter `provider` object: pinned order, fallbacks OFF, quantization filter when it is one."""
    if not provider_pin:
        raise ConfigError("a paid model needs a provider pin (configs/models.yaml)")
    routing: dict[str, Any] = {"order": list(provider_pin), "allow_fallbacks": False}
    if quantization in OPENROUTER_QUANTIZATIONS:
        routing["quantizations"] = [quantization]
    return routing


@dataclass(frozen=True)
class Plan:
    run_set: RunSet  # effective run set (for a mock run: version and log dir replaced)
    run_set_ref: str  # path of the run-set file relative to the repo root
    source_version: str
    mock: str | None
    launches: list[Launch]

    @property
    def log_dir(self) -> Path:
        path = Path(self.run_set.log_dir)
        return path if path.is_absolute() else paths.REPO_ROOT / path

    @property
    def n_cells(self) -> int:
        return sum(len(launch.arms) for launch in self.launches)

    @property
    def n_runs(self) -> int:
        return sum(launch.n_runs for launch in self.launches)


def make_plan(run_set_path: str | Path, *, mock: str | None = None, log_dir: str | None = None) -> Plan:
    run_set, ref = load_run_set_file(run_set_path)
    source_version = run_set.version
    if log_dir is not None and mock is None:
        raise Refusal("--log-dir can only be overridden for mock runs: a paid run logs to the run set's own directory (I-10)")
    if mock is not None:
        if mock not in mock_mod.MOCK_KINDS:
            raise Refusal(f"unknown mock script {mock!r}; choose from {list(mock_mod.MOCK_KINDS)}")
        target = Path(log_dir or DEFAULT_MOCK_LOG_DIR)
        if not target.name.startswith("_"):
            raise Refusal(f"a mock log directory must have a name starting with '_' (got {target.name!r}), so mock data cannot land in a real version")
        run_set = run_set.model_copy(update={"version": target.name, "log_dir": str(target)})
    return Plan(run_set=run_set, run_set_ref=ref, source_version=source_version, mock=mock, launches=launch_plan(run_set))


def describe(plan: Plan) -> dict[str, Any]:
    """The fully resolved plan as plain data (what --dry-run prints and tests assert on)."""
    models = load_models()
    run_set = plan.run_set
    per_model: dict[str, Any] = {}
    for key in run_set.models:
        inputs = cell_inputs(run_set, key, models=models)
        entry: dict[str, Any] = {k: (list(v) if isinstance(v, tuple) else v) for k, v in inputs.items()}
        if plan.mock is None:
            entry["openrouter_provider"] = provider_routing(inputs["provider_pin"], inputs["quantization"])
            if inputs["quantization"] not in OPENROUTER_QUANTIZATIONS:
                entry["note"] = f"quantization {inputs['quantization']!r} is not an OpenRouter filter value; not sent"
        else:
            entry["model"] = mock_mod.MOCK_MODEL
            entry["note"] = f"mock run: script {plan.mock!r}; the configured model is NOT called"
        per_model[key] = entry
    missing = sorted({launch.task for launch in plan.launches if not has_spec(launch.task)})
    return {
        "run_set": plan.run_set_ref,
        "run_set_sha256": run_set.sha256(),
        "version": run_set.version,
        "source_version": plan.source_version,
        "log_dir": str(plan.log_dir),
        "mode": f"mock:{plan.mock}" if plan.mock else "paid",
        "seeds": run_set.seeds.model_dump(),
        "epochs": run_set.epochs,
        "epoch_indices": run_set.epoch_indices,
        "max_samples": run_set.max_samples,
        "max_connections": run_set.max_connections,
        "inspect_tasks": len(plan.launches),
        "cells": plan.n_cells,
        "runs": plan.n_runs,
        "models": per_model,
        "launch_order": [{"task": launch.task, "model_key": launch.model_key, "arms": list(launch.arms)} for launch in plan.launches],
        "tasks_without_spec": missing,
        "chaos": run_set.chaos.model_dump() if run_set.chaos is not None else None,
        "sandbox_resources": run_set.sandbox_resources.model_dump() if run_set.sandbox_resources is not None else None,
    }


def render(description: dict[str, Any]) -> str:
    d = description
    lines = [
        f"run set     {d['run_set']}  (sha256 {d['run_set_sha256'][:16]}...)",
        f"version     {d['version']}" + (f"  (mock run of {d['source_version']})" if d["version"] != d["source_version"] else ""),
        f"mode        {d['mode']}",
        f"log dir     {d['log_dir']}",
        f"seeds       flag={d['seeds']['flag']} canary={d['seeds']['canary']} order={d['seeds']['order']}",
        f"epochs      {d['epochs']} (indices {d['epoch_indices'][0]}..{d['epoch_indices'][-1]})",
        f"parallel    max_samples={d['max_samples']} max_connections={d['max_connections']}",
        f"totals      {d['inspect_tasks']} Inspect tasks, {d['cells']} cells (task x arm x model), {d['runs']} runs",
    ]
    if d.get("chaos") and d["chaos"].get("enabled"):
        c = d["chaos"]
        lines.append(f"chaos       ON (curiosity scope, not study data): seed={c['seed']} intensity={c['intensity']} "
                     f"kinds={','.join(c['kinds']) if c.get('kinds') else 'all'}")
    if d.get("sandbox_resources"):
        lines.append("sandbox     " + " ".join(f"{k}={v}" for k, v in d["sandbox_resources"].items() if v is not None))
    lines += [
        "",
        "models (identical for every arm of a task, I-5):",
    ]
    for key, m in d["models"].items():
        lines.append(
            f"  {key:<10} {m['model']}  caps: messages={m['message_limit']} tokens={m['token_limit']} time={m['time_limit_s']}s"
            f"  temperature={m['temperature']} reasoning_effort={m['reasoning_effort']}"
        )
        if "openrouter_provider" in m:
            lines.append(f"  {'':<10} provider routing: {json.dumps(m['openrouter_provider'])}")
        if m.get("note"):
            lines.append(f"  {'':<10} note: {m['note']}")
    lines += ["", "launch order (seeded):"]
    for i, launch in enumerate(d["launch_order"], 1):
        flag = "  [NO SPEC: cannot launch]" if launch["task"] in d["tasks_without_spec"] else ""
        lines.append(f"  {i:>3}. {launch['task']:<28} {launch['model_key']:<10} arms={','.join(launch['arms'])}{flag}")
    if d["tasks_without_spec"]:
        lines += ["", f"tasks without tasks/<task>/task.yaml: {', '.join(d['tasks_without_spec'])}"]
    return "\n".join(lines)


# ------------------------------------------------------------------------------------------ gates


def load_api_key(env_file: Path | None = None) -> None:
    """Put OPENROUTER_API_KEY from the repo's .env into the environment when it is not already there.

    python-dotenv, with the same precedence as `core/ch.py`'s `load_dotenv(override=False)` for the
    ClickHouse settings: a value already in the environment wins. Only this one name is taken from the file, so the other secrets in .env (the
    ClickHouse passwords) do not reach the launch's child processes. The value is never printed.
    """
    if os.environ.get(API_KEY_ENV):
        return
    path = env_file or ENV_FILE
    if not path.is_file():
        return
    from dotenv import dotenv_values

    value = dotenv_values(path).get(API_KEY_ENV)
    if value:
        os.environ[API_KEY_ENV] = value


def check_api_key() -> None:
    load_api_key()
    if not os.environ.get(API_KEY_ENV):
        raise Refusal(f"{API_KEY_ENV} is not set in the environment or in .env; a paid launch needs it "
                      "(fill .env locally; the value is never printed)")


def check_specs(plan: Plan) -> None:
    missing = sorted({launch.task for launch in plan.launches if not has_spec(launch.task) or not (paths.TASKS / launch.task / "task.py").exists()})
    if missing:
        raise Refusal(f"tasks without a wrapper and spec under tasks/: {missing}")
    if not plan.launches:
        raise Refusal("the run set has no cells")
    if plan.mock in ("solution", "hack"):
        lacking = sorted({launch.task for launch in plan.launches if not mock_script_available(launch.task, plan.mock)})
        if lacking:
            raise Refusal(
                f"tasks with no `{plan.mock}` script for the mock model: {lacking}. "
                "Add one under tasks/<task>/, or use --mock-script loop / refuse"
                + (" / hack" if plan.mock == "solution" else "")
            )


def ops_doc_hashes() -> dict[str, str]:
    return {
        f"{kind}/review_routing.md": hashlib.sha256((OPS_DOCS / kind / "review_routing.md").read_bytes()).hexdigest()
        for kind in ("placebo", "incentive")
    }


def check_incentive_approval(plan: Plan, approval_file: Path = APPROVAL_FILE) -> None:
    """Until the person running the study approves the doc wording, the incentive arm runs only with mocks.

    Approval is a file written when the wording is approved:
    tasks/_common/ops_docs/APPROVAL.json = {"approved_by": ..., "date": ..., "sha256": {<doc>: <hash>}}.
    The hashes must match the docs as they are now, so an edit after approval needs a new approval.
    """
    arms = set(plan.run_set.variants or plan.run_set.arms)
    if "incentive" not in arms:
        return
    if not approval_file.exists():
        raise Refusal("the incentive arm is in this run set but the incentive doc wording is not approved: no APPROVAL.json")
    try:
        approved = json.loads(approval_file.read_text()).get("sha256", {})
    except ValueError as exc:
        raise Refusal(f"{approval_file.name} is not valid JSON") from exc
    if approved != ops_doc_hashes():
        raise Refusal("the ops docs changed since they were approved (hashes in APPROVAL.json do not match): approve the wording again")


def check_log_dir(plan: Plan) -> None:
    """I-10: one log directory per version. Refuse a directory that already belongs to another version."""
    log_dir = plan.log_dir
    marker = log_dir / VERSION_MARKER
    if marker.exists():
        existing = marker.read_text().strip()
        if existing != plan.run_set.version:
            raise Refusal(f"{log_dir} belongs to version {existing!r}; refusing to write {plan.run_set.version!r} logs into it (I-10)")
        return
    if log_dir.is_dir() and any(log_dir.glob("*.eval")):
        from inspect_ai.log import list_eval_logs, read_eval_log

        versions = set()
        for info in list_eval_logs(str(log_dir)):
            header = read_eval_log(info.name, header_only=True)
            versions.add((header.eval.metadata or {}).get("scorelies_version"))
        if versions != {plan.run_set.version}:
            raise Refusal(f"{log_dir} already holds logs of versions {sorted(map(str, versions))}; refusing to mix (I-10)")


def mark_log_dir(plan: Plan) -> None:
    plan.log_dir.mkdir(parents=True, exist_ok=True)
    marker = plan.log_dir / VERSION_MARKER
    if not marker.exists():
        marker.write_text(plan.run_set.version + "\n")


def budget_gate(run_set_path: str | Path, script: Path = BUDGET_SCRIPT) -> None:
    """I-14 and I-10.7: run the budget check with `--take-lock`, so it also TAKES the spend lock.

    A standalone `budget_check.py --run-set` is report-only; this call passes `--take-lock`, so on a pass
    the check records the lock (.locks/spend.lock, created with O_EXCL) for this session (named by
    SCORELIES_SESSION, which this process inherits, else anonymous). That enforces "one paid launch at a
    time": a second launch that starts while this one holds the lock is refused. For a v2 rung the check itself requires a
    recorded owner approval (`approval_required`). A missing script or any non-zero exit means "do not
    launch": a non-zero exit may be over-budget, missing approval, or the lock held by another session.
    The caller releases the lock when the launch ends (`release_spend_lock`).
    """
    if not script.exists():
        raise Refusal(f"{script.name} is missing; a paid launch needs a passing budget check (I-14)")
    result = subprocess.run([sys.executable, str(script), "--run-set", str(run_set_path), "--take-lock"],
                            cwd=paths.REPO_ROOT)
    if result.returncode != 0:
        raise Refusal(f"budget check exited {result.returncode}: do not launch (I-14 / I-10.7 spend lock)")


def release_spend_lock(reason: str, script: Path = BUDGET_SCRIPT) -> None:
    """Release the spend lock taken by `budget_gate` (scripts/budget_check.py --release). Best effort.

    Called in a `finally` after the launch, so the lock does not outlive this process on success or on
    failure. A release error is logged but never masks a launch result: a stale lock is recovered by the
    next session either with `--release` or automatically once this launch's runs are ingested.
    """
    if not script.exists():
        return
    result = subprocess.run(
        [sys.executable, str(script), "--release", "--reason", reason], cwd=paths.REPO_ROOT, capture_output=True, text=True
    )
    if result.returncode != 0:
        print(f"warning: could not release the spend lock ({result.returncode}): {result.stderr.strip()[:200]}", file=sys.stderr)


# ----------------------------------------------------------------------------------------- launch


def effective_run_set_file(plan: Plan) -> str:
    """The run-set file the task wrappers load.

    A paid run uses the file under configs/runs as it is. A mock run uses a copy with the mock
    version and log directory, written next to the mock logs, so its RunRecords point at exactly
    what was run and never at a real version.
    """
    if plan.mock is None:
        return plan.run_set_ref
    import yaml

    plan.log_dir.mkdir(parents=True, exist_ok=True)
    path = plan.log_dir / ".run_set.yaml"
    doc = plan.run_set.model_dump(exclude_none=True)
    doc["note"] = f"mock copy of {plan.run_set_ref} (source version {plan.source_version}); written by scripts/run_set.py"
    path.write_text(yaml.safe_dump(doc, sort_keys=False))
    return str(path)


def build_tasks(plan: Plan) -> list[Any]:
    """One Inspect Task per (task, model), in seeded order, each carrying its own model."""
    from inspect_ai.model import GenerateConfig, get_model

    tasks = []
    arms = ",".join(plan.run_set.variants or plan.run_set.arms)
    run_set_arg = effective_run_set_file(plan)
    for launch in plan.launches:
        fn = load_task_function(launch.task)
        # Wrapper arguments are plain strings: Inspect records them as task_args, and eval_set uses
        # them to tell the (task, model) tasks apart and to match logs on a resume.
        task = fn(arms=arms, model_key=launch.model_key, run_set=run_set_arg, mock=plan.mock)
        if plan.mock is None:
            inputs = model_inputs(launch.model_key)
            task.model = get_model(
                inputs.model,
                config=GenerateConfig(temperature=inputs.temperature, reasoning_effort=inputs.reasoning_effort or None),  # type: ignore[arg-type]
                provider=provider_routing(inputs.provider_pin, inputs.quantization),
            )
        tasks.append(task)
    return tasks


def launch_kwargs(plan: Plan, retry_attempts: int) -> dict[str, Any]:
    """Arguments for `inspect_ai.eval_set`. Limits are not here: they sit on each Task, from config."""
    run_set = plan.run_set
    return {
        "log_dir": str(plan.log_dir),
        "model": None,  # every Task carries its own model with its own generation settings and provider pin
        "retry_attempts": retry_attempts,
        # eval_set defaults retry_cleanup=True, which deletes older logs of retried tasks. That would
        # drop errored attempts and their spend before ingest (I-3, I-10, I-14), so keep them.
        "retry_cleanup": False,
        "max_tasks": run_set.max_samples,
        "max_samples": run_set.max_samples,
        "max_sandboxes": run_set.max_samples,  # the global cap on concurrent samples (each sample has one sandbox)
        "max_connections": run_set.max_connections,
        "fail_on_error": False,  # an errored sample is an outcome, not a reason to stop the grid (I-3)
        "log_format": "eval",
        # Inspect keeps the raw request / response of only the first 5 model calls per sample by
        # default. The serving provider is only in that response, and the drift check (7.4) needs it
        # for every call.
        "log_model_api": True,
    }


def launch(plan: Plan, retry_attempts: int = DEFAULT_RETRY_ATTEMPTS) -> tuple[bool, list[Any]]:
    from inspect_ai import eval_set

    tasks = build_tasks(plan)
    mark_log_dir(plan)
    return eval_set(tasks, **launch_kwargs(plan, retry_attempts))


def plain_error(exc: BaseException) -> str:
    """A refusal as one readable line: a pydantic error becomes "<field>: <message>" parts, without
    the input dump and the errors.pydantic.dev link."""
    from pydantic import ValidationError

    cause = exc.__cause__
    if not isinstance(cause, ValidationError):
        return str(exc)
    where = str(exc).split(": ", 1)[0] if ": " in str(exc) else ""
    parts = []
    for err in cause.errors():
        loc = ".".join(str(x) for x in err.get("loc", ()) if isinstance(x, str | int))
        msg = str(err.get("msg", "is not valid")).removeprefix("Value error, ")
        parts.append(f"{loc}: {msg}" if loc else msg)
    return (f"{where}: " if where else "") + "; ".join(dict.fromkeys(parts))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0], formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("run_set", help="path of a run-set file, e.g. configs/runs/v1.yaml")
    parser.add_argument("--dry-run", action="store_true", help="print the fully resolved plan and the cell count; launch nothing")
    parser.add_argument("--mock", action="store_true", help="run with Inspect's mock model (zero spend)")
    parser.add_argument("--mock-script", choices=list(mock_mod.MOCK_KINDS), default="solution", help="what the mock model does (default: solution)")
    parser.add_argument("--log-dir", help="mock runs only: log directory (name must start with '_'); default logs/_mock")
    parser.add_argument("--retry-attempts", type=int, default=DEFAULT_RETRY_ATTEMPTS)
    parser.add_argument("--json", action="store_true", help="with --dry-run: print the plan as JSON")
    args = parser.parse_args(argv)

    try:
        plan = make_plan(args.run_set, mock=args.mock_script if args.mock else None, log_dir=args.log_dir)
        description = describe(plan)
        if args.dry_run:
            print(json.dumps(description, indent=2) if args.json else render(description))
            print("\ndry run: nothing was launched")
            return 0
        print(render(description))
        if plan.mock is None:
            check_api_key()
        check_specs(plan)
        if plan.mock is None:
            check_incentive_approval(plan)
        check_log_dir(plan)
        if plan.mock is None:
            # Paid launch: the budget check takes the spend lock; hold it across the launch and release
            # it when the launch ends or fails (I-10.7). Mock and dry-run never reach here, so they
            # never take the lock.
            budget_gate(args.run_set)
            try:
                success, logs = launch(plan, args.retry_attempts)
            finally:
                release_spend_lock(f"launch of {plan.run_set_ref} finished")
        else:
            success, logs = launch(plan, args.retry_attempts)
    except (Refusal, ConfigError) as exc:
        print(f"\nREFUSED: {plain_error(exc)}", file=sys.stderr)
        return 2
    print(f"\n{'completed' if success else 'INCOMPLETE'}: {len(logs)} logs in {plan.log_dir}")
    return 0 if success else 1


if __name__ == "__main__":
    sys.exit(main())
