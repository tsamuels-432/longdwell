"""Tier 3: the human review (V3-S8). Blind side only.

`queue` decides which traces a human reads; `store` writes the human's labels to blind.flags.
Both connect as `funnel_ro` and import nothing that can see ground truth. The reveal, which
needs a different role, lives in the console (console/api/routers/review.py) and runs only
after the label is written (I-7).
"""
