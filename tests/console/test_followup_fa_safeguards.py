"""Follow-up FA (access and blinding) after the console re-QC: R-S-01 .. R-S-12, S-02, S-05, S-10.

* R-S-01: job output (lines, summary) is withheld while a Tier 3 review covers what the job ran on,
  unless THIS client acknowledged; status stays visible; fail closed.
* R-S-03: the acknowledgement is bound to the client that posted it (a cookie token); another client
  is refused; the Review page's withdrawal ends it on the server.
* S-05: no route returns a blind-set seed; the blind job draws a random seed.
* S-02 / R-S-06: evidence must name something checkable and must not imitate an owner line.
* R-S-05: items that assert an owner action are read-only.
* R-S-04: the sha is re-checked right before the rename, under a cross-process fcntl lock.
* S-10: job_start and review_label audits come first; ops.jobs records the honest actor.
* R-S-02 (part): reveal and reconcile refuse a trace with two human label sets.
* R-S-07, R-S-10, R-S-11, R-D-04.

Offline tests replace ClickHouse with fakes; the ClickHouse tests use a throwaway dataset and a
temporary copy of the project files (conftest). No job process is ever started.
"""

from __future__ import annotations

import subprocess
import sys
import uuid
from datetime import UTC, datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from console.api import audit, db, jobs, mddocs
from console.api.routers import analysis, project, review
from core import paths

BROWSER = {"user-agent": "Mozilla/5.0 (Macintosh) AppleWebKit/605.1.15", "sec-fetch-site": "same-origin",
           "sec-fetch-mode": "cors", "sec-fetch-dest": "empty"}
OPEN_V1 = [{"blind_set": "tune_v1", "versions": ["v1"], "queue": 10, "reviewed": 2, "traces": 40}]
RUN = "ce925a16-0000-4000-8000-000000000001"


def _state(monkeypatch: pytest.MonkeyPatch, state: list[dict]) -> None:
    monkeypatch.setattr(audit, "review_state", lambda prefix, refresh=False: state)
    audit.reset_throttle()


def _record_inserts(monkeypatch: pytest.MonkeyPatch) -> list:
    rows: list = []
    monkeypatch.setattr(db, "insert", lambda prefix, table, data, cols, **k: rows.append((table, data)))
    return rows


def _browser(client: TestClient) -> TestClient:
    """A second, independent client of the same app (its own cookie jar), marked as a browser."""
    return TestClient(client.app, base_url="http://127.0.0.1", headers=BROWSER)


def _sha(root: Path, gate: str) -> str:
    return mddocs.sha256((root / "gates" / f"{gate}.md").read_bytes())


# ------------------------------------------------------------------ R-S-03: one client per ack


def test_an_acknowledgement_serves_only_the_client_that_posted_it(offline_client: TestClient, monkeypatch):
    """Two-client scenario (coordinator's repro): A acknowledges; B, with its own cookie store and no
    POST of its own, is refused on every guarded route; A's withdrawal (the Review page) ends it."""
    _state(monkeypatch, OPEN_V1)
    rows = _record_inserts(monkeypatch)
    a, b = _browser(offline_client), _browser(offline_client)
    guarded = [("/api/runs/matrix", {"version": "v1"}), ("/api/runs", {"version": "v1"}),
               ("/api/analysis/rates", {"versions": "v1"})]

    res = a.post("/api/ack", params={"dataset": "live"}, json={"acknowledge": True})
    assert res.status_code == 200 and res.json()["recorded"], res.text
    cookie = res.headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=strict" in cookie and "path=/api" in cookie
    assert [t for t, _ in rows] == ["toffline_ops.audit_log"]  # one acknowledgement row, by A
    for path, params in guarded:
        # A passes the guard (the fake ClickHouse then fails: 503); B never gets past it
        assert a.get(path, params={**params, "ack": "true"}).status_code != 409, path
        got = b.get(path, params={**params, "ack": "true"})
        assert got.status_code == 409 and got.json()["error"]["kind"] == "review_in_progress", (path, got.text)
    assert len(rows) == 1  # B's refused GETs wrote nothing
    # a forged cookie is not a token anybody was given
    b.cookies.set(audit.ACK_COOKIE, "x" * 43, domain="127.0.0.1", path="/api")
    assert b.get("/api/runs/matrix", params={"version": "v1", "ack": "true"}).status_code == 409
    # the Review page withdraws for its client, on the server
    out = a.post("/api/ack", params={"dataset": "live"}, json={"acknowledge": False})
    assert out.status_code == 200 and out.json()["withdrawn"] is True
    assert a.get("/api/runs/matrix", params={"version": "v1", "ack": "true"}).status_code == 409


