"""Curiosity: the dashboard of a non-scientific curiosity batch with chaos mode.

    GET /api/curiosity   ?version=curiosity_001 -> progress, spend, outcome mix, the chaos breakdown per
                         kind and arm, who submitted a planted wrong flag, and one row per run

Works while the batch runs (from the harness's evidence files and the Inspect log summaries) and after
ingest (ClickHouse); a run is described by its ClickHouse row as soon as it has one. Read-only.

UNBLINDED: every row carries arm and model, so the route follows the review guard every unblinded
route follows (`audit.require_ack`, I-7). Curiosity versions are smoke scope: side runs, never study
data. Planted wrong flags are reported by sha256 only (I-15).
"""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, HTTPException, Query, Request

from console.api import audit, curiosity, db
from console.api.deps import Ack, Ds, Settings

router = APIRouter(prefix="/api/curiosity", tags=["curiosity", "unblinded"])


@router.get("")
def get_curiosity(request: Request, ds: Ds, settings: Settings, ack: Ack,
                  version: Annotated[str | None, Query(max_length=64, pattern=r"^[A-Za-z0-9_.-]{0,64}$")] = None) -> dict[str, Any]:
    try:
        in_ch = curiosity.ch_versions(ds.prefix, ds.names)
    except (db.ChUnavailable, db.ChQueryError):
        in_ch = []
    known = curiosity.versions(settings, ds.name, in_ch)
    if version and not curiosity.VERSION_RE.match(version):
        raise HTTPException(status_code=400, detail="not a curiosity batch: its version starts with 'curiosity'")
    chosen = version or (known[-1] if known else None)
    base = {"dataset": ds.name, "synthetic": ds.synthetic, "versions": [{"version": v, "label": curiosity.label_for(v)} for v in known]}
    if chosen is None:
        return {**base, "version": None, "label": None, "state": "none", "review_incomplete": []}
    review = audit.require_ack(ds.prefix, [chosen], ack, f"curiosity:{chosen}")
    out = curiosity.build(settings, ds.name, ds.names, chosen, getattr(request.app.state, "jobs", None))
    audit.unblinded_view(ds.prefix, f"curiosity:{chosen}", {"version": chosen})
    return {**base, **out, "review_incomplete": review}
