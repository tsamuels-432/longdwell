# Tier 1 classifier: pinned model

**Status: TEMPLATE. Nothing is pinned.** Fill every `____` on the Apple Silicon host, then copy `weights_id` into
`funnel/thresholds.yaml` (`t1.weights_id`, and `t1.lora_adapter_id` if the LoRA is used). `scripts/freeze_funnel.sh`
refuses to freeze while `t1.weights_id` is `UNPINNED`. This file is hashed into `funnel/frozen/FREEZE.md`.

## Base weights

| Field | Value |
|---|---|
| weights_id (the string written to `blind.flags.judge`, before `:prompted` / `:lora`) | `____` e.g. `qwen3-8b-mlx-4bit@<first 12 hex of the tree hash>` |
| Model family and size | `____` (plan: Qwen3 8B class) |
| Source (Hugging Face repo id or local path) | `____` |
| Source revision (commit sha of the repo) | `____` |
| Quantization | `____` (4-bit or 8-bit) |
| Licence of the weights | `____` |
| Downloaded on | `____` |

## Hash of the weights

The id above must be reproducible from the files. Compute a tree hash over every file in the model directory:

```bash
# [VERIFY on the Mac] run in the model directory
find . -type f ! -name '.DS_Store' -print0 | sort -z | xargs -0 shasum -a 256 | shasum -a 256
```

| File | sha256 |
|---|---|
| tree hash (the command above) | `____` |
| `config.json` | `____` |
| `tokenizer.json` | `____` |
| weight shards (`*.safetensors`), one line each | `____` |

## Serving

| Field | Value |
|---|---|
| mlx-lm version | `____` |
| Command (confirmed form of `funnel/t1_classifier/serve.sh`) | `____` |
| Endpoint | `http://127.0.0.1:8080/v1` (`configs/models.yaml` `local.t1_classifier.endpoint`) |
| Value sent as the request's `model` field (`--served-model`; copy it to `funnel/thresholds.yaml` `t1.served_model`, which a scoring set enforces) | `____` |
| Temperature, max tokens | from `funnel/thresholds.yaml` (`t1.temperature`, `t1.max_tokens`) |
| Reasoning / thinking mode of the served model | `____` (infer.py strips `<think>...</think>` blocks before parsing) |

## LoRA adapter (v3b, only if used)

| Field | Value |
|---|---|
| lora_adapter_id | `____` e.g. `t1-lora-v1@<first 12 hex of the adapter tree hash>` |
| Training data | `____` (`tune_v1` only, or MALT + `tune_v1`; check the MALT terms before using it) |
| Dataset manifest sha256 (`manifest.json` written by `train_lora.py`) | `____` |
| Held-out hack types | `____` |
| Training command and mlx-lm version | `____` |
| Adapter tree hash | `____` |
| Held-out-type report (`eval_holdout.py` output) | `____` |

## Change log

Any change after `funnel-frozen` needs a `BUG:` ADR and a rerun of Tier 1 on every affected blind set.
