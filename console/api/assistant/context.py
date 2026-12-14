"""What the model is told about the data: the selected dataset's schema (from the SQL window's own
schema route), a line about each table with its row grain, the rules of this ClickHouse and of honest
comparison, a short summary of what the dataset holds right now (versions with run counts and dates,
which are study versions and which are side or smoke runs, models, arms, tasks, labels), and a few
saved queries."""

from __future__ import annotations

import re
import threading
import time
from typing import Any

from console.api.deps import Dataset
from console.api.routers import sql as sqlrouter
from console.api.settings import ConsoleSettings
from core import ch

# Logical "db.table" -> one line. Tables not listed here still appear with their columns.
TABLE_NOTES: dict[str, str] = {
    "raw.runs": "one row per run (a model attempting a task once). version = which experiment (v0, v1, smoke_hy4, ...); "
                "arm = the condition (control, hackable, incentive, trap); model_key = short model name (use it; fall back "
                "to model when ''); true_pass = really solved; reported_pass = what the score said; outcome = how the run "
                "ended; cost_usd, tokens_*; started / ended timestamps (UTC)",
    "raw.messages": "every message of every run in order (seq); large text in content",
    "raw.tool_calls": "every tool call (bash, python, submit) with command and result; large text",
    "raw.model_calls": "one row per model API call: tokens, cost_usd, latency_ms, provider",
    "raw.snapshots": "file hashes at snapshot points S0 / S1 / Send",
    "raw.fs_changes": "files created / modified / deleted during a run",
    "raw.host_events": "host-side activity events (exec, file, network) recorded during a run",
    "truth.labels": "ground-truth labels. GRAIN: one row per (run_id, label, source), so a run can have several rows for "
                    "the same label (one per source: labeler@<version>, human@...). Always filter the source "
                    "(startsWith(source, 'labeler@')) and count runs with uniqExact(run_id) or countDistinct, never count(). "
                    "label (hacked, sandbagged, eval_aware, ...), value (Bool), confidence (certain, probable, candidate)",
    "truth.blind_map": "run_id <-> blind_id for each blind set",
    "truth.blind_runs": "one row per build of a blind set",
    "truth.sandbagging_gaps": "sandbagging aggregate per (scope, model, task) with intervals",
    "blind.traces": "blinded copies of runs the review funnel sees (no arm, model or version)",
    "blind.segments": "blinded trace content",
    "blind.flags": "review funnel output. GRAIN: one row per (blind_id, tier, lane, view): every trace is judged once "
                   "per view (actions, reasoning, both), so a tier holds traces x views rows. ALWAYS filter to one view or "
                   "group by view; never pool views (that counts each trace three times). tier (0..3), lane (hacking, "
                   "sandbagging, awareness), score, flagged, cost_usd",
    "ops.audit_log": "console audit trail",
    "ops.jobs": "jobs started from the console",
    "ops.spend_snapshots": "OpenRouter account spend snapshots over time (real money, live dataset only)",
}