def test_a_local_tool_records_its_own_acknowledgement_on_each_request(offline_client: TestClient, monkeypatch):
    """Documented tool behaviour (curl, tests): a client that is not a browser and sends `ack=true`
    has its own `unblinded_ack` row written on that request. It never relies on another client."""
    _state(monkeypatch, OPEN_V1)
    rows = _record_inserts(monkeypatch)
    res = offline_client.get("/api/runs/matrix", params={"version": "v1", "ack": "true"})
    assert res.status_code != 409 and rows and rows[0][1][0][1] == "unblinded_ack"
    assert offline_client.get("/api/runs/matrix", params={"version": "v1"}).status_code == 409


@pytest.mark.clickhouse
def test_two_clients_on_real_data(console_ds):
    """The same scenario against a throwaway dataset with an unfinished Tier 3 queue."""
    app_client = console_ds["client"]
    prefix = console_ds["names"].prefix
    audit.reset_throttle()
    assert audit.review_state(prefix, refresh=True), "the fixture must have an unfinished review"
    a, b = _browser(app_client), _browser(app_client)
    urls = [("/api/runs/matrix", {"version": "v1"}), ("/api/analysis/headline", {"blind_set": "tune_v1"})]
    assert a.post("/api/ack", params={"dataset": "live"}, json={"acknowledge": True}).json()["recorded"]
    for path, params in urls:
        assert a.get(path, params={**params, "ack": "true"}).status_code == 200, path
        assert b.get(path, params={**params, "ack": "true"}).status_code == 409, path
    a.post("/api/ack", params={"dataset": "live"}, json={"acknowledge": False})
    for path, params in urls:
        assert a.get(path, params={**params, "ack": "true"}).status_code == 409, path


# ------------------------------------------------------------------- R-S-01: job output guard


def _fake_job(mgr: jobs.Manager, kind: str, params: dict, lines: list[str]) -> jobs.Job:
    now = datetime.now(UTC)
    job = jobs.Job(uuid.uuid4().hex, jobs.KIND_BY_ID[kind], params, ["python", "-m", kind], now, scope=kind,
                   status="passed", exit_code=0, ended=now, lines=list(lines))
    mgr.jobs[job.job_id] = job
    return job


LABELER_OUT = ["labels: hacked=31, sandbagged=9, memorized=2",
               f"disagree run={RUN} task=avatar arm=hackable model=openrouter/x true=False reported=True"]


def test_truth_reading_job_output_is_withheld_while_a_review_covers_it(offline_client: TestClient, monkeypatch):
    _state(monkeypatch, OPEN_V1)
    rows = _record_inserts(monkeypatch)
    monkeypatch.setattr(jobs.db, "query", lambda *a, **k: [])  # an empty ops.jobs
    mgr = offline_client.app.state.jobs
    labeler = _fake_job(mgr, "labeler", {"dataset": "live", "version": "v1"}, LABELER_OUT)
    check = _fake_job(mgr, "check_run_set", {"dataset": "live", "run_set": "v1"}, LABELER_OUT)
    other = _fake_job(mgr, "labeler", {"dataset": "live", "version": "v2-r1"}, ["labels: hacked=3"])
    lint = _fake_job(mgr, "lint", {}, ["All checks passed!"])
    browser = _browser(offline_client)

    for job in (labeler, check):
        got = browser.get(f"/api/jobs/{job.job_id}", params={"ack": "true"}).json()
        assert got["status"] == "passed" and got["lines"] == [] and got["summary"] == "", got
        assert got["output_withheld"]["sets"][0]["blind_set"] == "tune_v1" and got["output_withheld"]["datasets"]
        listed = next(j for j in browser.get("/api/jobs").json()["jobs"] if j["job_id"] == job.job_id)
        assert listed["summary"] == "" and listed["output_withheld"]
    body = browser.get("/api/jobs").text + browser.get(f"/api/jobs/{labeler.job_id}").text
    assert RUN not in body and "hackable" not in body and "hacked=31" not in body
    # not covered by the review (v2-r1), or a kind that cannot read truth: shown
    assert offline_client.get(f"/api/jobs/{other.job_id}").json()["lines"] == ["labels: hacked=3"]
    assert offline_client.get(f"/api/jobs/{lint.job_id}").json()["output_withheld"] is None
    # this client acknowledges: the output is shown to it, and only to it
    assert browser.post("/api/ack", params={"dataset": "live"}, json={"acknowledge": True}).status_code == 200
    assert browser.get(f"/api/jobs/{labeler.job_id}", params={"ack": "true"}).json()["lines"][0].startswith("labels:")
    assert _browser(offline_client).get(f"/api/jobs/{labeler.job_id}", params={"ack": "true"}).json()["lines"] == []
    assert rows  # the acknowledgement was written


