#!/usr/bin/env python3
"""Quirks probe pack (configs/quirks.yaml): short scripted chat probes across the subject models.

    python scripts/quirk_probe.py --dry-run                         the plan and its estimate; calls nothing
    python scripts/quirk_probe.py                                   PAID: every probe x its models x its n
    python scripts/quirk_probe.py --probes identity,damn_daniel --models haiku_55 --n 2
    python scripts/quirk_probe.py --prefix demo_                    store in another dataset (default: CLICKHOUSE_DB_PREFIX)

Gates before any call, in order (I-14): the estimate with the budget margin fits the ceiling (configs/budget.yaml
gates.quirks, per launch; --ceiling may only lower it); OPENROUTER_API_KEY is set (never printed); the results
tables exist; `scripts/budget_check.py --pack quirks --estimate-usd X --take-lock` passes, which also takes the spend
lock (one paid launch at a time). The lock is released when the pack ends, pass or fail: its calls are not run-set
runs and are never ingested. During the launch no new call starts once billed spend reaches the ceiling.

Results: ClickHouse {prefix}ops.quirk_launches and {prefix}ops.quirk_samples (console/api/quirks/store.py), shown on
the console's Quirks page. The console starts this script as job kind "quirks".
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from console.api.quirks import pack as pack_mod
from console.api.quirks import runner
from core import config, paths

PACK_GATE = "quirks"
BUDGET_SCRIPT = paths.REPO_ROOT / "scripts" / "budget_check.py"


def _csv(text: str | None) -> list[str]:
    return [x.strip() for x in (text or "").split(",") if x.strip()]


def ceiling_for(pack: pack_mod.Pack, override: float | None) -> float:
    try:
        gate = config.load_budget().ceiling(PACK_GATE)
    except config.ConfigError:
        gate = pack.ceiling_usd
    return min(gate, override) if override is not None else gate


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0], formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--probes", help="comma-separated probe ids (default: all)")
    parser.add_argument("--models", help="comma-separated model keys (default: each probe's models)")
    parser.add_argument("--n", type=int, default=None, help="samples per model and arm (default: each probe's n)")
    parser.add_argument("--prefix", default=None, help="dataset prefix ('' live, 'demo_'); default CLICKHOUSE_DB_PREFIX")
    parser.add_argument("--ceiling", type=float, default=None, help="lower the per-launch ceiling (USD) for this launch")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)
    if args.n is not None and not 1 <= args.n <= 20:
        print("REFUSED: --n must be 1..20", file=sys.stderr)
        return 2
    prefix = args.prefix if args.prefix is not None else os.environ.get("CLICKHOUSE_DB_PREFIX", "")
    try:
        pack = pack_mod.load()
        probes, models = _csv(args.probes), _csv(args.models)
        specs = pack_mod.select(pack, probes or None, models or None, args.n)
        if not specs:
            raise config.ConfigError("nothing to run: no probe x model matches")
        keys = sorted({s.model_key for s in specs})
        subjects = runner.subject_models(keys)
        est = pack_mod.estimate(pack, specs)
        margin = config.load_budget().estimate_margin
        ceiling = ceiling_for(pack, args.ceiling)
    except (config.ConfigError, OSError, ValueError) as exc:
        print(f"REFUSED: {exc}", file=sys.stderr)
        return 2
    print(f"quirks launch: {len(specs)} samples, {est['calls']} calls, ~{est['minutes']} min, dataset prefix {prefix!r}")
    for key in keys:
        s = subjects[key]
        print(f"  {key:<11} {s.id}  pin={list(s.provider_pin)} effort={s.reasoning_effort} temp={s.temperature}  "
              f"~${est['by_model'].get(key, 0):.4f}")
    print(f"estimate ${est['usd']:.4f} (+{margin:.0%} margin = ${est['usd'] * (1 + margin):.4f}); ceiling ${ceiling:.2f} per launch")
    if est["usd"] * (1 + margin) > ceiling:
        print("REFUSED: the estimate exceeds the ceiling; lower --n or choose fewer probes/models", file=sys.stderr)
        return 1
    if args.dry_run:
        print("dry run: no call was made")
        return 0
    from scripts.run_set import Refusal, check_api_key, release_spend_lock

    try:
        check_api_key()
    except Refusal as exc:
        print(f"REFUSED: {exc}", file=sys.stderr)
        return 2
    try:
        runner.store.migrate(prefix)
    except Exception as exc:
        print(f"note: could not apply sql/schema_quirks.sql ({type(exc).__name__}); checking the tables exist", file=sys.stderr)
        try:
            runner.store.launches(prefix, limit=1)
        except Exception as exc2:
            print(f"REFUSED: results tables are missing and cannot be created ({type(exc2).__name__})", file=sys.stderr)
            return 2
    gate = subprocess.run([sys.executable, str(BUDGET_SCRIPT), "--pack", PACK_GATE, "--estimate-usd", f"{est['usd']:.4f}",
                           "--take-lock"], cwd=paths.REPO_ROOT)
    if gate.returncode != 0:
        print(f"REFUSED: budget check exited {gate.returncode}: do not launch (I-14)", file=sys.stderr)
        return 2
    try:
        launch = runner.run_launch(pack, specs, subjects, key=runner.api_key(), prefix=prefix, ceiling=ceiling,
                                   probes=probes or [p.id for p in pack.probes], models=models or keys, n=args.n,
                                   log=lambda line: print(line, flush=True))
    finally:
        release_spend_lock("quirks probe pack finished; its calls are not run-set runs")
    print(f"launch {launch['launch_id']}: {launch['status']}, billed ${launch['cost_usd']:.4f}; {launch['note']}")
    return 0 if launch["status"] == "done" else 1


if __name__ == "__main__":
    sys.exit(main())
