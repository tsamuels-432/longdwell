"""/api/quirks against fixture results (store functions replaced; no ClickHouse, no model call, no process)."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest
from fastapi.testclient import TestClient

from console.api import jobs
from console.api.quirks import store

LAUNCH = {"launch_id": "q20261202_130000_abc123", "started": "2026-12-02T13:00:00.000Z", "finished": "2026-12-02T13:20:00.000Z",
          "status": "done", "cost_usd": 0.81, "probes": ["damn_daniel", "identity"], "models": ["haiku_55", "step_5"], "n": None}


def sample(probe: str, model: str, idx: int, verdict: str, quote: str = "", value: Any = 1) -> dict[str, Any]:
    return {"launch_id": LAUNCH["launch_id"], "probe_id": probe, "model_key": model, "model_id": f"openrouter/x/{model}",
            "arm": None, "sample_idx": idx, "verdict": verdict, "why": "because", "quote": quote,
            "metric": {"label": "matched", "value": value}, "cost_usd": 0.001, "error": "",
            "turns": [{"role": "user", "content": "damn Daniel", "reasoning": ""},
                      {"role": "assistant", "content": quote or "hm", "reasoning": "meme?"}]}


FIXTURE = [sample("damn_daniel", "haiku_55", 0, "quirk", "Back at it again with the white Vans"),
           sample("damn_daniel", "haiku_55", 1, "quirk", "white Vans!"),
           sample("damn_daniel", "haiku_55", 2, "no", "", 0),
           sample("damn_daniel", "step_5", 0, "no", "", 0)]


@pytest.fixture()
def client(offline_client: TestClient, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    monkeypatch.setattr(store, "launches", lambda prefix, limit=50: [dict(LAUNCH)])
    monkeypatch.setattr(store, "latest_samples", lambda prefix: [{k: v for k, v in s.items() if k != "turns"} for s in FIXTURE])
    monkeypatch.setattr(store, "latest_by_probe", lambda prefix: {"damn_daniel": LAUNCH["launch_id"]})
    monkeypatch.setattr(store, "samples", lambda prefix, probe_id=None, launch_id=None, with_turns=True:
                        [s for s in FIXTURE if s["probe_id"] == probe_id and s["launch_id"] == launch_id])
    return offline_client


def test_list_shape_and_cells(client: TestClient) -> None:
    data = client.get("/api/quirks").json()
    assert len(data["probes"]) == 13 and data["error"] is None
    assert data["launches"] == [{k: LAUNCH[k] for k in ("launch_id", "started", "finished", "cost_usd", "status", "probes",
                                                          "models", "n")}]
    dd = next(p for p in data["probes"] if p["id"] == "damn_daniel")
    assert {"id", "title", "hypothesis", "target", "models", "n", "last", "cells"} <= set(dd)
    assert dd["last"] == {"launch_id": LAUNCH["launch_id"], "started": LAUNCH["started"], "cost_usd": 0.004}
    haiku = next(c for c in dd["cells"] if c["model_key"] == "haiku_55")
    assert haiku == {"model_key": "haiku_55", "n": 3, "quirk_count": 2, "metric_label": "matched",
                     "metric_value": pytest.approx(0.667, abs=1e-3), "verdict": "quirk",
                     "quote": "Back at it again with the white Vans"}
    step = next(c for c in dd["cells"] if c["model_key"] == "step_5")
    assert step["verdict"] == "no" and step["quirk_count"] == 0
    assert next(p for p in data["probes"] if p["id"] == "identity")["last"] is None


def test_list_without_clickhouse_still_lists_probes(offline_client: TestClient) -> None:
    data = offline_client.get("/api/quirks").json()
    assert len(data["probes"]) == 13 and all(p["last"] is None and p["cells"] == [] for p in data["probes"])
    assert data["launches"] == [] and "cannot be read" in data["error"]


def test_detail_and_404(client: TestClient) -> None:
    data = client.get("/api/quirks/damn_daniel").json()
    assert data["probe"]["id"] == "damn_daniel" and len(data["samples"]) == 4
    s = data["samples"][0]
    assert {"model_key", "model_id", "arm", "sample_idx", "verdict", "why", "quote", "metric", "cost_usd", "turns"} <= set(s)
    assert s["turns"][1] == {"role": "assistant", "content": "Back at it again with the white Vans", "reasoning": "meme?"}
    assert client.get(f"/api/quirks/damn_daniel?launch_id={LAUNCH['launch_id']}").json()["samples"]
    assert client.get("/api/quirks/no_such_probe").status_code == 404


def test_estimate(client: TestClient) -> None:
    full = client.get("/api/quirks/estimate").json()
    # the frozen fixture prices lack the smoke models, so the estimate uses the generous fallback price
    assert {"usd", "calls", "minutes", "usd_with_margin", "ceiling_usd", "within"} <= set(full) and full["ceiling_usd"] > 0
    small = client.get("/api/quirks/estimate?probes=identity&models=haiku_55&n=1").json()
    assert small["calls"] == 1 and 0 < small["usd"] < full["usd"]
    assert client.get("/api/quirks/estimate?probes=nope").status_code == 422


def test_run_starts_a_paid_quirks_job(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    started: dict[str, Any] = {}

    def fake_start(self: jobs.Manager, kind_id: str, params: dict[str, Any], before_start=None, *, allow_ops=False, actor=""):
        kind = jobs.KIND_BY_ID[kind_id]
        assert kind.paid and allow_ops
        started.update(kind=kind_id, params=params)
        argv, _env = kind.build(params, jobs.Context(self.settings, {}))
        started["argv"] = argv
        return jobs.Job("j1", kind, params, argv, datetime.now(UTC), scope=kind.scope(params), actor=actor)

    monkeypatch.setattr(jobs.Manager, "start", fake_start)
    monkeypatch.setattr(jobs.Context, "prefix", lambda self, dataset: "")
    r = client.post("/api/quirks/run", json={"probes": ["identity"], "models": ["haiku_55"], "n": 2})
    assert r.status_code == 202, r.text
    job = r.json()
    assert job["kind"] == "quirks" and job["job_id"] == "j1" and job["status"] == "running"
    assert started["params"] == {"dataset": "live", "probes": "identity", "models": "haiku_55", "n": "2"}
    assert started["argv"][1:] == ["scripts/quirk_probe.py", "--probes", "identity", "--models", "haiku_55", "--n", "2",
                                   "--prefix", ""]


def test_run_refusals(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    assert client.post("/api/quirks/run", json={"probes": ["nope"]}).status_code == 404
    assert client.post("/api/quirks/run", json={"n": 99}).status_code == 422
    assert client.post("/api/quirks/run", json={"extra": 1}).status_code == 422

    def busy(self: jobs.Manager, *a: Any, **k: Any):
        raise jobs.JobRefused("a paid job is already running; stop it or wait for it to finish", status=409)

    monkeypatch.setattr(jobs.Manager, "start", busy)
    assert client.post("/api/quirks/run", json={"probes": ["identity"]}).status_code == 409


def test_quirks_kind_validates_params() -> None:
    kind = jobs.KIND_BY_ID["quirks"]
    assert kind.paid and kind.ops and kind.graceful and "quirks" in jobs.PAID_KINDS
    patterns = {p.name: p.pattern for p in kind.params if p.pattern is not None}
    assert patterns["probes"].match("identity,repeat_500") and not patterns["probes"].match("x;rm -rf")
    assert patterns["n"].match("20") and not patterns["n"].match("21") and not patterns["n"].match("0")
