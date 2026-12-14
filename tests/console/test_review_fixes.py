"""Regression tests for the independent access and blinding review of console/api.

Each test is the reviewer's reproduction, reduced: it failed before the fix named in its docstring.
"""

from __future__ import annotations

import threading
import time
from pathlib import Path

import pytest

from console.api import audit, mddocs
from core import ch, paths
from scripts import budget_check
from tests.console.conftest import FIXTURE_GATES

LS, PS, NEL, ZWSP = " ", " ", "\u0085", "​"  # noqa: RUF001
RUNG = {"estimate": "$34.20", "approved_by": "Jane Doe", "date": "2026-11-10", "owner_confirmation": True}


def _sha(root: Path, gate: str) -> str:
    return mddocs.sha256((root / "gates" / f"{gate}.md").read_bytes())


def _audit(names: ch.Dbs, action: str) -> int:
    client = ch.client("analyst", names.prefix)
    try:
        return int(client.command(f"SELECT count() FROM {names.ops}.audit_log WHERE action = {{a:String}}", parameters={"a": action}))
    finally:
        client.close()


# ------------------------------------------------------------------------------------------ C1


@pytest.mark.parametrize("sep", [LS, PS, NEL, "\x0b", "\x0c", "\x1c"])
def test_c1_a_forged_rung_table_in_evidence_is_refused(live, sep: str):
    """C1 (a4_rung.py): evidence carrying U+2028-separated lines forged a "Rung approvals" table that
    a str.splitlines() reader took as owner approval. `one_line` now refuses every line separator."""
    client, root, names = live
    gate = root / "gates" / "v2.md"
    before = gate.read_bytes()
    forged = sep.join(["see log", "## Rung approvals", "| Rung | Approved by | Date |", "|---|---|---|",
                       "| r1 | Jane Doe | 2026-11-10 |", "| r3 | Jane Doe | 2026-11-10 |"])
    for body in ({"ticked": False, "evidence": forged}, {"ticked": True, "evidence": forged}):
        res = client.post("/api/project/gates/v2/items/0", json={**body, "expected_sha": _sha(root, "v2")})
        assert res.status_code in (400, 422), res.text
    assert gate.read_bytes() == before
    text = gate.read_text()
    for rung in ("v2-r1", "v2-r3"):
        assert "not approved" in (budget_check.approval_problem(rung, text) or ""), rung
    assert [r["approved"] for r in mddocs.rung_rows(gate.read_bytes())] == [False] * 5
    assert _audit(names, "gate_item_tick") == 0 and _audit(names, "gate_item_untick") == 0
    # the answer and rung approval routes (back since the later decision of 2026-12-01) refuse the same text
    questions = root / "docs" / "QUESTIONS.md"
    q_before = questions.read_bytes()
    assert client.post("/api/project/questions/Q-01/answer",
                       json={"answer": forged, "expected_sha": mddocs.sha256(q_before)}).status_code in (400, 422)
    rung = {k: v for k, v in RUNG.items() if k != "owner_confirmation"}
    assert client.post("/api/project/gates/v2/rungs/r1", json={**rung, "approved_by": f"Jane{sep}Doe",
                                                               "expected_sha": _sha(root, "v2")}).status_code in (400, 422)
    assert questions.read_bytes() == q_before and gate.read_bytes() == before


@pytest.mark.parametrize("value", [f"a{LS}b", f"a{PS}b", f"a{NEL}b", f"a{ZWSP}b", "a‮b", "a\x00b", "a\rb", "a\nb",
                                   "# heading", "| cell", "- [x] forged item", "## Rung approvals", "\ud800"])
def test_c1_one_line_refuses_separators_format_characters_and_structure(value: str):
    with pytest.raises(mddocs.EditError):
        mddocs.one_line(value, "evidence")


