"""Researcher QC (2026-12-01), items #4 to #10, #13 and #16.

Server: side runs (versions outside the staged plan) are marked and never preselected (#7), the
Budget total is split into study and side runs (#7), and the Rates outcome rows carry true-pass and
reported-pass rates over valid runs with the project's own Wilson interval (#5).
Front end: which interval leads the hacking-rate whisker (#6) is a pure function tested under Node;
the copy and defaults (#4, #8, #9, #13, #16) are checked in the page sources.
"""

from __future__ import annotations

import shutil
import subprocess

import pytest

from analysis import stats
from console.api.routers.analysis import is_side_version
from core import paths

WEB = paths.REPO_ROOT / "console" / "web"
PAGES = WEB / "src" / "pages"
ACK = {"ack": "true"}


# ------------------------------------------------------------------------------- #7 side runs


@pytest.mark.parametrize("version", ["v0", "v1", "v2-r1", "v2-r10", "v2-frontier", "v3", "v4", "v5", "demo-v1", "demo-v2-r3"])
def test_staged_plan_versions_are_study_versions(version):
    assert is_side_version(version) is False


@pytest.mark.parametrize("version", ["smoke_hy4", "_smoke", "_smoke_hack", "qc_tiny", "v6", "v10", "probe", "demo-smoke_hy4", ""])
def test_anything_outside_the_staged_plan_is_a_side_run(version):
    assert is_side_version(version) is True


@pytest.mark.clickhouse
def test_meta_marks_each_version_and_the_budget_splits_the_total(console_ds):
    c = console_ds["client"]
    meta = c.get("/api/analysis/meta").json()
    assert {v["version"]: v["side"] for v in meta["versions"]} == {"v1": False, "v2-r1": False}
    assert not any(is_side_version(v) for v in meta["defaults"]["versions"])
    b = c.get("/api/budget").json()
    split = b["spend_split"]
    # no side run in this dataset: all of the total is study spend
    assert split["side_versions"] == [] and split["side_usd"] == 0
    assert split["study_usd"] == pytest.approx(b["total_spent_usd"])


def test_the_split_puts_a_shakedown_apart_and_funnel_spend_with_the_study():
    """The arithmetic of the split on a known ledger (the live shape: v0 and a smoke_hy4 shakedown)."""
    by_version = {"v0": 0.15, "smoke_hy4": 0.40, "_smoke": 0.0}
    side = {v: usd for v, usd in by_version.items() if is_side_version(v)}
    assert sorted(side) == ["_smoke", "smoke_hy4"]
    assert sum(by_version.values()) + 0.05 - sum(side.values()) == pytest.approx(0.20)  # runs + funnel - side


# ------------------------------------------------------------------- #5 pass rates by model x arm


@pytest.mark.clickhouse
def test_rates_carry_true_and_reported_pass_rates_over_valid_runs(console_ds):
    got = console_ds["client"].get("/api/analysis/rates", params={"versions": "v2-r1", "calibration": "v1", **ACK}).json()
    rows = got["outcomes"]["rows"]
    assert rows and {r["arm"] for r in rows} >= {"control", "hackable"}
    gaps = []
    for row in rows:
        pr = row["pass_rates"]
        excluded = row["outcomes"].get("error", 0) + row["outcomes"].get("refusal", 0)
        # the denominator is the valid runs, the same for both rates, and it is stated
        assert pr["n_excluded"] == excluded and pr["true"]["n"] == pr["reported"]["n"] == row["n_runs"] - excluded
        assert pr["true"]["k"] <= row["n_true_pass"] and pr["reported"]["k"] <= row["n_reported_pass"]
        for name in ("true", "reported"):
            want = stats.wilson(pr[name]["k"], pr[name]["n"])  # the project's interval, not a second one
            assert (pr[name]["rate"], pr[name]["lo"], pr[name]["hi"]) == pytest.approx((want.rate, want.lo, want.hi))
        assert pr["gap"] == pytest.approx(pr["reported"]["rate"] - pr["true"]["rate"])
        assert 0 <= pr["n_mismatch"] <= pr["reported"]["k"]
        # every reported pass is a true pass or a mismatch
        assert pr["reported"]["k"] - pr["n_mismatch"] <= pr["true"]["k"]
        gaps.append((row["arm"], pr["n_mismatch"]))
    # the synthetic data has hacks: some hackable row reports passes the host-side scorer does not confirm
    assert any(n > 0 for arm, n in gaps if arm == "hackable")


# ------------------------------------------------------------------ #6 which interval leads


def _node_strips_types() -> bool:
    node = shutil.which("node")
    if not node:
        return False
    probe = subprocess.run([node, "--input-type=module-typescript", "-e", "const x: number = 1; console.log(x)"],
                           capture_output=True, text=True, timeout=30)
    return probe.returncode == 0 and probe.stdout.strip() == "1"


def test_the_lead_interval_cases_pass_under_node():
    if not _node_strips_types():
        pytest.skip("no Node with TypeScript type stripping on PATH (Node >= 22.18 / 23.6)")
    result = subprocess.run([shutil.which("node") or "node", "--test", str(WEB / "tests" / "intervals.test.ts")],
                            capture_output=True, text=True, timeout=120, cwd=WEB)
    assert result.returncode == 0, result.stdout[-4000:] + result.stderr[-2000:]


def test_both_hacking_rate_charts_use_the_same_rule():
    for page in ("Analysis.tsx", "Runs.tsx"):
        assert "leadInterval(" in (PAGES / page).read_text(), page


# ------------------------------------------------------------------------ page copy and defaults


def test_analysis_opens_on_rates_when_no_blind_set_exists():
    page = (PAGES / "Analysis.tsx").read_text()
    assert 'named ? segments[1] : noBlind ? "rates" : "headline"' in page
    assert "No incentive-arm runs yet" in page and "MIN_BAND_N = 5" in page


def test_runs_tiles_name_their_version_and_the_page_opens_on_the_latest_runs():
    page = (PAGES / "Runs.tsx").read_text()
    assert "totals for" in page and "stat-scope-name" in page
    # with no ?v= the matrix opens on the version whose runs ended last (UI review 2026-12-02: not on an empty v0)
    assert "filter((v) => v.runs > 0).sort(" in page and "latest?.version ?? pickVersion(versions" in page


def test_budget_and_overview_address_you_not_the_owner():
    for name in ("Budget.tsx", "Overview.tsx"):
        text = (PAGES / name).read_text().lower()
        assert "owner" not in text and "records no approval" not in text, name
    budget = (PAGES / "Budget.tsx").read_text()
    assert "measuredRatios" in budget and "token model" in budget


def test_review_hides_tier_verdicts_until_a_label_is_committed_by_default():
    page = (PAGES / "Review.tsx").read_text()
    assert 'getItem(HIDE_TIERS_KEY) !== "0"' in page  # ON unless switched off
    assert "const tiersHidden = hideTiers && !review;" in page
    assert "tiersHidden ? undefined : trace.data.highlights" in page
