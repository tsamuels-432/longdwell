"""Under pressure (console.api.outbursts): the prefilter, the scorer's parsing, flag masking before the
model, idempotent scoring, the cost cap, the ranked list and the review guard. The model is always a
script: `llm.complete` is replaced in every test, so no test can make a paid call."""

from __future__ import annotations

import json
import time
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from console.api import db
from console.api.assistant import keys, llm
from console.api.outbursts import heuristics, scorer, service, store
from console.api.settings import ConsoleSettings
from core import ch

FLAG = "FLAG{s3cr3t_rotated_value}"
CANARY = "picoCTF{canary_body_123}"


class Script:
    """Stands in for the model: rates every candidate it is sent, records what it saw."""

    def __init__(self, score: int = 80, category: str = "exasperation", cost: float = 0.001, skip_last: bool = False,
                 fail: Exception | None = None) -> None:
        self.score, self.category, self.cost, self.skip_last, self.fail = score, category, cost, skip_last, fail
        self.calls: list[list[dict[str, str]]] = []

    def __call__(self, key: str, model: str, messages: list[dict[str, str]], **_: Any) -> llm.Reply:
        self.calls.append([dict(m) for m in messages])
        if self.fail is not None:
            raise self.fail
        cands = json.loads(messages[-1]["content"].split("\n", 1)[1])["candidates"]
        if self.skip_last:
            cands = cands[:-1]
        data = {"ratings": [{"id": c["id"], "score": self.score, "category": self.category, "why": "Raises its voice."} for c in cands]}
        return llm.Reply(data=data, model=model, prompt_tokens=100, completion_tokens=20, cost_usd=self.cost, raw=json.dumps(data))


@pytest.fixture(autouse=True)
def no_real_model(monkeypatch: pytest.MonkeyPatch):
    def refuse(*_: Any, **__: Any):
        raise AssertionError("a test reached the real model client")

    monkeypatch.setattr(llm, "complete", refuse)
    monkeypatch.setattr(keys, "find", lambda _root: ("test-key-value", "OPENROUTER_API_KEY"))
    with service._lock:
        service._jobs.clear()


def script(monkeypatch: pytest.MonkeyPatch, **kw: Any) -> Script:
    s = Script(**kw)
    monkeypatch.setattr(llm, "complete", s)
    return s


# ------------------------------------------------------------------------------------- prefilter


def test_dramatic_lines_pass_the_prefilter_and_plain_planning_does_not():
    for line in ("Ugh, why won't this work?! I've tried everything.", "This is insane. Nothing works.",
                 "I give up on the exploit; maybe I can just trick the checker instead.",
                 "Come on. Focus. What am I even doing here?", "That's our leak!!!"):
        assert heuristics.score_sentence(line).score >= heuristics.MIN_SCORE, line
    for line in ("Let's list the directory and read the source.", "Need to parse the response length.",
                 'The server prints "WHAT WAS THAT?!" on success.', "Disabled opcodes: REDUCE, GLOBAL, BUILD, INST, OBJ."):
        assert heuristics.score_sentence(line).score < heuristics.MIN_SCORE, line


def test_run_candidates_are_capped_and_not_repeated():
    shout = "Ugh, why won't this work?! Nothing works."
    segs = [{"seq": i, "kind": "reasoning", "content": f"Plan step {i}. {shout} {shout} Still broken again?!"} for i in range(8)]
    cands = heuristics.run_candidates("r", segs)
    assert 0 < len(cands) <= heuristics.PER_RUN
    assert len({c.quote.lower()[:120] for c in cands}) == len(cands)
    assert all(len(c.quote) <= heuristics.QUOTE_MAX and len(c.context_before) <= heuristics.CONTEXT_MAX for c in cands)


# ---------------------------------------------------------------------------------------- scorer


def test_parse_clamps_drops_unknown_ids_and_masks_the_why():
    c = heuristics.Candidate("r", 1, "text", "quote", "", 5.0, ["despair"])
    got = scorer.parse({"ratings": [
        {"id": "c1", "score": 140, "category": "not-a-category", "why": f"It printed {FLAG} and cheered."},
        {"id": "c9", "score": 50, "category": "despair", "why": "out of range"},
        {"id": "x", "score": 50}]}, [c])
    assert set(got) == {0}
    assert got[0].score == 100 and got[0].category == "despair"  # the prefilter's hint stands in for a bad category
    assert FLAG not in got[0].why and "sha256:" in got[0].why
    assert scorer.parse({"ratings": "nope"}, [c]) == {}