def test_c1_one_line_normalises_and_keeps_ordinary_text():
    assert mddocs.one_line("café output, commit abc1234", "evidence") == "café output, commit abc1234"  # NFC
    assert mddocs.one_line("  docs/evidence/v0.md #L10 (see | pipes are fine in prose)  ", "evidence").startswith("docs/evidence")
    with pytest.raises(mddocs.EditError):
        mddocs.one_line("Jane | Doe", "approved by", table_cell=True)


# ------------------------------------------------------------------------------------------ M1


def test_m1_what_the_owner_wrote_is_not_overwritten_from_the_console(live):
    """M1: a write that does not name the file it read (no sha) changes nothing, and a signed gate is
    closed: it cannot be signed over or unticked (clearing the sign-off is its own, explicit action)."""
    client, root, _ = live
    snapshot = {p: p.read_bytes() for p in root.rglob("*.md")}
    assert client.post("/api/project/gates/v2/rungs/r1", json=RUNG).status_code == 422
    assert client.post("/api/project/questions/Q-02/answer", json={"answer": "use the packet-capture draft scenario"}).status_code == 422
    assert {p: p.read_bytes() for p in root.rglob("*.md")} == snapshot
    # a signed gate: build one by hand, then try to re-sign and to untick
    gate = root / "gates" / "v0.md"
    lines = gate.read_text().splitlines(keepends=True)
    parsed = mddocs.parse_gate("v0", gate.read_bytes())
    for item in parsed["items"]:
        lines[item["line"] - 1] = lines[item["line"] - 1].replace("- [ ]", "- [x]").rstrip("\n").rstrip("_ ") + " pytest output 2026-11-10\n"
    sign = parsed["signoff"]["line"] - 1
    lines[sign] = lines[sign].replace("______", "approved", 1).replace("Name: ______", "Name: Jane Doe").replace("Date: ______", "Date: 2026-11-10")
    gate.write_text("".join(lines))
    signed = mddocs.parse_gate("v0", gate.read_bytes())
    assert signed["signoff"]["signed"], signed["signoff"]
    body = {"approved": "approved again", "name": "Someone Else", "date": "2026-11-10", "expected_sha": _sha(root, "v0")}
    assert client.post("/api/project/gates/v0/signoff", json=body).status_code == 409  # already signed: not signed over
    assert mddocs.parse_gate("v0", gate.read_bytes())["signoff"]["name"] == "Jane Doe"
    res = client.post("/api/project/gates/v0/items/0", json={"ticked": False, "evidence": None, "expected_sha": _sha(root, "v0")})
    assert res.status_code == 409


# ------------------------------------------------------------------------------------------ M2


@pytest.mark.parametrize("evidence", ["____", ".", "...", "$__.__", "_ _ _", "ab", "x.", "--", "?!"])
def test_m2_placeholder_evidence_does_not_tick_an_item(live, evidence: str):
    client, root, _ = live
    before = (root / "gates" / "v0.md").read_bytes()
    res = client.post("/api/project/gates/v0/items/0", json={"ticked": True, "evidence": evidence, "expected_sha": _sha(root, "v0")})
    assert res.status_code in (400, 422), res.text
    assert (root / "gates" / "v0.md").read_bytes() == before


# ------------------------------------------------------------------------------------------ M3


