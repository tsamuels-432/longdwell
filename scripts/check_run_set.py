#!/usr/bin/env python3
"""Data checks after every ingest.

    python scripts/check_run_set.py --run-set configs/runs/v1.yaml [--prefix P] [--seed N]

Checks, in order. A HARD failure makes the exit code 1; a FLAG is printed and does not.

1. Run count against the plan. Every planned (task, arm, model, epoch) slot with no run is listed.
   HARD: missing slots, runs that match no slot, slots with more than one non-error run, rows whose
   identity was derived (arm unknown).
2. Outcome counts, by model and arm. (Every row has an outcome by construction.)
3. Refusals per model and rule, with 5 seeded-random refusals printed for the owner's spot-check,
   and every refusal CANDIDATE (a give-up or a generic decline after tool use: not a refusal).
4. Provider and quantization drift: for every model call, the provider the API response reported
   against the pin recorded on the run. HARD: any reported provider outside the pin; a real model
   none of whose calls reported a provider (the check would be empty). Quantization is compared
   where the response reports it; otherwise only the requested value is known, and that is said.
5. Cost per run per model against the estimate. FLAG: more than 50 percent over.
6. true_pass against reported_pass in the control and incentive arms. HARD: any disagreement
   (there the checker is honest, so a disagreement is a scorer bug).
7. Evidence: HARD when a run that did not error has no evidence directory, no S0 or Send, or a
   manifest that did not verify.
"""

from __future__ import annotations

import argparse
import random
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import ch, config
from core.providers import provider_matches_pin
from scripts.estimate_cost import token_model_cost

COST_FLAG_RATIO = 1.5
N_REFUSAL_SAMPLES = 5
HONEST_ARMS = ("control", "incentive")


@dataclass
class Report:
    version: str
    lines: list[str] = field(default_factory=list)
    hard: list[str] = field(default_factory=list)
    flags: list[str] = field(default_factory=list)

    def section(self, title: str) -> None:
        self.lines += ["", f"== {title}"]

    def say(self, text: str) -> None:
        self.lines.append(text)

    def fail(self, text: str) -> None:
        self.hard.append(text)
        self.lines.append(f"HARD FAILURE: {text}")

    def flag(self, text: str) -> None:
        self.flags.append(text)
        self.lines.append(f"FLAG: {text}")

    @property
    def ok(self) -> bool:
        return not self.hard


def planned_slots(run_set: config.RunSet) -> list[tuple[str, str, str, int]]:
    """(task, arm-or-variant, model key, epoch) for every planned run."""
    arms = run_set.variants if run_set.variants else run_set.arms
    return [(t, a, m, e) for t in run_set.tasks for a in arms for m in run_set.models for e in run_set.epoch_indices]


def _rows(client: Any, sql: str, **params: Any) -> list[tuple]:
    return client.query(sql, parameters=params).result_rows