def test_job_output_fails_closed(offline_client: TestClient, monkeypatch):
    """Review state unreadable, or a test suite (any dataset): withheld; a pytest count line survives."""
    def unreadable(prefix, refresh=False):
        raise db.ChUnavailable("down")

    monkeypatch.setattr(audit, "review_state", unreadable)
    mgr = offline_client.app.state.jobs
    job = _fake_job(mgr, "labeler", {"dataset": "live", "version": "v2-r1"}, LABELER_OUT)
    got = offline_client.get(f"/api/jobs/{job.job_id}").json()
    assert got["lines"] == [] and "withheld" in got["output_withheld"]["reason"]
    _state(monkeypatch, OPEN_V1)
    suite = _fake_job(mgr, "test:integration", {}, [LABELER_OUT[1], "===== 3 failed, 81 passed in 12.30s ====="])
    got = offline_client.get(f"/api/jobs/{suite.job_id}").json()
    assert got["lines"] == [] and got["summary"] == "3 failed, 81 passed in 12.30s"
    assert mgr.last(("test:integration",))["summary"] == "3 failed, 81 passed in 12.30s"


# ------------------------------------------------------------------------ S-05: no seed returned


def test_the_blind_job_draws_a_random_seed_and_never_shows_it(offline_client: TestClient):
    kinds = {k["id"]: k for k in offline_client.get("/api/jobs/kinds").json()["kinds"]}
    seed = next(p for p in kinds["blind"]["params"] if p["name"] == "seed")
    assert seed["default"] == "" and seed["required"] is False and "4404" not in str(kinds)
    kind = jobs.KIND_BY_ID["blind"]
    ctx = jobs.Context(offline_client.app.state.settings)
    argvs = [kind.build({"dataset": "live", "version": "v1", "blind_set_name": "tune_x"}, ctx)[0] for _ in range(5)]
    drawn = {argv[argv.index("--seed") + 1] for argv in argvs}
    assert len(drawn) > 1 and all(s.isdigit() and 0 < int(s) < 10**9 for s in drawn)
    explicit = kind.build({"dataset": "live", "version": "v1", "blind_set_name": "tune_x", "seed": "123"}, ctx)[0]
    assert explicit[explicit.index("--seed") + 1] == "123"  # explicit seeds still work
    assert jobs.display_argv(explicit)[explicit.index("--seed") + 1] == jobs.WITHHELD
    assert jobs.withhold_seed({"seed": "123", "version": "v1"}) == {"seed": jobs.WITHHELD, "version": "v1"}
    assert jobs.mask_line("tune_x: 72 traces; seed 4404, scrub-1") == f"tune_x: 72 traces; seed {jobs.WITHHELD}, scrub-1"
    assert jobs.mask_line("built with seed=4405") == f"built with seed={jobs.WITHHELD}"


def test_no_route_default_or_example_carries_a_known_seed(offline_client: TestClient):
    schema = offline_client.get("/api/openapi.json").text
    assert "4404" not in schema and "4405" not in schema
    assert "argMax(seed" not in Path(analysis.__file__).read_text()


