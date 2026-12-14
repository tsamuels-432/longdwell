"""Score runs from the command line, the same job POST /api/outbursts/score starts.

    .venv/bin/python -m console.api.outbursts score [--dataset live] [--version V] [--max-usd 1.0]
    .venv/bin/python -m console.api.outbursts top [--dataset live] [--limit 10]

Prints counts and costs only (no key). Like the console route, it refuses while a blind review of
the data is incomplete unless --ack is given (I-7).
"""

from __future__ import annotations

import argparse
import json
import sys

from console.api import audit
from console.api.outbursts import service
from console.api.settings import ConsoleSettings


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m console.api.outbursts")
    ap.add_argument("command", choices=("score", "top"))
    ap.add_argument("--dataset", default="live")
    ap.add_argument("--version", default=None)
    ap.add_argument("--max-usd", type=float, default=1.0)
    ap.add_argument("--limit", type=int, default=10)
    ap.add_argument("--ack", action="store_true", help="acknowledge an incomplete blind review (writes an audit row)")
    args = ap.parse_args(argv)
    settings = ConsoleSettings()
    if args.dataset not in settings.datasets:
        print(f"unknown dataset {args.dataset!r}", file=sys.stderr)
        return 2
    names = settings.names(args.dataset)
    try:
        audit.require_ack(names.prefix, [args.version] if args.version else None, args.ack, "outbursts:cli")
    except audit.ReviewInProgress as exc:
        print(f"refused: {exc} (pass --ack to go ahead)", file=sys.stderr)
        return 3
    if args.command == "score":
        job, _ = service.start(settings, args.dataset, names.prefix, names, args.version, args.max_usd, background=False)
        runs = service.fetch_runs(names.prefix, names, settings, args.version)
        print(json.dumps({**job.as_dict(), **service.counts(settings.repo_root, args.dataset, runs)}, indent=2))
        return 1 if job.error and not job.runs_scored else 0
    runs = service.fetch_runs(names.prefix, names, settings)
    out = service.listing(settings, args.dataset, runs, version=args.version, model=None, category=None, limit=args.limit, per_run=1)
    for it in out["items"]:
        print(f"{it['rank']:>2}. {it['score']:>3} {it['category']:<18} {it['model_key']:<14} {it['task']:<28} {it['quote'][:160]!r}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
