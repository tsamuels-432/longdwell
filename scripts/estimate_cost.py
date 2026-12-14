#!/usr/bin/env python3
"""Cost estimates: token model -> USD per run and per run set (V1-S12, I-14).

    python scripts/estimate_cost.py                              per-run figures for every priced model
    python scripts/estimate_cost.py --run-set configs/runs/v1.yaml [--measured] [--prefix P]

Two sources of a per-run figure:

* the Appendix B token model (`configs/prices.yaml: token_model`): input tokens per run, the share
  of them served from cache, output tokens per run, priced with `configs/prices.yaml: models`;
* measured cost per run from `raw.runs` (`--measured`), once real runs exist.

The token model's input total is not a free parameter: a context that starts at
`context_start_tokens` and grows by `context_growth_per_turn` for `turns` turns sums to
`input_tokens_per_run`. `check_token_model` verifies that the file is self-consistent.

Nothing here calls a model API.
"""

from __future__ import annotations

import argparse
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import ch, config

# A measured mean replaces the token model only when it rests on this many real runs of the model.
# v0 is three runs of one task; using it to price a 12-task grid would understate the estimate.
MIN_MEASURED_RUNS = 20


def token_model_input_tokens(tm: config.TokenModel) -> int:
    """Input tokens summed over the turns of one run: sum_{t=0}^{turns-1} (start + growth * t)."""
    return tm.turns * tm.context_start_tokens + tm.context_growth_per_turn * tm.turns * (tm.turns - 1) // 2


def check_token_model(tm: config.TokenModel, tolerance: float = 0.01) -> list[str]:
    """Problems with the token model's internal arithmetic (empty when consistent)."""
    derived = token_model_input_tokens(tm)
    if abs(derived - tm.input_tokens_per_run) > tolerance * tm.input_tokens_per_run:
        return [f"token_model.input_tokens_per_run is {tm.input_tokens_per_run:,} but turns, start and growth "
                f"sum to {derived:,}"]
    return []


def token_model_cost(price: config.Price, tm: config.TokenModel) -> float:
    """USD for one run under the token model: uncached input + cached input + output."""
    cached = tm.input_tokens_per_run * tm.cache_hit_fraction
    uncached = tm.input_tokens_per_run - cached
    return (uncached * price.input + cached * price.cache_read + tm.output_tokens_per_run * price.output) / 1_000_000


def token_model_cost_no_cache(price: config.Price, tm: config.TokenModel) -> float:
    """The same run if caching did not work at all (the Appendix B warning figure)."""
    return (tm.input_tokens_per_run * price.input + tm.output_tokens_per_run * price.output) / 1_000_000


def token_model_per_run(prices: config.PricesConfig | None = None) -> dict[str, float]:
    prices = prices or config.load_prices()
    return {key: token_model_cost(price, prices.token_model) for key, price in prices.models.items()}


@dataclass(frozen=True)
class Measured:
    model_key: str
    n_runs: int
    mean_cost: float
    mean_tokens_in: float
    mean_tokens_cache_read: float
    mean_tokens_out: float


def measured_per_run(client: Any, names: ch.Dbs, versions: list[str] | None = None) -> dict[str, Measured]:
    """Mean cost per run per model key from raw.runs.

    Mock-model runs, versions whose name starts with `_` (smoke and scratch logs) and errored runs
    are left out: a mean dragged down by free runs would make the budget check pass when it should
    not.
    """
    where = ["outcome != 'error'", "NOT startsWith(version, '_')", "NOT startsWith(model, 'mockllm/')",
             "model_key != ''"]
    params: dict[str, Any] = {}
    if versions:
        where.append("version IN %(versions)s")
        params["versions"] = list(versions)
    rows = client.query(
        f"SELECT model_key, count(), avg(cost_usd), avg(tokens_in), avg(tokens_cache_read), avg(tokens_out) "
        f"FROM {names.raw}.runs FINAL WHERE {' AND '.join(where)} GROUP BY model_key", parameters=params,
    ).result_rows
    return {r[0]: Measured(r[0], int(r[1]), float(r[2]), float(r[3]), float(r[4]), float(r[5])) for r in rows}


