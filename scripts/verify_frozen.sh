#!/usr/bin/env bash
# Fails if a frozen path changed without a BUG ADR.
# Before any freeze exists this is a no-op. The freeze scripts write the hash lists it checks.
set -euo pipefail
cd "$(git rev-parse --show-toplevel)"
exec uv run python -m scripts.frozen verify