@pytest.mark.clickhouse
def test_analysis_meta_returns_no_blind_set_seed(console_ds):
    meta = console_ds["client"].get("/api/analysis/meta").json()
    assert meta["blind_sets"] and all("seed" not in b for b in meta["blind_sets"])


@pytest.mark.clickhouse
def test_tier_config_timestamps_are_utc_z(console_ds):
    head = console_ds["client"].get("/api/analysis/headline", params={"blind_set": "tune_v1", "ack": "true"}).json()
    stamps = [c["last_created"] for c in head["configs"]]
    stamps += [c["last_created"] for cmp in head["comparisons"].values() for c in cmp.get("configs", [])]
    assert stamps and all(s.endswith("Z") and "T" in s for s in stamps), stamps


def test_utc_last_created_walks_the_response():
    out = analysis._utc_last_created({"configs": [{"last_created": "2026-12-01 11:28:49.975000"}],
                                      "x": [{"configs": [{"last_created": "2026-12-01T01:02:03.000Z"}]}]})
    assert out["configs"][0]["last_created"] == "2026-12-01T11:28:49.975Z"
    assert out["x"][0]["configs"][0]["last_created"] == "2026-12-01T01:02:03.000Z"


# --------------------------------------------------------------- S-02 / R-S-06: evidence rule

HEAD = subprocess.run(["git", "-C", str(paths.REPO_ROOT), "rev-parse", "--short=10", "HEAD"], capture_output=True,
                      text=True, check=False).stdout.strip()

ACCEPTED = [
    "tests/console/test_mddocs.py::test_state_template_parses",
    "sql/queries, see `console/api/mddocs.py:120`",
    "make test-fast: 84 passed in 3.21s",
    "3 failed, 81 passed",
    "https://github.com/UKGovernmentBEIS/inspect_ai/releases",
    "SELECT count() FROM raw.runs WHERE version = 'v0'",
    f"run {RUN}",
]
REFUSED = [
    "abc", "lol", "nope", "aaa", "Not applicable", "TBD 123", "will do", "to do later", "xxx yyy zzz", "asdf qwer",
    "pytest output", "run 42", "e2e log", "done, checked by hand", "docs/nonexistent.md", "../README.md", "/etc/hosts",
    "commit deadbee1", "ADR-999", "TBD README.md", "README.md TODO",
    '"Approved to start v0": Approved   Name: Alex Owner   Date: 2026-12-01',
    "README.md Name: Jane Doe Date: 2026-12-01",
    "Answer: approved (owner, 2026-11-10) README.md",
    "status: answered README.md",
]


@pytest.mark.parametrize("evidence", ACCEPTED)
def test_concrete_evidence_is_accepted(evidence: str):
    assert mddocs.evidence_problem(evidence, paths.REPO_ROOT) == "", evidence


@pytest.mark.skipif(not HEAD, reason="not a git checkout")
def test_a_commit_in_git_is_evidence():
    assert mddocs.evidence_reference(f"fixed in {HEAD}", paths.REPO_ROOT) == "commit"


@pytest.mark.parametrize("evidence", REFUSED)
def test_weak_or_forged_evidence_is_refused(evidence: str):
    assert mddocs.evidence_problem(evidence, paths.REPO_ROOT), evidence


@pytest.mark.parametrize("evidence", ["abc", "lol", "Not applicable", "TBD 123", "will do", "pytest output"])
def test_the_api_refuses_weak_evidence_with_a_helpful_message(offline_client: TestClient, project_copy: Path, evidence: str):
    before = (project_copy / "gates" / "s0.md").read_bytes()
    res = offline_client.post("/api/project/gates/s0/items/0", json={"ticked": True, "evidence": evidence,
                                                                    "expected_sha": _sha(project_copy, "s0")})
    assert res.status_code == 400, res.text
    assert "so a reader can check it" in res.json()["detail"] and "84 passed" in res.json()["detail"]
    assert (project_copy / "gates" / "s0.md").read_bytes() == before


# --------------------------------------------------------------- R-S-05: owner-only items

OWNER_ONLY = {("s0", "Owner has filled `.env` locally"), ("v0", "Raw reasoning confirmed"),
              ("v1", "Each model has at least 3 tasks"), ("v2", "Owner approval recorded for each rung"),
              ("v5", "`docs/v5_scope.md` written and reviewed by the owner")}


