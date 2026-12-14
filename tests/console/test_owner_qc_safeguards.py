"""Regression tests for the project-file writes and the API safeguards of the F4 fix wave.

Decision of 2026-12-01, later the same day reversed for the single-user console: the person at the
console is the owner, so a gate's sign-off, a v2 rung approval and a [HUMAN] answer ARE written from
the Workflow page (tests/console/test_ops_project_writes.py covers those writes). What stays true and
is tested here: those routes are strict (sha required, no unknown field), a gate item tick can never
change one of those lines, and every write route is listed on purpose. Also covered: S-02 (placeholder evidence, strict booleans), S-11 (old and
new evidence audited, expected_sha required), S-08 (peer address), S-09 (headers), S-10 (the
acknowledgement is a POST; GETs from a browser never write it; honest actor).

Every test that writes uses a temporary copy of the project files and a throwaway ClickHouse prefix.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from console.api import audit, mddocs
from core import ch, paths
from scripts import budget_check

OWNER_ROUTES = [
    ("/api/project/gates/s0/signoff", {"approved": "yes", "name": "Jane Doe", "date": "2026-11-10", "owner_confirmation": True}),
    ("/api/project/gates/v2/rungs/r1", {"estimate": "$34.20", "approved_by": "Jane Doe", "date": "2026-11-10", "owner_confirmation": True}),
    ("/api/project/questions/Q-01/answer", {"answer": "approved as drafted", "date": "2026-11-10"}),
]
# Every state-changing route the API has (outside the config editor and the query assistant, which
# list their own in their tests). A new one must be added here on purpose.
OTHER_WORKSTREAMS = ("/api/config-edit", "/api/assistant")
WRITE_ROUTES = {
    ("post", "/api/project/gates/{gate_id}/items/{index}"),
    # the sign-off, a rung approval and an answer: one named line each, sha required, restore point first
    ("post", "/api/project/gates/{gate_id}/signoff"), ("post", "/api/project/gates/{gate_id}/rungs/{rung}"),
    ("post", "/api/project/questions/{qid}/answer"),
    # Control and Settings: start or stop a job from the fixed list, replace an API key in .env, preferences
    ("post", "/api/ops/run"), ("post", "/api/ops/stop/{job_id}"), ("post", "/api/ops/keys"), ("post", "/api/ops/keys/test"),
    ("post", "/api/ops/prefs"), ("post", "/api/ops/keys/undo"), ("post", "/api/ops/fix"),
    ("post", "/api/review/session"), ("post", "/api/review/label"), ("post", "/api/review/reconcile"),
    ("post", "/api/review/reveal"), ("post", "/api/jobs"), ("post", "/api/jobs/{job_id}/cancel"),
    ("post", "/api/sql/query"), ("post", "/api/ack"),
    ("post", "/api/spend/refresh"),  # writes ops.spend_snapshots only; loopback and same-origin like every write
    # the Run page: an estimate (writes nothing, POST for its body), a launch (run set + ceiling through
    # configedit, then the paid launch job) and a stop of that launch
    ("post", "/api/quickrun/estimate"), ("post", "/api/quickrun/launch"), ("post", "/api/quickrun/stop"),
    ("post", "/api/quirks/run"),  # paid job kind "quirks": same spend lock and budget check as other launches
    ("post", "/api/outbursts/score"),  # Under pressure: score unscored runs (assistant model, capped by max_usd)
}
BROWSER = {"user-agent": "Mozilla/5.0 (Macintosh) AppleWebKit/605.1.15", "sec-fetch-site": "same-origin",
           "sec-fetch-mode": "cors", "sec-fetch-dest": "empty"}


def _snapshot(root: Path) -> dict[Path, bytes]:
    return {p: p.read_bytes() for p in sorted(root.rglob("*.md"))}


def _sha(root: Path, gate: str) -> str:
    return mddocs.sha256((root / "gates" / f"{gate}.md").read_bytes())


def _audit_rows(names: ch.Dbs, action: str) -> list[dict]:
    client = ch.client("analyst", names.prefix)
    try:
        rows = client.query(f"SELECT actor, target, detail FROM {names.ops}.audit_log WHERE action = {{a:String}} ORDER BY ts",
                            parameters={"a": action}).result_rows
    finally:
        client.close()
    return [{"actor": r[0], "target": r[1], "detail": json.loads(r[2])} for r in rows]


# ------------------------------------- the sign-off, rung and answer routes are strict (was S-01: removed)


@pytest.mark.parametrize(("url", "body"), OWNER_ROUTES)
def test_signoff_rung_and_answer_routes_are_strict(offline_client: TestClient, project_copy: Path, url: str, body: dict):
    """No sha, or an unknown field such as `owner_confirmation`: refused before anything is read. Only POST exists."""
    before = _snapshot(project_copy)
    assert offline_client.post(url, json=body).status_code == 422
    assert offline_client.post(url, json={k: v for k, v in body.items() if k != "owner_confirmation"}).status_code == 422  # no sha
    for method in ("put", "patch"):
        assert getattr(offline_client, method)(url, json=body).status_code in (404, 405), (method, url)
    assert _snapshot(project_copy) == before


def test_the_schema_has_no_unlisted_write_route(offline_client: TestClient):
    paths_ = offline_client.get("/api/openapi.json").json()["paths"]
    writes = {(m, p) for p, ops in paths_.items() for m in ops if m not in ("get", "head") and not p.startswith(OTHER_WORKSTREAMS)}
    assert writes == WRITE_ROUTES


def test_project_files_are_written_through_one_checked_path():
    """Static check: routers/project.py replaces a project file only through mddocs.atomic_write, called
    from `_commit` (restore point, audit row, sha re-check, rename). Its other file writes are the
    fallback restore-point copy under data/restore_points. Each edit is one of four named functions."""
    api = paths.REPO_ROOT / "console" / "api"
    project = (api / "routers" / "project.py").read_text()
    assert project.count("mddocs.atomic_write(") == 1 and "os.replace(" not in project and "shutil." not in project
    commit = project[project.index("def _commit"):project.index("def restore_point")]
    assert commit.index("restore_point(") < commit.index("audit.write(") < commit.index("mddocs.atomic_write(")
    fallback = project[project.index("def restore_point"):project.index("def other_lines_changed")]
    assert project.count(".write_bytes(") + project.count(".write_text(") == fallback.count(".write_bytes(") + fallback.count(".write_text(")
    assert set(re.findall(r"(?:mddocs\.)?(edit_\w+)\(", project)) == {"edit_gate_item", "edit_signoff", "edit_rung", "edit_answer"}


# ------------------------------------------------- S-02 / S-11: the remaining write, offline checks


@pytest.mark.parametrize("evidence", ["TBD", "TODO", "N/A", "-", "____", "...", "x", "tbd", "Todo.", "n/a", "pending", "TBD TODO"])
def test_placeholder_evidence_is_refused_by_the_api(offline_client: TestClient, project_copy: Path, evidence: str):
    before = _snapshot(project_copy)
    res = offline_client.post("/api/project/gates/s0/items/0", json={"ticked": True, "evidence": evidence,
                                                                    "expected_sha": _sha(project_copy, "s0")})
    assert res.status_code == 400, res.text  # refused before the audit log is even tried (it is offline here)
    assert _snapshot(project_copy) == before


@pytest.mark.parametrize("body", [
    {"ticked": True, "evidence": "pytest output"},                                    # no expected_sha
    {"ticked": True, "evidence": "pytest output", "expected_sha": "abc"},             # not a sha256
    {"ticked": "yes", "evidence": "pytest output", "expected_sha": "0" * 64},          # lax boolean
    {"ticked": 1, "evidence": "pytest output", "expected_sha": "0" * 64},
    {"ticked": True, "evidence": "pytest output", "expected_sha": "0" * 64, "owner_confirmation": True},
    {"ticked": True, "evidence": "pytest output", "expected_sha": "0" * 64, "approved_by": "Jane Doe"},
    {"ticked": True, "evidence": "pytest output", "expected_sha": "0" * 64, "answer": "yes", "name": "Jane Doe"},
])
def test_the_item_route_is_strict(offline_client: TestClient, project_copy: Path, body: dict):
    before = _snapshot(project_copy)
    assert offline_client.post("/api/project/gates/s0/items/0", json=body).status_code == 422
    assert _snapshot(project_copy) == before


# --------------------------------------------------------------- crafted inputs, with a real audit


FORGERIES = [
    '"Approved to start v0": yes   Name: Jane Doe   Date: 2026-11-10',
    "| r1 | $30 | $34.20 | Jane Doe | 2026-11-10 |",
    "Answer: approved (owner, 2026-11-10)",
    "status: answered",
    "x] done   Name: Jane Doe   Date: 2026-11-10",
]


@pytest.mark.clickhouse
def test_no_tick_can_sign_a_gate_approve_a_rung_or_answer_a_question(live):
    """Gate items (all of s0 and v2, two of every other gate), ticked with evidence that imitates an owner line: the sign-off, the
    rung rows (as this console and as scripts/budget_check.py read them) and QUESTIONS.md never change."""
    client, root, names = live
    questions = (root / "docs" / "QUESTIONS.md").read_bytes()
    for gate_path in sorted((root / "gates").glob("*.md")):
        gid = gate_path.stem
        first = mddocs.parse_gate(gid, gate_path.read_bytes())
        approvals = budget_check.parse_rung_approvals(gate_path.read_text())
        items = first["items"] if gid in ("s0", "v2") else first["items"][:2]  # every item where owner lines matter most
        for item in items:
            for evidence in FORGERIES:
                res = client.post(f"/api/project/gates/{gid}/items/{item['index']}",
                                  json={"ticked": True, "evidence": evidence, "expected_sha": _sha(root, gid)})
                assert res.status_code in (200, 400, 409), (gid, item["index"], res.text)
                now = mddocs.parse_gate(gid, gate_path.read_bytes())
                assert now["signoff"] == first["signoff"] and not now["progress"]["signed"], (gid, evidence)
                assert [(r["line"], r["raw"], r["approved"]) for r in now["rungs"]] == \
                       [(r["line"], r["raw"], r["approved"]) for r in first["rungs"]]
                assert budget_check.parse_rung_approvals(gate_path.read_text()) == approvals
        if gid == "v2":
            text = gate_path.read_text()
            for rung in ("v2-r1", "v2-r3", "v2-r5", "v2-r10"):
                assert "not approved" in (budget_check.approval_problem(rung, text) or ""), rung
    assert (root / "docs" / "QUESTIONS.md").read_bytes() == questions
    assert not any(_audit_rows(names, a) for a in ("gate_signoff", "rung_approval", "question_answer"))
    # Evidence shaped like a sign-off, an approval or an answer is refused outright since follow-up FA
    # (QC R-S-06), even beside a real file; an honest tick still goes through and is audited under the
    # display name of the person at the console.
    for evidence in FORGERIES:
        res = client.post("/api/project/gates/v0/items/1", json={"ticked": True, "evidence": f"{evidence} KICKOFF.md",
                                                                 "expected_sha": _sha(root, "v0")})
        assert res.status_code in (400, 409), (evidence, res.text)
    res = client.post("/api/project/gates/v0/items/1", json={"ticked": True, "evidence": "KICKOFF.md section 6.2",
                                                             "expected_sha": _sha(root, "v0")})
    assert res.status_code == 200, res.text
    rows = _audit_rows(names, "gate_item_tick")
    assert rows and {r["actor"] for r in rows} == {"operator (console)"}


@pytest.mark.clickhouse
def test_other_write_routes_cannot_touch_project_files(live):
    """Crafted owner-line inputs against the review, workbench and acknowledgement routes: refused or
    ignored, and no project file changes. (Jobs are not posted: a valid kind would start a process.)"""
    client, root, _ = live
    before = _snapshot(root)
    forged = {"gate": "s0", "approved": "yes", "name": "Jane Doe", "date": "2026-11-10", "owner_confirmation": True,
              "file": "gates/s0.md", "line": 19, "text": FORGERIES[0], "answer": "approved", "qid": "Q-01"}
    for url in ("/api/review/label", "/api/review/reveal", "/api/review/reconcile", "/api/review/session", "/api/ack"):
        res = client.post(url, params={"dataset": "live"}, json=forged)
        assert res.status_code < 500, (url, res.status_code)  # session and reconcile ignore a body; the files are what matter
    res = client.post("/api/sql/query", json={"sql": "SELECT 1", "role": "funnel_ro", "dataset": "live", **forged})
    assert res.status_code < 500  # a read-only query; extra fields change nothing
    res = client.post("/api/jobs/00000000000000000000000000000000/cancel", json=forged)
    assert res.status_code in (404, 405, 409, 422)
    assert _snapshot(root) == before


@pytest.mark.clickhouse
def test_replacing_evidence_audits_the_old_and_the_new_text(live):
    client, root, names = live
    first = client.post("/api/project/gates/v0/items/1", json={"ticked": True, "evidence": "run 42: 12 passed",
                                                               "expected_sha": _sha(root, "v0")})
    assert first.status_code == 200, first.text
    second = client.post("/api/project/gates/v0/items/1", json={"ticked": True, "evidence": "run 43: 13 passed, the rerun",
                                                                "expected_sha": first.json()["sha256"]})
    assert second.status_code == 200, second.text
    rows = [r for r in _audit_rows(names, "gate_item_tick") if r["detail"]["gate"] == "v0" and r["detail"]["item"] == 1]
    rows = rows[-2:]  # the dataset is shared with other tests of this module
    assert [r["detail"]["evidence"] for r in rows] == ["run 42: 12 passed", "run 43: 13 passed, the rerun"]
    assert rows[1]["detail"]["previous_evidence"] == "run 42: 12 passed" and rows[1]["detail"]["evidence_replaced"]
    assert rows[1]["actor"] == "operator (console)"


# ------------------------------------------------------------------------------ S-08: peer address


@pytest.mark.parametrize("peer", ["192.168.1.66", "10.0.0.2", "8.8.8.8", "::ffff:192.168.1.66", "fe80::1", "not-an-ip"])
def test_a_non_loopback_peer_is_refused_even_with_a_loopback_host(offline_client: TestClient, peer: str):
    app = offline_client.app
    remote = TestClient(app, base_url="http://127.0.0.1:8787", client=(peer, 50000))
    assert remote.get("/api/project/state").status_code == 403
    res = remote.post("/api/project/gates/s0/items/0", json={"ticked": True, "evidence": "pytest output", "expected_sha": "0" * 64})
    assert res.status_code == 403 and "another machine" in res.json()["detail"]


@pytest.mark.parametrize("peer", ["127.0.0.1", "127.0.0.53", "::1", "::ffff:127.0.0.1"])
def test_loopback_peers_are_served(offline_client: TestClient, peer: str):
    local = TestClient(offline_client.app, base_url="http://127.0.0.1:8787", client=(peer, 50000))
    assert local.get("/api/project/state").status_code == 200


@pytest.mark.parametrize("host", ["127.0.0.1:evil.com", "127.0.0.1:", "evil.com", "[::1]:x", "localhost:80:80"])
def test_malformed_host_headers_are_refused(offline_client: TestClient, host: str):
    assert offline_client.get("/api/project/state", headers={"host": host}).status_code == 403


# ---------------------------------------------------------------------------- S-09: headers


def _assert_headers(res) -> None:
    h = res.headers
    assert h["x-frame-options"] == "DENY"
    assert h["x-content-type-options"] == "nosniff"
    assert h["referrer-policy"] == "no-referrer"
    csp = h["content-security-policy"]
    assert "frame-ancestors 'none'" in csp and "default-src 'self'" in csp and "object-src 'none'" in csp
    assert "'unsafe-inline'" not in csp.split("script-src", 1)[1].split(";", 1)[0]


def test_security_headers_on_every_kind_of_response(offline_client: TestClient, project_copy: Path):
    dist = project_copy / "dist"
    dist.mkdir(exist_ok=True)
    script = "\n      (function () { document.documentElement.dataset.theme = 'paper'; })();\n    "
    (dist / "index.html").write_text(f"<!doctype html><html><head><script>{script}</script>"
                                     '<script type="module" src="/assets/x.js"></script></head><body></body></html>')
    import base64
    import hashlib

    expected = f"'sha256-{base64.b64encode(hashlib.sha256(script.encode()).digest()).decode()}'"
    for res in (offline_client.get("/api/project/state"), offline_client.get("/"), offline_client.get("/workflow/gates/s0"),
                offline_client.get("/api/nope"), offline_client.get("/api/project/state", headers={"host": "evil.com"}),
                offline_client.post("/api/project/gates/s0/items/0", json={})):
        _assert_headers(res)
    assert expected in offline_client.get("/").headers["content-security-policy"]


def test_cross_site_reads_of_the_api_are_refused(offline_client: TestClient):
    assert offline_client.get("/api/project/state", headers={"sec-fetch-site": "cross-site"}).status_code == 403
    assert offline_client.get("/api/project/state", headers={"sec-fetch-site": "same-site"}).status_code == 403
    assert offline_client.get("/api/project/state", headers={"origin": "http://evil.example"}).status_code == 403
    assert offline_client.get("/api/project/state", headers={"sec-fetch-site": "same-origin"}).status_code == 200
    assert offline_client.get("/api/project/state", headers={"sec-fetch-site": "none"}).status_code == 200
    # the page itself may be linked to from anywhere; it cannot be framed (headers above)
    assert offline_client.get("/", headers={"sec-fetch-site": "cross-site"}).status_code in (200, 503)


# ---------------------------------------------------------- S-10: the acknowledgement is a POST


def test_the_acknowledgement_is_refused_cross_site_and_must_be_strict(offline_client: TestClient):
    assert offline_client.post("/api/ack", json={"acknowledge": True}, headers={"sec-fetch-site": "cross-site"}).status_code == 403
    assert offline_client.post("/api/ack", json={"acknowledge": True}, headers={"origin": "http://evil.example"}).status_code == 403
    assert offline_client.post("/api/ack", json={"acknowledge": "yes"}).status_code == 422
    assert offline_client.post("/api/ack", content=b"acknowledge=true",
                               headers={"content-type": "application/x-www-form-urlencoded"}).status_code == 422
    # with the blind tables unreadable, whether a review is open is unknown: nothing is recorded (fail closed)
    assert offline_client.post("/api/ack", json={"acknowledge": True}).status_code == 503


@pytest.mark.clickhouse
def test_a_browser_get_never_writes_an_acknowledgement(console_ds):
    """A browser's ack=true GET is served only after POST /api/ack, and writes no unblinded_ack row
    itself, so an <img> on another site cannot forge one."""
    c, names = console_ds["client"], console_ds["names"]
    audit.reset_throttle()
    audit.invalidate_review_state(names.prefix)
    before = len(_audit_rows(names, "unblinded_ack"))
    params = {"blind_set": "tune_v1", "ack": "true"}
    res = c.get("/api/analysis/tiers", params=params, headers=BROWSER)
    assert res.status_code == 409 and res.json()["error"]["kind"] == "review_in_progress"
    assert "POST /api/ack" in res.json()["error"]["message"]
    assert len(_audit_rows(names, "unblinded_ack")) == before
    posted = c.post("/api/ack", params={"dataset": "live"}, json={"acknowledge": True}, headers=BROWSER)
    assert posted.status_code == 200 and posted.json()["recorded"], posted.text
    rows = _audit_rows(names, "unblinded_ack")
    assert len(rows) == before + 1 and rows[-1]["actor"] == audit.ACTOR and rows[-1]["detail"]["review_incomplete"]
    for _ in range(3):
        assert c.get("/api/analysis/tiers", params=params, headers=BROWSER).status_code == 200
    assert len(_audit_rows(names, "unblinded_ack")) == before + 1
    # without ack=true the browser is still asked, recorded acknowledgement or not
    assert c.get("/api/analysis/tiers", params={"blind_set": "tune_v1"}, headers=BROWSER).status_code == 409
    # withdrawn: asked again
    assert c.post("/api/ack", params={"dataset": "live"}, json={"acknowledge": False}, headers=BROWSER).status_code == 200
    assert c.get("/api/analysis/tiers", params=params, headers=BROWSER).status_code == 409
    # a cross-site GET is refused before any route runs
    assert c.get("/api/analysis/tiers", params=params, headers={**BROWSER, "sec-fetch-site": "cross-site"}).status_code == 403
    audit.reset_throttle()
