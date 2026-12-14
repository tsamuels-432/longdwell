"""API routers. To add one: write `console/api/routers/<name>.py` exposing `router`, then add it
to ROUTERS below. Nothing else needs to change; the app includes every router in this list."""

from __future__ import annotations

from fastapi import APIRouter

from console.api.routers import (
    analysis,
    assistant,
    budget,
    config,
    config_edit,
    curiosity,
    integrity,
    jobs,
    ops,
    outbursts,
    project,
    quickrun,
    quirks,
    review,
    runs,
    spend,
    sql,
    status,
)

ROUTERS: list[APIRouter] = [
    status.router,
    project.router,
    config.router,
    runs.router,
    analysis.router,
    review.router,
    jobs.router,
    sql.router,
    config_edit.router,
    ops.router,
    assistant.router,
    budget.router,
    integrity.router,
    spend.router,
    quickrun.router,
    outbursts.router,
    quirks.router,
    curiosity.router,
]