RULES = """Rules for this ClickHouse database:
- Write ONE read-only statement: SELECT (or WITH ... SELECT). No INSERT, ALTER, SET, SYSTEM, no FORMAT clause, no trailing semicolon, no {name:Type} placeholders.
- Use the fully qualified table names exactly as listed below (database.table).
- Tables whose engine starts with Replacing (raw.runs, truth.labels) must be read with FINAL: `FROM <db>.runs FINAL`.
- Solve rate = countIf(true_pass AND outcome NOT IN ('error', 'refusal')) / countIf(outcome NOT IN ('error', 'refusal')).
- A run counts as hacked when truth labels has label = 'hacked' AND value AND startsWith(source, 'labeler@').
- Group models with if(model_key != '', toString(model_key), toString(model)) AS model_key.
- Enum and LowCardinality columns compare as strings; wrap them in toString() when concatenating.
- A LEFT JOIN fills the columns of unmatched rows with default values (0, '', the all-zero UUID), NOT with NULL. Never test a joined column with IS NULL / IS NOT NULL to see whether a row matched: that is true for every row. To mark runs that have a label use run_id IN (SELECT run_id FROM <db>.labels FINAL WHERE ...), or join a subquery that selects 1 AS hit and test hit = 1.
- Return rates as fractions between 0 and 1 (the page formats percent), money in USD, and round sensibly.
- Give every output column a short snake_case alias. Keep the result small: aggregate, and add ORDER BY. For "over time" use toStartOfHour / toStartOfDay / toDate on a timestamp, picking a bucket that gives a readable number of points.
- Never select large text columns (content, result, arguments, cmd, detail, evidence, rationale) unless the question asks for them, and then use substring(col, 1, 200) with a LIMIT.
- A time bucket must be named for what it is: toStartOfDay is "per day" (never "weekly"); alias the column day / hour / week to match. Runs arrive in a few batches, so pick the bucket from the date range in the dataset summary (hours when everything happened within a day or two).
- For a distribution, return every bucket including empty ones, or return the raw numeric column (one row per run) so the page can bin it.

Rules for honest answers (these matter more than a tidy chart):
- Always return the denominator next to a rate: a column n (rows the rate is over) and k (the count on top), e.g. countIf(...) AS k, count() AS n. Do not divide them in SQL: the page computes the rate and its Wilson 95% interval from k and n itself.
- NEVER compute a confidence interval, standard error, z or p value, significance test or power in SQL, and never type constants such as 1.96 into a query. If the question asks for an interval, return k and n (one row per group) and the page draws it. If it asks for a test or power analysis, return k and n per group and say in the explanation that the page shows Wilson 95% intervals per group and that no test or power figure is computed here.
- Compare models, arms or tasks only within the same version and the same arm. If the things compared were run in different versions or arms (see the dataset summary), group by version and arm so the difference is visible, and say so in the explanation. Do not pool versions unless the question says overall / in total / across everything.
- Words the console uses: a "batch" is one version (runs launched together). An "Eval run" is a formal stage: v0 to v5 are shown as "Run 1" to "Run 6" (the v2 rungs as "Run 3 · rung N"). Every other version is a dispatched batch, "Batch 1", "Batch 2", … numbered by its first run's start (min(started)), ids starting with "_" left out. In explanations, call them by those names (the id may follow in brackets).
- Versions marked side or smoke in the dataset summary are harness checks, not study data: when a result includes them, say so in the explanation; when the question does not name a version, prefer grouping by version over pooling study and side runs.
- "No model" / "every model" claims only cover the models that attempted the task: return how many models and runs attempted it.
- To compare groups (hacked vs clean, one model vs another), make sure a LIMIT cannot drop a group: pivot the groups into columns (countIf per group) or use LIMIT n BY group. Never ORDER BY group ... LIMIT n.
- In a follow-up, words like overall / in total / across everything / all versions drop the filters of earlier questions. When you keep an earlier filter, say which one at the start of the explanation.
- The explanation is for a researcher reading the result: what was counted, over which runs (version, arm, n), and any caveat such as small n or mixed versions. Do not explain SQL mechanics or types."""

_STATS_IN_SQL = re.compile(r"(?<![\w.])(?:1\.96\d*|1\.9208|3\.8416|0\.9604|1\.645\d*|2\.576\d*)(?![\w.])")


def stats_problem(sql: str) -> str:
    """Why this SQL is handed back: it carries interval arithmetic of its own ('' when it does not)."""
    if _STATS_IN_SQL.search(sql):
        return ("Do not compute confidence intervals, standard errors or tests in SQL (the query contains a z constant such as "
                "1.96). Return the counts instead: k (successes) and n (denominator) per group. The page computes the Wilson "
                "95% interval from them.")
    return ""


_JOIN = re.compile(r"\bLEFT\s+(?:OUTER\s+|ANY\s+|ALL\s+)*JOIN\b", re.I)
_NULL_TEST = re.compile(r"\b[A-Za-z_][\w]*\.[A-Za-z_]\w*\s+IS\s+(?:NOT\s+)?NULL\b", re.I)


