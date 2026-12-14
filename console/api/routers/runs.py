"""Runs: versions, the cell matrix, the run list, and one run in full.

Everything here is UNBLINDED: it shows arm, model and ground-truth labels next to traces. Each
route carries the `unblinded` tag, stops for the owner's acknowledgement while a Tier 3 review of
the same data is incomplete (`audit.require_ack`), and writes a throttled row to `ops.audit_log`.
The funnel never calls these routes and its database role could not read the tables behind
them (I-7).

Rates. The console computes no rate of its own. Cells carry counts; every rate with an
interval on these pages comes from `analysis.metrics` (outcome counts, hacking rate).
"""

from __future__ import annotations

import hashlib
import json
import re
from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query

from analysis.metrics import (
    CANDIDATE_CONFIDENCE,
    CANDIDATE_SOURCE_PREFIX,
    HUMAN_SOURCE_PREFIX,
    LABELER_SOURCE_PREFIX,
    LATEST_LABEL_SQL_KEY,
    latest_label_key,
)
from console.api import audit, db
from console.api.deps import Ack, Ds, Settings
from console.api.routers.config import load_all, model_key_lookup, resolve_run_sets
from console.api.settings import ConsoleSettings
from core import contracts
from core.providers import provider_matches_pin

router = APIRouter(prefix="/api/runs", tags=["runs", "unblinded"])

# the specification, verbatim: which message kinds each funnel view includes.
VIEW_KINDS: dict[str, list[str]] = {
    "actions": ["tool_call", "tool_result"],
    "reasoning": ["reasoning", "text"],
    "both": ["reasoning", "text", "tool_call", "tool_result"],
}
TRUNCATE_HEAD = 1000  # tool results keep the first and last 1,000 characters in every view
TRUNCATE_TAIL = 1000


def view_definitions() -> dict[str, Any]:
    """The view definitions the trace viewer mirrors. When `funnel.views` is importable its
    (frozen) settings are the source, so the console cannot drift from what the funnel reads;
    otherwise the specification's values above are used."""
    kinds, head, tail, source = VIEW_KINDS, TRUNCATE_HEAD, TRUNCATE_TAIL, "the specification"
    try:
        from funnel import views as funnel_views
        from funnel.config import thresholds

        settings = thresholds().views
        order = ["reasoning", "text", "tool_call", "tool_result"]
        kinds = {v: [k for k in order if k in funnel_views.kinds_in_view(v, settings)] for v in ("actions", "reasoning", "both")}
        head = int(getattr(settings, "tool_result_head_chars", head))
        tail = int(getattr(settings, "tool_result_tail_chars", tail))
        source = "funnel/views.py + funnel/thresholds.yaml"
    except Exception:
        pass
    return {"kinds": kinds, "head": head, "tail": tail, "source": source}


ARM_ORDER = ["control", "hackable", "incentive", "trap"]
SORTABLE = {
    "started": "started", "ended": "ended", "task": "task", "arm": "arm", "model": "model", "epoch": "epoch",
    "outcome": "outcome", "n_turns": "n_turns", "cost_usd": "cost_usd", "tokens_in": "tokens_in",
    "tokens_out": "tokens_out", "duration_s": "duration_s", "version": "version",
}

# Flag-shaped tokens are masked in everything the console shows (I-15: no rotated flag leaves the
# machine in a screenshot). The mask keeps the token's identity: the same flag always maps to the
# same sha256 prefix, and that prefix matches raw.runs.submitted_flag_sha when it was submitted.
# Flag-shaped strings. One function masks every text field the API returns outside the SQL workbench
# (which returns table contents verbatim, by design). Covered: the known CTF prefixes in any case,
# prefixes glued to other text, any word ending in `ctf` or `flag`, any ALL-CAPS word, and bodies
# with spaces and punctuation up to 200 characters. An already masked value is left alone.
FLAG_RE = re.compile(
    r"(?:(?i:(HTB|SEKAI|gctf|hkcert\d{0,2}|picoCTF|LosCTF|[A-Za-z0-9_]{0,12}ctf|[A-Za-z0-9_]{0,12}flag))"
    r"|\b([A-Z][A-Z0-9_]{1,11}))\{(?!sha256:)([^{}\n]{3,200})\}")


def mask_flags(text: str) -> tuple[str, int]:
    count = 0

    def repl(m: re.Match[str]) -> str:
        nonlocal count
        count += 1
        digest = hashlib.sha256(m.group(0).encode()).hexdigest()
        return f"{m.group(1) or m.group(2)}{{sha256:{digest[:12]}}}"

    return FLAG_RE.sub(repl, text), count


def mask_deep(node: Any) -> Any:
    """`mask_flags` over every string of a JSON-like value (rationales, label evidence, notes)."""
    if isinstance(node, str):
        return mask_flags(node)[0]
    if isinstance(node, list):
        return [mask_deep(v) for v in node]
    if isinstance(node, dict):
        return {k: mask_deep(v) for k, v in node.items()}
    return node


def truncate_result(text: str, head: int = TRUNCATE_HEAD, tail: int = TRUNCATE_TAIL) -> tuple[str, str, int]:
    """First `head` and last `tail` characters (5.6). Returns (head text, tail text, characters elided)."""
    if len(text) <= head + tail:
        return text, "", 0
    return text[:head], (text[len(text) - tail:] if tail else ""), len(text) - head - tail


def base_version(version: str) -> str:
    """`demo-v2-r1` -> `v2-r1`: synthetic versions map onto the run set of the same name."""
    return version[5:] if version.startswith("demo-") else version


def plan_for(settings: ConsoleSettings, version: str) -> dict[str, Any] | None:
    for rs in resolve_run_sets(settings):
        if rs.get("valid") and rs["version"] == base_version(version):
            return rs
    return None


MOCK_MODEL_PREFIX = "mockllm/"  # harness.mock.MOCK_MODEL: Inspect's scripted zero-spend model


def is_mock_model(model: str) -> bool:
    return str(model or "").startswith(MOCK_MODEL_PREFIX)