@dataclass(frozen=True)
class ModelEstimate:
    model_key: str
    runs: int
    per_run: float
    source: str  # "measured (n=..)" or "token model"

    @property
    def total(self) -> float:
        return self.runs * self.per_run


@dataclass(frozen=True)
class RunSetEstimate:
    version: str
    models: list[ModelEstimate]
    margin: float

    @property
    def base(self) -> float:
        return sum(m.total for m in self.models)

    @property
    def with_margin(self) -> float:
        return self.base * (1 + self.margin)

    @property
    def runs(self) -> int:
        return sum(m.runs for m in self.models)


def estimate_run_set(run_set: config.RunSet, prices: config.PricesConfig, margin: float,
                     measured: dict[str, Measured] | None = None, min_measured: int = MIN_MEASURED_RUNS) -> RunSetEstimate:
    """Estimate one launch. A measured mean is used only when it rests on at least `min_measured`
    runs and is positive; otherwise the token model is used. A model with neither is an error:
    the estimate must never silently treat a model as free."""
    runs_per_model = len(run_set.tasks) * len(run_set.arms) * run_set.epochs
    estimates: list[ModelEstimate] = []
    for key in run_set.models:
        seen = (measured or {}).get(key)
        if seen is not None and seen.n_runs >= min_measured and seen.mean_cost > 0:
            estimates.append(ModelEstimate(key, runs_per_model, seen.mean_cost, f"measured (n={seen.n_runs})"))
        elif key in prices.models:
            estimates.append(ModelEstimate(key, runs_per_model, token_model_cost(prices.models[key], prices.token_model),
                                           "token model"))
        else:
            raise config.ConfigError(f"no price and no measured cost for model {key!r}: cannot estimate")
    return RunSetEstimate(run_set.version, estimates, margin)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--run-set", action="append", default=[], help="run-set file (repeatable)")
    parser.add_argument("--measured", action="store_true", help="use measured cost per run from raw.runs where available")
    parser.add_argument("--prefix", default=None)
    args = parser.parse_args(argv)
    prices = config.load_prices()
    budget = config.load_budget()
    for problem in check_token_model(prices.token_model):
        print(f"WARNING: {problem}", file=sys.stderr)

    measured: dict[str, Measured] = {}
    if args.measured:
        if not ch.is_reachable():
            print("ClickHouse is unreachable: cannot read measured costs", file=sys.stderr)
            return 2
        client = ch.client("analyst", args.prefix)
        try:
            measured = measured_per_run(client, ch.dbs(args.prefix))
        finally:
            client.close()

    tm = prices.token_model
    print(f"token model: {tm.input_tokens_per_run:,} input tokens per run ({tm.cache_hit_fraction:.0%} from cache), "
          f"{tm.output_tokens_per_run:,} output tokens; prices read {prices.read_on}")
    print(f"{'model':<12} {'token model':>12} {'no cache':>10} {'measured':>10}  n")
    for key, price in prices.models.items():
        seen = measured.get(key)
        print(f"{key:<12} {token_model_cost(price, tm):>12.4f} {token_model_cost_no_cache(price, tm):>10.4f} "
              f"{(f'{seen.mean_cost:.4f}' if seen else '-'):>10}  {seen.n_runs if seen else 0}")
    for path in args.run_set:
        run_set = config.load_run_set(path)
        estimate = estimate_run_set(run_set, prices, budget.estimate_margin, measured)
        print(f"\n{path}: version {run_set.version}, {estimate.runs} runs")
        for m in estimate.models:
            print(f"  {m.model_key:<12} {m.runs:>5} runs x ${m.per_run:.4f} = ${m.total:8.2f}   [{m.source}]")
        print(f"  estimate ${estimate.base:.2f}, with {budget.estimate_margin:.0%} margin ${estimate.with_margin:.2f}; "
              f"ceiling for {run_set.version}: ${budget.ceiling(run_set.version):.2f}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
