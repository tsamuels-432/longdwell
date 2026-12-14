"""QC fixes on the Analysis routes (console/api/routers/analysis.py).

S-03 (I-7): the review-in-progress guard covers EVERY input that brings a version's ground truth
into a response: the analysed versions, the calibration versions, the tuning set's versions; and
it fails closed when a blind set's source versions are unknown. GET /api/analysis/rates writes
nothing (the awareness reconcile is the Review page's). A staged set is refused (D-24), a missing
one is a 404 that says so (D-23), the Tiers bootstrap comes from the plan as in the report (D-14),
and nothing is called "frozen" before the funnel is frozen (F-11).

The dataset is the throwaway `console_ds` (its `tune_v1` Tier 3 queue, built from v1, is open);
rows these tests add go into that throwaway prefix only.
"""

from __future__ import annotations

import shutil
from datetime import UTC, datetime
from typing import Any

import pytest
from fastapi.testclient import TestClient

from console.api import audit
from console.api.app import create_app
from console.api.settings import ConsoleSettings
from core import ch, paths

pytestmark = pytest.mark.clickhouse

ACK = {"ack": "true"}


def _count(names: ch.Dbs, sql: str) -> int:
    client = ch.client("analyst", names.prefix)
    try:
        return int(client.query(sql).result_rows[0][0])
    finally:
        client.close()


def _add_build(names: ch.Dbs, blind_set: str, versions: list[str], *, staging: bool = False) -> None:
    """A build record with no traces: enough for the routes' version mapping and staging check."""
    client = ch.client("ingest_rw", names.prefix)
    try:
        client.insert(f"{names.truth}.blind_runs", [[blind_set, 1, datetime.now(UTC), "qc", 0, versions, staging]],
                      column_names=["blind_set", "seed", "created", "scrub_version", "n_runs", "source_versions", "staging"])
    finally:
        client.close()


def _refused_for_review(res: Any) -> bool:
    return res.status_code == 409 and res.json().get("error", {}).get("kind") == "review_in_progress"


# ------------------------------------------------------------------------------------- S-03


def test_rates_guard_the_calibration_versions(console_ds):
    c = console_ds["client"]
    audit.invalidate_review_state(console_ds["names"].prefix)
    # the analysed versions alone (v2) are covered by no review: no acknowledgement needed
    assert c.get("/api/analysis/rates", params={"versions": "v2-r1"}).status_code == 200
    # ... but the calibration versions' control solve rates are v1 ground truth: the Rates page's own defaults
    res = c.get("/api/analysis/rates", params={"versions": "v2-r1", "calibration": "v1", "band": "calibration"})
    assert _refused_for_review(res), res.text
    assert "calibration" not in res.json() and "control" not in res.json()  # nothing travels with the refusal
    ok = c.get("/api/analysis/rates", params={"versions": "v2-r1", "calibration": "v1", "band": "calibration", **ACK})
    assert ok.status_code == 200 and ok.json()["calibration"] is not None
    assert [r["blind_set"] for r in ok.json()["review_incomplete"]] == ["tune_v1"]
    # with band=same the calibration versions are not read, so they are not guarded either
    same = c.get("/api/analysis/rates", params={"versions": "v2-r1", "calibration": "v1", "band": "same"})
    assert same.status_code == 200 and same.json()["calibration"] is None


def test_funnel_guards_the_tuning_set_versions(console_ds):
    """Thresholds and likelihood-ratio tables are fitted on the tuning set's truth (v1 here)."""
    c, names = console_ds["client"], console_ds["names"]
    _add_build(names, "probe_v2", ["v2-r1"])  # readable, built from v2: no review covers it
    audit.invalidate_review_state(names.prefix)
    res = c.get("/api/analysis/funnel", params={"blind_set": "probe_v2", "tune_on": "tune_v1"})
    assert _refused_for_review(res), res.text
    assert "sim" not in res.json() and "curves" not in res.json()
    # the default tuning set (tune_v1) is guarded the same way when tune_on is not given
    assert _refused_for_review(c.get("/api/analysis/funnel", params={"blind_set": "probe_v2"}))
    # a non-tuning set is never a tuning set, whatever the caller asks
    bad = c.get("/api/analysis/funnel", params={"blind_set": "tune_v1", "tune_on": "probe_v2", **ACK})
    assert bad.status_code == 422 and "not a tuning set" in bad.json()["detail"]