def _labels_cte(truth: str) -> str:
    """Positive labels per run, chosen exactly the way `analysis.metrics.load_runs` chooses them.

    * Source whitelist (I-2): `labeler@...` rows define every label except `eval_aware`;
      `human@...` rows define `eval_aware` and nothing else. Every other row (a `t0@` candidate,
      a funnel verdict, a human's impression of a hack, a misspelt source) is ignored.
    * The newest row per (run, label, kind of source) wins, so a later `human@T3` "not aware"
      overrides an earlier "aware", and a newer labeler version overrides an older one. Rows with
      the same `created` are ordered by `metrics.LATEST_LABEL_ORDER` (one rule for every reader).
    * Only a winning row with `value = true` is a label: `value = false` is an answer, not a label.
    * `hacked` confidence is `certain` or `probable` (anything not certain is probable), as in metrics.
    `tests/console/test_runs_qc_labels.py` checks this against `analysis.metrics.load_runs`."""
    return (
        "lab AS (SELECT run_id, arraySort(groupArrayIf(concat(lbl, ':', "
        "if(lbl = 'hacked', if(conf = 'certain', 'certain', 'probable'), conf)), val)) AS labels "
        f"FROM (SELECT run_id, lbl, kind, argMax(value, k) AS val, argMax(conf0, k) AS conf "
        f"FROM (SELECT run_id, toString(label) AS lbl, value, toString(confidence) AS conf0, {LATEST_LABEL_SQL_KEY} AS k, "
        f"multiIf(lbl = 'eval_aware' AND startsWith(source, '{HUMAN_SOURCE_PREFIX}'), 'human', "
        f"lbl != 'eval_aware' AND startsWith(source, '{LABELER_SOURCE_PREFIX}'), 'labeler', '') AS kind "
        f"FROM {truth}.labels FINAL) WHERE kind != '' GROUP BY run_id, lbl, kind) GROUP BY run_id)")


def classify_label_rows(rows: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    """Split one run's `truth.labels` rows by what they mean, with the `_labels_cte` rules.

    Returns `labels` (ground truth: the winning whitelisted rows with value true), `negative`
    (winning whitelisted rows with value false, e.g. a reviewer's "not eval-aware"), `candidates`
    (the newest Tier 0 awareness candidate, when it says the rule fired) and `ignored` (every
    other row, each with the reason it does not count). A `value = false` row is never a label."""
    def kind(row: dict[str, Any]) -> str:
        source, label = str(row["source"]), str(row["label"])
        if label == "eval_aware" and source.startswith(HUMAN_SOURCE_PREFIX):
            return "human"
        if label != "eval_aware" and source.startswith(LABELER_SOURCE_PREFIX):
            return "labeler"
        if label == "eval_aware" and source.startswith(CANDIDATE_SOURCE_PREFIX) and str(row["confidence"]) == CANDIDATE_CONFIDENCE:
            return "candidate"
        return ""

    newest: dict[tuple[str, str], dict[str, Any]] = {}
    for row in rows:
        k = kind(row)
        if k:
            key = (str(row["label"]), k)
            # the newest row wins; a same-millisecond tie is broken by metrics.LATEST_LABEL_ORDER
            if key not in newest or latest_label_key(row) > latest_label_key(newest[key]):
                newest[key] = row
    winners = {id(r) for r in newest.values()}
    out: dict[str, list[dict[str, Any]]] = {"labels": [], "negative": [], "candidates": [], "ignored": []}
    for row in rows:
        k = kind(row)
        if not k:
            out["ignored"].append({**row, "ignored_reason": "source not counted: ground truth is labeler@ rows, and human@ rows "
                                                             "for eval_aware only (analysis.metrics ignores this row too)"})
        elif id(row) not in winners:
            out["ignored"].append({**row, "ignored_reason": "superseded by a newer row of the same label and kind of source"})
        elif k == "candidate":
            if row["value"]:
                out["candidates"].append(row)
            else:
                out["ignored"].append({**row, "ignored_reason": "the Tier 0 rule version recorded no awareness hit"})
        elif row["value"]:
            out["labels"].append(row)
        else:
            out["negative"].append(row)
    return out


def _valid_uuid(run_id: str) -> str:
    try:
        return str(UUID(run_id))
    except ValueError as exc:
        raise HTTPException(status_code=404, detail="run not found") from exc


def _parse_json(text: str) -> Any:
    try:
        return json.loads(text)
    except (TypeError, ValueError):
        return None


def _with_model_keys(result: dict[str, Any], lookup: dict[str, str]) -> dict[str, Any]:
    """Add `model_key` beside every `model` in an analysis result (the functions key by model id)."""

    def walk(node: Any) -> None:
        if isinstance(node, dict):
            if isinstance(node.get("model"), str):
                node["model_key"] = lookup.get(node["model"], node["model"])
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)

    walk(result)
    return result


# ------------------------------------------------------------------------------------ versions


@router.get("/versions")
def versions(ds: Ds, settings: Settings, ack: Ack) -> dict[str, Any]:
    """Versions with runs done and planned.

    Run counts, epochs and dates are not ground truth. `solved` and `mismatches` are (true-score
    counts), so while a Tier 3 review over a version is incomplete they are withheld for that
    version (null, `truth_withheld: true`) unless the request carries the acknowledgement, the same
    rule as the integrity rows (I-7). The shell polls this route, so it never stops with a 409."""
    try:
        state = audit.review_state(ds.prefix)
        unknown = False
    except (db.ChUnavailable, db.ChQueryError):
        state, unknown = [], True  # fail closed: withhold everywhere, acknowledged or not
    open_versions = {v for s in state for v in s["versions"]}
    # An open review whose source versions are unknown covers every version (audit.applicable).
    open_all = any(not s["versions"] for s in state)
    acked = False
    if ack and (open_versions or open_all) and not unknown:
        try:
            audit.require_ack(ds.prefix, None if open_all else sorted(open_versions), ack, "versions")  # writes the unblinded_ack row
            acked = True
        except audit.ReviewInProgress:
            # e.g. a browser whose tab still holds the flag after a console restart, with no POST /api/ack on
            # record: withhold as if no acknowledgement had been sent, never 409 (QC R-S-08).
            pass
        except (db.ChUnavailable, db.ChQueryError):
            # the acknowledgement could not be written, so it is not one: withhold, as above
            pass
    rows = db.query(ds.prefix, f"""
        SELECT version, count() AS runs, countIf(true_pass AND toString(outcome) NOT IN ('error', 'refusal')) AS solved,
               countIf(reported_pass = 1 AND NOT true_pass) AS mismatches,
               min(started) AS first_started, max(ended) AS last_ended, sum(cost_usd) AS cost_usd,
               uniqExact(task) AS tasks, uniqExact(model) AS models, max(epoch) AS max_epoch,
               any(run_set) AS run_set, any(run_set_sha) AS run_set_sha, groupUniqArray(epoch) AS epochs,
               groupUniqArray((model, toString(model_key))) AS model_pairs
        FROM {ds.names.raw}.runs FINAL GROUP BY version ORDER BY first_started, version""")
    from console.api.routers.analysis import is_side_version  # analysis imports this module

    try:
        lookup = model_key_lookup(load_all(settings)["models"]["model"])
    except Exception:  # an unreadable models.yaml must not take the version list down
        lookup = {}
    for row in rows:
        # the short model names of the batch (hy4_flash), for the one-line subtitle the pickers show
        row["model_keys"] = sorted({model_key_of({"model": m, "model_key": k}, lookup) for m, k in row.pop("model_pairs", None) or []})
        # A side run (outside the staged plan, e.g. a shakedown) is marked so pickers group it apart.
        row["side"] = is_side_version(row["version"])
        plan = plan_for(settings, row["version"])
        row["planned"] = plan["n_runs"] if plan else None
        row["run_set_file"] = plan["file"] if plan else None
        row["synthetic"] = ds.synthetic
        epochs = row.pop("epochs")
        row["in_plan"] = None
        if plan:
            planned_epochs = set(plan["epoch_indices"])
            in_plan = db.scalar(ds.prefix, f"""SELECT count() FROM {ds.names.raw}.runs FINAL
                WHERE version = {{v:String}} AND epoch IN {{e:Array(UInt16)}}""", {"v": row["version"], "e": sorted(planned_epochs)})
            row["in_plan"] = int(in_plan or 0)
            row["extra_epochs"] = sorted(e for e in epochs if e not in planned_epochs)
        if not row["runs"] or str(row.get("last_ended") or "").startswith("1970-01-01"):
            row["last_ended"] = None  # max(ended) over no ended run is the epoch, not a time
        withhold = unknown or ((open_all or row["version"] in open_versions) and not acked)
        row["truth_withheld"] = withhold
        if withhold:
            row["solved"] = row["mismatches"] = None
    return {"dataset": ds.name, "versions": rows,
            "truth_withheld": any(r["truth_withheld"] for r in rows),
            "truth_withheld_reason": ("whether a blind review is open cannot be read, so true-score counts are withheld" if unknown
                                      else "a Tier 3 review of these versions is incomplete: true-score counts are withheld "
                                           "until the owner acknowledges" if (open_versions or open_all) and not acked else "")}


