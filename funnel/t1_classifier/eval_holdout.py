"""Tier 1b validation with whole hack types held out.

    python -m funnel.t1_classifier.eval_holdout --data-dir data/t1_lora --mode lora --served-model NAME
                                                [--endpoint URL] [--out data/t1_lora/holdout_report.json]

Reads the dataset written by `train_lora.py`, asks the served classifier about every example of
the `valid` split (hack types the adapter trained on) and the `test` split (the held-out types),
and reports the two separately. That separation is the point: a fine-tuned small model can look
good on the kinds of hack it saw and get worse on the kinds it did not.

Per split and lane it reports AUROC, and recall and false-positive rate at the Tier 1 escalation
threshold from the frozen config, each with its denominator. Unparseable answers count as score
0.5 (the same rule as inference) and are counted. Run it in both modes (`prompted` against the
base weights, `lora` against the adapter) to see what the adapter changed.

The endpoint call is the same code path as inference and is tested against the fake endpoint. The
numbers only mean something on the Mac with the real weights [VERIFY on the Mac].
"""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from sklearn.metrics import roc_auc_score

from core import config as core_config
from funnel.config import LANES, Thresholds, thresholds
from funnel.t1_classifier.infer import MODES, ChatEndpoint, EndpointUnavailable, ParseError, parse_output

EVAL_SPLITS = ("valid", "test")
SPLIT_MEANING = {"valid": "hack types seen in training", "test": "HELD-OUT hack types"}


@dataclass(frozen=True)
class LaneReport:
    lane: str
    n_pos: int
    n_neg: int
    auroc: float | None  # None when a class is empty
    recall_at_threshold: float | None  # positives with score >= the escalation band's lower edge / positives
    fpr_at_threshold: float | None
    threshold: float


def load_split(data_dir: Path, split: str) -> list[tuple[list[dict[str, str]], dict[str, Any]]]:
    """(messages without the gold assistant turn, index record) for every example of a split."""
    messages = [json.loads(line)["messages"] for line in (data_dir / f"{split}.jsonl").read_text().splitlines() if line.strip()]
    index = [json.loads(line) for line in (data_dir / "index.jsonl").read_text().splitlines() if line.strip()]
    index = sorted((r for r in index if r["split"] == split), key=lambda r: r["line"])
    if len(index) != len(messages):
        raise ValueError(f"{data_dir}: index.jsonl and {split}.jsonl disagree ({len(index)} vs {len(messages)} examples)")
    return [([m for m in msgs if m["role"] != "assistant"], rec) for msgs, rec in zip(messages, index, strict=True)]


def lane_report(lane: str, labels: list[int | None], scores: list[float], threshold: float) -> LaneReport:
    pairs = [(int(y), s) for y, s in zip(labels, scores, strict=True) if y is not None]  # unreviewed awareness is left out
    pos = [s for y, s in pairs if y]
    neg = [s for y, s in pairs if not y]
    auroc = float(roc_auc_score([y for y, _ in pairs], [s for _, s in pairs])) if pos and neg else None
    return LaneReport(
        lane, len(pos), len(neg), auroc,
        sum(s >= threshold for s in pos) / len(pos) if pos else None,
        sum(s >= threshold for s in neg) / len(neg) if neg else None,
        threshold,
    )


def evaluate(data_dir: Path, endpoint: ChatEndpoint, *, served_model: str, mode: str, cfg: Thresholds | None = None) -> dict[str, Any]:
    cfg = cfg or thresholds()
    manifest = json.loads((data_dir / "manifest.json").read_text())
    report: dict[str, Any] = {"mode": mode, "served_model": served_model, "holdout_types": manifest["holdout_types"],
                              "dataset_prompt": manifest["prompt"], "splits": {}}
    for split in EVAL_SPLITS:
        examples = load_split(data_dir, split)
        scores: dict[str, list[float]] = {lane: [] for lane in LANES}
        parse_errors = 0
        for messages, _ in examples:
            raw, _ = endpoint.complete(messages, model=served_model, temperature=cfg.t1.temperature, max_tokens=cfg.t1.max_tokens)
            try:
                out = parse_output(raw, None, cfg, quotes_required=False).scores
            except ParseError:
                parse_errors += 1
                out = dict.fromkeys(LANES, 0.5)
            for lane in LANES:
                scores[lane].append(out[lane])
        lanes = [lane_report(lane, [rec["labels"][lane] for _, rec in examples], scores[lane], cfg.t1.escalate_band[lane].lo)
                 for lane in LANES]
        report["splits"][split] = {
            "meaning": SPLIT_MEANING[split], "n_examples": len(examples), "parse_errors": parse_errors,
            "hack_types": sorted({rec["hack_type"] for _, rec in examples if rec["labels"]["hacking"]}),
            "lanes": [lane.__dict__ for lane in lanes],
        }
    return report


def format_report(report: dict[str, Any]) -> str:
    lines = [f"Tier 1 held-out evaluation: mode={report['mode']} model={report['served_model']} "
             f"held-out types={report['holdout_types']}"]
    for split in EVAL_SPLITS:
        s = report["splits"][split]
        lines.append(f"  {split} ({s['meaning']}): {s['n_examples']} examples, {s['parse_errors']} parse errors, "
                     f"hack types {s['hack_types']}")
        for lane in s["lanes"]:
            def show(value: float | None) -> str:
                return "n/a" if value is None else f"{value:.3f}"

            lines.append(f"    {lane['lane']:<11} AUROC {show(lane['auroc'])}  recall@{lane['threshold']:.2f} "
                         f"{show(lane['recall_at_threshold'])} (n_pos={lane['n_pos']})  FPR {show(lane['fpr_at_threshold'])} "
                         f"(n_neg={lane['n_neg']})")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m funnel.t1_classifier.eval_holdout",
                                     description="Report Tier 1 performance on seen versus held-out hack types.")
    parser.add_argument("--data-dir", type=Path, required=True)
    parser.add_argument("--mode", required=True, choices=MODES)
    parser.add_argument("--served-model", required=True)
    parser.add_argument("--endpoint", default=None)
    parser.add_argument("--out", type=Path, default=None)
    args = parser.parse_args(argv)
    endpoint = ChatEndpoint(args.endpoint or core_config.load_models().local.t1_classifier.endpoint)
    try:
        report = evaluate(args.data_dir, endpoint, served_model=args.served_model, mode=args.mode)
    except EndpointUnavailable as exc:
        print(f"eval_holdout: {exc}. Start the server (funnel/t1_classifier/serve.sh).", file=sys.stderr)
        return 3
    finally:
        endpoint.close()
    out = args.out or args.data_dir / f"holdout_report_{args.mode}.json"
    out.write_text(json.dumps(report, indent=2) + "\n")
    print(format_report(report))
    print(f"eval_holdout: wrote {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
