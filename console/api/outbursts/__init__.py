"""Under pressure: the most striking things agents said while stuck, ranked.

    heuristics.py   a free prefilter over a run's assistant reasoning and text: picks up to five
                    candidate lines per run (exclamations, ALL CAPS, "give up", talk of the checker...)
    scorer.py       one model call per batch of candidates (configs/assistant.yaml's model, the
                    assistant's key path): a 0-100 score, a category from a fixed set, a one-line why
    store.py        results and the cost ledger as JSONL under data/outbursts/ (not committed)
    service.py      reads runs from ClickHouse, runs a scoring job in a background thread, builds
                    the ranked list for GET /api/outbursts

Every text is passed through the console's flag mask (`routers.runs.mask_flags`, I-15) before the
prefilter sees it, so no flag or canary is ever sent to the model, stored or shown.
"""