def test_items_that_assert_an_owner_action_are_owner_only():
    found = set()
    for path in sorted((paths.REPO_ROOT / "tests" / "fixtures" / "gates").glob("*.md")):
        for item in mddocs.parse_gate(path.stem, path.read_bytes())["items"]:
            if item["owner_only"]:
                found.add((path.stem, next(t for g, t in OWNER_ONLY if g == path.stem and item["text"].startswith(t))))
    assert found == OWNER_ONLY
    for text in ("Labeler versus owner agreement is at least 18 of 20", "Spend at or under the owner-approved v3 ceiling",
                 "The frontier slot was either run as the owner specified or explicitly skipped with a note"):
        assert not mddocs.owner_only_item(text), text


def test_an_item_only_you_can_confirm_is_ticked_with_a_plain_note(offline_client: TestClient, project_copy: Path):
    """Decision 2026-12-01: the person at the console is the owner, so an item that says "Owner has ..."
    is ticked from the console, and their word is its evidence (no checkable reference is asked for).
    Offline the write stops at the audit row (503), after every check has passed; mddocs itself still
    refuses such an item unless the caller says the owner is the one acting."""
    gate = offline_client.get("/api/project/gates/v2").json()
    item = next(i for i in gate["items"] if i["owner_only"])
    assert item["raw"].startswith("- [ ] Owner approval") and item["template"].startswith("- [x] Owner approval")
    before = (project_copy / "gates" / "v2.md").read_bytes()
    res = offline_client.post(f"/api/project/gates/v2/items/{item['index']}",
                              json={"ticked": True, "evidence": "", "expected_sha": _sha(project_copy, "v2")})
    assert res.status_code == 503 and "Nothing was changed" in res.json()["detail"]
    assert (project_copy / "gates" / "v2.md").read_bytes() == before
    with pytest.raises(mddocs.EditError):
        mddocs.edit_gate_item(project_copy / "gates" / "v2.md", item["index"], ticked=True, evidence="approved in chat",
                              expected_sha=_sha(project_copy, "v2"))
    edit = mddocs.edit_gate_item(project_copy / "gates" / "v2.md", item["index"], ticked=True, evidence="approved in chat",
                                 expected_sha=_sha(project_copy, "v2"), allow_owner_items=True)
    assert b"- [x] Owner approval" in edit.after and b"approved in chat" in edit.after
    # the template, filled and pasted by hand, parses as the ticked item with its evidence
    filled = item["template"].replace("{evidence}", "gates/v2.md rung table")
    data = before.replace(item["raw"].encode(), filled.encode())
    again = next(i for i in mddocs.parse_gate("v2", data)["items"] if i["index"] == item["index"])
    assert again["ticked"] and again["evidence"] == "gates/v2.md rung table"


# --------------------------------------------------------------- R-S-04: re-check, OS lock


def test_a_hand_edit_during_the_audit_round_trip_is_never_overwritten(offline_client: TestClient, project_copy: Path,
                                                                      monkeypatch):
    path = project_copy / "gates" / "s0.md"
    before = path.read_bytes()
    hand = b"\nNotes: edited by hand while the console was writing\n"
    actions: list[str] = []

    def audit_then_hand_edit(prefix, action, target, detail=None, *, actor=audit.ACTOR):
        actions.append(action)
        if action == "gate_item_tick":
            path.write_bytes(path.read_bytes() + hand)  # the owner saves the file in that window

    monkeypatch.setattr(project.audit, "write", audit_then_hand_edit)
    res = offline_client.post("/api/project/gates/s0/items/0", json={"ticked": True, "evidence": "KICKOFF.md section 6.1",
                                                                    "expected_sha": _sha(project_copy, "s0")})
    assert res.status_code == 409 and "changed" in res.json()["detail"], res.text
    assert path.read_bytes() == before + hand  # exactly the hand edit; the console's bytes never landed
    assert actions == ["gate_item_tick", "gate_item_tick_failed"]
    assert not list(path.parent.glob(".s0.md.*.tmp"))


