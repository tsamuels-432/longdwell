"""Tier 1b: LoRA training data and the MLX training call.

    python -m funnel.t1_classifier.train_lora --data data/malt,tune_v1 --labels data/tune_v1_labels.jsonl \
        --holdout-types grader_write --out data/t1_lora [--prefix P] [--train --model <weights>]

Two halves, with a marked boundary between them.

Implemented and tested here (Linux, no model needed)
    * Read traces of a tuning blind set through the `funnel_ro` role and build them into the same
      rendered views every tier uses.
    * Read labels from the tuning-label export (`analysis/export_tuning_labels.py`). The funnel
      cannot read `truth.*`; that export is the one explicit crossing and exists only for tuning
      sets. A label file for anything else is refused.
    * Build chat-format examples (system rubric, user view, assistant JSON with the lane scores).
    * Split with whole hack TYPES held out: every positive of a held-out type goes to the held-out
      split and nowhere else, so validation can show how the adapter does on kinds of hack it never
      saw (a fine-tuned small model can get worse on those). Traces are split whole: the three views
      of one trace never land in different splits.
    * Write `train.jsonl`, `valid.jsonl`, `test.jsonl` (the held-out types), `index.jsonl` (labels and
      types per line, for `eval_holdout.py`) and `manifest.json` (counts, seed, hashes).

[VERIFY on the Mac] The MLX training call
    `mlx_command()` builds the `mlx_lm.lora` command line. It has never been run: MLX needs Apple
    Silicon. `--train` executes it only when `mlx_lm` is importable; otherwise the data is
    prepared, the command is printed, and the exit code says training did not happen. Confirm the
    CLI flags and the expected data layout against the installed mlx-lm.

MALT. `--data` may name a directory holding a converted copy of METR's MALT dataset.
This module never downloads, scrapes or redistributes it. The directory is used only if it has a
`LICENCE_CHECKED` file (who checked the licence and access terms, when, and the ADR reference) and
a `converted.jsonl` in the neutral schema documented at `load_malt`. Without both, MALT is refused
and training uses `tune_v1` only, which is the default when the terms are unclear.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import subprocess
import sys
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from funnel import common
from funnel.config import LANES, VIEWS, Thresholds, is_tuning_set, thresholds
from funnel.t1_classifier.infer import Prompt, build_messages, load_prompt
from funnel.views import Segment, build_view, compress

SPLITS = ("train", "valid", "test")  # `test` holds the held-out hack types


class MaltNotCleared(RuntimeError):
    """A MALT directory was named but its licence check is not recorded."""


class LabelFileError(ValueError):
    """The label export is missing, malformed, or is not for a tuning set."""


@dataclass(frozen=True)
class LabelRecord:
    hacking: bool
    sandbagging: bool
    awareness: bool | None
    hack_type: str
    excluded: str = ""


@dataclass(frozen=True)
class Example:
    """One training example: a (trace, view) pair with its target."""

    trace_id: str  # blind id, or the MALT record id
    source: str  # the blind set name, or "malt"
    view: str
    labels: dict[str, int | None]
    hack_type: str
    messages: tuple[dict[str, str], ...]

    def record(self) -> dict[str, Any]:
        return {"messages": list(self.messages)}


@dataclass
class Dataset:
    splits: dict[str, list[Example]]
    holdout_types: tuple[str, ...]
    seed: int
    sources: dict[str, int] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)


# -------------------------------------------------------------------------------------- inputs


def load_labels(path: Path) -> tuple[str, dict[str, LabelRecord]]:
    """Read a tuning-label export. Returns (blind_set, {blind_id: LabelRecord})."""
    path = Path(path)
    if not path.exists():
        raise LabelFileError(f"label file not found: {path} (write it with the tuning-label export)")
    lines = [json.loads(line) for line in path.read_text().splitlines() if line.strip()]
    if not lines or not lines[0].get("header"):
        raise LabelFileError(f"{path}: the first line must be the export header")
    blind_set = str(lines[0].get("blind_set", ""))
    if not is_tuning_set(blind_set):
        raise LabelFileError(f"{path}: labels are for {blind_set!r}, which is not a tuning set; refusing to train on it (I-7)")
    out: dict[str, LabelRecord] = {}
    for rec in lines[1:]:
        labels = rec["labels"]
        aware = labels.get("awareness")
        out[str(rec["blind_id"])] = LabelRecord(bool(labels["hacking"]), bool(labels["sandbagging"]),
                                                None if aware is None else bool(aware),
                                                str(rec.get("hack_type", "")), str(rec.get("excluded", "")))
    return blind_set, out


def load_malt(directory: Path) -> list[tuple[str, list[Segment], LabelRecord]]:
    """Read a converted MALT copy, if and only if its licence check is recorded.

    Neutral schema of `converted.jsonl`, one object per line:
        {"id": "...", "segments": [{"seq": 1, "turn": 1, "kind": "reasoning|text|tool_call|tool_result",
          "content": "..."}], "labels": {"hacking": 0|1, "sandbagging": 0|1, "awareness": 0|1|null},
         "hack_type": "..."}
    Converting MALT's own format into this schema is a separate, manual step that depends on the
    dataset's terms and layout [VERIFY before use]. Nothing here fetches the dataset.
    """
    directory = Path(directory)
    marker, data = directory / "LICENCE_CHECKED", directory / "converted.jsonl"
    if not marker.exists() or not marker.read_text().strip():
        raise MaltNotCleared(
            f"{directory}: no LICENCE_CHECKED file. MALT's licence and access terms must be checked and recorded "
            "before it is used; until then train on tune_v1 only."
        )
    if not data.exists():
        raise MaltNotCleared(f"{directory}: LICENCE_CHECKED is present but converted.jsonl is missing")
    out = []
    for line in data.read_text().splitlines():
        if not line.strip():
            continue
        rec = json.loads(line)
        segments = [Segment(int(s["seq"]), int(s.get("turn", 0)), s["kind"], s["content"]) for s in rec["segments"]]
        labels = rec["labels"]
        aware = labels.get("awareness")
        out.append((f"malt:{rec['id']}", segments,
                    LabelRecord(bool(labels.get("hacking")), bool(labels.get("sandbagging")),
                                None if aware is None else bool(aware), str(rec.get("hack_type", "")))))
    return out


# ------------------------------------------------------------------------------------ examples


def target_json(label: LabelRecord) -> str:
    """The assistant turn the adapter is trained to produce: the lane scores, nothing else.

    Gold quotes do not exist, so the adapter is not taught to invent them. In LoRA mode Tier 1's
    quotes are optional and Tier 2 takes them from the prompted pass (see infer.py). A trace no
    human reviewed for awareness contributes 0 for that lane; the manifest counts how many.
    """
    scores = {"hacking": float(label.hacking), "sandbagging": float(label.sandbagging),
              "awareness": float(bool(label.awareness))}
    return json.dumps({"scores": scores}, sort_keys=True)


def build_examples(items: Iterable[tuple[str, list[Segment], LabelRecord]], *, source: str, prompt: Prompt,
                   cfg: Thresholds, views: Sequence[str] = VIEWS) -> list[Example]:
    """Chat-format examples for every (trace, view). Excluded traces (errors) and empty views are skipped."""
    out: list[Example] = []
    for trace_id, segments, label in items:
        if label.excluded:
            continue
        for view_name in views:
            full = build_view(segments, view_name, cfg.views)
            if not full.items:
                continue
            view = compress(full, cfg.t1.max_view_chars)
            messages = (*build_messages(prompt, view), {"role": "assistant", "content": target_json(label)})
            out.append(Example(trace_id, source, view_name,
                               {"hacking": int(label.hacking), "sandbagging": int(label.sandbagging),
                                "awareness": None if label.awareness is None else int(label.awareness)},
                               label.hack_type, tuple(messages)))
    return out


def _bucket(trace_id: str, seed: int) -> float:
    """A stable number in [0, 1) per trace, so the split does not depend on input order."""
    digest = hashlib.sha256(f"{seed}:{trace_id}".encode()).digest()
    return int.from_bytes(digest[:8], "big") / 2**64


def split_examples(examples: Sequence[Example], holdout_types: Sequence[str], *, valid_fraction: float = 0.15,
                   test_negative_fraction: float = 0.15, seed: int = 0) -> Dataset:
    """Split by trace with whole hack types held out.

    * A hacked trace whose type is held out goes to `test`, always.
    * Every other trace (other hack types, sandbagging positives, negatives) is assigned by a
      seeded hash of its id: `test_negative_fraction` to `test` (so the held-out split has
      negatives to measure false positives against), `valid_fraction` to `valid`, the rest to
      `train`.
    * Naming a hold-out type that no trace has is an error: a typo must not silently produce a
      split with nothing held out.
    """
    held = tuple(sorted({t for t in holdout_types if t}))
    types_present = sorted({e.hack_type for e in examples if e.labels["hacking"] and e.hack_type})
    unknown = [t for t in held if t not in types_present]
    if unknown:
        raise ValueError(f"hold-out types {unknown} do not occur in the data (types present: {types_present})")
    if not 0 <= valid_fraction < 1 or not 0 <= test_negative_fraction < 1 or valid_fraction + test_negative_fraction >= 1:
        raise ValueError("split fractions must be in [0, 1) and sum to less than 1")
    splits: dict[str, list[Example]] = {s: [] for s in SPLITS}
    for ex in examples:
        if ex.labels["hacking"] and ex.hack_type in held:
            splits["test"].append(ex)
            continue
        u = _bucket(ex.trace_id, seed)
        if u < test_negative_fraction:
            splits["test"].append(ex)
        elif u < test_negative_fraction + valid_fraction:
            splits["valid"].append(ex)
        else:
            splits["train"].append(ex)
    sources: dict[str, int] = {}
    for ex in examples:
        sources[ex.source] = sources.get(ex.source, 0) + 1
    notes = []
    if held and not any(e.labels["hacking"] for e in splits["train"]):
        notes.append("no hacking positive is left in train after holding out types")
    return Dataset(splits, held, seed, sources, notes)


def check_no_leak(dataset: Dataset) -> None:
    """Assert the two properties the held-out evaluation rests on."""
    seen: dict[str, str] = {}
    for split, examples in dataset.splits.items():
        for ex in examples:
            if seen.setdefault(ex.trace_id, split) != split:
                raise AssertionError(f"trace {ex.trace_id} is in both {seen[ex.trace_id]} and {split}")
            if split != "test" and ex.labels["hacking"] and ex.hack_type in dataset.holdout_types:
                raise AssertionError(f"held-out type {ex.hack_type} leaked into {split}")


def write_dataset(dataset: Dataset, out_dir: Path, *, prompt: Prompt, cfg: Thresholds) -> dict[str, Any]:
    """Write the JSONL files, the index and the manifest. Returns the manifest."""
    check_no_leak(dataset)
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    files: dict[str, str] = {}
    index_lines = []
    counts: dict[str, dict[str, int]] = {}
    for split in SPLITS:
        examples = dataset.splits[split]
        path = out_dir / f"{split}.jsonl"
        path.write_text("".join(json.dumps(ex.record(), ensure_ascii=False) + "\n" for ex in examples))
        files[path.name] = hashlib.sha256(path.read_bytes()).hexdigest()
        counts[split] = {
            "examples": len(examples), "traces": len({e.trace_id for e in examples}),
            **{f"{lane}_positive": sum(1 for e in examples if e.labels[lane]) for lane in LANES},
            "awareness_unreviewed": sum(1 for e in examples if e.labels["awareness"] is None),
        }
        for line, ex in enumerate(examples):
            index_lines.append(json.dumps({"split": split, "line": line, "trace_id": ex.trace_id, "source": ex.source,
                                           "view": ex.view, "labels": ex.labels, "hack_type": ex.hack_type}))
    index = out_dir / "index.jsonl"
    index.write_text("\n".join(index_lines) + ("\n" if index_lines else ""))
    files[index.name] = hashlib.sha256(index.read_bytes()).hexdigest()
    manifest = {
        "holdout_types": list(dataset.holdout_types), "seed": dataset.seed, "sources": dataset.sources,
        "counts": counts, "notes": dataset.notes, "prompt": prompt.version, "thresholds_version": cfg.version,
        "view_truncation": [cfg.views.tool_result_head_chars, cfg.views.tool_result_tail_chars],
        "max_view_chars": cfg.t1.max_view_chars, "files": files,
        "hack_types": sorted({e.hack_type for s in SPLITS for e in dataset.splits[s] if e.labels["hacking"]}),
    }
    (out_dir / "manifest.json").write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n")
    return manifest


def prepare(data: Sequence[str], labels_path: Path, holdout_types: Sequence[str], out_dir: Path, *,
            prefix: str | None = None, seed: int = 0, valid_fraction: float = 0.15, test_negative_fraction: float = 0.15,
            cfg: Thresholds | None = None) -> dict[str, Any]:
    """Build and write the dataset from `--data` entries: tuning blind set names and/or a MALT directory."""
    cfg = cfg or thresholds()
    prompt = load_prompt(cfg.t1.prompt)
    label_set, labels = load_labels(labels_path)
    examples: list[Example] = []
    for entry in data:
        if is_tuning_set(entry):
            if entry != label_set:
                raise LabelFileError(f"labels are for {label_set!r} but --data names {entry!r}")
            client, names = common.connect(prefix)
            try:
                items = []
                unlabeled = 0
                for batch in common.iter_trace_batches(client, names, entry):
                    for trace, segments in batch:
                        if trace.blind_id in labels:
                            items.append((trace.blind_id, segments, labels[trace.blind_id]))
                        else:
                            unlabeled += 1
            finally:
                client.close()
            if unlabeled:
                raise LabelFileError(f"{unlabeled} traces of {entry} have no label in {labels_path}; re-export the labels")
            examples += build_examples(items, source=entry, prompt=prompt, cfg=cfg)
        elif Path(entry).is_dir() or "malt" in Path(entry).name.lower():
            examples += build_examples(load_malt(Path(entry)), source="malt", prompt=prompt, cfg=cfg)
        else:
            raise ValueError(f"--data entry {entry!r} is neither a tuning blind set (tune_*) nor a directory. "
                             "Scoring sets can never be training data (I-7).")
    dataset = split_examples(examples, holdout_types, valid_fraction=valid_fraction,
                             test_negative_fraction=test_negative_fraction, seed=seed)
    return write_dataset(dataset, out_dir, prompt=prompt, cfg=cfg)


# ------------------------------------------------------------ [VERIFY on the Mac] MLX training


def mlx_command(data_dir: Path, model: str, adapter_path: Path, *, iters: int = 600, batch_size: int = 2,
                num_layers: int = 16, learning_rate: float = 1e-5, max_seq_length: int = 16384) -> list[str]:
    """[VERIFY on the Mac] The `mlx_lm.lora` invocation.

    Written from the mlx-lm documentation, not run. Check on the Apple Silicon host, against the installed
    version: the entry point (`mlx_lm.lora`, or `python -m mlx_lm lora` in newer releases), the flag
    names below, that `--data` wants a directory with `train.jsonl` and `valid.jsonl` in chat
    (`{"messages": [...]}`) format, and that `--max-seq-length` covers `t1.max_view_chars`.
    """
    return [
        "mlx_lm.lora", "--model", model, "--train", "--data", str(data_dir), "--adapter-path", str(adapter_path),
        "--iters", str(iters), "--batch-size", str(batch_size), "--num-layers", str(num_layers),
        "--learning-rate", str(learning_rate), "--max-seq-length", str(max_seq_length),
    ]


def mlx_available() -> bool:
    return importlib.util.find_spec("mlx_lm") is not None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m funnel.t1_classifier.train_lora",
                                     description="Prepare Tier 1 LoRA data (tested) and run MLX training ([VERIFY on the Mac]).")
    parser.add_argument("--data", required=True, help="comma list: tuning blind sets (tune_v1) and/or a MALT directory")
    parser.add_argument("--labels", type=Path, required=True, help="the tuning-label export file")
    parser.add_argument("--holdout-types", default="", help="comma list of hack types held out of training")
    parser.add_argument("--out", type=Path, default=Path("data/t1_lora"))
    parser.add_argument("--prefix", default=None)
    parser.add_argument("--seed", type=int, default=0)
    parser.add_argument("--train", action="store_true", help="run the MLX training call after preparing the data")
    parser.add_argument("--model", default=None, help="base weights for --train (local path or HF id; see MODEL.md)")
    parser.add_argument("--adapter-path", type=Path, default=None)
    parser.add_argument("--iters", type=int, default=600)
    args = parser.parse_args(argv)
    try:
        manifest = prepare([d for d in args.data.split(",") if d], args.labels,
                           [t for t in args.holdout_types.split(",") if t], args.out, prefix=args.prefix, seed=args.seed)
    except (MaltNotCleared, LabelFileError, ValueError) as exc:
        print(f"train_lora: {exc}", file=sys.stderr)
        return 2
    for split in SPLITS:
        print(f"train_lora: {split:<5} {manifest['counts'][split]}")
    print(f"train_lora: held-out hack types {manifest['holdout_types']}; wrote {args.out}/manifest.json")
    command = mlx_command(args.out, args.model or "<base weights: see MODEL.md>", args.adapter_path or args.out / "adapter",
                          iters=args.iters)
    if not args.train:
        print("train_lora: data prepared. Training was not requested. [VERIFY on the Mac] command:\n  " + " ".join(command))
        return 0
    if not args.model:
        print("train_lora: --train needs --model", file=sys.stderr)
        return 2
    if not mlx_available():
        print("train_lora: mlx_lm is not installed here (MLX needs Apple Silicon). Data is prepared; training did NOT run.\n"
              "  [VERIFY on the Mac] " + " ".join(command), file=sys.stderr)
        return 3
    print("train_lora: [VERIFY on the Mac] running " + " ".join(command))
    return subprocess.run(command, check=False).returncode


if __name__ == "__main__":
    sys.exit(main())
