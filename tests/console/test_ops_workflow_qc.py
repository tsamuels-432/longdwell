"""Workflow writes after the Control/Settings/Workflow QC: the server checks what the page checks.

A sign-off must say yes and carry a person's name and a real, recent date; rungs are approved in
ladder order with an estimate above $0 and within the rung's ceiling; an answer is not a placeholder,
and an answer can be cleared again. Each runs on a temporary copy of the project files (fixture
gates) and a throwaway ClickHouse prefix.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from console.api import mddocs
from console.api.routers import project
from core import ch
from scripts import budget_check

pytestmark = pytest.mark.clickhouse


def _sha(path: Path) -> str:
    return mddocs.sha256(path.read_bytes())


def _audit(names: ch.Dbs, action: str) -> list[dict]:
    client = ch.client("analyst", names.prefix)
    try:
        rows = client.query(f"SELECT actor, detail FROM {names.ops}.audit_log WHERE action = {{a:String}} ORDER BY ts",
                            parameters={"a": action}).result_rows
    finally:
        client.close()
    return [{"actor": r[0], "detail": json.loads(r[1])} for r in rows]


def _tick_everything(client, gate_path: Path, gid: str) -> None:
    for item in mddocs.parse_gate(gid, gate_path.read_bytes())["items"]:
        res = client.post(f"/api/project/gates/{gid}/items/{item['index']}",
                          json={"ticked": True, "evidence": "" if item["owner_only"] else "KICKOFF.md section 6",
                                "expected_sha": _sha(gate_path)})
        assert res.status_code == 200, (item["text"], res.text)


@pytest.mark.parametrize("words", ["yes", "Yes, approved", "approved", "signed", "OK", "agreed to start v1"])
def test_approval_words_that_say_yes(words):
    assert project.approval_problem(words) is None


@pytest.mark.parametrize("words", ["no", "not yet", "TBD", "yes but not yet", "pending review", "maybe", "later", "----"])
def test_approval_words_that_do_not(words):
    assert project.approval_problem(words)


@pytest.mark.parametrize("answer", ["TBD", "todo", "?", "n/a", "-", "...", "same", "Same as above", "  tbd. ", "…"])
def test_placeholder_answers(answer):
    assert project.answer_placeholder(answer)


@pytest.mark.parametrize("answer", ["yes", "no", "none", "go with the default", "Use the packet-capture draft scenario"])
def test_real_answers(answer):
    assert not project.answer_placeholder(answer)


def test_dates_must_be_real_recent_and_not_in_the_future():
    today = datetime.now(UTC).date()
    assert project._iso_date(None) == today.isoformat()
    assert project._iso_date((today + timedelta(days=1)).isoformat())  # a time zone east of UTC
    for bad in ((today + timedelta(days=2)).isoformat(), "2999-01-01", "1970-01-01", "2023-12-31", "2026-02-30", "soon"):
        with pytest.raises(mddocs.EditError):
            project._iso_date(bad)


def test_a_sign_off_must_say_yes_with_a_persons_name(live):
    client, root, _ = live
    gate = root / "gates" / "v0.md"
    _tick_everything(client, gate, "v0")
    before = gate.read_bytes()
    for bad in ({"approved": "no"}, {"approved": "not yet"}, {"approved": "TBD"}, {"name": "Claude"}, {"name": "agent session"},
                {"date": "2999-01-01"}, {"date": "1970-01-01"}):
        res = client.post("/api/project/gates/v0/signoff", json={**bad, "expected_sha": _sha(gate)})
        assert res.status_code == 400, (bad, res.text)
        assert "owner" not in res.json()["detail"].lower()
    assert gate.read_bytes() == before
    res = client.post("/api/project/gates/v0/signoff", json={"approved": "yes, approved", "expected_sha": _sha(gate)})
    assert res.status_code == 200, res.text
    # a signed gate's items say how to change them, without "owner"
    res = client.post("/api/project/gates/v0/items/0", json={"ticked": False, "evidence": None, "expected_sha": _sha(gate)})
    assert res.status_code == 409 and "Clear the sign-off" in res.json()["detail"] and "owner" not in res.json()["detail"].lower()


def test_rungs_are_approved_in_order_with_a_sane_estimate(live):
    client, root, _ = live
    gate = root / "gates" / "v2.md"
    before = gate.read_bytes()
    res = client.post("/api/project/gates/v2/rungs/r3", json={"estimate": "$80.00", "expected_sha": _sha(gate)})
    assert res.status_code == 409 and "approve r1 before r3" in res.json()["detail"]
    for est in ("$0", "$0.00", "$31.00", "$9999999.99"):  # r1's cumulative ceiling is $30 in the fixture
        res = client.post("/api/project/gates/v2/rungs/r1", json={"estimate": est, "expected_sha": _sha(gate)})
        assert res.status_code == 400, (est, res.text)
    res = client.post("/api/project/gates/v2/rungs/r1", json={"estimate": "$12.00", "date": "2999-01-01", "expected_sha": _sha(gate)})
    assert res.status_code == 400
    assert gate.read_bytes() == before
    assert client.post("/api/project/gates/v2/rungs/r1", json={"estimate": "$12.00", "expected_sha": _sha(gate)}).status_code == 200
    assert client.post("/api/project/gates/v2/rungs/r3", json={"estimate": "$40.00", "expected_sha": _sha(gate)}).status_code == 200
    text = gate.read_text()
    assert budget_check.approval_problem("v2-r3", text) is None
    # clearing an earlier rung is always allowed (it is an undo)
    assert client.post("/api/project/gates/v2/rungs/r1", json={"clear": True, "expected_sha": _sha(gate)}).status_code == 200


def test_placeholder_answers_are_refused_and_an_answer_can_be_cleared(live):
    client, root, names = live
    path = root / "docs" / "QUESTIONS.md"
    listing = client.get("/api/project/questions").json()
    q = next(x for x in listing["questions"] if not x["answered"] and x["answer_line"])
    before = path.read_bytes()
    for bad in ("TBD", "?", "n/a", "same"):
        res = client.post(f"/api/project/questions/{q['id']}/answer", json={"answer": bad, "expected_sha": listing["sha256"]})
        assert res.status_code == 400, bad
    # nothing to clear yet
    res = client.post(f"/api/project/questions/{q['id']}/answer", json={"clear": True, "expected_sha": listing["sha256"]})
    assert res.status_code == 409
    assert path.read_bytes() == before
    res = client.post(f"/api/project/questions/{q['id']}/answer",
                      json={"answer": "no", "expected_sha": listing["sha256"]})
    assert res.status_code == 200, res.text
    res = client.post(f"/api/project/questions/{q['id']}/answer", json={"clear": True, "expected_sha": _sha(path)})
    assert res.status_code == 200, res.text
    now = next(x for x in res.json()["questions"]["questions"] if x["id"] == q["id"])
    assert not now["answered"] and now["status"] == "open" and now["answer"] == ""
    assert path.read_bytes() == before  # the template line and the open status come back byte for byte
    row = _audit(names, "question_answer_clear")[-1]
    assert row["actor"] == "operator (console)" and row["detail"]["previous_answer"] == "no"
    assert (root / res.json()["restore_point"]).is_dir()