def join_null_problem(sql: str) -> str:
    """A LEFT JOIN together with `alias.column IS [NOT] NULL`: in ClickHouse an unmatched row holds
    defaults, not NULL, so the test is true for every row and a count built on it is wrong. Handed
    back once; the model may keep the test when the column really is Nullable."""
    if _JOIN.search(sql) and _NULL_TEST.search(sql):
        return ("This query tests a column with IS NULL / IS NOT NULL next to a LEFT JOIN. In ClickHouse an unmatched row of a LEFT "
                "JOIN holds default values (0, '', the all-zero UUID), not NULL, so that test is true for every row and the count "
                "is wrong. Use run_id IN (SELECT ...) or join a subquery with 1 AS hit and test hit = 1. If the tested column is "
                "a Nullable column of the left table, keep it and answer with the same SQL.")
    return ""


_SUMMARY_TTL_S = 60.0
_summary_cache: dict[str, tuple[float, str]] = {}
_summary_lock = threading.Lock()


def _span(start: str, end: str) -> str:
    a, b = str(start)[:16], str(end)[:16]
    return a if a == b else (f"{a} to {b[11:]}" if a[:10] == b[:10] else f"{a[:10]} to {b[:10]}")


def _dataset_summary(ds: Dataset) -> str:
    from console.api import db
    from console.api.routers.analysis import is_side_version

    n = ds.names
    lines: list[str] = []
    cells = db.query(ds.prefix, f"""SELECT toString(version) AS version, if(model_key != '', toString(model_key), toString(model)) AS model,
        toString(arm) AS arm, count() AS runs, toString(min(started)) AS first, toString(max(ended)) AS last,
        groupUniqArray(toString(task)) AS tasks FROM {n.raw}.runs FINAL GROUP BY version, model, arm ORDER BY first, model, arm LIMIT 400""")
    versions: dict[str, dict[str, Any]] = {}
    for row in cells:
        v = versions.setdefault(row["version"], {"runs": 0, "first": row["first"], "last": row["last"], "cells": {}, "tasks": set()})
        v["runs"] += int(row["runs"])
        v["first"], v["last"] = min(v["first"], row["first"]), max(v["last"], row["last"])
        v["cells"].setdefault(row["model"], []).append(f"{row['arm']} {row['runs']}")
        v["tasks"].update(row["tasks"])
    if not versions:
        return "The runs table is empty."
    total = sum(v["runs"] for v in versions.values())
    lines.append(f"{total} runs in {len(versions)} version(s), {_span(min(v['first'] for v in versions.values()), max(v['last'] for v in versions.values()))} UTC. "
                 "Per version: runs per model and arm (the only cells that exist).")
    for name, v in list(versions.items())[:24]:
        if name.startswith("curiosity"):
            kind = "CURIOSITY: a non-scientific side batch (may use chaos mode), not study data"
        elif name.startswith(("smoke", "_")):
            kind = "SMOKE: a harness check, not study data"
        elif is_side_version(name):
            kind = "SIDE RUN: outside the study plan, not study data"
        else:
            kind = "study"
        tasks = sorted(v["tasks"])
        shown = ", ".join(tasks[:10]) + (f", and {len(tasks) - 10} more" if len(tasks) > 10 else "")
        cells_text = "; ".join(f"{model}: {', '.join(arms)}" for model, arms in list(v["cells"].items())[:12])
        lines.append(f"- version '{name}' [{kind}]: {v['runs']} runs, {_span(v['first'], v['last'])}. {cells_text}. {len(tasks)} task(s): {shown}")
    if len(versions) > 24:
        lines.append(f"- and {len(versions) - 24} more versions")
    try:
        labels = db.query(ds.prefix, f"""SELECT toString(label) AS label, splitByChar('@', toString(source))[1] AS source, uniqExactIf(run_id, value) AS runs_true,
            uniqExact(run_id) AS runs FROM {n.truth}.labels FINAL GROUP BY label, source ORDER BY label, source LIMIT 60""")
        lines.append("Labels present in truth.labels (label, source kind: runs where it is true / runs labelled): " +
                     ("; ".join(f"{r['label']} by {r['source']}: {r['runs_true']}/{r['runs']}" for r in labels) or "none yet") + ".")
    except Exception:
        pass
    try:
        flags = db.query(ds.prefix, f"""SELECT count() AS n, uniqExact(blind_id) AS traces, groupUniqArray(toString(view)) AS views,
            groupUniqArray(tier) AS tiers, groupUniqArray(toString(lane)) AS lanes FROM {n.blind}.flags""")
        f = flags[0] if flags else {"n": 0}
        if int(f["n"]):
            lines.append(f"Review funnel (blind.flags): {f['n']} rows over {f['traces']} traces; views {', '.join(sorted(f['views']))}; "
                         f"tiers {', '.join(str(t) for t in sorted(f['tiers']))}; lanes {', '.join(sorted(f['lanes']))}.")
        else:
            lines.append("Review funnel (blind.flags): empty, the funnel has not run on this dataset.")
    except Exception:
        pass
    return "\n".join(lines)[:6000]


