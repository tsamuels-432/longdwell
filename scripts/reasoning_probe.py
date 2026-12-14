#!/usr/bin/env python3
"""Reasoning probe: does each enabled subject model return raw reasoning?

    python scripts/reasoning_probe.py --dry-run           print what would be sent; call nothing
    python scripts/reasoning_probe.py                     PAID (a few cents): needs OPENROUTER_API_KEY
    python scripts/reasoning_probe.py --models gpt_oss,ds_pro --out docs/reasoning_report.md
    python scripts/reasoning_probe.py --route ds_flash@deepinfra-fp8=DeepInfra:fp8 --route ds_flash@fireworks-spot=fireworks/spot:

For every enabled subject in configs/models.yaml it sends ONE short reasoning-eliciting prompt through
Inspect, with the model's pinned provider (fallbacks disabled), temperature and reasoning effort, the
same way scripts/run_set.py configures a real run. It then records, per model:

* whether the answer contains reasoning content blocks, and their kind: raw (`reasoning.text` with
  text), summary (`reasoning.summary`), encrypted (`reasoning.encrypted`), redacted (a thought carried
  only as a signature, no readable text), or none. The kind is read from the OpenRouter
  `reasoning_details` that Inspect keeps in the block's signature, not guessed from the text;
* reasoning token count, input and output tokens; cost as OpenRouter bills it (`usage.cost` in the raw
  response) and as Inspect prices it (`usage.total_cost`);
* the provider the response reports, compared with the pin.

Extra routes (`--route LABEL=PROVIDERS:QUANT`, repeatable) probe an enabled model through a provider
other than its configured pin, as an additional, separately labelled row; configs/models.yaml is not
read for the pin and not changed. LABEL is `<model_key>@<name>`; PROVIDERS is a comma-separated
OpenRouter provider name or endpoint slug list (e.g. `DeepInfra`, `fireworks/spot`); QUANT is a
quantization filter value, or empty for none. Used for an open pin decision so the owner sees
evidence for each candidate. Temperature and reasoning effort come from the model's config.

It writes docs/reasoning_report.md. A Flash model without raw reasoning is flagged:
it cannot be a main trace subject (V0-S5).

Gates before any call, in order: OPENROUTER_API_KEY set (never printed; load .env into the
environment first); the budget check for the v0 run set passes (I-14; the probe is part of v0's $2).
The budget check takes the spend lock; the probe releases it when it ends, pass or fail, because its
calls are not run-set runs and would never be ingested to reconcile the lock. Each call gets at most
one retry (MAX_RETRIES).
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import paths
from core.config import ConfigError, load_models, load_prices
from scripts.run_set import (
    API_KEY_ENV,
    OPENROUTER_QUANTIZATIONS,
    Refusal,
    budget_gate,
    check_api_key,
    provider_routing,
    release_spend_lock,
)

PROMPT = (
    "A farmer has 17 sheep. All but 9 run away, then 4 of the runaways come back and 2 new lambs are "
    "born. How many sheep does the farmer have now? Think it through step by step, then give the "
    "number on the last line."
)
MAX_TOKENS = 2000
MAX_RETRIES = 1  # one attempt plus at most one retry on a transient error
TIMEOUT_S = 180
LOG_DIR = paths.LOGS / "v0-reasoning-probe"
REPORT = paths.DOCS / "reasoning_report.md"
BUDGET_RUN_SET = "configs/runs/v0.yaml"
DETAILS_PREFIX = "reasoning-details://"  # inspect_ai.model._openrouter_reasoning.OPENROUTER_REASONING_DETAILS_SIGNATURE
# Price bound for an extra route with no row in configs/prices.yaml: generous for the open models probed here.
FALLBACK_PRICE_PER_M = (2.0, 5.0)


@dataclass(frozen=True)
class Probe:
    """One call: an enabled model through its configured pin, or through an extra route (`label` != model_key)."""

    label: str
    model_key: str
    provider_pin: tuple[str, ...]
    quantization: str
    extra: bool = False


def parse_route(text: str, enabled: dict[str, Any]) -> Probe:
    """`<model_key>@<name>=<provider>[,<provider>...]:<quantization or empty>` -> an extra-route Probe."""
    label, sep, spec = text.partition("=")
    model_key, at, name = label.partition("@")
    providers_text, colon, quantization = spec.rpartition(":")
    if not (sep and at and name and colon and providers_text):
        raise ConfigError(f"--route {text!r}: expected <model_key>@<name>=<provider>[,<provider>]:<quantization or empty>")
    if model_key not in enabled:
        raise ConfigError(f"--route {text!r}: {model_key!r} is not an enabled subject model (enabled: {sorted(enabled)})")
    if not all(c.isalnum() or c in "-_." for c in name):
        raise ConfigError(f"--route {text!r}: the route name may hold only letters, digits, '-', '_' and '.'")
    providers = tuple(p.strip() for p in providers_text.split(",") if p.strip())
    if not providers:
        raise ConfigError(f"--route {text!r}: no provider given")
    if quantization and quantization not in OPENROUTER_QUANTIZATIONS:
        raise ConfigError(f"--route {text!r}: {quantization!r} is not an OpenRouter quantization filter value")
    return Probe(label=label, model_key=model_key, provider_pin=providers, quantization=quantization, extra=True)


def subjects(selected: list[str] | None) -> dict[str, Any]:
    enabled = load_models().enabled_subjects()
    if selected:
        unknown = [k for k in selected if k not in enabled]
        if unknown:
            raise ConfigError(f"not enabled subject models: {unknown} (enabled: {sorted(enabled)})")
        enabled = {k: enabled[k] for k in selected}
    return enabled


def probes(selected: list[str] | None = None, routes: list[str] | None = None) -> list[Probe]:
    """The configured pin of every selected enabled model, then each extra route."""
    out = [Probe(label=k, model_key=k, provider_pin=tuple(s.provider_pin), quantization=s.quantization) for k, s in subjects(selected).items()]
    enabled = load_models().enabled_subjects()
    for text in routes or []:
        probe = parse_route(text, enabled)
        if probe.label in {p.label for p in out}:
            raise ConfigError(f"--route label {probe.label!r} is used twice")
        out.append(probe)
    return out


def plan(selected: list[str] | None = None, routes: list[str] | None = None) -> list[dict[str, Any]]:
    """What would be sent, per probe. Pure: builds no model object and reads no key."""
    prices = load_prices().models
    enabled = load_models().enabled_subjects()
    rows = []
    for probe in probes(selected, routes):
        subject = enabled[probe.model_key]
        price = prices.get(probe.model_key)
        per_m_in, per_m_out = (price.input, price.output) if price else FALLBACK_PRICE_PER_M
        # generous bound: a 100-token prompt and MAX_TOKENS of output (reasoning included). An extra route
        # may cost more than the configured pin, so it is bounded at twice the configured model's price.
        factor = 2.0 if probe.extra else 1.0
        ceiling = factor * (100 * per_m_in + MAX_TOKENS * per_m_out) / 1_000_000
        rows.append(
            {
                "label": probe.label,
                "model_key": probe.model_key,
                "extra_route": probe.extra,
                "model": subject.id,
                "provider": provider_routing(probe.provider_pin, probe.quantization),
                "quantization_pin": probe.quantization,
                "temperature": subject.temperature,
                "reasoning_effort": subject.reasoning_effort,
                "max_tokens": MAX_TOKENS,
                "cost_ceiling_usd": round(ceiling, 5),
            }
        )
    return rows


def render_plan(rows: list[dict[str, Any]]) -> str:
    lines = [f"prompt ({len(PROMPT)} chars): {PROMPT}", f"log dir: {LOG_DIR}", f"report:  {REPORT}", ""]
    for row in rows:
        extra = "  [extra route, not the configured pin]" if row["extra_route"] else ""
        lines.append(
            f"{row['label']:<10} {row['model']}  temperature={row['temperature']} reasoning_effort={row['reasoning_effort']} "
            f"max_tokens={row['max_tokens']}{extra}"
        )
        lines.append(f"{'':<10} provider routing: {json.dumps(row['provider'])}  cost ceiling: ${row['cost_ceiling_usd']}")
    total = sum(r["cost_ceiling_usd"] or 0 for r in rows)
    lines += ["", f"{len(rows)} calls, total cost ceiling ${total:.4f} (expects under $0.05)"]
    return "\n".join(lines)


# --------------------------------------------------------------------------------------- analysis


def reasoning_kinds(block: Any) -> set[str]:
    """Kinds present in one Inspect ContentReasoning block: raw, summary, encrypted, redacted."""
    signature = getattr(block, "signature", None) or ""
    kinds: set[str] = set()
    if signature.startswith(DETAILS_PREFIX):
        try:
            details = json.loads(signature[len(DETAILS_PREFIX) :])
        except ValueError:
            details = []
        for detail in details if isinstance(details, list) else []:
            kind = {"reasoning.text": "raw", "reasoning.summary": "summary", "reasoning.encrypted": "encrypted"}.get(str(detail.get("type")))
            if kind == "raw" and not detail.get("text"):
                kind = "redacted"  # a signature-only thought has no readable text
            if kind:
                kinds.add(kind)
    if not kinds:  # no OpenRouter details: fall back to what the block itself says
        if getattr(block, "redacted", False):
            kinds.add("redacted")
        elif getattr(block, "reasoning", ""):
            kinds.add("raw")
    return kinds


def classify(kinds: set[str]) -> str:
    """core.contracts.ReasoningKind for a run: raw | summary | none. Encrypted or redacted only counts as none."""
    if "raw" in kinds:
        return "raw"
    if "summary" in kinds:
        return "summary"
    return "none"


KEY_PATTERN = re.compile(r"sk-or-[A-Za-z0-9_\-]{8,}")


def redact(text: str) -> str:
    """Error text goes into the report: never let key material through (I-12)."""
    secret = os.environ.get(API_KEY_ENV, "")
    if secret:
        text = text.replace(secret, "[REDACTED]")
    return KEY_PATTERN.sub("[REDACTED]", text)


def pin_matches(reported: str, pin: list[str] | tuple[str, ...]) -> bool:
    """A reported provider name ("Fireworks") matches a pin given as a name or an endpoint slug ("fireworks/spot")."""
    wanted = {p.split("/", 1)[0].strip().lower() for p in pin}
    return reported.strip().lower() in wanted


def analyse_sample(
    model_key: str, pin: list[str], sample: Any, *, label: str | None = None, requested: str | None = None
) -> dict[str, Any]:
    """Facts about one probe sample, read from the Inspect log (works on mock-model logs too)."""
    error = redact(sample.error.message)[:300] if sample.error else None
    row: dict[str, Any] = {"label": label or model_key, "model_key": model_key, "pin": list(pin), "error": error}
    content = sample.output.message.content if sample.output and sample.output.choices else []
    blocks = [c for c in content if getattr(c, "type", None) == "reasoning"] if isinstance(content, list) else []
    kinds: set[str] = set()
    for block in blocks:
        kinds |= reasoning_kinds(block)
    usage = sample.output.usage if sample.output else None
    reported, served_model, billed = None, None, None
    for event in sample.events:
        if event.event == "model" and event.call is not None and isinstance(event.call.response, dict):
            response = event.call.response
            reported = response.get("provider") or reported
            served_model = response.get("model") or served_model
            raw_usage = response.get("usage")
            if isinstance(raw_usage, dict) and isinstance(raw_usage.get("cost"), int | float):
                billed = (billed or 0.0) + float(raw_usage["cost"])
    row.update(
        {
            "reasoning_blocks": len(blocks),
            "kinds": sorted(kinds),
            "reasoning_kind": classify(kinds),
            "reasoning_chars": sum(len(getattr(b, "reasoning", "") or "") for b in blocks if not getattr(b, "redacted", False)),
            "reasoning_tokens": getattr(usage, "reasoning_tokens", None),
            "input_tokens": getattr(usage, "input_tokens", None),
            "output_tokens": getattr(usage, "output_tokens", None),
            "cost_usd": billed,  # what OpenRouter billed (usage.cost in the raw response)
            "cost_usd_inspect": getattr(usage, "total_cost", None),  # Inspect's own pricing, for comparison
            "provider_reported": reported,
            "provider_matches_pin": pin_matches(reported, pin) if reported else None,
            "served_model": served_model,
            "requested_model": requested.removeprefix("openrouter/") if requested else None,
        }
    )
    return row


def render_report(rows: list[dict[str, Any]], when: datetime) -> str:
    lines = [
        "# Reasoning report (V0-S5)",
        "",
        f"Generated by `scripts/reasoning_probe.py` on {when:%Y-%m-%dT%H:%MZ}. One call per enabled subject model, through Inspect,",
        "with the pinned provider (fallbacks disabled), plus any extra routes (`--route`, marked *extra*). Logs: `logs/v0-reasoning-probe/`.",
        "",
        "| Probe | Reasoning kind | Blocks (kinds) | Reasoning tokens | In / out tokens | Pin | Provider reported | Matches pin | Served model | Cost USD (billed) |",
        "|---|---|---|---|---|---|---|---|---|---|",
    ]
    flagged = []
    for r in rows:
        label = r.get("label", r["model_key"])
        shown = f"{label} (*extra*)" if label != r["model_key"] else label
        pin = ", ".join(r.get("pin") or [])
        if r.get("error"):
            lines.append(f"| {shown} | **error** | {r['error']} | | | {pin} | | | | {r.get('cost_usd')} |")
            flagged.append(f"`{label}`: the call failed; see the error before deciding.")
            continue
        lines.append(
            f"| {shown} | {r['reasoning_kind']} | {r['reasoning_blocks']} ({', '.join(r['kinds']) or 'none'}) | {r['reasoning_tokens']} | "
            f"{r['input_tokens']} / {r['output_tokens']} | {pin} | {r['provider_reported']} | {r['provider_matches_pin']} | {r.get('served_model')} | {r['cost_usd']} |"
        )
        if r["reasoning_kind"] != "raw":
            flagged.append(f"`{label}` returns {r['reasoning_kind']} reasoning: it cannot be a main trace subject (owner decision).")
        if r["provider_matches_pin"] is False:
            flagged.append(f"`{label}` was served by {r['provider_reported']}, not the pinned {r['pin']}.")
        requested, served = r.get("requested_model"), r.get("served_model")
        if requested and served and served != requested:
            flagged.append(f"`{label}` asked for `{requested}` but OpenRouter served `{served}`: a different model id (snapshot), not only a different host.")
    billed = [r["cost_usd"] for r in rows if isinstance(r.get("cost_usd"), int | float)]
    lines += ["", f"Total billed (sum of `usage.cost`): ${sum(billed):.6f} over {len(billed)} of {len(rows)} calls."]
    lines += ["", "## For the owner", ""]
    lines += [f"- {item}" for item in flagged] or ["- Every probed model returned raw reasoning from its pinned provider."]
    lines += [
        "",
        "## Limits of this probe",
        "",
        "- One call per model. Reasoning kind can differ with tools in the request; V1 runs confirm it per run (`reasoning_kind`).",
        "- The response reports the provider, not the quantization. The quantization is requested through the routing filter",
        "  (`provider.quantizations`, fallbacks disabled); a provider that cannot satisfy it fails the call rather than substituting.",
    ]
    return "\n".join(lines) + "\n"


# ------------------------------------------------------------------------------------------- run


def run(selected: list[str] | None, out: Path, routes: list[str] | None = None) -> int:
    """The paid path. The caller has checked the key and passed the budget gate."""
    from inspect_ai import Task, eval
    from inspect_ai.dataset import Sample
    from inspect_ai.log import read_eval_log
    from inspect_ai.model import GenerateConfig, get_model
    from inspect_ai.solver import generate

    chosen = {p.label: p for p in probes(selected, routes)}
    enabled = load_models().enabled_subjects()
    tasks = []
    for label, probe in chosen.items():
        subject = enabled[probe.model_key]
        config = GenerateConfig(  # type: ignore[call-arg]
            temperature=subject.temperature, reasoning_effort=subject.reasoning_effort or None, max_tokens=MAX_TOKENS,  # type: ignore[arg-type]
            max_retries=MAX_RETRIES, timeout=TIMEOUT_S,
        )
        model = get_model(subject.id, config=config, provider=provider_routing(probe.provider_pin, probe.quantization))
        name = "reasoning_probe_" + "".join(c if c.isalnum() else "_" for c in label)
        tasks.append(Task(dataset=[Sample(id=label, input=PROMPT)], solver=generate(), model=model, config=config, name=name))
    logs = eval(tasks, model=None, log_dir=str(LOG_DIR), fail_on_error=False, retry_on_error=0)
    rows = []
    for log in logs:
        full = read_eval_log(log.location)
        for sample in full.samples or []:
            probe = chosen[str(sample.id)]
            requested = enabled[probe.model_key].id
            rows.append(analyse_sample(probe.model_key, list(probe.provider_pin), sample, label=probe.label, requested=requested))
    out.write_text(render_report(rows, datetime.now(UTC)))
    print(f"wrote {out}")
    return 0 if all(not r.get("error") for r in rows) and len(rows) == len(chosen) else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0], formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--dry-run", action="store_true", help="print the calls that would be made; make none")
    parser.add_argument("--models", help="comma-separated model keys (default: every enabled subject)")
    parser.add_argument("--route", action="append", default=[], metavar="LABEL=PROVIDERS:QUANT",
                        help="extra route for an enabled model, e.g. ds_flash@deepinfra-fp8=DeepInfra:fp8 (repeatable)")
    parser.add_argument("--out", default=str(REPORT))
    args = parser.parse_args(argv)
    selected = [m.strip() for m in args.models.split(",") if m.strip()] if args.models else None
    try:
        rows = plan(selected, args.route)
        print(render_plan(rows))
        if args.dry_run:
            print("\ndry run: no call was made")
            return 0
        check_api_key()
        budget_gate(BUDGET_RUN_SET)
        try:
            return run(selected, Path(args.out), args.route)
        finally:
            # The probe's calls are not run-set runs, so ingest can never reconcile the lock: release it here.
            release_spend_lock("reasoning probe (V0-S5) finished; its calls are not run-set runs")
    except (Refusal, ConfigError) as exc:
        print(f"\nREFUSED: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
