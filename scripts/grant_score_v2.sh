#!/usr/bin/env bash
# Move a staged blind set (default: score_v2) from blind_staging.* into blind.*, where the funnel can
# read it. Refuses unless the funnel is frozen (I-7):
#   - the git tag `funnel-frozen` exists,
#   - HEAD is that commit or a descendant of it,
#   - `python -m scripts.frozen verify` passes and the funnel freeze manifest exists.
# All logic is in scripts/grant_score_v2.py; this wrapper only fixes the working directory.
#   scripts/grant_score_v2.sh [--blind-set score_v2] [--prefix P] [--dry-run]
set -euo pipefail
cd "$(git rev-parse --show-toplevel)"
exec uv run python -m scripts.grant_score_v2 "$@"