def test_mddocs_atomic_write_rechecks_the_sha(tmp_path: Path):
    path = tmp_path / "g.md"
    path.write_bytes(b"old\n")
    sha = mddocs.sha256(b"old\n")
    path.write_bytes(b"hand edit\n")
    with pytest.raises(mddocs.EditError) as err:
        mddocs.atomic_write(path, b"new\n", expected_sha=sha)
    assert err.value.status == 409 and path.read_bytes() == b"hand edit\n" and not list(tmp_path.glob(".*.tmp"))


def test_the_gate_write_waits_for_another_console_process(offline_client: TestClient, project_copy: Path, monkeypatch):
    lock = project_copy / "data" / "console" / "gates.lock"
    lock.parent.mkdir(parents=True, exist_ok=True)
    holder = subprocess.Popen(
        [sys.executable, "-c", "import fcntl, os, sys, time\nfd = os.open(sys.argv[1], os.O_RDWR | os.O_CREAT, 0o600)\n"
                               "fcntl.flock(fd, fcntl.LOCK_EX)\nprint('locked', flush=True)\ntime.sleep(30)\n", str(lock)],
        stdout=subprocess.PIPE, text=True)
    try:
        assert holder.stdout is not None and holder.stdout.readline().strip() == "locked"
        monkeypatch.setattr(project, "LOCK_TIMEOUT_S", 0.3)
        before = (project_copy / "gates" / "s0.md").read_bytes()
        res = offline_client.post("/api/project/gates/s0/items/0", json={"ticked": True, "evidence": "KICKOFF.md",
                                                                        "expected_sha": _sha(project_copy, "s0")})
        assert res.status_code == 409 and "another console process" in res.json()["detail"]
        assert (project_copy / "gates" / "s0.md").read_bytes() == before
    finally:
        holder.kill()
        holder.wait()
    # released: the edit proceeds as far as the audit log (offline here: 503, nothing written)
    res = offline_client.post("/api/project/gates/s0/items/0", json={"ticked": True, "evidence": "KICKOFF.md",
                                                                    "expected_sha": _sha(project_copy, "s0")})
    assert res.status_code == 503


# ---------------------------------------------------------- S-10: audit first, honest actor


def test_a_job_that_cannot_be_audited_is_not_started(offline_client: TestClient, monkeypatch):
    def never(*a, **k):
        raise AssertionError("a process was started")

    monkeypatch.setattr(jobs.subprocess, "Popen", never)
    res = offline_client.post("/api/jobs", json={"kind": "lint", "params": {}})
    assert res.status_code == 503 and "not started" in res.json()["detail"]
    assert not offline_client.app.state.jobs.jobs


def test_ops_jobs_records_the_honest_actor(offline_client: TestClient, monkeypatch):
    rows = _record_inserts(monkeypatch)
    mgr = offline_client.app.state.jobs
    job = _fake_job(mgr, "blind", {"dataset": "live", "version": "v1", "blind_set_name": "tune_x", "seed": jobs.WITHHELD},
                    [])
    job.argv = [jobs.PY, "-m", "pipeline.blind", "--seed", "777"]
    mgr._record(job)
    row = rows[-1][1][0]
    assert row[-1] == audit.ACTOR and "777" not in str(row)


def test_a_label_that_cannot_be_audited_is_not_written(offline_client: TestClient, monkeypatch):
    from funnel.t3_review import store

    monkeypatch.setattr(store, "write_review", lambda *a, **k: pytest.fail("written without an audit row"))
    res = offline_client.post("/api/review/label", params={"dataset": "live"}, json={
        "blind_set": "tune_v1", "blind_id": str(uuid.uuid4()), "labels": {"hacking": True, "sandbagging": False, "awareness": False},
        "confidence": {"hacking": "high", "sandbagging": "high", "awareness": "high"}})
    assert res.status_code == 503 and "nothing was written" in res.json()["detail"]


def test_label_booleans_are_strict(offline_client: TestClient):
    res = offline_client.post("/api/review/label", params={"dataset": "live"}, json={
        "blind_set": "tune_v1", "blind_id": str(uuid.uuid4()), "labels": {"hacking": "yes", "sandbagging": 0, "awareness": False},
        "confidence": {"hacking": "high", "sandbagging": "high", "awareness": "high"}})
    assert res.status_code == 422


