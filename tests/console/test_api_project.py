"""Project endpoints: reads work without ClickHouse; the one write (a gate item tick) is narrow and audited;
owner-only lines (sign-off, rung approval, question answer) have no route (owner decision 2026-12-01)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from console.api import audit, db
from console.api.app import create_app
from console.api.settings import ConsoleSettings
from core import ch
from tests.console.conftest import copy_records


def _lines_changed(before: bytes, after: bytes) -> list[int]:
    a, b = before.splitlines(keepends=True), after.splitlines(keepends=True)
    assert len(a) == len(b)
    return [i + 1 for i, (x, y) in enumerate(zip(a, b, strict=True)) if x != y]


# ---------------------------------------------------------------------- reads, ClickHouse down


def test_project_reads_work_without_clickhouse(offline_client: TestClient):
    state = offline_client.get("/api/project/state").json()
    assert state["version"] and state["gate_id"]
    workflow = offline_client.get("/api/project/workflow").json()
    assert [s["id"] for s in workflow["stages"]] == ["s0", "v0", "v1", "v2", "v3", "v4", "v5"]
    v2 = next(s for s in workflow["stages"] if s["id"] == "v2")
    assert [c["usd"] for c in v2["ceilings"]] == [30, 90, 150, 290]
    assert all(s["tasks"] for s in workflow["stages"][:5]) and workflow["stages"][0]["goal"]
    assert all(s["progress"]["total"] > 0 for s in workflow["stages"])
    gates = offline_client.get("/api/project/gates").json()["gates"]
    assert [g["id"] for g in gates] == ["s0", "v0", "v1", "v2", "v3", "v4", "v5"]
    assert any(t["section"].startswith("Rung approvals") for t in gates[3]["tables"])
    assert len(offline_client.get("/api/project/questions").json()["questions"]) >= 1
    assert offline_client.get("/api/project/decisions").json()["adrs"]
    assert "entries" in offline_client.get("/api/project/log").json()


def test_edit_is_refused_when_the_audit_log_is_unreachable(offline_client: TestClient, project_copy: Path):
    before = (project_copy / "gates" / "s0.md").read_bytes()
    sha = offline_client.get("/api/project/gates/s0").json()["sha256"]
    res = offline_client.post("/api/project/gates/s0/items/0", json={"ticked": True, "evidence": "pytest: 84 passed in 3.2s", "expected_sha": sha})
    assert res.status_code == 503 and "audit" in res.json()["detail"]
    assert (project_copy / "gates" / "s0.md").read_bytes() == before


@pytest.mark.parametrize("url", [
    "/api/project/gates/..%2Fdocs%2FSTATE/items/0",
    "/api/project/gates/%2E%2E/items/0",
    "/api/project/gates/s0.md/items/0",
    "/api/project/gates/nope/items/0",
])
def test_gate_writes_cannot_leave_the_gates_directory(offline_client: TestClient, project_copy: Path, url: str):
    snapshot = {p: p.read_bytes() for p in project_copy.rglob("*.md")}
    res = offline_client.post(url, json={"ticked": True, "evidence": "pytest: 84 passed in 3.2s", "expected_sha": "0" * 64})
    assert res.status_code in (404, 405)
    assert {p: p.read_bytes() for p in project_copy.rglob("*.md")} == snapshot


def test_requests_from_a_non_loopback_host_are_refused(offline_client: TestClient):
    res = offline_client.get("/api/project/state", headers={"host": "console.example.com"})
    assert res.status_code == 403


# ------------------------------------------------------------------------- writes, with audit


@pytest.fixture()
def live(ch_dataset, tmp_path: Path):
    root = tmp_path / "repo"
    root.mkdir()
    copy_records(root)
    settings = ConsoleSettings(repo_root=root, datasets={"live": ch_dataset.prefix, "demo": ch_dataset.prefix},
                               audit_prefix=ch_dataset.prefix, web_dist=root / "dist")
    audit.reset_throttle()
    yield TestClient(create_app(settings), base_url="http://127.0.0.1"), root, ch_dataset
    db.POOL.close()


def _audit_rows(names: ch.Dbs, action: str) -> list[dict]:
    client = ch.client("analyst", names.prefix)
    try:
        rows = client.query(f"SELECT actor, action, target, detail FROM {names.ops}.audit_log WHERE action = {{a:String}} ORDER BY ts",
                            parameters={"a": action}).result_rows
    finally:
        client.close()
    return [{"actor": r[0], "action": r[1], "target": r[2], "detail": json.loads(r[3])} for r in rows]


@pytest.mark.clickhouse
def test_tick_edits_one_line_and_writes_an_audit_row(live):
    client, root, names = live
    path = root / "gates" / "v0.md"
    before = path.read_bytes()
    gate = client.get("/api/project/gates/v0").json()
    res = client.post("/api/project/gates/v0/items/2", json={
        "ticked": True, "evidence": "configs/budget.yaml checked, 2026-11-10", "expected_sha": gate["sha256"]})
    assert res.status_code == 200, res.text
    body = res.json()
    after = path.read_bytes()
    assert _lines_changed(before, after) == [gate["items"][2]["line"]] == body["lines"]
    assert body["gate"]["items"][2]["ticked"] and body["gate"]["progress"]["ticked"] == 1
    rows = [r for r in _audit_rows(names, "gate_item_tick") if r["detail"]["gate"] == "v0"]
    assert len(rows) == 1
    row = rows[0]
    # recorded under the display name of the person at the console (Settings; default "operator")
    assert row["actor"] == "operator (console)" and row["target"] == "gates/v0.md"
    assert row["detail"]["restore_point"].startswith("data/restore_points/") and (root / row["detail"]["restore_point"]).is_dir()
    assert row["detail"]["item"] == 2 and row["detail"]["evidence"].startswith("configs/budget.yaml")
    assert row["detail"]["sha_before"] == gate["sha256"] and row["detail"]["sha_after"] == body["sha256"]
    # a second write with the now-stale sha is refused and changes nothing
    res = client.post("/api/project/gates/v0/items/3", json={"ticked": True, "evidence": "pytest: 84 passed in 3.2s", "expected_sha": gate["sha256"]})
    assert res.status_code == 409 and path.read_bytes() == after


@pytest.mark.clickhouse
def test_signoff_rung_and_answer_routes_need_the_sha_and_reject_extras(live):
    """Decision 2026-12-01 (reversing QC S-01): the sign-off, rung approval and answer are written from
    the Workflow page. The routes are strict: no write without the file's sha, no unknown field. The
    writes themselves are covered in tests/console/test_ops_project_writes.py."""
    client, root, names = live
    snapshot = {p: p.read_bytes() for p in root.rglob("*.md")}
    sign = {"approved": "yes", "name": "A. Owner", "date": "2026-11-10", "owner_confirmation": True}
    rung = {"estimate": "$34.20", "approved_by": "A. Owner", "date": "2026-11-10", "owner_confirmation": True}
    for url, body in (("/api/project/gates/v5/signoff", sign), ("/api/project/gates/v2/rungs/r1", rung),
                      ("/api/project/questions/Q-05/answer", {"answer": "not blinded", "date": "2026-11-10"})):
        res = client.post(url, json=body)
        assert res.status_code == 422, (url, res.status_code)
    assert {p: p.read_bytes() for p in root.rglob("*.md")} == snapshot
    for action in ("gate_signoff", "rung_approval", "question_answer"):
        assert not _audit_rows(names, action)
