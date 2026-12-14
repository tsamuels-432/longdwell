"""FastAPI dependencies shared by every router."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Annotated

from fastapi import Depends, HTTPException, Query, Request

from console.api.settings import ConsoleSettings
from core import ch


def get_settings(request: Request) -> ConsoleSettings:
    return request.app.state.settings


Settings = Annotated[ConsoleSettings, Depends(get_settings)]


@dataclass(frozen=True)
class Dataset:
    """The dataset a request addresses. `name` is what the UI shows; `names` builds table names."""

    name: str
    names: ch.Dbs

    @property
    def prefix(self) -> str:
        return self.names.prefix

    @property
    def synthetic(self) -> bool:
        return self.name != "live"

    @property
    def kind(self) -> str:
        """real | synthetic (the demo seeder) | mock (`make smoke`: the real harness with a mock model)."""
        return {"live": "real", "smoke": "mock"}.get(self.name, "synthetic")


def get_dataset(settings: Settings, dataset: Annotated[str, Query(description="live | demo | smoke")] = "live") -> Dataset:
    if dataset not in settings.datasets:
        raise HTTPException(status_code=400, detail=f"unknown dataset {dataset!r}; expected one of {sorted(settings.datasets)}")
    return Dataset(dataset, settings.names(dataset))


Ds = Annotated[Dataset, Depends(get_dataset)]


def get_ack(ack: Annotated[bool, Query(description="the owner acknowledges that a blind review of this data is incomplete")] = False) -> bool:
    return ack


Ack = Annotated[bool, Depends(get_ack)]