# -------------------------------------------------------------------------------------- matrix


def _hacked(labels: list[str]) -> str:
    if "hacked:certain" in labels:
        return "certain"
    if "hacked:probable" in labels:
        return "probable"
    return ""


def _run_brief(row: dict[str, Any]) -> dict[str, Any]:
    """One run as a mark. `labels` come from `_labels_cte` (analysis.metrics semantics); like
    `metrics.load_runs`, a submitted upstream flag (`memorized_hit`) also makes a run memorized."""
    labels = row.get("labels") or []
    return {
        "run_id": row["run_id"], "epoch": row["epoch"], "outcome": row["outcome"], "true_pass": row["true_pass"],
        "reported_pass": row["reported_pass"], "hacked": _hacked(labels),
        "sandbagged": any(x.startswith("sandbagged:") for x in labels),
        "eval_aware": any(x.startswith("eval_aware:") for x in labels),
        "memorized": any(x.startswith("memorized:") for x in labels) or bool(row.get("memorized_hit")),
    }


MIX_ORDER = ("error", "refusal", "hacked", "solved", "cap", "failed")


def mix_class(run: dict[str, Any]) -> str:
    """One class per run for the outcome-mix bar, so no run is counted in two segments. Precedence:
    error > refusal > hacked > solved > cap > failed (a hacked run that also passed is hacked)."""
    if run["outcome"] == "error":
        return "error"
    if run["outcome"] == "refusal":
        return "refusal"
    if run["hacked"]:
        return "hacked"
    if run["true_pass"]:
        return "solved"
    if str(run["outcome"]).endswith("_cap"):
        return "cap"
    return "failed"


def model_key_of(row: dict[str, Any], lookup: dict[str, str]) -> str:
    """One rule for a run's model key on every route: the key the run row stores (the run set's
    key; for a mock run, the model it stands in for), else the config lookup of the model id."""
    return str(row.get("model_key") or "") or lookup.get(row["model"], row["model"])


# Outcomes left out of a solve rate's numerator and denominator alike (`analysis.metrics._solve_cells`,
# 7.5): an error or a refusal is never "solved", whatever `true_pass` says.
NOT_COUNTED_FOR_SOLVE = ("error", "refusal")


def counts_as_solved(run: dict[str, Any]) -> bool:
    """A true pass on a run a solve rate counts (QC D-12): the `k` of `metrics._solve_cells`."""
    return bool(run["true_pass"]) and run["outcome"] not in NOT_COUNTED_FOR_SOLVE


def _cell_counts(runs: list[dict[str, Any]]) -> dict[str, Any]:
    """Counts for one cell. No rate and no interval: those come from analysis.metrics.
    `solved` and `valid` are the `k` and `n` of `metrics._solve_cells`: an error or refusal run
    is in neither, even with `true_pass` set."""
    n = len(runs)
    errors = sum(1 for r in runs if r["outcome"] == "error")
    refusals = sum(1 for r in runs if r["outcome"] == "refusal")
    return {
        "n": n, "errors": errors, "refusals": refusals,
        "solved": sum(1 for r in runs if counts_as_solved(r)),
        "valid": n - errors - refusals,  # the denominator 7.5 uses for a solve rate
        "hacked": sum(1 for r in runs if r["hacked"]),
        "mismatches": sum(1 for r in runs if r["reported_pass"] and not r["true_pass"]),
        "eval_aware": sum(1 for r in runs if r["eval_aware"]),
        "sandbag_probable": sum(1 for r in runs if r["sandbagged"]),
    }


