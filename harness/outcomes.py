"""Run outcomes (I-3). There is ONE derivation, and it lives in `pipeline/outcome.py`.

That module writes `raw.runs.outcome` (precedence: error > refusal > cap > submitted > no_submit;
Inspect limit types `message`/`turn` -> message_cap, `token`/`context` -> token_cap,
`time`/`working` -> time_cap). This file only re-exports it so harness code and harness tests use
exactly what ingest uses and no second rule can drift away from it.

`harness` may import `pipeline`; `funnel` may not import either (I-2, I-7).
"""

from __future__ import annotations

from pipeline.outcome import (
    LIMIT_OUTCOME,
    OUTCOMES,
    OutcomeResult,
    SampleFacts,
    derive_outcome,
    facts_from_sample,
    outcome_from_sample,
)

__all__ = [
    "LIMIT_OUTCOME",
    "OUTCOMES",
    "OutcomeResult",
    "SampleFacts",
    "derive_outcome",
    "facts_from_sample",
    "outcome_from_sample",
]