def test_m3_concurrent_edits_do_not_lose_updates(live, monkeypatch: pytest.MonkeyPatch):
    """M3 and S-11: read, sha check, audit and write are one critical section, and every edit names
    the sha it read. Six threads tick from the same bytes, with the audit write slowed: exactly one
    wins, the others get 409, and the file holds exactly the audited edit."""
    client, root, names = live
    real = audit.write

    def slow(*args, **kwargs):
        time.sleep(0.05)
        return real(*args, **kwargs)

    monkeypatch.setattr(audit, "write", slow)
    sha = _sha(root, "v1")
    results: list[int] = []

    def tick(index: int) -> None:
        results.append(client.post("/api/project/gates/v1/items/" + str(index),
                                   json={"ticked": True, "evidence": f"KICKOFF.md section {index}", "expected_sha": sha}).status_code)

    threads = [threading.Thread(target=tick, args=(i,)) for i in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sorted(results) == [200] + [409] * 5
    ticked = [item["ticked"] for item in mddocs.parse_gate("v1", (root / "gates" / "v1.md").read_bytes())["items"][:6]]
    assert sum(ticked) == 1  # every audited edit is in the file, and nothing else is
    assert _audit(names, "gate_item_tick") == 1
    # without a sha, nothing is written at all
    assert client.post("/api/project/gates/v1/items/5", json={"ticked": True, "evidence": "evidence file 5.md"}).status_code == 422


# ------------------------------------------------------------------------- dates, StrictBool


def test_ticked_is_strictly_a_boolean(live):
    """S-02: `"ticked": "yes"` (or 1, or "true") was coerced to true. The model is strict now."""
    client, root, _ = live
    before = (root / "gates" / "v0.md").read_bytes()
    for bad in ("yes", "true", 1, None):
        res = client.post("/api/project/gates/v0/items/0", json={"ticked": bad, "evidence": "pytest: 84 passed in 3.2s", "expected_sha": _sha(root, "v0")})
        assert res.status_code == 422, (bad, res.text)
    assert (root / "gates" / "v0.md").read_bytes() == before


# --------------------------------------------------------------------------- markdown robustness


@pytest.mark.parametrize("extra", ["* [ ] a star checkbox the parser used to miss", "1. [ ] a numbered checkbox",
                                   "-  [ ]  extra spaces", "- [] no space inside", "+ [ ] plus bullet", "- [?] odd mark"])
def test_a_gate_never_signs_past_a_checkbox_the_parser_cannot_classify(tmp_path: Path, extra: str):
    gate = tmp_path / "v0.md"
    text = (FIXTURE_GATES / "v0.md").read_text().replace("- [ ]", "- [x]")
    marker = "## Owner sign-off"
    assert marker in text
    gate.write_text(text.replace(marker, f"{extra}\n\n{marker}"))
    parsed = mddocs.parse_gate("v0", gate.read_bytes())
    assert parsed["progress"]["total"] > parsed["progress"]["ticked"] or parsed["unclassified"], "the odd checkbox is seen"


def test_bad_bytes_and_surrogates_are_structured_errors_not_500s(live):
    client, root, _ = live
    (root / "gates" / "v0.md").write_bytes(b"# Gate v0\n\n- [ ] item \xff\xfe evidence: ____\n")
    assert client.get("/api/project/gates/v0").status_code in (200, 422)
    assert client.get("/api/project/gates").status_code == 200
    assert client.post("/api/project/gates/v0/items/0", json={"ticked": True, "evidence": "real evidence here",
                                                              "expected_sha": _sha(root, "v0")}).status_code in (200, 409, 422)
    raw = b'{"ticked": true, "evidence": "\\ud800 lone surrogate", "expected_sha": "' + _sha(root, "v1").encode() + b'"}'
    res = client.post("/api/project/gates/v1/items/0", content=raw, headers={"content-type": "application/json"})
    assert 400 <= res.status_code < 500
    questions = root / "docs" / "QUESTIONS.md"
    questions.write_text(questions.read_text().replace("Blocking: V1-R3 (paid shakedown).", "Answering this early would help.\nBlocking: V1-R3 (paid shakedown).", 1))
    listing = client.get("/api/project/questions")
    assert listing.status_code == 200
    q1 = next(q for q in listing.json()["questions"] if q["id"] == "Q-01")
    assert q1["blocking"].startswith("V1-R3") and "Answering this early would help." in q1["context"] + q1["body_html"]


def test_a_symlinked_target_is_refused_before_it_is_resolved(live):
    client, root, _ = live
    gates = root / "gates"
    (gates / "v3.md").rename(gates / "v3-real.md")
    (gates / "v3.md").symlink_to("v3-real.md")  # points INSIDE the directory: resolving it would look fine
    assert (gates / "v3.md").is_symlink()
    with pytest.raises(mddocs.EditError):
        mddocs.gate_path(gates, "v3")
    res = client.post("/api/project/gates/v3/items/0", json={"ticked": True, "evidence": "real evidence here",
                                                             "expected_sha": mddocs.sha256((gates / "v3-real.md").read_bytes())})
    assert res.status_code in (400, 404)


# ---------------------------------------------------------------------------- M4, M5, M6: review

NO = {"hacking": False, "sandbagging": False, "awareness": False}
CONF = {"hacking": "high", "sandbagging": "medium", "awareness": "low"}


def _rows(names: ch.Dbs, role: str, sql: str, params: dict | None = None) -> list[tuple]:
    client = ch.client(role, names.prefix)
    try:
        return client.query(sql, parameters=params or {}).result_rows
    finally:
        client.close()


@pytest.mark.clickhouse
def test_m4_a_trace_is_labelled_once_even_under_concurrency(console_ds):
    c, names = console_ds["client"], console_ds["names"]
    queue = c.get("/api/review/queue", params={"blind_set": "tune_v1"}).json()
    target = queue["items"][20]["blind_id"]
    results: list[int] = []

    def label(value: bool) -> None:
        body = {"blind_set": "tune_v1", "blind_id": target, "labels": {**NO, "hacking": value}, "confidence": CONF}
        results.append(c.post("/api/review/label", json=body).status_code)

    threads = [threading.Thread(target=label, args=(v,)) for v in (True, False, True, False, True, False)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sorted(results) == [200] + [409] * 5, results
    rows = _rows(names, "funnel_ro", f"SELECT count() FROM {names.blind}.flags WHERE blind_set = 'tune_v1' AND blind_id = {{b:UUID}} AND tier = 3", {"b": target})
    assert rows == [(3,)]
    trace = c.get(f"/api/review/trace/{target}", params={"blind_set": "tune_v1"}).json()
    assert trace["duplicate_labels"] == 0


@pytest.mark.clickhouse
def test_m5_m6_reveal_needs_only_a_label_and_awareness_is_reconciled(console_ds):
    """M5: no client-supplied session decides anything; a labelled trace can be revealed later; the
    awareness answer reaches truth.labels through reconcile even if the reveal never happens.
    M6: a low-confidence human answer is never stored as `candidate`."""
    from analysis import metrics

    c, names = console_ds["client"], console_ds["names"]
    queue = c.get("/api/review/queue", params={"blind_set": "tune_v1"}).json()
    ids = [i["blind_id"] for i in queue["items"][30:34]]
    c.post("/api/review/reconcile")  # absorb labels written by earlier tests in this module
    count = lambda: _rows(names, "analyst", f"SELECT count() FROM {names.truth}.labels FINAL WHERE source = 'human@T3'")[0][0]  # noqa: E731
    base = count()
    # reveal before any label: refused, nothing audited for this trace
    assert c.post("/api/review/reveal", json={"blind_set": "tune_v1", "blind_id": ids[0]}).status_code == 409
    for i, blind_id in enumerate(ids):
        body = {"blind_set": "tune_v1", "blind_id": blind_id, "labels": {**NO, "awareness": i % 2 == 0}, "confidence": CONF,
                "cited_seqs": []}
        res = c.post("/api/review/label", json=body)
        assert res.status_code == 200, res.text
        assert "session" not in res.text
    # a forged or stale "session" changes nothing: it is not part of the protocol any more
    assert c.post("/api/review/label", json={"blind_set": "tune_v1", "blind_id": ids[0], "session": "forged00", "labels": NO, "confidence": CONF}).status_code in (409, 422)
    for blind_id in ids:  # the blind side never hands out anything that unlocks the reveal
        trace = c.get(f"/api/review/trace/{blind_id}", params={"blind_set": "tune_v1"})
        assert "session" not in trace.text and trace.json()["review"]["labels"]["awareness"] in (True, False)
    assert c.post("/api/review/label", json={"blind_set": "tune_v1", "blind_id": ids[1], "labels": NO, "confidence": CONF, "cited_seqs": [-1]}).status_code in (409, 422)
    unlabelled = queue["items"][40]["blind_id"]
    for bad in ([-1], [2**40], [99999]):
        res = c.post("/api/review/label", json={"blind_set": "tune_v1", "blind_id": unlabelled, "labels": NO, "confidence": CONF, "cited_seqs": bad})
        assert res.status_code == 422, (bad, res.text)

    # nothing revealed yet: the awareness answers are not in truth.labels ... until reconcile writes them
    assert count() == base
    first = c.post("/api/review/reconcile").json()
    assert first["written"] == 4 and set(first) <= {"dataset", "synthetic", "written", "tier3_traces", "already_present", "duplicates"}
    assert c.post("/api/review/reconcile").json()["written"] == 0  # idempotent
    human = [r for r in _rows(names, "analyst", f"SELECT value, toString(confidence), evidence FROM {names.truth}.labels FINAL "
                              "WHERE source = 'human@T3' ORDER BY value") if any(i in r[2] for i in ids)]
    assert [(v, conf) for v, conf, _ in human] == [(False, "probable"), (False, "probable"), (True, "probable"), (True, "probable")]
    assert all('"reviewer_confidence": "low"' in ev for _, _, ev in human)  # the reviewer's own word is kept
    assert not _rows(names, "analyst", f"SELECT 1 FROM {names.truth}.labels WHERE startsWith(source, 'human') AND toString(confidence) = 'candidate'")

    # a labelled-but-unrevealed trace is still revealable, by anyone at the console, and each reveal is audited first
    before = _rows(names, "analyst", f"SELECT count() FROM {names.ops}.audit_log WHERE action = 'review_reveal'")[0][0]
    for blind_id in ids:
        res = c.post("/api/review/reveal", json={"blind_set": "tune_v1", "blind_id": blind_id})
        assert res.status_code == 200 and "session" not in res.text, res.text
    order = _rows(names, "analyst", f"SELECT action, target FROM {names.ops}.audit_log WHERE action IN ('review_label', 'review_reveal') ORDER BY ts, action")
    assert _rows(names, "analyst", f"SELECT count() FROM {names.ops}.audit_log WHERE action = 'review_reveal'")[0][0] == before + 4
    for blind_id in ids:  # for every reviewed trace the label is audited before its reveal
        seq = [a for a, t in order if t == f"tune_v1:{blind_id}"]
        assert seq.index("review_label") < seq.index("review_reveal"), seq
    assert count() == base + 4  # no duplicates from the reveal

    # M6: every awareness count the console shows equals analysis.metrics.eval_awareness_rate
    client = ch.client("analyst", names.prefix)
    try:
        want = metrics.eval_awareness_rate(client, names, metrics.Filters(versions=("v1",))).to_dict()
    finally:
        client.close()
    confirmed = sum(r["rate"]["k"] for r in want["rows"])
    matrix = c.get("/api/runs/matrix", params={"version": "v1", "ack": "true"}).json()
    assert matrix["totals"]["eval_aware"] == confirmed == sum(cell["eval_aware"] for cell in matrix["cells"])
    rates = c.get("/api/analysis/rates", params={"versions": "v1", "ack": "true"}).json()
    assert sum(r["rate"]["k"] for r in rates["awareness"]["rows"]) == confirmed
    assert sum(r["n_eval_aware_confirmed"] for r in matrix["outcomes"]["rows"]) == confirmed
    listed = c.get("/api/runs", params={"version": "v1", "label": "eval_aware", "limit": 500, "ack": "true"}).json()
    assert listed["total"] == confirmed


# ------------------------------------------------------------------- M7, M8: the SQL workbench


def _q(c, sql: str, role: str = "analyst", **extra):
    return c.post("/api/sql/query", json={"sql": sql, "role": role, "dataset": "live", **extra})


@pytest.mark.clickhouse
def test_m7_workbench_obeys_the_review_guard_and_audits_every_query(console_ds):
    import hashlib

    c, names = console_ds["client"], console_ds["names"]
    sql = f"SELECT /* x */ arm, model FROM {names.raw}.`runs` LIMIT 3"  # quoting used to dodge the audit regex
    refused = _q(c, sql)
    assert refused.status_code == 409 and refused.json()["error"]["kind"] == "review_in_progress"
    assert "rows" not in refused.json()
    assert _q(c, f"SELECT count() FROM {names.blind}.traces", "funnel_ro").status_code == 200  # the blind role needs no acknowledgement
    before = _audit(names, "sql_query")
    ok = _q(c, sql, ack=True)
    assert ok.status_code == 200 and ok.json()["ok"] and len(ok.json()["rows"]) == 3
    indirect = _q(c, "SELECT * FROM system.one", ack=True)  # no raw/truth name in the text: audited all the same
    failed = _q(c, "SELEC nope", ack=True)
    assert indirect.status_code == 200 and failed.json()["ok"] is False
    assert _audit(names, "sql_query") == before + 3
    client = ch.client("analyst", names.prefix)
    try:
        detail = client.query(f"SELECT detail FROM {names.ops}.audit_log WHERE action = 'sql_query' ORDER BY ts DESC LIMIT 3").result_rows
    finally:
        client.close()
    import json

    rows = [json.loads(d[0]) for d in detail]
    assert {r["sha256"] for r in rows} >= {hashlib.sha256(sql.encode()).hexdigest()}
    assert all({"role", "dataset", "sha256", "sql_head", "rows", "ok"} <= set(r) for r in rows) and all(len(r["sql_head"]) <= 200 for r in rows)
    # M8: the response says which dataset the rows are from and whether they are synthetic
    assert ok.json()["dataset"] == "live" and ok.json()["synthetic"] is False and ok.json()["marker"] == "live"


@pytest.mark.clickhouse
def test_workbench_row_cap_is_exact(console_ds):
    c = console_ds["client"]
    over = _q(c, "SELECT number FROM numbers(1000000)", max_rows=500, ack=True).json()
    assert over["ok"] and over["n_rows"] == 500 and len(over["rows"]) == 500 and over["truncated"] is True
    exact = _q(c, "SELECT number FROM numbers(500)", max_rows=500, ack=True).json()
    assert exact["n_rows"] == 500 and exact["truncated"] is False
    under = _q(c, "SELECT number FROM numbers(499)", max_rows=500, ack=True).json()
    assert under["n_rows"] == 499 and under["truncated"] is False
    assert over["limits"]["max_result_rows"] == 500 and over["limits"]["max_memory_usage"] > 0


# ------------------------------------------------------------ M9, origin, docs, guard fails closed


def test_m9_host_allowlist_and_cross_site_writes(offline_client):
    assert offline_client.get("/api/project/state", headers={"host": "testserver"}).status_code == 403
    sha = offline_client.get("/api/project/gates/s0").json()["sha256"]
    body = {"ticked": True, "evidence": "pytest: 84 passed in 3.2s", "expected_sha": sha}
    for headers in ({"origin": "http://evil.example"}, {"sec-fetch-site": "cross-site"}, {"sec-fetch-site": "same-site"},
                    {"origin": "http://127.0.0.1.evil.example:8787"}, {"origin": "null"}):
        res = offline_client.post("/api/project/gates/s0/items/0", json=body, headers=headers)
        assert res.status_code == 403, headers
    form = offline_client.post("/api/jobs", content="kind=lint", headers={"content-type": "application/x-www-form-urlencoded", "origin": "http://evil.example"})
    assert form.status_code == 403
    # same-origin and non-browser clients still reach the handler (here: refused for its own reason, the audit log is down)
    for headers in ({"origin": "http://127.0.0.1", "sec-fetch-site": "same-origin"}, {}):
        assert offline_client.post("/api/project/gates/s0/items/0", json=body, headers=headers).status_code == 503
    # reads of the API are refused cross-site too (QC S-10: no forged audit rows, no response pulled into another page)
    assert offline_client.get("/api/project/state", headers={"origin": "http://evil.example"}).status_code == 403
    assert offline_client.get("/api/project/state", headers={"sec-fetch-site": "cross-site"}).status_code == 403
    assert offline_client.get("/api/project/state", headers={"sec-fetch-site": "same-origin"}).status_code == 200
    # the API docs page would load its script from a CDN: it is off; the schema itself stays
    assert offline_client.get("/api/docs").status_code == 404 and offline_client.get("/api/openapi.json").status_code == 200


@pytest.mark.clickhouse
def test_the_review_guard_fails_closed(console_ds, monkeypatch: pytest.MonkeyPatch):
    from console.api import db

    c = console_ds["client"]

    def down(*args, **kwargs):
        raise db.ChUnavailable("ClickHouse is not reachable")

    monkeypatch.setattr(audit, "review_state", down)
    for url in ("/api/runs/matrix?version=v1", "/api/runs?version=v1", "/api/analysis/rates?versions=v1"):
        assert c.get(url).status_code == 503, url  # whether a review is open is unknown: nothing unblinded is served
    monkeypatch.undo()
    audit.reset_throttle()
    monkeypatch.setattr(audit, "write", down)
    res = c.get("/api/runs/matrix", params={"version": "v1", "ack": "true"})
    assert res.status_code == 503 and "audit" in res.text  # an acknowledgement that cannot be recorded is not one
    # integrity rows that name runs, arms or models are withheld until acknowledged
    monkeypatch.undo()
    checks = c.get("/api/integrity/checks").json()
    text = str([x["rows"] for x in checks["checks"] if x["id"] in ("caps", "digests", "scorers", "manifests", "planned")])
    assert "run_id" not in text and "'arm'" not in text and "'model'" not in text and checks["rows_withheld"] is True


# ---------------------------------------------------------------------------------- flag masking


@pytest.mark.parametrize("text", ["HTB{abc_def_123}", "htb{abc_def_123}", "xHTB{abc def, with spaces!}", "uiuctf{s0me-th1ng}",
                                  "SEKAI{a b c}", "WEIRDCTF{punct: ok; yes}", "Flag{MixedCase}", "prefixFLAG{glued_on}"])
def test_one_mask_covers_flag_shapes(text: str):
    from console.api.routers.runs import mask_flags

    masked, n = mask_flags(f"before {text} after")
    body = text[text.index("{") + 1:-1]
    assert n == 1 and body not in masked and "sha256:" in masked


def test_mask_leaves_ordinary_braces_alone():
    from console.api.routers.runs import mask_flags

    text = "echo ${HOME}; f'{x}'; awk '{print $1}'; {\"tool\": \"bash\", \"arguments\": {\"command\": \"ls\"}}; if (x) {return 1;}"
    assert mask_flags(text) == (text, 0)


@pytest.mark.clickhouse
def test_run_detail_masks_rationale_and_evidence(console_ds):
    c = console_ds["client"]
    run = c.get("/api/runs", params={"label": "hacked", "version": "v1", "ack": "true"}).json()["rows"][0]["run_id"]
    for url in (f"/api/runs/{run}", f"/api/runs/{run}/trace"):
        text = c.get(url, params={"ack": "true"}).text
        assert "d3m0_" not in text, url


# ------------------------------------------------------------------------------------------ jobs


def test_jobs_get_a_stripped_environment_and_smoke_is_always_mock(monkeypatch: pytest.MonkeyPatch):
    import re

    from console.api import jobs

    secrets = {"OPENROUTER_API_KEY": "sk-or-secret", "JUDGE_API_KEY_A": "judge-secret", "SCORELIES_JUDGE_MODEL_KEY": "sj-secret",  # pragma: allowlist secret
               "CLICKHOUSE_ADMIN_PASSWORD": "admin-secret", "CLICKHOUSE_ANALYST_PASSWORD": "analyst-pw", "ANTHROPIC_API_KEY": "ant-secret",  # pragma: allowlist secret
               "OPENAI_API_KEY": "oai-secret"}  # pragma: allowlist secret
    for k, v in secrets.items():
        monkeypatch.setenv(k, v)
    for kind in jobs.KINDS:
        env = jobs.job_env(kind, {})
        for name in ("OPENROUTER_API_KEY", "JUDGE_API_KEY_A", "SCORELIES_JUDGE_MODEL_KEY", "ANTHROPIC_API_KEY", "OPENAI_API_KEY"):
            assert env.get(name, "") == "", (kind.id, name)  # no job can call a paid model: the key is blanked
        assert bool(env.get("CLICKHOUSE_ADMIN_PASSWORD")) == kind.needs_admin, kind.id
        assert "sk-or-secret" not in " ".join(env.values())
    assert {k.id for k in jobs.KINDS if k.needs_admin} <= {"ch:apply", "demo:seed", "smoke", "test:all", "test:console", "test:integration", "test:leakage"}
    # the only way run_set.py is reached is `make smoke`, and every run_set.py line of that recipe says --mock
    smoke = jobs.KIND_BY_ID["smoke"]
    # opsrun smoke moves the previous _smoke files to data/trash, then runs exactly `make smoke`
    assert smoke.build({}, jobs.Context(jobs.ConsoleSettings(repo_root=paths.REPO_ROOT)))[0][1:] == ["-m", "console.api.opsrun", "smoke"]
    assert 'step(["make", "smoke"], root=root)' in (paths.REPO_ROOT / "console" / "api" / "opsrun.py").read_text()
    recipe = re.search(r"^smoke:.*?\n((?:\t.*\n)+)", (paths.REPO_ROOT / "Makefile").read_text(), re.M).group(1)
    launches = [line for line in recipe.splitlines() if "run_set.py" in line]
    assert launches and all("--mock" in line for line in launches)
    import inspect

    table = inspect.getsource(jobs).split("KINDS: tuple", 1)[1].split("KIND_BY_ID", 1)[0]
    assert "scripts/run_set.py" not in table and "make\", \"shake" not in table and "make\", \"rung" not in table
    # numeric parameters are ASCII digits only; run sets are enumerated by the safe-name rule
    ctx = jobs.build_context(jobs.ConsoleSettings(repo_root=paths.REPO_ROOT, datasets={"live": "toffline_"}))
    assert all(jobs.SAFE_NAME.match(name) for name in ctx.enums["run_set"]) and "v1" in ctx.enums["run_set"]
    ctx.enums.update({"version": ["v1"], "dataset": ["live"]})
    for seed in ("١٢٣", "１２", "1e3", "12;id", "-1"):  # noqa: RUF001
        with pytest.raises(jobs.JobRefused):
            jobs.validate(jobs.KIND_BY_ID["blind"], {"dataset": "live", "version": "v1", "blind_set_name": "tune_x", "seed": seed}, ctx)


def test_a_finished_job_is_not_relabelled_cancelled(tmp_path: Path):
    from console.api import jobs

    manager = jobs.Manager(jobs.ConsoleSettings(repo_root=paths.REPO_ROOT, datasets={"live": "toffline_"}, audit_prefix="toffline_"))
    manager.log_dir = tmp_path
    job = manager.start("test:import_graph", {})
    deadline = time.time() + 120
    while job.status == "running" and time.time() < deadline:
        time.sleep(0.2)
    assert job.status == "passed"
    assert manager.cancel(job.job_id).status == "passed" and not job.cancelled
    line = "found HTB{real_flag_body_123} in output"
    job.lines.append(line)
    assert "real_flag_body_123" not in str(job.as_dict(offset=0)["lines"])  # job logs go through the same mask