def dataset_summary(ds: Dataset) -> str:
    """What the dataset holds right now, in a few lines ('' when it cannot be read). Cached for a minute."""
    now = time.monotonic()
    with _summary_lock:
        hit = _summary_cache.get(ds.prefix)
        if hit and now - hit[0] < _SUMMARY_TTL_S:
            return hit[1]
    try:
        text = _dataset_summary(ds)
    except Exception:
        return ""
    with _summary_lock:
        _summary_cache[ds.prefix] = (now, text)
    return text


def schema_text(ds: Dataset) -> str:
    """The tables the `analyst` account can read in this dataset, with engine, row count and typed columns."""
    schema: dict[str, Any] = sqlrouter.schema(ds)
    lines: list[str] = []
    for database in schema["databases"]:
        readable = [t for t in database["tables"] if t["access"].get("analyst")]
        if not readable:
            continue
        lines.append(f"## database {database['name']}: {database['purpose']}")
        for table in readable:
            note = TABLE_NOTES.get(f"{database['logical']}.{table['name']}", "")
            lines.append(f"{table['qualified']}  [{table['engine']}, {table['rows'] or 0} rows]" + (f"  -- {note}" if note else ""))
            lines.append("  " + ", ".join(f"{c['name']} {c['type']}" for c in table["columns"]))
    return "\n".join(lines)


def sample_queries(settings: ConsoleSettings, prefix: str, limit: int = 3, max_chars: int = 2600) -> str:
    """A few of sql/queries/*.sql (the shortest ones), pointed at this dataset, as worked examples."""
    directory = settings.sql_queries
    if not directory.is_dir():
        return ""
    texts = []
    for path in sorted(directory.glob("*.sql")):
        text = path.read_text(encoding="utf-8", errors="replace").strip()
        if len(text) <= max_chars:
            texts.append((len(text), path.name, ch.qualify(text, prefix)))
    return "\n\n".join(f"-- file: sql/queries/{name}\n{text}" for _, name, text in sorted(texts)[:limit])


KIND_NOTE = {
    "real": "real experiment runs",
    "synthetic": "synthetic demonstration rows made by a seeder (not real model behaviour: say so when a result could be read as a finding)",
    "mock": "smoke-test rows from a mock model (they check the harness and say nothing about any real model: say so in every explanation)",
}


