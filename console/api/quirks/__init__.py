"""Quirks probe pack: short scripted chat probes across the subject models (configs/quirks.yaml).

    pack.py     load configs/quirks.yaml, expand a launch into calls, estimate its cost
    runner.py   the paid path: OpenRouter chat calls (provider pins, reasoning settings), concurrency, cost
    metrics.py  deterministic metrics and the Haiku judge; per-sample verdict, why, quote; per-cell summary
    store.py    ClickHouse ops.quirk_launches / ops.quirk_samples (sql/schema_quirks.sql), built from core.ch.Dbs

The CLI is scripts/quirk_probe.py; the console starts it as job kind "quirks" (paid, spend lock) and serves
results under /api/quirks (console/api/routers/quirks.py).
"""