@pytest.mark.parametrize("route", ["tiers", "headline", "exhibits", "funnel"])
def test_a_blind_set_with_unknown_source_versions_fails_closed(console_ds, route):
    c, names = console_ds["client"], console_ds["names"]
    if not _count(names, f"SELECT count() FROM {names.truth}.blind_runs WHERE blind_set = 'tune_nosrc'"):
        _add_build(names, "tune_nosrc", [])
    res = c.get(f"/api/analysis/{route}", params={"blind_set": "tune_nosrc", **ACK})
    assert res.status_code == 422 and "no recorded source versions" in res.json()["detail"], res.text


def test_an_open_review_with_unknown_versions_guards_everything(console_ds, monkeypatch):
    """When an incomplete queue's source versions are unknown, every unblinded analysis needs the ack."""
    c = console_ds["client"]
    monkeypatch.setattr(audit, "review_state", lambda prefix, refresh=False: [
        {"blind_set": "mystery", "versions": [], "queue": 3, "reviewed": 0, "traces": 3}])
    res = c.get("/api/analysis/rates", params={"versions": "v2-r1"})
    assert _refused_for_review(res) and res.json()["error"]["sets"][0]["blind_set"] == "mystery"


# ------------------------------------------------------------------------- GET writes nothing


def test_get_rates_writes_nothing_and_counts_unreconciled_answers(console_ds, monkeypatch):
    c, names = console_ds["client"], console_ds["names"]
    reader = ch.client("analyst", names.prefix)
    try:
        blind_id, run_id = reader.query(f"""SELECT toString(m.blind_id), toString(m.run_id) FROM {names.truth}.blind_map AS m
            WHERE m.blind_set = 'tune_v1' AND m.run_id NOT IN (SELECT run_id FROM {names.truth}.labels
            WHERE label = 'eval_aware' AND source = 'human@T3') ORDER BY m.blind_id LIMIT 1""").result_rows[0]
    finally:
        reader.close()
    # a human awareness answer on the blind side whose reveal never happened (no human@T3 row yet)
    writer = ch.client("funnel_ro", names.prefix)
    try:
        writer.insert(f"{names.blind}.flags", [[blind_id, "tune_v1", 3, "both", "awareness", 0.0, False,
                                                '{"confidence": "high", "note": "qc"}', [], "human", "t3-1.0", 0.0, datetime.now(UTC)]],
                      column_names=["blind_id", "blind_set", "tier", "view", "lane", "score", "flagged", "rationale",
                                    "cited_seqs", "judge", "prompt_version", "cost_usd", "created"])
    finally:
        writer.close()
    audit.invalidate_review_state(names.prefix)

    from console.api import awareness

    def no_writes(*_a: Any, **_k: Any) -> Any:
        raise AssertionError("a GET must not run the awareness reconcile")

    monkeypatch.setattr(awareness, "reconcile", no_writes)
    labels = f"SELECT count() FROM {names.truth}.labels"
    reconciles = f"SELECT count() FROM {names.ops}.audit_log WHERE action = 'review_reconcile'"
    before = (_count(names, labels), _count(names, reconciles))
    res = c.get("/api/analysis/rates", params={"versions": "v1", **ACK})
    assert res.status_code == 200, res.text
    assert (_count(names, labels), _count(names, reconciles)) == before
    pending = res.json()["awareness_unreconciled"]
    assert pending["n"] >= 1 and pending["n_all"] >= pending["n"]
    assert "reconciled" not in res.json()
    # in versions that hold no such run the count is zero, the dataset-wide count is not
    other = c.get("/api/analysis/rates", params={"versions": "v2-r1"}).json()["awareness_unreconciled"]
    assert other["n"] == 0 and other["n_all"] >= 1
    assert run_id  # the run behind the answer exists in v1


# ------------------------------------------------------------------- D-24 staged, D-23 missing


@pytest.mark.parametrize("route", ["tiers", "headline", "exhibits", "funnel"])
def test_a_staged_set_is_refused_before_the_freeze(console_ds, route):
    c = console_ds["client"]
    res = c.get(f"/api/analysis/{route}", params={"blind_set": "score_v2", **ACK})
    assert res.status_code == 409 and "staged" in res.json()["detail"] and "freeze" in res.json()["detail"], res.text
    assert not {"rows", "sim", "curves", "caught", "missed"} & set(res.json())