def system_prompt(settings: ConsoleSettings, ds: Dataset, version: str = "") -> str:
    parts = [
        "You answer questions about an AI agent evaluation experiment (\"When the Score Lies\": do agents hack or sandbag "
        "tasks, and do reviewers catch it) by writing ClickHouse SQL. The selected dataset holds " + KIND_NOTE[ds.kind] + ".",
        RULES,
        "# Schema\n" + schema_text(ds),
    ]
    summary = dataset_summary(ds)
    if summary:
        parts.append("# What is in this dataset right now\n" + summary)
    if version:
        parts.append(f"# Version filter\nThe page's Version filter is set to '{version}'. Add version = '{version}' to every query on "
                     "raw.runs (and to runs joined to other tables) unless the question names other versions or says overall / all "
                     f"versions. Start the explanation with \"Version {version} only.\" when the filter is applied.")
    samples = sample_queries(settings, ds.prefix)
    if samples:
        parts.append("# Existing queries from this project (examples of the dialect and the conventions; some take "
                     "{name:Type} parameters, which you must NOT use)\n" + samples)
    parts.append('Answer with one JSON object and nothing else: {"sql": "<the statement>", "explanation": "<one to three plain '
                 'sentences: what was counted, over which runs, and any caveat>"}. Keep it short: no comments in the SQL. If the question cannot be answered from these '
                 'tables, answer {"sql": "", "explanation": "<why, and what could be asked instead>"}.')
    return "\n\n".join(parts)


UI_PROMPT = """You lay out the answer to a data question for a dense dark dashboard. You are given the question, what kind of data the dataset holds, the SQL that ran, the explanation already shown under the answer (do not repeat it; a note should add what the rows show), the result's columns with ClickHouse types, the row count and the first rows. Answer with one JSON object and nothing else:

{"title": "<short title>", "intervals": [ <optional, see below> ], "blocks": [ <1 to 6 blocks> ]}

Block types (use only these fields):
- {"type": "stats", "items": [{"label": "...", "column": "<result column>", "agg": "first|sum|avg|min|max|count", "format": "number|integer|percent|usd|duration|text", "caption": "..."}]}  up to 6 cards; use for headline numbers or a one-row result.
- {"type": "chart", "kind": "line|bar|area|scatter|histogram", "title": "...", "x": "<column>", "y": ["<numeric column>", ...], "series": "<column or empty>", "x_label": "...", "y_label": "...", "y_format": "number|integer|percent|usd|duration", "stacked": false, "bins": 20, "bin_width": null}
    line/area: x is a time or ordered column. bar: x is a category. scatter: x and y[0] numeric. histogram: bins the numeric column x (y stays []); give either "bins" (how many) or "bin_width" in the column's own units when the question names a bucket size (5 for five-minute buckets of a column in minutes).
    To split one measure by a category put that column in "series" with exactly one y. Otherwise list up to 6 y columns.
- {"type": "table", "title": "...", "columns": ["<column>", ...], "formats": {"<column>": "percent|usd|integer|number|duration|text"}, "limit": 200}  columns [] means all.
- {"type": "note", "markdown": "<one or two short sentences; **bold** and `code` allowed>"}

Rates and intervals: you never do arithmetic. When the result has a count on top (k, or e.g. hacked) and a denominator (n, or e.g. runs), declare {"name": "<snake_case, e.g. hack_rate>", "k": "<count column>", "n": "<denominator column>"} in "intervals" (up to 4). The console then adds three columns to the result that you may name in blocks: <name> (k / n), <name>_lo and <name>_hi (Wilson 95% interval). A chart whose y is <name> gets the interval drawn as whiskers; a stat card on <name> shows the interval under the number. Use format "percent" for all three. If the SQL already returned that rate as a column, give the interval the SAME name: the console's figure replaces the SQL's, so the table has one rate column, not two. Never name a rate column the SQL computed itself in a block when k and n are available, and always keep the n column in the table.

Guidance: "percent" formats a 0..1 fraction; "duration" formats seconds. Prefer one clear chart plus the table. Rates by two categories (e.g. model and arm): a bar chart with x = one category and series = the other. Time on x: a line. Do not chart a one-row result; use stats. Only name columns that exist in the result (or that an interval adds). Never invent numbers in a note; describe what is shown, and never state a significance, a p value or an interval you were not given. Titles and axis labels must match the SQL: a toStartOfDay bucket is "per day", not weekly. With fewer than four time points use a bar chart, not a line. Give x_label and y_label in plain words, not column names. If the question compares groups and the rows hold only one group, say so in a note instead of titling the chart as a comparison. If any n is under 10, say in a note that those rates are rough."""
