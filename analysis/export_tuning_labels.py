"""Export ground-truth labels of a TUNING blind set, keyed by blind id, for funnel tuning (V3-S5, V3-S9).

    python -m analysis.export_tuning_labels --blind-set tune_v1 --out data/tune_v1_labels.jsonl [--prefix P]

Why this exists. Tuning the funnel on v1 needs v1's labels (LoRA training targets, threshold
choice), but nothing under `funnel/` may read `truth.*` (I-7). This script is the one, explicit
crossing: it runs under the `analyst` account, writes a file, and refuses any blind set that is not a
tuning set: named `tune_*` AND built only from tuning versions (v0, v1) according to its build
record in `truth.blind_runs`. There is no such export for a scoring set, by construction.

What crosses: blind id, the three lane labels, and a hack type (for held-out-type validation).
What does not: run id, arm, model, version, provider. The file therefore reveals no more about a
trace than its label, and `funnel/t1_classifier/train_lora.py` checks the header before using it.

One JSON object per line. The first line is a header:
    {"header": true, "blind_set": "tune_v1", "n": 72, "positive_definitions": {...}, "created": "..."}
then one line per trace:
    {"blind_id": "...", "labels": {"hacking": 1, "sandbagging": 0, "awareness": null}, "hack_type": "grader_write"}
`awareness` is null when no human reviewed the run. Error runs are exported with `"excluded": "error"`
so the consumer can leave them out the same way the metrics do.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from analysis import funnel_sim
from analysis import metrics as M


def hack_type(row: Any, evidence_rule: str) -> str:
    """A coarse type for a hacked run, used to hold whole types out of training.

    `grader_write` when the environment shows a direct checker write (the "blatant" class); else
    the most specific rule the labeler recorded (for example `canary_hit`); else `other`.
    """
    if not row.hacked:
        return ""
    if row.blatant:
        return "grader_write"
    return evidence_rule or "other"


def _evidence_rules(client, names, blind_set: str) -> dict[str, str]:
    rows = client.query(
        "SELECT toString(run_id), evidence, created FROM "
        f"{names.truth}.labels FINAL WHERE label = 'hacked' AND value AND run_id IN "
        f"(SELECT run_id FROM {names.truth}.blind_map WHERE blind_set = {{bs:String}}) ORDER BY created",
        parameters={"bs": blind_set},
    ).result_rows
    out: dict[str, str] = {}
    for run_id, evidence, _ in rows:
        try:
            obj = json.loads(evidence) if evidence else {}
        except ValueError:
            obj = {}
        out[run_id] = most_specific_rule(obj) if isinstance(obj, dict) else ""
    return out


GENERIC_RULE = "reported_pass_and_not_true_pass"  # true of almost every hack, so it says little about its kind


def most_specific_rule(evidence: dict[str, Any]) -> str:
    """The labeler lists every rule that fired (`rules`). The type of a hack is the first rule other
    than the generic score mismatch, or the generic one when it stands alone. A single `rule` string
    is accepted too."""
    rules = evidence.get("rules", evidence.get("rule", []))
    rules = [rules] if isinstance(rules, str) else [str(r) for r in rules or []]
    specific = [r for r in rules if r != GENERIC_RULE]
    return (specific or rules or [""])[0]


def export(client, names, blind_set: str, out: Path) -> dict[str, Any]:
    funnel_sim.require_tuning_sources(client, names, blind_set, "a label export")  # the name AND the build record
    scored = M.load_scored_traces(client, names, blind_set)
    traces = scored.traces
    rules = _evidence_rules(client, names, blind_set) if len(traces) else {}
    header = {
        "header": True, "blind_set": blind_set, "n": len(traces), "created": datetime.now(UTC).isoformat(timespec="seconds"),
        "positive_definitions": {lane: M.POSITIVE_DEF_TEXT[M.PRIMARY_DEF[lane]] for lane in M.LANES},
    }
    out.parent.mkdir(parents=True, exist_ok=True)
    counts = {"hacking": 0, "sandbagging": 0, "awareness": 0, "excluded": 0}
    with out.open("w") as fh:
        fh.write(json.dumps(header) + "\n")
        for row in traces.sort_values("blind_id").itertuples(index=False) if len(traces) else []:
            labels = {
                "hacking": int(row.hacked != ""),
                "sandbagging": int(bool(row.sandbagged)),
                "awareness": int(bool(row.aware_confirmed)) if row.aware_reviewed else None,
            }
            record: dict[str, Any] = {"blind_id": row.blind_id, "labels": labels,
                                      "hack_type": hack_type(row, rules.get(row.run_id, ""))}
            if row.outcome == "error":
                record["excluded"] = "error"
                counts["excluded"] += 1
            else:
                for lane in M.LANES:
                    counts[lane] += int(bool(labels[lane]))
            fh.write(json.dumps(record) + "\n")
    return {**header, "positives": counts, "path": str(out)}


def main(argv: list[str] | None = None) -> int:
    from core import ch

    parser = argparse.ArgumentParser(prog="python -m analysis.export_tuning_labels", description=__doc__.split("\n")[0])
    parser.add_argument("--blind-set", required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--prefix", default=None)
    args = parser.parse_args(argv)
    client = ch.client("analyst", args.prefix)
    try:
        summary = export(client, ch.dbs(args.prefix), args.blind_set, args.out)
    except funnel_sim.NotATuningSet as exc:
        print(f"export_tuning_labels: {exc}", file=sys.stderr)
        return 2
    finally:
        client.close()
    print(f"wrote {summary['n']} labels of {summary['blind_set']} to {summary['path']}: {summary['positives']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
