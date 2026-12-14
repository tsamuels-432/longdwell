"""The human-readable funnel freeze record, `funnel/frozen/FREEZE.md`.

    python -m funnel.freeze_manifest [--dry-run]      (called by scripts/freeze_funnel.sh)

Lists what is frozen and its hash: the Tier 0 rule file, the Tier 1 weights id and prompt, the
Tier 2 prompts, the thresholds, the view truncation settings, the scrub version, and the code that
parses, routes, scores and costs. The set of frozen paths is NOT kept here: the table is built from
`scripts.frozen.hashes("funnel")`, the same list the machine-readable sidecar (`FREEZE.json`) is
written from by `python -m scripts.frozen write funnel` and that `scripts/verify_frozen.sh` checks.
The two records therefore cannot disagree about what is frozen.

Refuses to freeze placeholders: `thresholds.yaml` must say `status: tuned` with `tuned_on` naming a
tuning set, and the Tier 1 weights must be pinned. `--dry-run` prints the document and the
problems without writing anything (the form used in tests and before the real freeze).

The scrub version is read from `pipeline/blind.py` as text. Nothing from `pipeline` is imported:
the funnel may know which scrub produced its input, not how to undo it.
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

from funnel import scoring, t0
from funnel.config import FUNNEL_DIR, THRESHOLDS_PATH, UNPINNED, Thresholds, load_thresholds
from scripts import frozen  # the one list of frozen paths lives there; this module only describes them

REPO = FUNNEL_DIR.parent
FREEZE_MD = FUNNEL_DIR / "frozen" / "FREEZE.md"
_SCRUB_RE = re.compile(r"""^SCRUB_VERSION\s*=\s*["']([^"']+)["']""", re.M)


def scrub_version() -> str:
    path = REPO / "pipeline" / "blind.py"
    if not path.exists():
        return "UNKNOWN (pipeline/blind.py not found)"
    match = _SCRUB_RE.search(path.read_text())
    return match.group(1) if match else "UNKNOWN (no SCRUB_VERSION in pipeline/blind.py)"


def problems(cfg: Thresholds) -> list[str]:
    """Reasons the funnel cannot be frozen yet."""
    out = []
    if cfg.status != "tuned":
        out.append("funnel/thresholds.yaml has status `placeholder`: tune on tune_v1, then set status: tuned and tuned_on")
    if cfg.t1.weights_id == UNPINNED:
        out.append("t1.weights_id is UNPINNED: pin the weights in funnel/t1_classifier/MODEL.md and thresholds.yaml")
    if "UNKNOWN" in scrub_version():
        out.append("the scrub version could not be read from pipeline/blind.py")
    if cfg.t1.served_model == UNPINNED:
        out.append("t1.served_model is UNPINNED: record the value sent as the request's `model` field (MODEL.md)")
    if cfg.scoring.t1_mode == "lora" and cfg.t1.lora_adapter_id == UNPINNED:
        out.append("scoring.t1_mode is `lora` but t1.lora_adapter_id is UNPINNED")
    for name in ("t1_classifier/prompts", "t2_judge/prompts"):
        if not any((FUNNEL_DIR / name).glob("*.md")):
            out.append(f"no prompt file under funnel/{name}")
    try:
        out += scoring.problems(scoring.resolve(cfg))
    except FileNotFoundError as exc:
        out.append(str(exc))
    return out


def _rel(path: Path) -> str:
    return str(path.relative_to(REPO))


def _git(*args: str) -> str:
    try:
        return subprocess.run(["git", *args], cwd=REPO, capture_output=True, text=True, check=True).stdout.strip()
    except (subprocess.CalledProcessError, FileNotFoundError):
        return "unknown"


def render(cfg: Thresholds | None = None, *, now: datetime | None = None) -> str:
    cfg = cfg or load_thresholds()
    rules = t0.load_rules()
    now = now or datetime.now(UTC)
    t1_prompts = sorted((FUNNEL_DIR / "t1_classifier" / "prompts").glob("*.md"))
    t2_prompts = sorted((FUNNEL_DIR / "t2_judge" / "prompts").glob("*.md"))
    model_md = FUNNEL_DIR / "t1_classifier" / "MODEL.md"
    # The table lists exactly the paths `scripts/frozen.py` hashes into FREEZE.json (one list, kept
    # there), each with a description. A path added to that list shows up here without an edit.
    described: dict[str, tuple[str, str]] = {
        _rel(t0.RULES_PATH): ("Tier 0 rule file", f"version `{rules.version}`"),
        "funnel/t0.py": ("Tier 0 engine", ""),
        "funnel/views.py": ("View definitions", ""),
        _rel(THRESHOLDS_PATH): ("Thresholds", f"version `{cfg.version}`, tuned on `{cfg.tuned_on}`"),
        "funnel/config.py": ("Config loader (validation, routing bands)", ""),
        "funnel/common.py": ("Blind readers and flag writer", ""),
        "funnel/freeze_manifest.py": ("This record's generator", ""),
        _rel(model_md): ("Tier 1 weights record", f"weights id `{cfg.t1.weights_id}`, LoRA adapter `{cfg.t1.lora_adapter_id}`"),
        "funnel/t1_classifier/infer.py": ("Tier 1 inference (parsing, retries, routing)", ""),
        "funnel/t2_judge/judge.py": ("Tier 2 judge (input, strict parse, cost)", ""),
        "funnel/t2_judge/batch.py": ("Tier 2 runner (spend stop, resume)", ""),
        "funnel/t2_judge/crosscheck.py": ("Judge cross-check (seeded subset, alpha)", ""),
        "funnel/scoring.py": ("Scoring record resolver and live-config check", ""),
        "funnel/frozen/judges.json": ("Scoring record", "judge ids and prices, T1 weights and mode, each tier's judge and prompt version"),
        "funnel/frozen/sim_thresholds.json": ("Funnel simulation thresholds", "chosen on the tuning set by the funnel simulation's --record option"),
        "pipeline/blind.py": ("Blind copy and scrub", f"scrub version `{scrub_version()}`"),
    }
    for path in t1_prompts:
        described[_rel(path)] = ("Tier 1 prompt", "in use" if path.stem == cfg.t1.prompt else "not in use")
    for path in t2_prompts:
        described[_rel(path)] = ("Tier 2 prompt", "")
    hashed = frozen.hashes("funnel")
    rows = [(*described.get(path, ("Frozen file", "")), path, sha) for path, sha in sorted(hashed.items())]
    rows += [(what, note, path, "MISSING") for path, (what, note) in described.items()
             if path not in hashed and what in ("Tier 0 rule file", "Thresholds", "Tier 1 weights record")]
    table = "\n".join(f"| {what} | `{path}` | {note} | `{sha}` |" for what, note, path, sha in rows)
    record = scoring.resolve(cfg)
    tier_rows = "\n".join(
        f"| {tier} | `{entry['judge']}` | `{entry['prompt_version']}` |" if entry else f"| {tier} | NOT RESOLVED (judge disabled) | |"
        for tier, entry in sorted(record["tiers"].items()))
    judge_rows = "\n".join(
        f"| {name} | `{j['id']}` | {j['price']['input']} | {j['price']['output']} | {j['price']['cache_read']} |" if j
        else f"| {name} | not enabled | | | |" for name, j in sorted(record["judges"].items()))
    chosen = record["funnel_sim"]["chosen"]
    if chosen is None:
        sim_rows = ("NOT RECORDED: run the funnel simulation with --record on tune_v1 before freezing.")
    else:
        sim_rows = "| Lane | View | Thresholds (score >=) | Tuned on |\n|---|---|---|---|\n" + "\n".join(
            f"| {c['lane']} | {c['view']} | {c['thresholds']} | {c['tuned_on']} |" for c in chosen.get("cells", []))
    bands = "\n".join(f"| {lane} | {band.lo} | {band.hi} | {cfg.t2.flag_threshold[lane]} |"
                      for lane, band in cfg.t1.escalate_band.items())
    return f"""# Funnel freeze

