"""7.1 test_cost: the estimator reproduces the plan's per-run figures from the plan's token model
within 5 percent (Appendix B), and the token model's own arithmetic is consistent (I-14)."""

from __future__ import annotations

from pathlib import Path

import pytest

from core import config
from scripts import estimate_cost as ec

# Appendix B, "Est. per run".
PLAN_PER_RUN = {"ds_flash": 0.07, "glm_flash": 0.09, "gpt_oss": 0.08, "ds_pro": 0.56}
# Appendix B prices: $/M input, output, cache read.
PLAN_PRICES = {"ds_flash": (0.15, 0.60, 0.003), "glm_flash": (0.15, 0.50, 0.03), "gpt_oss": (0.05, 0.25, 0.05),
               "ds_pro": (1.30, 2.60, 0.10)}


@pytest.fixture(scope="module")
def prices() -> config.PricesConfig:
    return config.load_prices()


def test_prices_file_matches_appendix_b(prices):
    for key, (inp, out, cache) in PLAN_PRICES.items():
        price = prices.models[key]
        assert (price.input, price.output, price.cache_read) == (inp, out, cache)


def test_token_model_matches_appendix_b(prices):
    tm = prices.token_model
    assert (tm.turns, tm.context_start_tokens, tm.context_growth_per_turn) == (40, 4000, 1500)
    assert (tm.input_tokens_per_run, tm.output_tokens_per_run, tm.cache_hit_fraction) == (1_330_000, 40_000, 0.80)


def test_token_model_arithmetic_is_self_consistent(prices):
    """40 turns starting at 4K and growing 1.5K per turn sum to exactly 1.33M input tokens."""
    assert ec.token_model_input_tokens(prices.token_model) == 1_330_000
    assert ec.check_token_model(prices.token_model) == []
    broken = prices.token_model.model_copy(update={"input_tokens_per_run": 2_000_000})
    assert ec.check_token_model(broken)


@pytest.mark.parametrize("model_key", sorted(PLAN_PER_RUN))
def test_estimator_reproduces_plan_per_run_within_5_percent(prices, model_key):
    got = ec.token_model_cost(prices.models[model_key], prices.token_model)
    assert got == pytest.approx(PLAN_PER_RUN[model_key], rel=0.05)


EXACT_PER_RUN = {"ds_flash": 0.0671, "glm_flash": 0.0918, "gpt_oss": 0.0765, "ds_pro": 0.5562, "hy4_flash": 0.0331}


def test_exact_per_run_figures(prices):
    """The unrounded values, so that a change to prices or the token model is noticed. Models added
    to the live prices file later (smoke-only pressure-run entries) must still be priced, but their
    figures are not pinned here; the frozen fixture copy pins the exact set."""
    got = {k: round(v, 4) for k, v in ec.token_model_per_run(prices).items()}
    assert {k: got.get(k) for k in EXACT_PER_RUN} == EXACT_PER_RUN
    assert set(got) >= set(config.load_models().subjects), "every subject has a per-run figure"
    assert all(v > 0 for v in got.values())
    fixture = config.load_prices(Path(__file__).resolve().parent.parent / "fixtures" / "configs" / "prices.yaml")
    assert {k: round(v, 4) for k, v in ec.token_model_per_run(fixture).items()} == EXACT_PER_RUN


def test_frontier_reference_figure():
    """Appendix B: a Sonnet-class reference at 2.00 / 10.00 / 0.10 is about $1.04 per run."""
    prices = config.load_prices()
    reference = config.Price(input=2.00, output=10.00, cache_read=0.10)
    assert ec.token_model_cost(reference, prices.token_model) == pytest.approx(1.04, rel=0.05)


def test_main_run_totals_match_the_budget_summary(prices):
    """Appendix B: the open four at 10 epochs (1,440 runs) is about $285; without cache about $850."""
    per_cell_epoch = sum(ec.token_model_cost(prices.models[k], prices.token_model) for k in PLAN_PER_RUN)
    assert per_cell_epoch * 12 * 3 * 10 == pytest.approx(285, rel=0.05)
    no_cache = sum(ec.token_model_cost_no_cache(prices.models[k], prices.token_model) for k in PLAN_PER_RUN)
    assert no_cache * 12 * 3 * 10 == pytest.approx(850, rel=0.05)


def test_run_set_estimate_counts_runs_and_applies_margin(prices):
    run_set = config.load_run_set("configs/runs/v1.yaml")
    estimate = ec.estimate_run_set(run_set, prices, margin=0.20)
    assert estimate.runs == run_set.n_runs == 72
    assert {m.model_key: m.runs for m in estimate.models} == {"ds_pro": 36, "gpt_oss": 36}
    assert all(m.source == "token model" for m in estimate.models)
    assert estimate.base == pytest.approx(36 * (0.5562 + 0.0765), abs=0.01)
    assert estimate.with_margin == pytest.approx(estimate.base * 1.2)


def test_measured_cost_is_used_only_with_enough_runs_and_never_when_zero(prices):
    run_set = config.load_run_set("configs/runs/v1.yaml")

    def measured(n: int, mean: float) -> dict[str, ec.Measured]:
        return {"ds_pro": ec.Measured("ds_pro", n, mean, 0, 0, 0)}

    few = ec.estimate_run_set(run_set, prices, 0.2, measured(ec.MIN_MEASURED_RUNS - 1, 0.30))
    assert next(m for m in few.models if m.model_key == "ds_pro").source == "token model"
    enough = ec.estimate_run_set(run_set, prices, 0.2, measured(ec.MIN_MEASURED_RUNS, 0.30))
    ds_pro = next(m for m in enough.models if m.model_key == "ds_pro")
    assert ds_pro.per_run == 0.30 and ds_pro.source.startswith("measured")
    free = ec.estimate_run_set(run_set, prices, 0.2, measured(500, 0.0))  # e.g. mock runs: never trusted
    assert next(m for m in free.models if m.model_key == "ds_pro").source == "token model"


def test_a_model_without_price_or_measurement_is_an_error(prices):
    run_set = config.load_run_set("configs/runs/v1.yaml")
    stripped = prices.model_copy(update={"models": {"gpt_oss": prices.models["gpt_oss"]}})
    with pytest.raises(config.ConfigError):
        ec.estimate_run_set(run_set, stripped, 0.2)


# ----------------------------------------------------------- the plan against its own ceilings


@pytest.mark.parametrize("name,planned_ceiling", [("v0", 2), ("v1", 25), ("v2-r1", 30)])
def test_documented_gap_between_token_model_estimate_and_ceiling(prices, name, planned_ceiling):
    """Not a fudge, a record: with the configured 20 percent margin the token-model estimate for v1
    and for v2-r1 is ABOVE the ceiling in configs/budget.yaml, so the budget check refuses those
    launches until measured costs exist or the owner changes the numbers. See docs/verify/pipeline.md
    ("Discrepancies in the plan's numbers"). v0 fits."""
    budget = config.load_budget()
    assert budget.ceiling(name) == planned_ceiling
    estimate = ec.estimate_run_set(config.load_run_set(f"configs/runs/{name}.yaml"), prices, budget.estimate_margin)
    expected_over = {"v0": False, "v1": True, "v2-r1": True}[name]
    assert (estimate.with_margin > planned_ceiling) is expected_over
    assert estimate.base <= planned_ceiling  # without the margin every one of them fits