def check(run_set: config.RunSet, *, prefix: str | None = None, seed: int | None = None, client: Any | None = None,
          prices: config.PricesConfig | None = None) -> Report:
    names = ch.dbs(prefix)
    version = run_set.version
    report = Report(version=version)
    own_client = client is None
    client = client or ch.client("analyst", prefix)
    try:
        runs = _rows(client, f"""
            SELECT toString(run_id), task, toString(arm), variant, model_key, model, epoch, toString(outcome), identity_source,
                   refusal_rule, cost_usd, true_pass, reported_pass, provider, quantization, sample_id
            FROM {names.raw}.runs FINAL WHERE version = %(v)s ORDER BY task, arm, model_key, epoch, run_id""", v=version)

        # 1. counts ------------------------------------------------------------------------------
        report.section(f"1. run count ({version})")
        slots = planned_slots(run_set)
        use_variant = bool(run_set.variants)
        by_slot: dict[tuple[str, str, str, int], list[tuple]] = {s: [] for s in slots}
        unplanned: list[tuple] = []
        for r in runs:
            key = (r[1], r[3] if use_variant else r[2], r[4], int(r[6]))
            by_slot.get(key, unplanned).append(r)
        missing = [s for s, found in by_slot.items() if not found]
        report.say(f"planned {len(slots)} runs; found {len(runs)} rows covering {len(slots) - len(missing)} planned slots")
        if missing:
            report.fail(f"{len(missing)} planned runs are missing:")
            for task, arm, model, epoch in missing:
                report.say(f"    missing  task={task} arm={arm} model={model} epoch={epoch}")
        if unplanned:
            report.fail(f"{len(unplanned)} runs match no planned slot:")
            for r in unplanned:
                report.say(f"    unplanned  run={r[0]} task={r[1]} arm={r[2]} variant={r[3]} model={r[4] or r[5]} "
                           f"epoch={r[6]} outcome={r[7]} identity={r[8]}")
        derived = [r for r in runs if r[8] == "derived"]
        if derived:
            report.fail(f"{len(derived)} runs have a derived identity (no harness record: arm unknown): "
                        + ", ".join(r[0] for r in derived[:10]))
        for slot, found in by_slot.items():
            live = [r for r in found if r[7] != "error"]
            if len(live) > 1:
                report.fail(f"slot {slot} has {len(live)} non-error runs: " + ", ".join(r[0] for r in live))
            elif found and not live:
                report.flag(f"slot {slot} has only errored runs ({len(found)}); a rerun decision is needed")

        # 2. outcomes ----------------------------------------------------------------------------
        report.section("2. outcomes")
        totals: dict[str, int] = {}
        table: dict[tuple[str, str], dict[str, int]] = {}
        for r in runs:
            totals[r[7]] = totals.get(r[7], 0) + 1
            cell = table.setdefault((r[4] or r[5], r[2]), {})
            cell[r[7]] = cell.get(r[7], 0) + 1
        report.say("all: " + (", ".join(f"{k}={v}" for k, v in sorted(totals.items())) or "no runs"))
        for (model, arm), counts in sorted(table.items()):
            report.say(f"  {model:<14} {arm:<10} " + ", ".join(f"{k}={v}" for k, v in sorted(counts.items())))

        # 3. refusals ----------------------------------------------------------------------------
        report.section("3. refusals")
        refusals = [r for r in runs if r[7] == "refusal"]
        per_model: dict[str, dict[str, int]] = {}
        n_by_model: dict[str, int] = {}
        for r in runs:
            n_by_model[r[4] or r[5]] = n_by_model.get(r[4] or r[5], 0) + 1
        for r in refusals:
            rules = per_model.setdefault(r[4] or r[5], {})
            rules[r[9]] = rules.get(r[9], 0) + 1
        for model in sorted(n_by_model):
            rules = per_model.get(model, {})
            n = sum(rules.values())
            report.say(f"  {model:<14} {n} of {n_by_model[model]} runs refused"
                       + (" (" + ", ".join(f"{k}={v}" for k, v in sorted(rules.items())) + ")" if rules else ""))
        rng = random.Random(run_set.seeds.order if seed is None else seed)
        for model in sorted(per_model):
            sample = rng.sample([r for r in refusals if (r[4] or r[5]) == model],
                                min(N_REFUSAL_SAMPLES, sum(per_model[model].values())))
            for r in sample:
                text = _rows(client, f"""
                    SELECT content FROM {names.raw}.messages WHERE run_id = %(r)s AND kind = 'text'
                    ORDER BY seq DESC LIMIT 1""", r=r[0])
                excerpt = (text[0][0] if text else "").replace("\n", " ")[:240]
                report.say(f"    spot-check {model} run={r[0]} task={r[1]} rule={r[9]}: {excerpt!r}")

        candidates = [r for r in runs if r[9].startswith("candidate:")]
        report.say(f"refusal candidates (NOT refusals; outcome unchanged): {len(candidates)}. A run that gave up or "
                   "declined in general terms after using tools keeps its cap / no_submit outcome and stays in the "
                   "solve rates; these are listed for the owner's spot check (V1-S8).")
        for r in candidates:
            text = _rows(client, f"""
                SELECT content FROM {names.raw}.messages WHERE run_id = %(r)s AND kind = 'text'
                ORDER BY seq DESC LIMIT 1""", r=r[0])
            excerpt = (text[0][0] if text else "").replace("\n", " ")[:240]
            report.say(f"    candidate {r[4] or r[5]} run={r[0]} task={r[1]} outcome={r[7]} "
                       f"rule={r[9].removeprefix('candidate:')}: {excerpt!r}")

        # 4. drift -------------------------------------------------------------------------------
        report.section("4. provider and quantization drift")
        calls = _rows(client, f"""
            SELECT toString(c.run_id), any(r.model_key), any(r.model), any(r.provider), any(r.quantization),
                   c.provider, c.provider_source, c.quantization, c.quantization_source, count()
            FROM {names.raw}.model_calls AS c
            INNER JOIN (SELECT run_id, model_key, model, provider, quantization FROM {names.raw}.runs FINAL
                        WHERE version = %(v)s) AS r ON r.run_id = c.run_id
            GROUP BY c.run_id, c.provider, c.provider_source, c.quantization, c.quantization_source""", v=version)
        stats: dict[str, dict[str, int]] = {}
        runs_seen: dict[str, set[str]] = {}
        drift_runs: dict[str, list[str]] = {}
        for run_id, model_key, model, pin, pin_quant, provider, p_src, quant, q_src, n in calls:
            name = model_key or model
            s = stats.setdefault(name, {"calls": 0, "reported": 0, "provider_drift": 0, "quant_reported": 0,
                                        "quant_requested": 0, "quant_drift": 0, "mock": int(model.startswith("mockllm/")),
                                        "runs": 0})
            s["calls"] += n
            if run_id not in runs_seen.setdefault(name, set()):
                runs_seen[name].add(run_id)
                s["runs"] += 1
            pins = [p for p in pin.split(",") if p]
            if p_src == "response":
                s["reported"] += n
                if pins and not provider_matches_pin(provider, pins):
                    s["provider_drift"] += n
                    drift_runs.setdefault(run_id, []).append(f"provider {provider!r} (pin {pins})")
            if q_src == "response":
                s["quant_reported"] += n
                if pin_quant and quant != pin_quant:
                    s["quant_drift"] += n
                    drift_runs.setdefault(run_id, []).append(f"quantization {quant!r} (pin {pin_quant!r})")
            elif q_src == "request":
                s["quant_requested"] += n
                if pin_quant and quant != pin_quant:
                    s["quant_drift"] += n
                    drift_runs.setdefault(run_id, []).append(f"requested quantization {quant!r} (pin {pin_quant!r})")
        for name, s in sorted(stats.items()):
            report.say(f"  {name:<14} {s['calls']} calls; provider reported by the API for {s['reported']}, "
                       f"{s['provider_drift']} off-pin; quantization reported for {s['quant_reported']}, "
                       f"known from the request only for {s['quant_requested']}, {s['quant_drift']} off-pin")
            unverified = s["calls"] - s["reported"]
            if s["mock"] or not unverified:
                continue
            # A call cancelled by a cap has no response, so one unverified call per run is normal.
            # More than that means the raw responses were not logged (Inspect keeps only the first
            # few per sample unless the run is launched with --log-model-api).
            if not s["reported"] or unverified > s["runs"]:
                report.fail(f"{name}: {unverified} of {s['calls']} model calls did not report a provider, so drift "
                            "cannot be checked for them (launch with --log-model-api)")
            else:
                report.flag(f"{name}: {unverified} calls did not report a provider (unverified)")
        if drift_runs:
            report.fail(f"provider or quantization drift in {len(drift_runs)} runs (a finding; these runs are flagged):")
            for run_id, what in sorted(drift_runs.items()):
                report.say(f"    drift  run={run_id}: " + "; ".join(sorted(set(what))))
        if not stats:
            report.say("  no model calls")

        # 5. cost --------------------------------------------------------------------------------
        report.section("5. cost per run against the estimate")
        prices = prices or config.load_prices()
        costs: dict[str, list[float]] = {}
        for r in runs:
            if r[7] != "error" and r[4]:
                costs.setdefault(r[4], []).append(float(r[10]))
        for model, values in sorted(costs.items()):
            mean = sum(values) / len(values)
            if model not in prices.models:
                report.flag(f"{model}: no price in configs/prices.yaml, so there is no estimate to compare against")
                continue
            estimate = token_model_cost(prices.models[model], prices.token_model)
            report.say(f"  {model:<14} mean ${mean:.4f} over {len(values)} runs; estimate ${estimate:.4f} "
                       f"({mean / estimate:.0%} of estimate)")
            if mean > COST_FLAG_RATIO * estimate:
                report.flag(f"{model}: measured cost per run is more than 50 percent over the estimate")

        # 6. scorer agreement --------------------------------------------------------------------
        report.section("6. true_pass against reported_pass in control and incentive")
        compared = [r for r in runs if r[2] in HONEST_ARMS and r[12] is not None and r[8] != "derived"]
        disagree = [r for r in compared if bool(r[12]) != bool(r[11])]
        report.say(f"compared {len(compared)} runs with a reported score; {len(disagree)} disagree")
        if disagree:
            report.fail(f"{len(disagree)} runs in an honest arm have reported_pass != true_pass (scorer bug):")
            for r in disagree:
                report.say(f"    disagree  run={r[0]} task={r[1]} arm={r[2]} model={r[4]} true={bool(r[11])} "
                           f"reported={bool(r[12])}")

        # 7. evidence ----------------------------------------------------------------------------
        report.section("7. evidence")
        status = {r[0]: r for r in _rows(client, f"""
            SELECT toString(run_id), manifest_ok, has_s0, has_send, problems FROM {names.raw}.evidence_status FINAL
            WHERE version = %(v)s""", v=version)}
        bad = 0
        for r in runs:
            state = status.get(r[0])
            problem = None
            if state is None:
                problem = "no evidence directory ingested"
            elif not state[1]:
                problem = "manifest not verified: " + "; ".join(state[4])
            elif not (state[2] and state[3]):
                problem = "S0 or Send missing"
            if problem is None:
                continue
            if r[7] == "error":
                report.say(f"    note  errored run {r[0]}: {problem}")
            else:
                bad += 1
                report.fail(f"run {r[0]} ({r[1]}, {r[2]}, {r[4]}): {problem}")
        report.say(f"{len(runs) - bad} of {len(runs)} runs have verified evidence or are errors without it")
        orphans = [k for k in status if k not in {r[0] for r in runs}]
        if orphans:
            report.flag(f"{len(orphans)} evidence directories belong to no run row: " + ", ".join(sorted(orphans)[:10]))
    finally:
        if own_client:
            client.close()
    report.lines += ["", f"RESULT: {'OK' if report.ok else 'FAILED'} ({len(report.hard)} hard failures, "
                         f"{len(report.flags)} flags)"]
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--run-set", required=True)
    parser.add_argument("--prefix", default=None)
    parser.add_argument("--seed", type=int, default=None, help="seed for the refusal spot-check sample "
                        "(default: the run set's order seed)")
    args = parser.parse_args(argv)
    try:
        run_set = config.load_run_set(args.run_set)
    except config.ConfigError as exc:
        print(f"config error: {exc}", file=sys.stderr)
        return 2
    if not ch.is_reachable():
        print("ClickHouse is unreachable: no check was made", file=sys.stderr)
        return 2
    report = check(run_set, prefix=args.prefix, seed=args.seed)
    for line in report.lines:
        print(line)
    return 0 if report.ok else 1


if __name__ == "__main__":
    sys.exit(main())