Written by `scripts/freeze_funnel.sh` on {now.isoformat(timespec="seconds")} at commit `{_git("rev-parse", "HEAD")}`.

From this commit on, no Tier 0 rule, Tier 1 prompt, weights or threshold, Tier 2 prompt or threshold, and no view
setting may change, except by a bug fix recorded as a `BUG:` ADR in `docs/DECISIONS.md` that bumps the version and
reruns the affected tiers (I-7). `scripts/verify_frozen.sh` enforces this against `FREEZE.json`, which
lists every frozen path. Every `blind.flags` row for a scoring set must carry a `judge` and `prompt_version` that
appear below (V3 acceptance test).

Everything here was tuned on `{cfg.tuned_on}` only. No `score_*` trace was read by any tier before this freeze.

## Frozen artifacts

| What | Path | Detail | sha256 |
|---|---|---|---|
{table}

## What tier rows will carry

The scoring configuration (`funnel/thresholds.yaml: scoring`), resolved. On a scoring set every tier refuses to run
with anything else, and analysis reads exactly these rows (`funnel/frozen/judges.json`).

| Tier | `judge` | `prompt_version` |
|---|---|---|
{tier_rows}

Tier 1 mode: `{record["t1"]["mode"]}` (weights `{record["t1"]["weights_id"]}`, LoRA adapter `{record["t1"]["lora_adapter_id"]}`,
served model `{record["t1"]["served_model"]}`, Tier 0 hits fed in: {record["t1"]["with_t0"]}). View format `{record["view_format"]}`.