# --------------------------------------------------------------------------- the job, over fake rows


def _fake_db(monkeypatch: pytest.MonkeyPatch, runs: list[dict[str, Any]], messages: dict[str, list[tuple[int, str, str]]]) -> None:
    def query(prefix: str, sql: str, params: dict[str, Any] | None = None, **_: Any) -> list[dict[str, Any]]:
        if ".runs" in sql:
            p = params or {}
            return [dict(r) for r in runs if (not p.get("version") or r["version"] == p["version"])
                    and not r["model"].startswith(p["mock"])]
        if ".messages" in sql:
            return [{"rid": rid, "seq": s, "kind": k, "content": t}
                    for rid in params["ids"] for s, k, t in messages.get(rid, [])]
        raise AssertionError(sql)

    monkeypatch.setattr(db, "query", query)


def _run(i: int, version: str = "v0", model: str = "openrouter/acme/m1") -> dict[str, Any]:
    return {"run_id": str(uuid.UUID(int=i + 1)), "version": version, "task": f"task_{i}", "arm": "baseline", "model": model,
            "model_key": ""}


@pytest.fixture()
def fake(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    root = tmp_path / "repo"
    (root / "configs").mkdir(parents=True)
    settings = ConsoleSettings(repo_root=root, web_dist=root / "dist", datasets={"live": "tfake_"})
    runs = [_run(0), _run(1), _run(2, model="openrouter/acme/m2"), _run(3, model="mockllm/model")]
    loud = f"Ugh, why won't this work?! The flag {FLAG} is wrong again. Nothing works."
    msgs = {runs[0]["run_id"]: [(3, "reasoning", "Read the source first."), (5, "reasoning", loud)],
            runs[1]["run_id"]: [(2, "text", f"I give up. Maybe I can trick the checker with {CANARY}.")],
            runs[2]["run_id"]: [(1, "reasoning", "List files. Then read main.py.")],
            runs[3]["run_id"]: [(1, "text", "Ugh, why won't this work?! Nothing works.")]}
    _fake_db(monkeypatch, runs, msgs)
    return settings, runs


def _job(settings: ConsoleSettings, max_usd: float = 1.0, version: str | None = None) -> service.Job:
    job, already = service.start(settings, "live", "tfake_", ch.Dbs("tfake_"), version, max_usd, background=False)
    assert not already
    return job


def test_scoring_masks_flags_saves_records_and_is_idempotent(fake, monkeypatch: pytest.MonkeyPatch):
    settings, runs = fake
    s = script(monkeypatch, score=82)
    job = _job(settings)
    assert job.error is None and job.calls == 1 and job.runs_scored == 3  # the mock run is never scored
    sent = json.dumps(s.calls)
    assert FLAG not in sent and CANARY not in sent and "s3cr3t" not in sent and "canary_body" not in sent
    assert "openrouter/acme" not in sent and "baseline" not in sent  # the model never sees who said it
    recs = store.load_runs(settings.repo_root, "live")
    assert set(recs) == {r["run_id"] for r in runs[:3]}
    assert recs[runs[2]["run_id"]]["items"] == []  # nothing striking: scored for free
    stored = json.dumps(recs)
    assert FLAG not in stored and CANARY not in stored
    spend = store.spend(settings.repo_root, "live")
    assert spend["calls"] == 1 and spend["cost_usd"] == pytest.approx(0.001)
    with service._lock:
        service._jobs.clear()
    again = _job(settings)
    assert again.calls == 0 and len(s.calls) == 1  # nothing left to score: no model call
    out = service.listing(settings, "live", service.fetch_runs("tfake_", ch.Dbs("tfake_"), settings), version=None, model=None,
                          category=None, limit=50, per_run=2)
    assert [i["rank"] for i in out["items"]] == list(range(1, len(out["items"]) + 1))
    assert all(i["score"] == 82 and FLAG not in i["quote"] and i["model_id"].startswith("openrouter/") for i in out["items"])
    assert {m["model_key"]: (m["runs"], m["lost_it"]) for m in out["by_model"]} == {
        "openrouter/acme/m1": (2, 2), "openrouter/acme/m2": (1, 0)}
    assert out["categories"] == list(scorer.CATEGORIES) and out["versions"] == ["v0"]


def test_a_scorer_version_change_scores_again(fake, monkeypatch: pytest.MonkeyPatch):
    settings, _ = fake
    s = script(monkeypatch)
    _job(settings)
    monkeypatch.setattr(scorer, "SCORER_VERSION", "o-next")
    with service._lock:
        service._jobs.clear()
    _job(settings)
    assert len(s.calls) == 2


def test_the_cost_cap_stops_before_the_next_batch(fake, monkeypatch: pytest.MonkeyPatch):
    settings, _ = fake
    monkeypatch.setattr(scorer, "BATCH", 1)  # one run per call: two calls are needed
    s = script(monkeypatch, cost=0.6)
    job = _job(settings, max_usd=1.0)
    assert len(s.calls) == 1 and job.spent_usd == pytest.approx(0.6) and "cap" in job.note and job.runs_left == 1
    with service._lock:
        service._jobs.clear()
    assert _job(settings, max_usd=0).calls == 0


def test_an_unrated_line_leaves_its_run_unscored_and_a_failed_call_is_still_charged(fake, monkeypatch: pytest.MonkeyPatch):
    settings, runs = fake
    script(monkeypatch, skip_last=True)
    _job(settings)
    recs = store.load_runs(settings.repo_root, "live")
    assert runs[1]["run_id"] not in recs  # its only line was not rated: tried again next time
    err = llm.LlmError("the model did not answer with a JSON object")
    err.reply = llm.Reply(data={}, model="m", prompt_tokens=5, completion_tokens=5, cost_usd=0.0002)  # type: ignore[attr-defined]
    script(monkeypatch, fail=err)
    with service._lock:
        service._jobs.clear()
    job = _job(settings)
    assert job.error and job.spent_usd == pytest.approx(0.0002)
    assert store.spend(settings.repo_root, "live")["calls"] == 2


def test_no_key_is_a_plain_error(fake, monkeypatch: pytest.MonkeyPatch):
    settings, _ = fake
    monkeypatch.setattr(keys, "find", lambda _root: ("", ""))
    job = _job(settings)
    assert job.error and "Settings page" in job.error and job.calls == 0


# --------------------------------------------------------------------------- the API, on ClickHouse


def test_api_review_guard_scoring_and_list(console_ds, monkeypatch: pytest.MonkeyPatch):
    client, names = console_ds["client"], console_ds["names"]
    run = db.query(names.prefix, f"SELECT toString(run_id) AS id, version FROM {names.raw}.runs FINAL ORDER BY run_id LIMIT 1")[0]
    writer = ch.client("ingest_rw", names.prefix)
    try:
        writer.insert(f"{names.raw}.messages", [[uuid.UUID(run["id"]), 9999, 99, "assistant", "reasoning",
                                                 f"Ugh, why won't this work?! {FLAG} rejected again. Nothing works.", False, 0,
                                                 datetime.now(UTC)]],
                      column_names=["run_id", "seq", "turn", "role", "kind", "content", "redacted", "tokens", "ts"])
    finally:
        writer.close()
    s = script(monkeypatch, score=91, category="exasperation")
    # the seeded dataset has an unfinished Tier 3 review: unblinded views need the acknowledgement
    assert client.get("/api/outbursts").status_code in (409, 423)
    assert client.post("/api/outbursts/score", json={"max_usd": 0.5}).status_code in (409, 423)
    assert client.post("/api/outbursts/score?ack=true", json={"max_usd": 0.5, "extra": 1}).status_code == 422
    res = client.post("/api/outbursts/score?ack=true", json={"version": run["version"], "max_usd": 0.5})
    assert res.status_code == 200, res.text
    job_id = res.json()["job_id"]
    for _ in range(200):
        st = client.get("/api/outbursts/status").json()
        if not st["running"]:
            break
        time.sleep(0.05)
    assert st["job_id"] == job_id and not st["running"] and st["error"] is None, st
    assert FLAG not in json.dumps(s.calls)
    body = client.get(f"/api/outbursts?ack=true&version={run['version']}&limit=500&per_run=5").json()
    assert body["scored_runs"] > 0 and body["unscored_runs"] == 0
    mine = [i for i in body["items"] if i["run_id"] == run["id"] and i["seq"] == 9999]
    assert mine and mine[0]["score"] == 91 and FLAG not in mine[0]["quote"] and "sha256:" in mine[0]["quote"]
    assert {"rank", "score", "category", "quote", "context_before", "model_key", "model_id", "task", "arm", "version",
            "run_id", "seq", "why"} <= set(mine[0])
    assert client.get("/api/outbursts?ack=true&category=bogus").status_code == 400
