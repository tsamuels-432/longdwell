#!/usr/bin/env bash
# Freeze the funnel. Run once, by the owner, after tuning on tune_v1 and
# before any score_v2 trace is read by any tier (I-7).
#
#   scripts/freeze_funnel.sh            write funnel/frozen/FREEZE.md and FREEZE.json
#   scripts/freeze_funnel.sh --dry-run  print what would be written; write nothing
#
# Before running: record the funnel simulation's thresholds on the tuning set and commit them
#   uv run python -m analysis.funnel_sim --blind-set tune_v1 --record     (writes funnel/frozen/sim_thresholds.json)
#
# Writes
#   funnel/frozen/judges.json  the scoring record: each tier's judge and prompt version, T1 weights and
#                              mode, judge ids and prices, the simulation inputs and recorded thresholds
#   funnel/frozen/FREEZE.md    human-readable: hashes of the T0 rule file, T1 weights id and prompt,
#                              T2 prompts, thresholds, view truncation, scrub version
#   funnel/frozen/FREEZE.json  machine sidecar (python -m scripts.frozen write funnel), checked by
#                              scripts/verify_frozen.sh from then on
# This script keeps no list of frozen paths. The list is the `funnel` entry in scripts/frozen.py;
# FREEZE.md is built from it (funnel/freeze_manifest.py), so both files describe the same set.
#
# Refuses to run when the working tree is dirty (the freeze must describe a commit, not a state
# nobody can recover) and when placeholders remain (thresholds not tuned, T1 weights or served
# model not pinned, T2 judge not confirmed, simulation thresholds not recorded).
# It does NOT commit and does NOT tag. It prints the commands; the owner makes the freeze.
set -euo pipefail
cd "$(git rev-parse --show-toplevel)"

if [[ "${1:-}" == "--dry-run" ]]; then
  exec uv run python -m funnel.freeze_manifest --dry-run
fi
if [[ $# -gt 0 ]]; then
  echo "usage: scripts/freeze_funnel.sh [--dry-run]" >&2
  exit 2
fi

if [[ -n "$(git status --porcelain)" ]]; then
  echo "freeze_funnel: the working tree is dirty. Commit or remove these first:" >&2
  git status --porcelain >&2
  exit 1
fi
if git rev-parse -q --verify "refs/tags/funnel-frozen" >/dev/null; then
  echo "freeze_funnel: the tag funnel-frozen already exists. A frozen funnel changes only through a BUG: ADR" >&2
  echo "  (docs/DECISIONS.md), never by freezing again." >&2
  exit 1
fi

# The tests that guard what is about to be frozen must pass on this commit.
uv run pytest -q tests/unit/test_views.py tests/unit/test_t0_rules.py tests/unit/test_import_graph.py

uv run python -m funnel.freeze_manifest          # refuses placeholders; writes judges.json, then FREEZE.md
uv run python -m scripts.frozen write funnel     # writes FREEZE.json
uv run python -m scripts.frozen verify           # the sidecar matches the tree it was written from

cat <<'NEXT'

freeze_funnel: wrote funnel/frozen/judges.json, funnel/frozen/FREEZE.md and funnel/frozen/FREEZE.json.
Nothing was committed or tagged. Read FREEZE.md, then make the freeze yourself:

  git add funnel/frozen/judges.json funnel/frozen/FREEZE.md funnel/frozen/FREEZE.json
  git commit -m "v3: funnel frozen (V3-S10)"
  git tag -a funnel-frozen -m "Funnel frozen before scoring v2"

Only after the tag:

  scripts/grant_score_v2.sh
NEXT