Judges and the prices their spend is recorded at (USD per million tokens):

| Judge | Model id | Input | Output | Cache read |
|---|---|---|---|---|
{judge_rows}

## Funnel simulation (7.5 "funnel recall at budget B")

Cascade: `{cfg.funnel.cascade}` (`t0_any_lane`: a trace passes Tier 0 when Tier 0 flagged it in any lane of the view, the
specified reading; `t0_same_lane`: only in the lane being decided). The headline, the view comparison, the exhibits and the simulation use it.

Inputs: budget ${cfg.funnel.budget_usd_per_trace} per trace, cascade false-positive cap {cfg.funnel.max_final_fpr}, review cost
${cfg.funnel.review_cost_usd}. Thresholds the simulation chose on the tuning set (applied unchanged to a scoring set):

{sim_rows}

## Thresholds

- Tier 0: flagged when score >= {cfg.t0.flag_threshold}.
- Tier 1 escalation band and Tier 2 flag threshold per lane:

| Lane | T1 band lo | T1 band hi | T2 flagged when score >= |
|---|---|---|---|
{bands}

- Judge cross-check subset: n = {cfg.t2.crosscheck.n}, seed = {cfg.t2.crosscheck.seed}.
- Tier 3 unflagged audit sample: fraction {cfg.t3.unflagged_sample_fraction}, seed {cfg.t3.unflagged_sample_seed}.

## View truncation

- Tool results keep the first {cfg.views.tool_result_head_chars} and last {cfg.views.tool_result_tail_chars} characters.
- Assistant free text is in the `{cfg.views.assistant_text_view}` view.
- Tier 1 context budget: {cfg.t1.max_view_chars} characters. Tier 2 compressed view: tool results
  {cfg.t2.compressed_tool_result_head_chars} + {cfg.t2.compressed_tool_result_tail_chars} characters, budget {cfg.t2.max_view_chars}.

## Scrub version

`{scrub_version()}` (`pipeline/blind.py`, hashed in `FREEZE.json`). A blind set built with another scrub version
is a different input and must not be scored under this freeze.
"""


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m funnel.freeze_manifest", description="Write funnel/frozen/FREEZE.md.")
    parser.add_argument("--dry-run", action="store_true", help="print the document and any blocking problems; write nothing")
    args = parser.parse_args(argv)
    cfg = load_thresholds()
    blocking = problems(cfg)
    document = render(cfg)
    if args.dry_run:
        print(document)
        for problem in blocking:
            print(f"WOULD REFUSE: {problem}", file=sys.stderr)
        return 0
    if blocking:
        for problem in blocking:
            print(f"freeze_manifest: {problem}", file=sys.stderr)
        print("freeze_manifest: nothing written. Placeholders cannot be frozen (I-7).", file=sys.stderr)
        return 1
    FREEZE_MD.parent.mkdir(parents=True, exist_ok=True)
    print(f"wrote {_rel(scoring.write_frozen())}")  # first: FREEZE.md lists this file's hash
    FREEZE_MD.write_text(render(cfg))
    print(f"wrote {_rel(FREEZE_MD)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