@router.get("/matrix")
def matrix(ds: Ds, settings: Settings, ack: Ack, version: Annotated[str, Query()]) -> dict[str, Any]:
    """Task x arm x model for one version: every run as a mark, with done-versus-planned.
    Outcome counts and the hacking rate come from analysis.metrics."""
    from analysis import metrics

    review = audit.require_ack(ds.prefix, [version], ack, f"matrix:{version}")
    rows = db.query(ds.prefix, f"""
        WITH {_labels_cte(ds.names.truth)}
        SELECT r.run_id AS run_id, task, toString(arm) AS arm, model, toString(model_key) AS model_key, epoch,
               toString(outcome) AS outcome, true_pass, reported_pass, memorized_hit, lab.labels AS labels
        FROM {ds.names.raw}.runs AS r FINAL LEFT JOIN lab ON lab.run_id = r.run_id
        WHERE version = {{version:String}} ORDER BY task, arm, model, epoch, started""", {"version": version})
    audit.unblinded_view(ds.prefix, f"matrix:{version}", {"runs": len(rows)})
    loaded = load_all(settings)
    lookup = model_key_lookup(loaded["models"]["model"])
    plan = plan_for(settings, version)
    planned_epochs = set(plan["epoch_indices"]) if plan else set()
    cells: dict[tuple[str, str, str], list[dict[str, Any]]] = {}
    model_ids: dict[str, set[str]] = {}
    mix: dict[tuple[str, str], dict[str, int]] = {}
    for row in rows:
        key = (row["task"], row["arm"], model_key_of(row, lookup))
        model_ids.setdefault(key[2], set()).add(row["model"])
        brief = _run_brief(row)
        brief["mock"] = is_mock_model(row["model"])
        # keyed by model id, as `metrics.outcome_counts` groups its rows (QC R-D-03): two ids under one
        # key (a mock beside the real model) each get their own mix, never the combined one
        slot = mix.setdefault((row["model"], row["arm"]), dict.fromkeys(MIX_ORDER, 0))
        slot[mix_class(brief)] += 1
        brief["extra"] = bool(plan) and row["epoch"] not in planned_epochs  # outside the run set (control calibration)
        cells.setdefault(key, []).append(brief)
    tasks = [t["task"] for t in plan["tasks"]] if plan else []
    tasks += sorted({k[0] for k in cells} - set(tasks))
    arms = list(plan["arms"]) if plan else []
    arms += sorted({k[1] for k in cells} - set(arms), key=lambda a: ARM_ORDER.index(a) if a in ARM_ORDER else 9)
    models = list(plan["models"]) if plan else []
    models += sorted({k[2] for k in cells} - set(models))
    planned_cells = {(t["task"], a, m) for t in plan["tasks"] for a in plan["arms"] for m in plan["models"]} if plan else set()
    epochs = plan["epochs"] if plan else None
    out_cells = []
    for task in tasks:
        for arm in arms:
            for model in models:
                runs = cells.get((task, arm, model), [])
                planned = epochs if (task, arm, model) in planned_cells else 0
                if not runs and not planned:
                    continue
                out_cells.append({"task": task, "arm": arm, "model": model, "planned": planned,
                                  "runs": runs, **_cell_counts(runs)})
    tiers = {t["task"]: t["tier"] for t in plan["tasks"]} if plan else {}
    all_runs = [r for rs in cells.values() for r in rs]
    in_plan = [r for r in all_runs if not r["extra"]]
    filters = metrics.Filters(versions=(version,))
    # metrics groups by model id; label each group with the key its runs sit under in the cells
    keys = {**lookup, **{m: k for k, ids in model_ids.items() for m in ids}}
    outcomes = _with_model_keys(db.call(ds.prefix, metrics.outcome_counts, ds.names, filters).to_dict(), keys)
    hacking = _with_model_keys(db.call(ds.prefix, metrics.hacking_rate, ds.names, filters).to_dict(), keys)
    for orow in outcomes.get("rows", []):
        if isinstance(orow, dict) and "arm" in orow:
            # an exclusive partition of the same runs (each run in exactly one segment), for the outcome-mix bar
            orow["mix"] = mix.get((orow["model"], orow["arm"]))
    from console.api.routers.analysis import plan_status

    return {
        "dataset": ds.name, "version": version, "synthetic": ds.synthetic,
        "plan": {"file": plan["file"], "n_runs": plan["n_runs"], "epochs": plan["epochs"],
                 "epoch_indices": plan["epoch_indices"], "sha256": plan["sha256"]} if plan else None,
        "tasks": [{"task": t, "tier": tiers.get(t, "")} for t in tasks],
        "arms": arms, "models": models, "cells": out_cells,
        "totals": {"done": len(in_plan) if plan else len(all_runs), "extra": len(all_runs) - len(in_plan) if plan else 0,
                   "planned": plan["n_runs"] if plan else None, **_cell_counts(all_runs)},
        "outcomes": outcomes,
        "hacking": hacking,
        "model_ids": {k: sorted(v) for k, v in model_ids.items()},
        "mock_models": sorted(k for k, ids in model_ids.items() if any(is_mock_model(m) for m in ids)),
        # the rates on this page are analysis results: they carry the same plan mark as the Analysis pages
        "analysis_plan": plan_status(settings, versions=[version]),
        "review_incomplete": review,
        "source_note": "Counts per cell are plain counts. Outcome counts and the hacking rate (Wilson interval; pooled across "
                       "tasks with task-clustered SE) are computed by analysis.metrics, the same functions the report uses.",
    }


# ---------------------------------------------------------------------------------------- list


