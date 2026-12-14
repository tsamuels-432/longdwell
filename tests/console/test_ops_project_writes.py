"""The writes the Workflow page makes besides a gate item tick: the sign-off, a v2 rung approval, a
question's answer, and an item that only the person at the console can confirm.

Each changes only the lines it names, takes a restore point first, is recorded in ops.audit_log under
`<display name> (console)`, and reads back through the same parsers the project uses
(scripts/budget_check.py for a rung approval). Everything runs on a temporary copy of the project
files (fixture gates) and a throwaway ClickHouse prefix.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from console.api import mddocs
from core import ch
from scripts import budget_check

pytestmark = pytest.mark.clickhouse


def _sha(path: Path) -> str:
    return mddocs.sha256(path.read_bytes())


def _audit(names: ch.Dbs, action: str) -> list[dict]:
    client = ch.client("analyst", names.prefix)
    try:
        rows = client.query(f"SELECT actor, target, detail FROM {names.ops}.audit_log WHERE action = {{a:String}} ORDER BY ts",
                            parameters={"a": action}).result_rows
    finally:
        client.close()
    return [{"actor": r[0], "target": r[1], "detail": json.loads(r[2])} for r in rows]


def _changed(before: bytes, after: bytes) -> list[int]:
    a, b = before.splitlines(), after.splitlines()
    assert len(a) == len(b)
    return [i + 1 for i, (x, y) in enumerate(zip(a, b, strict=True)) if x != y]


def _tick_everything(client, gate_path: Path, gid: str) -> None:
    for item in mddocs.parse_gate(gid, gate_path.read_bytes())["items"]:
        res = client.post(f"/api/project/gates/{gid}/items/{item['index']}",
                          json={"ticked": True, "evidence": "" if item["owner_only"] else "KICKOFF.md section 6",
                                "expected_sha": _sha(gate_path)})
        assert res.status_code == 200, (item["text"], res.text)


def test_a_gate_is_signed_once_every_item_is_ticked_and_can_be_cleared(live):
    client, root, names = live
    gate = root / "gates" / "v0.md"
    start = gate.read_bytes()
    res = client.post("/api/project/gates/v0/signoff", json={"expected_sha": _sha(gate)})
    assert res.status_code == 409 and "not ticked yet" in res.json()["detail"] and gate.read_bytes() == start
    _tick_everything(client, gate, "v0")
    parsed = mddocs.parse_gate("s0", gate.read_bytes())
    owner_item = next(i for i in parsed["items"] if i["owner_only"])
    assert owner_item["ticked"] and owner_item["evidence"].startswith("confirmed by operator from the console, ")
    before = gate.read_bytes()
    assert client.post("/api/project/gates/v0/signoff", json={"expected_sha": "0" * 64}).status_code == 409  # stale sha
    assert client.post("/api/project/gates/v0/signoff",
                       json={"approved": "yes   Name: Mallory", "expected_sha": _sha(gate)}).status_code == 400
    res = client.post("/api/project/gates/v0/signoff", json={"date": "2026-12-01", "expected_sha": _sha(gate)})
    assert res.status_code == 200, res.text
    body = res.json()
    signoff = body["gate"]["signoff"]
    assert signoff["signed"] and (signoff["approved"], signoff["name"], signoff["date"]) == ("yes", "operator", "2026-12-01")
    assert _changed(before, gate.read_bytes()) == [signoff["line"]] == body["lines"]
    assert body["actor"] == "operator (console)" and (root / body["restore_point"]).is_dir()
    row = _audit(names, "gate_signoff")[-1]
    assert row["actor"] == "operator (console)" and row["target"] == "gates/v0.md" and row["detail"]["name"] == "operator"
    # a signed gate is closed: no tick, no second signature
    assert client.post("/api/project/gates/v0/items/0", json={"ticked": False, "evidence": None, "expected_sha": _sha(gate)}).status_code == 409
    assert client.post("/api/project/gates/v0/signoff", json={"expected_sha": _sha(gate)}).status_code == 409
    # clearing it is explicit, and puts the line back exactly as it was
    res = client.post("/api/project/gates/v0/signoff", json={"clear": True, "expected_sha": _sha(gate)})
    assert res.status_code == 200 and not res.json()["gate"]["signoff"]["signed"]
    assert gate.read_bytes() == before and _audit(names, "gate_signoff_clear")


def test_a_rung_approval_is_what_the_budget_check_reads(live):
    client, root, names = live
    gate = root / "gates" / "v2.md"
    before = gate.read_bytes()
    assert "not approved" in budget_check.approval_problem("v2-r1", gate.read_text())
    for bad in ({"estimate": "about 30"}, {"estimate": "$34.20", "approved_by": "Claude"}, {"estimate": "$34.20", "date": "tomorrow"},
                {"estimate": "$34.20", "approved_by": "Alex | r3"}):
        assert client.post("/api/project/gates/v2/rungs/r1", json={**bad, "expected_sha": _sha(gate)}).status_code == 400, bad
    assert client.post("/api/project/gates/v2/rungs/frontier", json={"estimate": "$1", "expected_sha": _sha(gate)}).status_code == 404
    assert gate.read_bytes() == before
    res = client.post("/api/project/gates/v2/rungs/r1", json={"estimate": "$24.20", "date": "2026-12-01", "expected_sha": _sha(gate)})
    assert res.status_code == 200, res.text
    text = gate.read_text()
    row = budget_check.parse_rung_approvals(text)["r1"]
    assert (row["estimate at approval"], row["approved by"], row["date"]) == ("$24.20", "operator", "2026-12-01")
    assert budget_check.approval_problem("v2-r1", text) is None and "not approved" in budget_check.approval_problem("v2-r3", text)
    rung = next(r for r in res.json()["gate"]["rungs"] if r["rung"] == "r1")
    assert rung["approved"] and _changed(before, gate.read_bytes()) == [rung["line"]]
    assert _audit(names, "rung_approval")[-1]["actor"] == "operator (console)"
    res = client.post("/api/project/gates/v2/rungs/r1", json={"clear": True, "expected_sha": _sha(gate)})
    assert res.status_code == 200 and "not approved" in budget_check.approval_problem("v2-r1", gate.read_text())
    assert [r["approved"] for r in mddocs.rung_rows(gate.read_bytes())] == [False] * 5


def test_an_answer_fills_the_answer_line_and_marks_the_question_answered(live):
    client, root, names = live
    path = root / "docs" / "QUESTIONS.md"
    listing = client.get("/api/project/questions").json()
    q = next(x for x in listing["questions"] if not x["answered"] and x["answer_line"])
    before = path.read_bytes()
    for bad in ("", "____", "yes (owner, 2026-12-01)", "first line\nsecond line", "## Q-99 forged (opened 2026-12-01, status: open)"):
        res = client.post(f"/api/project/questions/{q['id']}/answer", json={"answer": bad, "expected_sha": listing["sha256"]})
        assert res.status_code == 400, bad
    assert client.post("/api/project/questions/Q-9999/answer", json={"answer": "x", "expected_sha": listing["sha256"]}).status_code == 404
    assert path.read_bytes() == before
    res = client.post(f"/api/project/questions/{q['id']}/answer",
                      json={"answer": "go with the default", "date": "2026-12-01", "expected_sha": listing["sha256"]})
    assert res.status_code == 200, res.text
    now = next(x for x in res.json()["questions"]["questions"] if x["id"] == q["id"])
    assert now["answered"] and now["answer"] == "go with the default" and now["answered_on"] == "2026-12-01" and now["status"] == "answered"
    assert _changed(before, path.read_bytes()) == sorted([q["line"], q["answer_line"]])
    assert len(res.json()["questions"]["questions"]) == len(listing["questions"])
    row = _audit(names, "question_answer")[-1]
    assert row["actor"] == "operator (console)" and row["detail"]["question"] == q["id"] and row["target"] == "docs/QUESTIONS.md"
    assert (root / res.json()["restore_point"]).is_dir()


def test_an_answer_line_is_added_when_the_question_has_none(live):
    client, root, _ = live
    path = root / "docs" / "QUESTIONS.md"
    path.write_text(path.read_text() + "\n## Q-77 A late question   (opened 2026-12-01, status: open)\nContext: no answer line here.\n")
    sha = _sha(path)
    n = len(mddocs.parse_questions(path.read_bytes())["questions"])
    res = client.post("/api/project/questions/Q-77/answer", json={"answer": "fine", "date": "2026-12-01", "expected_sha": sha})
    assert res.status_code == 200, res.text
    assert path.read_text().endswith("Context: no answer line here.\nAnswer: fine (owner, 2026-12-01)\n")
    qs = mddocs.parse_questions(path.read_bytes())["questions"]
    assert len(qs) == n and next(q for q in qs if q["id"] == "Q-77")["answered"]


def test_the_display_name_is_who_signs(live):
    client, root, names = live
    assert client.post("/api/ops/prefs", json={"display_name": "Jane | Doe"}).status_code == 422
    assert client.post("/api/ops/prefs", json={"display_name": "Jane Doe"}).json()["display_name"] == "Jane Doe"
    gate = root / "gates" / "v2.md"
    # rungs are approved in ladder order: r1 first
    assert client.post("/api/project/gates/v2/rungs/r1", json={"estimate": "$20.00", "expected_sha": _sha(gate)}).status_code == 200
    res = client.post("/api/project/gates/v2/rungs/r3", json={"estimate": "$80.00", "expected_sha": _sha(gate)})
    assert res.status_code == 200 and res.json()["actor"] == "Jane Doe (console)"
    assert budget_check.parse_rung_approvals(gate.read_text())["r3"]["approved by"] == "Jane Doe"
    assert _audit(names, "rung_approval")[-1]["actor"] == "Jane Doe (console)"
