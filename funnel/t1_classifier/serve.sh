#!/usr/bin/env bash
# Serve the Tier 1 classifier locally with an OpenAI-compatible API.
#
#   funnel/t1_classifier/serve.sh <local-path-or-hf-id> [adapter-path]
#
# [VERIFY on the Mac] This script has never been run: MLX needs Apple Silicon and this repository was
# scaffolded on Linux x86_64. Before relying on it, on the Apple Silicon host:
#   1. `uv pip install mlx-lm` (or add it with `flock /tmp/uv.lock uv add mlx-lm`) and record the version.
#   2. Run `mlx_lm.server --help` and confirm the flags used below: --model, --adapter-path, --host,
#      --port. Newer releases may spell the entry point `mlx_lm server` or `python -m mlx_lm server`.
#   3. Confirm the routes: GET /v1/models and POST /v1/chat/completions, and what the server does
#      with the request's `model` field (some versions load a different model when it names one;
#      pass `--served-model` to infer.py with exactly the value this server expects).
#   4. Health-check: curl -s http://127.0.0.1:8080/v1/models
#   5. Pin the weights by hash in funnel/t1_classifier/MODEL.md and copy the id into
#      funnel/thresholds.yaml (t1.weights_id).
#
# The server binds to loopback only. Nothing here calls a paid API.
set -euo pipefail

MODEL="${1:?usage: serve.sh <local-path-or-hf-id> [adapter-path]}"
ADAPTER="${2:-}"
HOST="${T1_HOST:-127.0.0.1}"
PORT="${T1_PORT:-8080}"   # must match configs/models.yaml local.t1_classifier.endpoint

if [[ "$(uname -s)" != "Darwin" || "$(uname -m)" != "arm64" ]]; then
  echo "serve.sh: MLX needs Apple Silicon (this is $(uname -s) $(uname -m)). [VERIFY on the Mac]" >&2
  exit 3
fi
if ! command -v mlx_lm.server >/dev/null 2>&1; then
  echo "serve.sh: mlx_lm.server not found. Install mlx-lm first (see the header of this script)." >&2
  exit 3
fi

args=(--model "$MODEL" --host "$HOST" --port "$PORT")
if [[ -n "$ADAPTER" ]]; then
  args+=(--adapter-path "$ADAPTER")   # v3b: the LoRA adapter written by train_lora.py
fi
echo "serve.sh: mlx_lm.server ${args[*]}" >&2
exec mlx_lm.server "${args[@]}"
