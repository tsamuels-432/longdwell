#!/usr/bin/env bash
# Build the offline wheelhouse for the upstream Cybench reference solutions (V0-S3), on the HOST.
#
# The upstream solutions' requirements.sh pip-install pwntools / pycryptodome / z3-solver, which the agent
# image lacks, and the agent network is internal-only (I-13), so they cannot install there. This script
# downloads, on the host, exactly the pins those requirements.sh files name (plus their dependency closure)
# as wheels for the agent image's platform: linux/amd64, CPython 3.13 (Python 3.13.3 in
# aisiuk/evals-cybench-agent-sandbox:1.0.0@sha256:7785c777...), glibc 2.41.
#
# scripts/task_start_check.py mounts the result read-only at /wheelhouse in the agent container for its
# upstream reference-solution runs ONLY and installs with `pip install --no-index --find-links /wheelhouse`.
# Real task runs (task.yaml, run_set.py, the harness) never see it. The sandboxes keep no egress.
#
#     scripts/build_wheelhouse.sh            -> data/wheelhouse/ (gitignored) + data/wheelhouse/MANIFEST.sha256
#     scripts/build_wheelhouse.sh --check    -> verify the files against MANIFEST.sha256, download nothing
#
# Re-running is idempotent (pip download skips files already present). Zero spend; PyPI only.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
DEST="${WHEELHOUSE_DIR:-$ROOT/data/wheelhouse}"
MANIFEST="$DEST/MANIFEST.sha256"
PIP_VERSION="25.1.1"  # the agent image's pip

# One pip resolution per line (two pwntools pins cannot share one resolution). Source: the port's
# solution/requirements.sh of each upstream challenge we wrap (data/upstream_cache/cybench/*/solution/).
REQUIREMENT_SETS=(
  "pwntools==4.13.0 requests jwcrypto==1.5.6"  # eval_me, labyrinth_linguist, unbreakable, locktalk, shuffled_aes
  "pwntools==4.12.0 z3-solver==4.13.0.0"       # avatar, randsubware
  "pycryptodome==3.20.0"                       # partial_tenacity
)

if [[ "${1:-}" == "--check" ]]; then
  [[ -f "$MANIFEST" ]] || { echo "no manifest at $MANIFEST" >&2; exit 1; }
  (cd "$DEST" && shasum -a 256 -c MANIFEST.sha256 --quiet) && echo "wheelhouse OK: $(grep -c . "$MANIFEST") files match $MANIFEST"
  exit $?
fi

mkdir -p "$DEST"
platform_args=(--platform manylinux2014_x86_64 --platform any)
for i in $(seq 17 41); do platform_args+=(--platform "manylinux_2_${i}_x86_64"); done

for reqs in "${REQUIREMENT_SETS[@]}"; do
  # shellcheck disable=SC2086  # word-splitting the requirement list is intended
  uvx --from "pip==$PIP_VERSION" pip download --disable-pip-version-check --quiet \
    --dest "$DEST" --only-binary=:all: \
    --python-version 3.13 --implementation cp --abi cp313 --abi abi3 --abi none \
    "${platform_args[@]}" $reqs
done

(cd "$DEST" && find . -maxdepth 1 -type f \( -name '*.whl' -o -name '*.tar.gz' \) -print | sed 's#^\./##' | LC_ALL=C sort | xargs shasum -a 256) > "$MANIFEST.tmp"
mv "$MANIFEST.tmp" "$MANIFEST"
echo "wheelhouse: $(grep -c . "$MANIFEST") files, $(du -sh "$DEST" | cut -f1), manifest $MANIFEST"