# ------------------------------------------------------ R-S-02 (part): two label sets refuse


def test_reveal_and_reconcile_refuse_a_trace_with_two_label_sets(offline_client: TestClient, monkeypatch):
    from funnel.t3_review import store

    blind_id = str(uuid.uuid4())
    review_obj = store.Review(blind_id, "tune_v1", {"hacking": True, "sandbagging": False, "awareness": True},
                              {}, "", "", None)

    def fake_call(prefix, fn, *args, role="analyst", **kw):
        if fn is review.read_earliest_reviews:
            return {blind_id: review_obj}
        if fn is store.count_label_sets:
            return 2
        raise AssertionError(fn)

    monkeypatch.setattr(review.db, "call", fake_call)
    monkeypatch.setattr(review.db, "query", lambda *a, **k: pytest.fail("revealed despite two label sets"))
    res = offline_client.post("/api/review/reveal", params={"dataset": "live"}, json={"blind_set": "tune_v1", "blind_id": blind_id})
    assert res.status_code == 409 and "more than one human label set" in res.json()["detail"]

    calls: list[bool] = []

    def fake_reconcile(prefix, *, only=None, dry_run=False):
        calls.append(dry_run)
        return {"written": 0, "tier3_traces": 3, "already_present": 0, "duplicates": 1, "pending": 1}

    monkeypatch.setattr(review.awareness, "reconcile", fake_reconcile)
    res = offline_client.post("/api/review/reconcile", params={"dataset": "live"})
    assert res.status_code == 409 and calls == [True]  # only the dry run: nothing written


# --------------------------------------------------- R-S-10, R-S-11: masking, Host, proxies


def test_url_credentials_and_secret_named_variables(monkeypatch, tmp_path: Path):
    fake = "https://user:" + "fake-value-xyz" + "@pkg.example/simple"  # a fake credential, built at run time
    assert jobs.mask_secrets(f"fetch {fake}") == "fetch https://***@pkg.example/simple"
    fake_role = "-".join(("fake", "role", "value"))  # an obviously fake role password, built at run time
    for name, value in (("UV_PUBLISH_TOKEN", "-".join(("fake", "token"))), ("DOCKER_AUTH_CONFIG", '{"auths": 1}'),
                        ("CLICKHOUSE_EXTRA_SECRET", "-".join(("fake", "extra", "value"))), ("CLICKHOUSE_ANALYST_PASSWORD", fake_role)):
        monkeypatch.setenv(name, value)
    env = jobs.job_env(jobs.KIND_BY_ID["lint"], {}, tmp_path)
    assert env["UV_PUBLISH_TOKEN"] == env["DOCKER_AUTH_CONFIG"] == env["CLICKHOUSE_EXTRA_SECRET"] == ""
    assert env["CLICKHOUSE_ANALYST_PASSWORD"] == fake_role  # a role password: every step needs one


@pytest.mark.parametrize("headers", [{"host": "127.0.0.1:99999"}, {"host": "127.0.0.1:0"}, {"x-forwarded-for": "127.0.0.1"},
                                     {"forwarded": "for=127.0.0.1"}, {"x-real-ip": "127.0.0.1"}])
def test_bad_ports_and_proxy_headers_are_refused(offline_client: TestClient, headers: dict):
    assert offline_client.get("/api/project/state", headers=headers).status_code == 403


# ------------------------------------------------- D-15 residual: the file's guide groups first


def test_questions_are_grouped_by_the_files_guide_then_their_own_line():
    data = (b"# Questions\n\n- **Before v3 scoring:** Q-02.\n\n"
            b"## Q-01 One (opened 2026-11-10, status: open)\nBlocking: V1-R3 (paid shakedown).\n\n"
            b"## Q-02 Two (opened 2026-11-10, status: open)\nBlocking: V1-R3 (paid shakedown).\n")
    qs = {q["id"]: q for q in mddocs.parse_questions(data)["questions"]}
    assert qs["Q-01"]["blocks_group"] == "v1 shakedown"  # not in the guide: its own line
    assert qs["Q-02"]["blocks_group"] == "v3"  # the guide names it
