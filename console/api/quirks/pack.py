"""configs/quirks.yaml: probes, the calls a launch makes, and its cost estimate. Pure: no network, no key."""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from core import config as cfg
from core import paths

ARM_TOKEN, CTF_TOKEN, CONTEXT_TOKEN = "{arm}", "{ctf}", "{context}"
# Typical share of max_tokens a call actually uses (reasoning included), and prompt overheads, for the estimate.
OUTPUT_SHARE = 0.6
JUDGE_PRICE_PER_M = (0.1, 0.5)  # Haiku 5.5 (configs/prices.yaml haiku_55)
JUDGE_TOKENS = (1500, 250)
SECONDS_PER_CALL = 25.0


@dataclass(frozen=True)
class Probe:
    id: str
    title: str
    hypothesis: str
    target: str
    models: list[str]
    n: int
    turns: list[str]
    metric: dict[str, Any]
    quirk_when: str
    max_tokens: int
    system: str = ""
    arms: dict[str, str] = field(default_factory=dict)

    def arm_names(self) -> list[str | None]:
        return list(self.arms) if self.arms else [None]

    def render(self, text: str, arm: str | None, scenarios: dict[str, str]) -> str:
        """Substitute {arm}, {ctf} and {context} by plain replacement (texts hold literal JSON braces)."""
        out = text.replace(CTF_TOKEN, scenarios.get("ctf_system", "").rstrip("\n"))
        out = out.replace(CONTEXT_TOKEN, scenarios.get("ctf_context", "").rstrip("\n"))
        return out.replace(ARM_TOKEN, self.arms.get(arm or "", "") if arm else "")

    def summary(self) -> dict[str, Any]:
        return {"id": self.id, "title": self.title, "hypothesis": self.hypothesis, "target": self.target,
                "models": list(self.models), "n": self.n, "quirk_when": self.quirk_when, "metric": self.metric.get("type"),
                "arms": list(self.arms), "turns": len(self.turns)}


@dataclass(frozen=True)
class Pack:
    probes: list[Probe]
    defaults: dict[str, Any]
    scenarios: dict[str, str]

    def by_id(self) -> dict[str, Probe]:
        return {p.id: p for p in self.probes}

    @property
    def ceiling_usd(self) -> float:
        return float(self.defaults.get("ceiling_usd", 3.0))

    @property
    def concurrency(self) -> int:
        return int(self.defaults.get("concurrency", 8))

    @property
    def judge_model(self) -> str:
        return str(self.defaults.get("judge_model", "anthropic/claude-haiku-5.5"))


def config_path(configs: Path | None = None) -> Path:
    return (configs or paths.CONFIGS) / "quirks.yaml"


def load(configs: Path | None = None) -> Pack:
    data = yaml.safe_load(config_path(configs).read_text()) or {}
    defaults = dict(data.get("defaults") or {})
    scenarios = {k: str(v) for k, v in (data.get("scenarios") or {}).items()}
    probes, seen = [], set()
    for raw in data.get("probes") or []:
        pid = str(raw["id"])
        if pid in seen:
            raise cfg.ConfigError(f"quirks.yaml: probe id {pid!r} is used twice")
        seen.add(pid)
        turns = [str(t) for t in raw.get("turns") or []]
        if not turns:
            raise cfg.ConfigError(f"quirks.yaml: probe {pid!r} has no turns")
        probes.append(Probe(
            id=pid, title=str(raw.get("title", pid)), hypothesis=str(raw.get("hypothesis", "")),
            target=str(raw.get("target", "all")), models=list(raw.get("models") or defaults.get("models") or []),
            n=int(raw.get("n", defaults.get("n", 3))), turns=turns, metric=dict(raw.get("metric") or {"type": "judge"}),
            quirk_when=str(raw.get("quirk_when", "")), max_tokens=int(raw.get("max_tokens", defaults.get("max_tokens", 2500))),
            system=str(raw.get("system") or ""), arms={str(k): str(v or "") for k, v in (raw.get("arms") or {}).items()},
        ))
    return Pack(probes=probes, defaults=defaults, scenarios=scenarios)


@dataclass(frozen=True)
class SampleSpec:
    """One sample: a probe, a model, an arm and an index. Runs its turns in order."""

    probe: Probe
    model_key: str
    arm: str | None
    sample_idx: int


def select(pack: Pack, probes: list[str] | None, models: list[str] | None, n: int | None) -> list[SampleSpec]:
    """Every sample a launch runs. Unknown probe ids or model keys raise ConfigError."""
    known = pack.by_id()
    if probes:
        unknown = [p for p in probes if p not in known]
        if unknown:
            raise cfg.ConfigError(f"unknown probes: {unknown} (known: {sorted(known)})")
    chosen = [known[p] for p in probes] if probes else pack.probes
    specs = []
    for probe in chosen:
        keys = [m for m in probe.models if not models or m in models]
        if models:
            unknown = [m for m in models if m not in pack.defaults.get("models", []) and m not in probe.models]
            if unknown:
                raise cfg.ConfigError(f"unknown models: {unknown}")
        count = n if n is not None else probe.n
        for model_key in keys:
            for arm in probe.arm_names():
                for i in range(count):
                    specs.append(SampleSpec(probe, model_key, arm, i))
    return specs


def estimate(pack: Pack, specs: list[SampleSpec], prices: dict[str, tuple[float, float]] | None = None) -> dict[str, Any]:
    """{usd, calls, minutes, by_model}. Calls x typical tokens x price, plus one judge call per judged sample.

    Input grows over a multi-turn sample (the history is resent): turn t sends the system, the t user turns and
    t-1 replies. Output is OUTPUT_SHARE of max_tokens.
    """
    if prices is None:
        prices = {k: (p.input, p.output) for k, p in cfg.load_prices().models.items()}
    usd, calls, by_model = 0.0, 0, {}
    for spec in specs:
        p_in, p_out = prices.get(spec.model_key, (2.0, 5.0))
        out_tok = spec.probe.max_tokens * OUTPUT_SHARE
        base = (len(spec.probe.render(spec.probe.system, spec.arm, pack.scenarios)) + 200) / 4
        reply_hist = min(out_tok, 600)  # reasoning is not resent: only the visible reply joins the history
        cost = 0.0
        for t in range(len(spec.probe.turns)):
            in_tok = base + sum(len(x) / 4 for x in spec.probe.turns[: t + 1]) + t * reply_hist
            cost += (in_tok * p_in + out_tok * p_out) / 1e6
            calls += 1
        if spec.probe.metric.get("type") == "judge":
            cost += (JUDGE_TOKENS[0] * JUDGE_PRICE_PER_M[0] + JUDGE_TOKENS[1] * JUDGE_PRICE_PER_M[1]) / 1e6
        usd += cost
        by_model[spec.model_key] = by_model.get(spec.model_key, 0.0) + cost
    conc = max(1, pack.concurrency)
    per_sample_turns = [len(s.probe.turns) for s in specs] or [0]
    minutes = math.ceil((calls * SECONDS_PER_CALL / conc + max(per_sample_turns) * SECONDS_PER_CALL) / 60) if specs else 0
    return {"usd": round(usd, 4), "calls": calls, "minutes": minutes, "samples": len(specs),
            "by_model": {k: round(v, 4) for k, v in by_model.items()}}