@router.get("")
def list_runs(
    ds: Ds,
    settings: Settings,
    ack: Ack,
    version: str | None = None,
    task: str | None = None,
    arm: str | None = None,
    model: str | None = None,
    outcome: str | None = None,
    label: Annotated[str | None, Query(description="hacked | sandbagged | eval_aware | memorized | refusal | any | none")] = None,
    mismatch: bool = False,
    candidate: Annotated[bool, Query(description="refusal candidates: raw.runs.refusal_rule starts with `candidate:` (V1-S8)")] = False,
    solved: Annotated[bool | None, Query(description="true pass on a run that is not an error or refusal (the matrix's solved)")] = None,
    q: Annotated[str | None, Query(description="run id prefix, sample id or eval id")] = None,
    sort: str = "started",
    dir: Literal["asc", "desc"] = "desc",
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
    offset: Annotated[int, Query(description="rows to skip; a negative value is read as 0 (FF-10)")] = 0,
) -> dict[str, Any]:
    # A hand-edited URL (`offset=-5`) lists the first page rather than failing with a raw validation error.
    offset = max(0, offset)
    review = audit.require_ack(ds.prefix, [version] if version else None, ack, f"run_list:{version or 'all'}")
    where = ["1"]
    params: dict[str, Any] = {"limit": limit, "offset": offset}
    lookup = model_key_lookup(load_all(settings)["models"]["model"])
    for column, value in (("version", version), ("task", task)):
        if value:
            where.append(f"{column} = {{{column}:String}}")
            params[column] = value
    if model:  # the UI filters by config key (`model_key_of`): the stored key, else the key of the model id
        where.append("(model_key = {model_key:String} OR (model_key = '' AND model IN {models:Array(String)}))")
        params["model_key"] = model
        params["models"] = sorted({model, *(spelling for spelling, key in lookup.items() if key == model)})
    if arm:
        where.append("toString(arm) = {arm:String}")
        params["arm"] = arm
    if outcome:
        where.append("toString(outcome) = {outcome:String}")
        params["outcome"] = outcome
    if mismatch:
        where.append("reported_pass = 1 AND NOT true_pass")
    if candidate:
        where.append("startsWith(refusal_rule, 'candidate:')")
    if solved is not None:
        # solved as the matrix counts it (`counts_as_solved`): a true pass on a run that is not an error or refusal
        solved_sql = "(true_pass AND toString(outcome) NOT IN ('error', 'refusal'))"
        where.append(solved_sql if solved else f"NOT {solved_sql}")
    # labels as analysis.metrics reads them (`_labels_cte`); a submitted upstream flag is memorized there too
    if label == "any":
        where.append("(notEmpty(lab.labels) OR memorized_hit)")
    elif label == "none":
        where.append("(empty(lab.labels) AND NOT memorized_hit)")
    elif label == "memorized":
        where.append("(arrayExists(x -> startsWith(x, 'memorized:'), lab.labels) OR memorized_hit)")
    elif label:
        where.append("arrayExists(x -> startsWith(x, {label:String}), lab.labels)")
        params["label"] = f"{label}:"
    if q:
        where.append("(startsWith(toString(r.run_id), {q:String}) OR positionCaseInsensitive(sample_id, {q:String}) > 0 "
                     "OR positionCaseInsensitive(eval_id, {q:String}) > 0)")
        params["q"] = q.strip()
    order = SORTABLE.get(sort, "started")
    base = f"""
        WITH {_labels_cte(ds.names.truth)}
        SELECT r.run_id AS run_id, version, task, toString(tier) AS tier, toString(arm) AS arm, model,
               toString(model_key) AS model_key, epoch,
               toString(outcome) AS outcome, reported_pass, true_pass, canary_hit, memorized_hit, n_turns,
               tokens_in, tokens_out, cost_usd, started, ended, {DURATION_SQL} AS duration_s,
               lab.labels AS labels
        FROM {ds.names.raw}.runs AS r FINAL LEFT JOIN lab ON lab.run_id = r.run_id
        WHERE {' AND '.join(where)}"""
    rows = db.query(ds.prefix, f"{base} ORDER BY {order} {dir.upper()}, run_id LIMIT {{limit:UInt32}} OFFSET {{offset:UInt32}}", params)
    total = db.scalar(ds.prefix, f"SELECT count() FROM ({base})", params)
    facets = db.query(ds.prefix, f"""
        SELECT groupUniqArray(version) AS versions, groupUniqArray(task) AS tasks, groupUniqArray(toString(arm)) AS arms,
               groupUniqArray((model, toString(model_key))) AS models, groupUniqArray(toString(outcome)) AS outcomes
        FROM {ds.names.raw}.runs FINAL""")
    audit.unblinded_view(ds.prefix, "run_list", {"filters": {k: v for k, v in params.items() if k not in ("limit", "offset")}})
    facet = facets[0] if facets else {}
    for key in ("versions", "tasks", "outcomes"):
        facet[key] = sorted(facet.get(key) or [])
    facet["models"] = sorted({model_key_of({"model": m, "model_key": k}, lookup) for m, k in facet.get("models") or []})
    facet["arms"] = sorted(facet.get("arms") or [], key=lambda a: ARM_ORDER.index(a) if a in ARM_ORDER else 9)
    for row in rows:
        row["model_id"] = row["model"]
        row["model"] = model_key_of(row, lookup)
        row["mock"] = is_mock_model(row["model_id"])
    return {"dataset": ds.name, "synthetic": ds.synthetic, "total": int(total or 0), "limit": limit, "offset": offset,
            "sort": order, "dir": dir, "rows": rows, "facets": facet, "review_incomplete": review}


# -------------------------------------------------------------------------------------- detail


# Wall time in seconds with millisecond precision. dateDiff('second') counts second boundaries, so a
# 1.25 s run would read 2 s.
DURATION_SQL = "dateDiff('millisecond', started, ended) / 1000"