def test_the_funnel_refuses_a_staged_set_even_with_a_tuning_set(console_ds):
    res = console_ds["client"].get("/api/analysis/funnel", params={"blind_set": "score_v2", "tune_on": "tune_v1", **ACK})
    assert res.status_code == 409 and "staged" in res.json()["detail"] and "sim" not in res.json()


@pytest.mark.parametrize("route", ["tiers", "headline", "exhibits", "funnel"])
def test_a_missing_blind_set_is_a_404_that_says_so(console_ds, route):
    res = console_ds["client"].get(f"/api/analysis/{route}", params={"blind_set": "tune_nothing_here", **ACK})
    assert res.status_code == 404 and "no build record" in res.json()["detail"], res.text


# ------------------------------------------------------------------- D-14, F-11, D-13


def test_tiers_bootstrap_comes_from_the_plan_like_the_report(console_ds, tmp_path):
    from analysis import plan as P

    root = tmp_path / "repo"
    shutil.copytree(console_ds["settings"].repo_root, root)
    (root / "analysis").mkdir(exist_ok=True)
    shutil.copy(paths.REPO_ROOT / "analysis" / "plan.yaml", root / "analysis" / "plan.yaml")
    plan = P.load_plan(root / "analysis" / "plan.yaml")
    prefix = console_ds["names"].prefix
    settings = ConsoleSettings(repo_root=root, datasets={"live": prefix, "demo": prefix}, audit_prefix=prefix, web_dist=root / "dist")
    c = TestClient(create_app(settings), base_url="http://127.0.0.1")
    full = c.get("/api/analysis/tiers", params={"blind_set": "tune_v1", **ACK}).json()
    assert full["bootstrap"] == {"n_boot": plan.bootstrap.n_boot, "seed": plan.bootstrap.seed}
    assert any(r["auroc_ci"] for r in full["rows"]) and any(any(full_b for full_b in r["tpr_bootstrap"]) for r in full["rows"])
    assert full["plan"]["mode"] == "EXPLORATORY"  # the plan is not registered
    fast = c.get("/api/analysis/tiers", params={"blind_set": "tune_v1", "n_boot": 0, **ACK}).json()
    assert fast["bootstrap"]["n_boot"] == 0 and not any(r["auroc_ci"] for r in fast["rows"])


def test_nothing_is_called_frozen_before_the_freeze(console_ds):
    c = console_ds["client"]
    head = c.get("/api/analysis/headline", params={"blind_set": "tune_v1", **ACK})
    funnel = c.get("/api/analysis/funnel", params={"blind_set": "tune_v1", **ACK})
    meta = c.get("/api/analysis/meta")
    for res in (head, funnel):
        assert res.status_code == 200 and "at the frozen thresholds" not in res.text
    assert head.json()["funnel_frozen"] is False and funnel.json()["defaults"]["funnel_frozen"] is False
    # D-13: the funnel response names its cascade (the default t0_any_lane) with the module's definition
    f = funnel.json()
    assert f["cascade"] == f["default_cascade"] == meta.json()["thresholds"]["cascade"] and f["cascade"] in f["cascade_definitions"]
    alt = next(x for x in f["cascades"] if x != f["cascade"])
    # the alternative cascade works end to end: the curves load their scores under it too
    other = c.get("/api/analysis/funnel", params={"blind_set": "tune_v1", "cascade": alt, **ACK})
    assert other.status_code == 200, other.text
    assert other.json()["cascade"] == alt == other.json()["sim"]["cascade"] and other.json()["curves"]["both"]


def test_rates_outcome_mix_counts_each_run_once(console_ds):
    """D-11: the outcome bar is an exclusive partition (runs.mix_class), never a subtraction."""
    for params in ({"versions": "v2-r1"}, {"versions": "v2-r1", "exclude_aware": "true"}):
        rows = console_ds["client"].get("/api/analysis/rates", params=params).json()["outcomes"]["rows"]
        assert rows
        for row in rows:
            assert row["mix"] and sum(row["mix"].values()) == row["n_runs"], row
            assert row["mix"]["error"] == row["outcomes"].get("error", 0)
            assert row["mix"]["refusal"] == row["outcomes"].get("refusal", 0)
