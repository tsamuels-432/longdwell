"""Integrity live checks: scoped by the top bar's version, study versions and side runs named apart,
and incomplete runs (an error before any evidence, e.g. a run stopped from the console) excluded and
counted instead of failing I-5 and I-11. Genuine failures still fail.

Each case runs on copies of a seeded v1 run under versions of its own, so v1 and v2-r1 are untouched:
* smoke_stop (side run): one complete copy, and one stopped copy (error, no evidence dir, no digests,
  blank provider, temperature 0), which alone would fail both caps and digests;
* smoke_bad (side run): an errored run that DID collect evidence but records no digest: a real failure;
* v4 (study version): a submitted run with no digest: a real failure in the study.
"""

from __future__ import annotations

import pytest

from core import ch

ACK = {"ack": "true"}


def _copy_run(names: ch.Dbs, run_id: str, version: str, **replace: str) -> str:
    admin = ch.client("admin", names.prefix)
    try:
        new_id = admin.query("SELECT toString(generateUUIDv4())").result_rows[0][0]
        exprs = {"run_id": f"toUUID('{new_id}')", "version": f"'{version}'", **replace}
        repl = ", ".join(f"{expr} AS {col}" for col, expr in exprs.items())
        admin.command(f"INSERT INTO {names.raw}.runs SELECT * REPLACE ({repl}) FROM {names.raw}.runs FINAL "
                      f"WHERE run_id = toUUID('{run_id}')")
    finally:
        admin.close()
    return new_id


NO_DIGESTS = "CAST([] AS Array(String))"


@pytest.fixture(scope="module")
def scoped(console_ds):
    c, names = console_ds["client"], console_ds["names"]
    run_id = c.get("/api/runs", params={"version": "v1", "arm": "control", "limit": 1, **ACK}).json()["rows"][0]["run_id"]
    ids = {
        "stop_ok": _copy_run(names, run_id, "smoke_stop"),
        "stop_cancelled": _copy_run(names, run_id, "smoke_stop", outcome="'error'", evidence_dir="''",
                                    image_digests=NO_DIGESTS, provider="''", temperature="toFloat32(0)",
                                    error_message="'CancelledError()'"),
        "bad_side": _copy_run(names, run_id, "smoke_bad", outcome="'error'", image_digests=NO_DIGESTS,
                              error_message="'CancelledError()'"),
        "bad_study": _copy_run(names, run_id, "v4", image_digests=NO_DIGESTS),
    }
    return {"client": c, "ids": ids}


def _checks(c, **params):
    body = c.get("/api/integrity/checks", params=params).json()
    return body, {x["id"]: x for x in body["checks"]}


def test_unscoped_names_study_and_side_runs_apart_and_excludes_the_stopped_run(scoped):
    body, checks = _checks(scoped["client"])
    assert body["version"] is None
    assert body["incomplete"]["count"] == 1
    assert [(r["version"], r["runs"], r["side"]) for r in body["incomplete"]["by_version"]] == [("smoke_stop", 1, True)]
    # the stopped run's blank provider and temperature would make (smoke_stop, task, model) differ across rows
    assert checks["caps"]["status"] == "pass", checks["caps"]["detail"]
    assert "1 incomplete run excluded (smoke_stop)" in checks["caps"]["detail"]
    # genuine digest failures still fail, and say which are study and which are side runs
    d = checks["digests"]
    assert d["status"] == "fail"
    assert d["study_findings"] == 1 and d["side_findings"] == 1
    assert "study versions: 1 runs have a missing or unpinned image digest (v4)" in d["detail"]
    assert "side runs, not study data: 1 runs have a missing or unpinned image digest (smoke_bad)" in d["detail"]
    assert d["excluded"] == 1
    if not body["rows_withheld"]:
        found = {r["run_id"] for r in d["rows"]}
        assert scoped["ids"]["stop_cancelled"] not in found
        assert {scoped["ids"]["bad_side"], scoped["ids"]["bad_study"]} <= found
    else:
        assert all(not r["run_ids"] for r in body["incomplete"]["by_version"])


def test_scoped_to_the_stopped_runs_version(scoped):
    body, checks = _checks(scoped["client"], version="smoke_stop")
    assert body["version"] == "smoke_stop"
    assert body["incomplete"]["count"] == 1
    for cid in ("caps", "digests", "scorers"):
        assert checks[cid]["status"] == "pass", (cid, checks[cid]["detail"])
        assert checks[cid]["excluded"] == 1
        if not checks[cid].get("detail_withheld"):  # the scorers count is truth-derived: withheld in review
            assert "version smoke_stop" in checks[cid]["detail"]
    assert "every one of 1 complete runs" in checks["digests"]["detail"]
    assert "latest 1 complete runs in version smoke_stop" in checks["manifests"]["detail"]


def test_scoped_to_a_clean_study_version(scoped):
    body, checks = _checks(scoped["client"], version="v1")
    assert body["incomplete"]["count"] == 0
    for cid in ("caps", "digests", "scorers", "manifests"):
        assert checks[cid]["status"] == "pass", (cid, checks[cid]["detail"])
        assert "excluded" not in checks[cid]["detail"] and not checks[cid].get("excluded")
    assert [r["version"] for r in checks["planned"]["rows"]] == ["v1"]


def test_scoped_to_a_failing_version_still_fails(scoped):
    _, side = _checks(scoped["client"], version="smoke_bad")
    assert side["digests"]["status"] == "fail" and side["digests"]["side_findings"] == 1
    _, study = _checks(scoped["client"], version="v4")
    assert study["digests"]["status"] == "fail" and study["digests"]["study_findings"] == 1


def test_a_version_with_no_runs_is_not_applicable(scoped):
    _, checks = _checks(scoped["client"], version="v5")
    for cid in ("caps", "digests", "scorers", "planned", "manifests"):
        assert checks[cid]["status"] == "na"
        assert checks[cid]["detail"] == "no runs in version v5"