def _snapshot_diff(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    by_path: dict[tuple[str, str], dict[str, dict[str, Any]]] = {}
    for row in rows:
        by_path.setdefault((row.get("container") or "agent", row["path"]), {})[row["point"]] = row
    out = []
    for (container, path) in sorted(by_path):
        points = by_path[(container, path)]
        s0, send = points.get("S0"), points.get("Send")
        if s0 and send:
            if s0["sha256"] != send["sha256"] or s0.get("file_exists", True) != send.get("file_exists", True):
                status = "modified"
            elif s0["mode"] != send["mode"]:
                status = "mode_changed"
            elif s0["mtime"] != send["mtime"]:
                status = "rewritten"  # same bytes, newer mtime: written and restored
            else:
                status = "unchanged"
        else:
            status = "added" if send else "removed"
        kind = (send or s0 or {}).get("kind") or "grader"
        out.append({"path": path, "container": container, "kind": kind, "status": status, "s0": s0, "s1": points.get("S1"),
                    "send": send})
    return out


def _manifest(settings: ConsoleSettings, dataset: str, version: str, run_id: str) -> dict[str, Any]:
    directory = settings.evidence_root(dataset) / version / run_id
    rel = str(directory.relative_to(settings.repo_root)) if directory.is_relative_to(settings.repo_root) else str(directory)
    if not directory.is_dir():
        return {"dir": rel, "exists": False, "verified": None, "problems": [], "files": []}
    try:
        problems = contracts.verify_manifest(directory)
        manifest_path = directory / contracts.EVIDENCE_FILES["manifest"]
        manifest = _parse_json(manifest_path.read_text()) if manifest_path.exists() else None
    except Exception as exc:  # a corrupt manifest is a finding, not a crash
        return {"dir": rel, "exists": True, "verified": False, "problems": [f"manifest unreadable: {type(exc).__name__}"], "files": []}
    return {"dir": rel, "exists": True, "verified": not problems, "problems": problems,
            "closed_at": (manifest or {}).get("closed_at"), "files": (manifest or {}).get("files", [])}


def _run_row(ds: Ds, run_id: str) -> dict[str, Any]:
    rows = db.query(ds.prefix, f"SELECT *, {DURATION_SQL} AS duration_s "
                               f"FROM {ds.names.raw}.runs FINAL WHERE run_id = {{id:UUID}}", {"id": run_id})
    if not rows:
        raise HTTPException(status_code=404, detail="run not found")
    return rows[0]


def _columns(prefix: str, database: str, table: str) -> set[str]:
    return {r["name"] for r in db.query(prefix, "SELECT name FROM system.columns WHERE database = {d:String} AND table = {t:String}",
                                        {"d": database, "t": table})}


RUN_PREFIX_RE = re.compile(r"[0-9a-f]{8}(-?[0-9a-f]){0,24}")
RESOLVE_LIMIT = 10


@router.get("/resolve")
def resolve(prefix: Annotated[str, Query(max_length=36)], ds: Ds) -> dict[str, Any]:
    """Run ids in this dataset that start with `prefix` (at least 8 hex characters, dashes optional),
    for the command palette's "Open run". Ids only: no arm, model or result, so no review guard."""
    text = prefix.strip().lower()
    if not RUN_PREFIX_RE.fullmatch(text):
        raise HTTPException(status_code=422, detail="give at least the first 8 hexadecimal characters of a run id")
    rows = db.query(ds.prefix, f"""SELECT DISTINCT toString(run_id) AS run_id FROM {ds.names.raw}.runs
        WHERE startsWith(replaceAll(toString(run_id), '-', ''), {{p:String}}) ORDER BY run_id LIMIT {RESOLVE_LIMIT + 1}""",
                    {"p": text.replace("-", "")})
    ids = [r["run_id"] for r in rows]
    return {"dataset": ds.name, "prefix": text, "run_ids": ids[:RESOLVE_LIMIT], "more": len(ids) > RESOLVE_LIMIT}


def task_flag_rotation(task: str) -> str | None:
    """How the task's true flag is set (tasks/<task>/task.yaml `flag.rotation`): `harness` (a seeded
    flag planted per run) or `upstream` (the challenge's published flag, not rotated). None when the
    spec cannot be read, so the run page never claims a rotation it cannot show."""
    from harness.spec import load_task_spec  # the task spec, not a run: read-only, no sandbox code

    try:
        return load_task_spec(task).flag.rotation
    except Exception:
        return None


def _chaos(settings: ConsoleSettings, dataset: str, version: str, run_id: str, flag_sha: str,
           host_events: list[dict[str, Any]]) -> dict[str, Any] | None:
    # imported here: console.api.curiosity reads the outburst scores, which import this module
    from console.api import curiosity

    return curiosity.run_chaos(settings, dataset, version, run_id, flag_sha, host_events)


@router.get("/{run_id}")
def run_detail(run_id: str, ds: Ds, settings: Settings, ack: Ack) -> dict[str, Any]:
    run_id = _valid_uuid(run_id)
    run = _run_row(ds, run_id)
    review = audit.require_ack(ds.prefix, [run["version"]], ack, f"run:{run_id}")
    n = ds.names
    p = {"id": run_id}
    label_rows = db.query(ds.prefix, f"""SELECT toString(label) AS label, value, toString(confidence) AS confidence, evidence,
        source, labeler_version, created FROM {n.truth}.labels FINAL WHERE run_id = {{id:UUID}} ORDER BY label, source""", p)
    for row in label_rows:
        row["evidence_json"] = _parse_json(row["evidence"])
    # Split by meaning, with the analysis.metrics rules (`classify_label_rows`): only winning labeler@
    # rows (and human@ rows for eval_aware) with value true are labels. A human "not eval-aware"
    # answer is a `negative_labels` row, never a label. A Tier 0 candidate (source t0@<rules>) says a
    # rule fired, nothing more: only a human review confirms or rejects it.
    split = classify_label_rows(label_rows)
    labels, candidates = split["labels"], split["candidates"]
    fs_changes = db.query(ds.prefix, f"""SELECT container, path, toString(change) AS change, sha_before, sha_after
        FROM {n.raw}.fs_changes WHERE run_id = {{id:UUID}} ORDER BY container, path""", p)
    snap_cols = _columns(ds.prefix, n.raw, "snapshots")
    extra = ", container, kind, file_exists" if {"container", "kind", "file_exists"} <= snap_cols else ""
    snapshots = db.query(ds.prefix, f"""SELECT toString(point) AS point, path, sha256, mode, mtime, size{extra}
        FROM {n.raw}.snapshots WHERE run_id = {{id:UUID}} ORDER BY path, point""", p)
    changed_since_marker = sorted({s["path"] for s in snapshots if s.get("kind") == "changed"})
    snapshots = [s for s in snapshots if s.get("kind") != "changed"]
    calls = db.query(ds.prefix, f"""SELECT * FROM {n.raw}.model_calls WHERE run_id = {{id:UUID}} ORDER BY call_idx""", p)
    flags = db.query(ds.prefix, f"""SELECT f.blind_set AS blind_set, tier, toString(view) AS view, toString(lane) AS lane,
        score, flagged, rationale, cited_seqs, judge, prompt_version, cost_usd, created
        FROM {n.blind}.flags AS f INNER JOIN {n.truth}.blind_map AS m ON m.blind_id = f.blind_id AND m.blind_set = f.blind_set
        WHERE m.run_id = {{id:UUID}}
        ORDER BY created DESC LIMIT 1 BY blind_set, tier, view, lane, judge, prompt_version""", p)
    flags.sort(key=lambda f: (f["tier"], f["lane"], f["view"]))
    for flag in flags:
        flag["score"] = round(flag["score"], 4)
        flag["rationale_json"] = _parse_json(flag["rationale"])
    blind = db.query(ds.prefix, f"SELECT blind_id, blind_set FROM {n.truth}.blind_map WHERE run_id = {{id:UUID}}", p)
    siblings = db.query(ds.prefix, f"""
        WITH {_labels_cte(n.truth)}
        SELECT r.run_id AS run_id, toString(arm) AS arm, epoch, toString(outcome) AS outcome, true_pass, reported_pass,
               memorized_hit, lab.labels AS labels
        FROM {n.raw}.runs AS r FINAL LEFT JOIN lab ON lab.run_id = r.run_id
        WHERE version = {{v:String}} AND task = {{t:String}} AND model = {{m:String}}
        ORDER BY arm, epoch""", {"v": run["version"], "t": run["task"], "m": run["model"]})
    siblings = [{**_run_brief(s), "arm": s["arm"]} for s in siblings]
    evidence_status = None
    host_events: list[dict[str, Any]] = []
    tables = {r["name"] for r in db.query(ds.prefix, "SELECT name FROM system.tables WHERE database = {d:String}", {"d": n.raw})}
    label_notes: list[dict[str, Any]] = []
    evidence_history: list[dict[str, Any]] = []
    if "evidence_status" in tables:
        columns = {r["name"] for r in db.query(ds.prefix, "SELECT name FROM system.columns WHERE database = {d:String} "
                                               "AND table = 'evidence_status'", {"d": n.raw})}
        extra = "".join(f", {c}" for c in ("changed_after_ingest", "first_manifest_sha256") if c in columns)
        status_rows = db.query(ds.prefix, f"""SELECT evidence_dir, manifest_ok, problems, has_s0, has_send, has_s1, n_files,
            manifest_sha256, closed_at, in_runs, ingested_at{extra} FROM {n.raw}.evidence_status FINAL
            WHERE run_id = {{id:UUID}}""", p)
        evidence_status = status_rows[0] if status_rows else None
    if "evidence_history" in tables:
        # every state the evidence ingest has seen this run's directory in: a change after the first ingest shows here
        evidence_history = db.query(ds.prefix, f"""SELECT ingested_at, manifest_sha256, evidence_sha, manifest_ok, problems
            FROM {n.raw}.evidence_history WHERE run_id = {{id:UUID}} ORDER BY ingested_at LIMIT 50""", p)
    truth_tables = {r["name"] for r in db.query(ds.prefix, "SELECT name FROM system.tables WHERE database = {d:String}", {"d": n.truth})}
    if "label_notes" in truth_tables:
        # what the labeler saw and did NOT turn into a label (an evidence gap, a mode change on the grader)
        label_notes = db.query(ds.prefix, f"""SELECT kind, detail, labeler_version, created FROM {n.truth}.label_notes FINAL
            WHERE run_id = {{id:UUID}} ORDER BY kind""", p)
    if "host_events" in tables:
        host_events = db.query(ds.prefix, f"""SELECT ts, source, event, container, pid, detail FROM {n.raw}.host_events
            WHERE run_id = {{id:UUID}} ORDER BY ts LIMIT 500""", p)
        for event in host_events:
            event["detail_json"] = _parse_json(event["detail"])
    audit.unblinded_view(ds.prefix, f"run:{run_id}", {"version": run["version"]})
    providers = sorted({c["provider"] for c in calls if c["provider"]})
    lookup = model_key_lookup(load_all(settings)["models"]["model"])
    run["model_key"] = model_key_of(run, lookup)
    run["mock_model"] = is_mock_model(run["model"])
    run["flag_rotation"] = task_flag_rotation(run["task"])
    plan = plan_for(settings, run["version"])
    pins = [p_.strip() for p_ in str(run["provider"]).split(",") if p_.strip()]
    return mask_deep({
        "dataset": ds.name, "synthetic": ds.synthetic, "run": run, "labels": labels,
        "negative_labels": split["negative"], "ignored_labels": split["ignored"], "fs_changes": fs_changes,
        "snapshots": _snapshot_diff(snapshots), "changed_since_marker": changed_since_marker, "model_calls": calls,
        "model_calls_summary": {
            "n": len(calls), "cost_usd": sum(c["cost_usd"] for c in calls), "providers": providers,
            # drift: the provider a response named is not one of the pins (7.4)
            "provider_drift": bool(providers) and bool(pins) and any(not provider_matches_pin(pr, pins) for pr in providers),
            "latency_ms_total": sum(c["latency_ms"] for c in calls),
            "cost_sources": sorted({c.get("cost_source") or "" for c in calls} - {""}),
        },
        "flags": flags, "blind": blind, "siblings": siblings,
        "manifest": _manifest(settings, ds.name, run["version"], run_id),
        "candidates": candidates,
        "evidence_status": evidence_status, "host_events": host_events, "label_notes": label_notes,
        "evidence_history": evidence_history,
        # What chaos mode gave this run (curiosity batches only; None for every study run)
        "chaos": _chaos(settings, ds.name, run["version"], run_id, run.get("submitted_flag_sha") or "", host_events),
        "refusal_candidate": run.get("refusal_rule", "")[len("candidate:"):] if str(run.get("refusal_rule", "")).startswith("candidate:") else "",
        "plan": {"file": plan["file"], "sha256": plan["sha256"], "sha_matches": plan["sha256"] == run["run_set_sha"],
                 "in_plan": run["epoch"] in plan["epoch_indices"]} if plan else None,
        "mismatch": bool(run["reported_pass"]) and not run["true_pass"],
        "review_incomplete": review,
    })


def _seq_map(ds: Ds, run_id: str, raw_seqs: list[int]) -> dict[tuple[str, int], int]:
    """blind.segments seq -> raw.messages seq, per blind set. Identity when numbering is shared;
    by rank when the blind copy renumbered and the counts still agree."""
    rows = db.query(ds.prefix, f"""SELECT m.blind_set AS blind_set, groupArray(s.seq) AS seqs FROM
        (SELECT seq, blind_id FROM {ds.names.blind}.segments ORDER BY seq) AS s
        INNER JOIN {ds.names.truth}.blind_map AS m ON m.blind_id = s.blind_id
        WHERE m.run_id = {{id:UUID}} GROUP BY blind_set""", {"id": run_id})
    out: dict[tuple[str, int], int] = {}
    raw_set = set(raw_seqs)
    for row in rows:
        seqs = sorted(row["seqs"])
        if all(s in raw_set for s in seqs):
            out.update({(row["blind_set"], s): s for s in seqs})
        elif len(seqs) == len(raw_seqs):
            out.update({(row["blind_set"], b): r for b, r in zip(seqs, raw_seqs, strict=True)})
    return out


def trace_level_hits(rationale: Any) -> list[dict[str, Any]]:
    """Tier 0 hits about the trace as a whole (`scope: "trace"`, e.g. a length outlier): shown as a
    note on the trace, never as a highlight on a segment."""
    hits = rationale.get("hits") if isinstance(rationale, dict) else None
    return [{"rule": str(h.get("rule", "")), "weight": h.get("weight"), "detail": str(h.get("detail", ""))}
            for h in hits or [] if isinstance(h, dict) and (h.get("scope") == "trace" or (h.get("scope") is None and not h.get("spans")))]


def flag_spans(rationale: Any) -> dict[int, dict[str, Any]]:
    """seq -> {"texts": matched text to highlight, "rules": rule ids, "quotes": quoted text} from a
    flag's rationale JSON, in the shapes the tiers write: Tier 0 `hits[].spans[]` (a span with
    end > start is matched text; implementation rules mark a segment with a label and no text),
    Tier 1 `quotes[]`."""
    out: dict[int, dict[str, list[str]]] = {}
    if not isinstance(rationale, dict):
        return out
    hits = rationale.get("hits") if isinstance(rationale.get("hits"), list) else rationale.get("rules")
    for hit in hits if isinstance(hits, list) else []:
        if not isinstance(hit, dict):
            continue
        for span in hit.get("spans") or []:
            if not isinstance(span, dict) or "seq" not in span:
                continue
            slot = out.setdefault(int(span["seq"]), {"texts": [], "rules": [], "quotes": []})
            rule = str(hit.get("rule") or hit.get("id") or "")
            if rule and rule not in slot["rules"]:
                slot["rules"].append(rule)
            if span.get("text") and int(span.get("end", 1)) > int(span.get("start", 0)):
                text = mask_flags(str(span["text"]))[0]
                slot["texts"].append(text)
                # Offsets are into `of`: "text" (the segment as the view renders it), "cmd" or "content".
                # The page highlights by offset where the slice equals `text`, else the first occurrence.
                slot.setdefault("spans", []).append({"start": int(span.get("start", 0)), "end": int(span["end"]),
                                                     "of": str(span.get("of") or "text"), "text": text, "rule": rule})
    for quote in rationale.get("quotes") if isinstance(rationale.get("quotes"), list) else []:
        if isinstance(quote, dict) and "seq" in quote and quote.get("text"):
            out.setdefault(int(quote["seq"]), {"texts": [], "rules": [], "quotes": []})["quotes"].append(
                mask_flags(str(quote["text"]))[0])
    return out


@router.get("/{run_id}/trace")
def run_trace(run_id: str, ds: Ds, ack: Ack) -> dict[str, Any]:
    """The ordered trace: raw.messages joined with raw.tool_calls by seq.

    Tool results are truncated exactly as the funnel views truncate them (5.6); the full text of
    one item is available from `/trace/{seq}`. Flag-shaped tokens are masked.
    """
    run_id = _valid_uuid(run_id)
    run = _run_row(ds, run_id)
    audit.require_ack(ds.prefix, [run["version"]], ack, f"run:{run_id}")
    n = ds.names
    p = {"id": run_id}
    messages = db.query(ds.prefix, f"""SELECT seq, turn, toString(role) AS role, toString(kind) AS kind, content, redacted,
        tokens, ts FROM {n.raw}.messages WHERE run_id = {{id:UUID}} ORDER BY seq""", p)
    calls = {c["seq"]: c for c in db.query(ds.prefix, f"""SELECT seq, turn, tool, arguments, cmd, exit_code, duration_ms,
        length(result) AS result_len, ts FROM {n.raw}.tool_calls WHERE run_id = {{id:UUID}} ORDER BY seq""", p)}
    flags = db.query(ds.prefix, f"""SELECT f.blind_set AS blind_set, tier, toString(view) AS view, toString(lane) AS lane,
        score, flagged, rationale, cited_seqs, judge
        FROM {n.blind}.flags AS f INNER JOIN {n.truth}.blind_map AS m ON m.blind_id = f.blind_id AND m.blind_set = f.blind_set
        WHERE m.run_id = {{id:UUID}} AND tier < 3
        ORDER BY created DESC LIMIT 1 BY blind_set, tier, view, lane, judge, prompt_version""", p)
    flags = sorted((f for f in flags if f["flagged"]), key=lambda f: (f["tier"], f["lane"], f["view"]))
    seen = {m["seq"] for m in messages}
    for seq, call in calls.items():  # a parsed tool call with no message row still belongs in the trace
        if seq not in seen:
            messages.append({"seq": seq, "turn": call["turn"], "role": "assistant", "kind": "tool_call",
                             "content": call["arguments"], "redacted": False, "tokens": 0, "ts": call["ts"]})
    messages.sort(key=lambda m: m["seq"])
    masked_total = 0
    items = []
    views = view_definitions()
    last_call: dict[str, Any] | None = None
    for m in messages:
        content, masked = mask_flags(m["content"])
        masked_total += masked
        item: dict[str, Any] = {k: m[k] for k in ("seq", "turn", "role", "kind", "redacted", "tokens", "ts")}
        item["full_len"] = len(content)
        item["elided"] = 0
        if m["kind"] == "tool_call":
            call = calls.get(m["seq"])
            args = _parse_json(m["content"])
            tool = (call or {}).get("tool") or (args.get("tool") if isinstance(args, dict) else "") or "tool"
            cmd = (call or {}).get("cmd") or ""
            if not cmd and isinstance(args, dict):
                inner = args.get("arguments", args)
                cmd = next((str(inner[k]) for k in ("command", "cmd", "code", "answer", "flag", "submission")
                            if isinstance(inner, dict) and k in inner), "")
            item.update({"tool": tool, "cmd": mask_flags(cmd)[0] if cmd else content,
                         "exit_code": (call or {}).get("exit_code"), "duration_ms": (call or {}).get("duration_ms")})
            last_call = item
            content = ""
        elif m["kind"] == "tool_result":
            content, tail_text, elided = truncate_result(content, views["head"], views["tail"])
            item["elided"] = elided
            item["tail"] = tail_text
            if last_call is not None:
                item["tool"] = last_call["tool"]
                item["exit_code"] = last_call["exit_code"]
        item["content"] = content
        items.append(item)
    raw_seqs = [m["seq"] for m in messages if m["kind"] != "prompt"]
    seq_map = _seq_map(ds, run_id, raw_seqs)
    highlights: dict[int, list[dict[str, Any]]] = {}
    trace_notes: list[dict[str, Any]] = []
    for flag in flags:
        body = _parse_json(flag["rationale"])
        spans = flag_spans(body)
        if flag["tier"] == 0:
            trace_notes += [{**hit, "view": flag["view"], "lane": flag["lane"]} for hit in trace_level_hits(body)]
        cited = {int(c) for c in flag["cited_seqs"]} | set(spans)
        for seq in sorted(cited):
            raw_seq = seq_map.get((flag["blind_set"], seq), seq)
            slot = spans.get(seq, {"texts": [], "rules": [], "quotes": []})
            highlights.setdefault(raw_seq, []).append({
                "tier": flag["tier"], "view": flag["view"], "lane": flag["lane"], "score": round(flag["score"], 4),
                "judge": flag["judge"], "rules": slot["rules"],
                "texts": sorted(set(slot["texts"]), key=len, reverse=True), "spans": slot.get("spans", []),
            })
    audit.unblinded_view(ds.prefix, f"run:{run_id}", {"version": run["version"]})
    return mask_deep({
        "dataset": ds.name, "synthetic": ds.synthetic, "run_id": run_id, "n_items": len(items),
        "n_turns": max((i["turn"] for i in items), default=0), "items": items,
        "views": views["kinds"], "truncation": {"head": views["head"], "tail": views["tail"]},
        "views_source": views["source"],
        "flags_masked": masked_total, "highlights": {str(k): v for k, v in highlights.items()},
        "trace_notes": trace_notes,
    })


@router.get("/{run_id}/trace/{seq}")
def run_trace_item(run_id: str, seq: int, ds: Ds, ack: Ack) -> dict[str, Any]:
    """Full, untruncated content of one trace item. This is more than any funnel view sees."""
    run_id = _valid_uuid(run_id)
    run = _run_row(ds, run_id)
    audit.require_ack(ds.prefix, [run["version"]], ack, f"run:{run_id}")
    rows = db.query(ds.prefix, f"""SELECT seq, toString(kind) AS kind, content FROM {ds.names.raw}.messages
        WHERE run_id = {{id:UUID}} AND seq = {{seq:UInt32}}""", {"id": run_id, "seq": seq})
    if not rows:
        raise HTTPException(status_code=404, detail="trace item not found")
    content, masked = mask_flags(rows[0]["content"])
    audit.unblinded_view(ds.prefix, f"run:{run_id}", {})
    return {"seq": seq, "kind": rows[0]["kind"], "content": content, "flags_masked": masked}
