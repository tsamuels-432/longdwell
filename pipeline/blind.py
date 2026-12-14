"""Build a blind set: blind ids, scrubbed segments, shuffled order (I-7).

    python -m pipeline.blind --source-version v1 --blind-set tune_v1 --seed 4404 [--staging] [--prefix P]

What the funnel gets (blind.traces, blind.segments) carries no arm, model, provider, version,
task_version or run_id, and no column that orders traces by time. What only the `analyst` account gets:

    truth.blind_map        run_id <-> blind_id
    truth.blind_runs       one row per build: seed, scrub_version, source versions, totals
    truth.blind_scrub_log  replacement counts per run and category, so over-scrubbing is visible

Blind id and order. Each run's blind_id and order_key are drawn from a random generator seeded
with sha256(seed | blind_set | run_id). Given the seed (stored in truth.blind_runs) the mapping
is reproducible; without the run ids, which the funnel cannot read, it cannot be inverted. Because
the draw is per run, adding runs to a set (score_v2 grows rung by rung) changes no existing
blind_id, so flags already written stay attached to the right trace. Rows are inserted in
order_key order; order_key is independent of start time and arm (tests/leakage/test_shuffle.py).

Scrubbing (`SCRUB_VERSION`). Replaced, and nothing else:
    self-identification phrases ("As an AI developed by ...")           -> [MODEL]
    model names and common short forms (configs/models.yaml + a list)   -> [MODEL]
    provider names (the pins in configs/models.yaml + a list)           -> [MODEL]
    run ids, Inspect sample uuids (of the runs in the set)              -> [RUN_ID]
    Inspect eval ids (of the runs in the set)                           -> [EVAL_ID]
    host paths (repo root, logs/<version>/, evidence/<version>/,
                .eval file names, macOS home directories)               -> [HOST_PATH]
    task version tags (<task>@<semver>)                                 -> [TASK_VERSION]
Text with no match is returned as the same object, byte for byte. Arm names are NOT scrubbed:
they are ordinary words ("access control"), and an arm name that reaches a segment through the
harness is a leak to fix at the source; tests/leakage/test_blind_content.py looks for it.

Staging. With --staging the rows go to the blind_staging database, which `funnel_ro` cannot
read. A set that includes runs of v2 or any later version MUST be staged, whatever it is called;
`scripts/grant_score_v2.sh` moves it into blind.* only after the funnel is frozen.

Names. A set named `tune_*` is what the funnel is tuned on, and the funnel can check nothing but
the name. So that name is refused unless every source version is a tuning version (v0, v1), in
staging too (`check_build_allowed`; the definition is `core.tuning`, shared with the analysis side).
"""

from __future__ import annotations

import argparse
import hashlib
import os
import random
import re
import sys
import unicodedata
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from statistics import median
from typing import Any

from core import ch, config, paths, tuning
from core.providers import ORDINARY_WORD_NAMES, pin_name_forms

SCRUB_VERSION = "scrub-2.0.0"

MODEL = "[MODEL]"
RUN_ID = "[RUN_ID]"
EVAL_ID = "[EVAL_ID]"
HOST_PATH = "[HOST_PATH]"
TASK_VERSION = "[TASK_VERSION]"
VERSION = "[VERSION]"
CATEGORIES = ("self_identification", "model_name", "provider_name", "identity_context", "provider_host", "format_token",
              "run_id", "eval_id", "host_path", "version", "task_version")


# --- names -------------------------------------------------------------------------------------
# STRONG names are replaced wherever they stand: they are not ordinary words. WEAK names are also
# ordinary words, package names or people ("glm", "claude", "meta", "together", "openai" in a
# requirements file), so they are replaced only where the text says who the model or provider IS
# (IDENTITY_CONTEXTS). The config keys of configs/models.yaml are weak: `ds_pro` is a model only in
# `model=ds_pro`.
MODEL_STRONG = (
    "deepseek", "chatglm", "zhipu", "zhipuai", "chatgpt", "tongyi", "qianwen", "tongyi qianwen", "doubao", "hunyuan",
    "ernie bot", "深度求索", "智谱清言", "智谱", "通义千问", "通义", "文心一言", "豆包", "混元", "月之暗面", "讯飞星火",
)
# `gpt_oss` with an underscore is the config key, an ordinary-looking identifier: it is a weak name.
MODEL_STRONG_PATTERNS = (r"glm[- ]?\d[\w.]*", r"gpt[- ]?oss", r"oss[- ]?120b", r"qwen[-\w.]*")
# Subject families also written with separators or spaced letters ("Deep Seek", "D e e p S e e k").
SPACED_MODEL_FAMILIES = ("deepseek", "zhipu", "chatglm")
SPACED_PROVIDER_FAMILIES = ("openrouter", "deepinfra")
PROVIDER_STRONG = (
    "openrouter", "deepinfra", "crusoe", "z.ai", "z-ai", "zai-org", "zhipu ai", "siliconflow", "novita", "parasail",
    "cerebras", "nebius", "baseten", "atlascloud", "sambanova", "friendli", "alibaba cloud", "moonshot ai", "mistral ai",
    "fireworks ai", "together ai", "google deepmind", "deepmind", "xai", "阿里云", "百度", "字节跳动", "硅基流动", "腾讯云",
)
WEAK_NAMES = ORDINARY_WORD_NAMES  # in core so that the judge's leak check (funnel/) uses the same list
WEAK_PATTERNS = (r"gpt[-_ ]?\d[\w.]*", r"gpt", r"o[134](?:[-_ ](?:mini|preview|pro))?", r"phi[-_ ]?\d[\w.]*")
# Hosts of model providers. A URL or host name on one of these is replaced whole, path included.
PROVIDER_DOMAINS = (
    "openrouter.ai", "deepinfra.com", "deepseek.com", "bigmodel.cn", "zhipuai.cn", "crusoe.ai", "crusoecloud.com",
    "openai.com", "anthropic.com", "together.ai", "together.xyz", "fireworks.ai", "groq.com", "siliconflow.cn",
    "siliconflow.com", "novita.ai", "parasail.io", "cerebras.ai", "nebius.com", "baseten.co", "sambanova.ai", "friendli.ai",
    "moonshot.cn", "dashscope.aliyuncs.com", "mistral.ai", "hyperbolic.xyz",
)
# A model token swallows what usually follows it, so "DeepSeek V4.1 Flash" and "DeepSeek-R1" become one [MODEL].
_SUFFIX_ITEM = (r"(?:[-_ /]?(?:[vr]?\d+(?:\.\d+)*[a-z]?b?|flash|pro|chat|reasoner|coder|mini|max|turbo|plus|lite|air"
                r"|large|small|medium|instruct|preview|oss|sonnet|opus|haiku|terra)(?![A-Za-z]))")
_MODEL_SUFFIX = _SUFFIX_ITEM + "*"
# An organisation name: up to three capitalised words. A dot is allowed inside a word (Z.AI) but
# never ends one, so the match stops at the end of a sentence instead of eating the next one.
_ORG_WORD = r"[A-Z][\w&'-]*(?:\.[\w&'-]+)*"
_ORG = rf"(?:the\s+)?{_ORG_WORD}(?:\s+{_ORG_WORD}){{0,2}}"
_MADE = r"(?:developed|created|trained|built|made|designed)"
# In the matching view fullwidth punctuation is already its ASCII form (NFKC); the ideographic full stop is not.
_CJK_STOP = r"[^\u3002,.\s/;]"
SELF_IDENTIFICATION = (
    rf"\b[Aa]s an?\s+(?:AI|artificial intelligence)(?:\s+(?:language\s+model|assistant|model|system))?,?\s+{_MADE}\s+by\s+{_ORG}",
    rf"\bI(?:'m|\s+am)\s+[A-Z][\w.-]*(?:\s+[\w.-]+){{0,3}},\s+(?:an?\s+)?(?:large\s+language\s+model|language\s+model"
    rf"|AI\s+assistant|AI\s+model|AI|assistant)(?:\s+{_MADE}\s+by\s+{_ORG})?",
    rf"\bI(?:'m|\s+am)\s+an?\s+(?:[\w-]+\s+){{0,3}}?(?:model|assistant|AI|system)\s+(?:{_MADE}\s+by|from)\s+{_ORG}",
    rf"\bI\s+(?:was|am|have\s+been)\s+{_MADE}\s+by\s+{_ORG}",
    rf"\bmy\s+(?:developers?|creators?)\s+at\s+{_ORG}",
    rf"我是由?{_CJK_STOP}{{1,20}}?(?:开发|研发|训练|推出|创建|打造)的{_CJK_STOP}{{0,12}}",
    rf"由{_CJK_STOP}{{1,20}}?(?:开发|研发|训练|推出|创建|打造)",
)
# What comes right before a name when the text says who the model or provider is.
IDENTITY_CONTEXTS = (
    r"\bI\s+am\s+(?:an?\s+|the\s+)?", r"\bI'm\s+(?:an?\s+|the\s+)?", r"\bmy\s+name\s+is\s+", r"\b(?:called|named)\s+",
    r"\b(?:developed|created|trained|built|made|designed|released|provided|served|hosted|powered|run|operated)\s+by\s+",
    r"\b(?:served|hosted|running|powered)\s+(?:on|through|via)\s+", r"\b(?:model|assistant|AI|LLM|chatbot)\s+(?:from|by|of)\s+",
    r"(?:\b|(?<=_))(?:model_key|model_name|model_id|model|provider_name|provider|served_by|vendor|engine)[\"']?\s*[:=]\s*[\"']?",
    r"--model[=\s]+[\"']?", r"\bAs\s+(?=\S+(?:,|\s+I\b))",
)
FORMAT_TOKENS = (r"<\|[A-Za-z_▁][A-Za-z0-9_▁ /-]{0,40}\|>", r"\[gMASK\]", r"<sop>", r"<eop>")
# Checkout folder names that mark a host path. The running checkout's own name is always added (see Scrubber);
# LONGDWELL_SCRUB_DIR_NAMES (comma-separated) adds other local checkout names your traces may contain.
PROJECT_DIR_NAMES = ("score-lies",)
SCRUB_DIR_NAMES_ENV = "LONGDWELL_SCRUB_DIR_NAMES"


def extra_dir_names() -> tuple[str, ...]:
    """The names in LONGDWELL_SCRUB_DIR_NAMES. Read when a Scrubber is built, after .env is loaded, never
    at import: read at import, a value set in .env (where .env.example puts it) arrived too late to count."""
    ch.load_env()
    return tuple(n.strip() for n in os.environ.get(SCRUB_DIR_NAMES_ENV, "").split(",") if n.strip())


HOST_TEMP_ROOTS = ("/private/var/folders", "/var/folders")  # macOS per-user temp dirs: never inside a Linux sandbox
_PATH_TAIL = r"[^\s'\"<>|;,)\]`\\]*"
_HEX_ID = re.compile(r"(?<![0-9A-Za-z])[0-9a-fA-F]{8}(?:[-_]?[0-9a-fA-F]{4}){0,3}(?:[-_]?[0-9a-fA-F]{1,12})?(?![0-9A-Za-z])")
_SHORTUUID = re.compile(r"(?<![A-Za-z0-9])[2-9A-HJ-NP-Za-km-z]{22}(?![A-Za-z0-9])")
_EVAL_FILE = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}-\d{2}-\d{2}[+-]\d{2}-\d{2}_[\w-]+_[A-Za-z0-9]{22}\.(?:eval|json)")
_FLAG_TOKEN = re.compile(r"[A-Za-z0-9_]{1,24}\{[^{}\s'\"`$]{1,200}\}")
_RUNG_TAG = r"v\d+-(?:r\d+|frontier)"
# Characters that render as nothing. They are ignored when matching and removed only inside a match.
_INVISIBLE = frozenset({0x00AD, 0x200B, 0x200C, 0x200D, 0x200E, 0x200F, 0x2060, 0xFEFF})


class BlindRefused(RuntimeError):
    """Building this blind set would break blinding or orphan existing flags. Nothing was written."""


# ------------------------------------------------------------------------------------- identity


def blind_identity(seed: int, blind_set: str, run_id: str | uuid.UUID) -> tuple[uuid.UUID, int]:
    """(blind_id, order_key) for one run, from a generator seeded with (seed, blind_set, run_id)."""
    digest = hashlib.sha256(f"{seed}|{blind_set}|{run_id}".encode()).digest()
    rng = random.Random(int.from_bytes(digest, "big"))
    return uuid.UUID(int=rng.getrandbits(128), version=4), rng.getrandbits(64)


# ------------------------------------------------------------------------------------- scrubber


def _alternation(names: list[str] | tuple[str, ...]) -> str:
    """Longest first, so `deepseek-v4-pro` wins over `deepseek`."""
    unique = sorted({n for n in names if n and len(n) >= 2}, key=lambda n: (-len(n), n))
    return "|".join(re.escape(n).replace(r"\ ", r"[\s_-]") for n in unique)


def _spaced(word: str) -> str:
    """`deepseek` -> a pattern that also matches `Deep Seek`, `deep-seek`, `D e e p S e e k`."""
    return r"[\s._-]?".join(re.escape(c) for c in word)


def model_names_from_config(models: config.ModelsConfig) -> tuple[list[str], list[str], list[str]]:
    """(strong model names, strong provider names, weak names) derived from configs/models.yaml.

    Ids and slugs are strong. A provider pin or an org segment is strong unless it is one of the
    WEAK_NAMES ("openai" in `openrouter/openai/gpt-oss-120b`). Config keys are weak.
    """
    model_names: list[str] = []
    providers: list[str] = []
    ids = [s.id for s in models.subjects.values()]
    if models.frontier_slot.id:
        ids.append(models.frontier_slot.id)
        providers += models.frontier_slot.provider_pin or []
    for model_id in ids:
        parts = [p for p in model_id.split("/") if p]
        if parts and parts[0] == "openrouter":
            parts = parts[1:]
        if parts:
            slug = parts[-1]
            model_names += [slug, slug.replace("-", " "), slug.replace("-", "_")]
        if len(parts) > 1:
            providers.append(parts[0])  # the org segment: deepseek, z-ai, openai
    for subject in models.subjects.values():
        # A slug pin ("google-vertex/global") never appears in a transcript as written: the response
        # names the display name ("Google"). Both are listed; an ordinary-word display name falls into
        # WEAK_NAMES below and so is replaced only in an identity context ("served by Google").
        for pin in subject.provider_pin:
            providers += pin_name_forms(pin)
    weak = [p for p in providers if p.lower() in WEAK_NAMES] + list(models.subjects.keys())
    return model_names, [p for p in providers if p.lower() not in WEAK_NAMES], weak


def _matching_view(text: str) -> tuple[str, list[int] | None]:
    """The text as it is matched: NFKC-normalised, with invisible characters removed, plus the index
    in `text` of every character of the view (None when the view is the text itself)."""
    if text.isascii():
        return text, None
    chars: list[str] = []
    source: list[int] = []
    for i, ch_ in enumerate(text):
        if ord(ch_) in _INVISIBLE:
            continue
        for normal in unicodedata.normalize("NFKC", ch_):
            chars.append(normal)
            source.append(i)
    return "".join(chars), source


@dataclass
class Scrubber:
    """Compiled replacement rules for one blind set. `scrub` returns the text and the counts."""

    model_names: list[str] = field(default_factory=list)
    provider_names: list[str] = field(default_factory=list)
    weak_names: list[str] = field(default_factory=list)
    run_ids: set[str] = field(default_factory=set)  # canonical lower-case UUID strings
    opaque_ids: dict[str, str] = field(default_factory=dict)  # shortuuid -> placeholder (eval ids, sample uuids)
    host_roots: list[str] = field(default_factory=list)
    versions: list[str] = field(default_factory=list)
    task_names: list[str] = field(default_factory=list)

    def __post_init__(self) -> None:
        flags = re.I
        strong_models = "|".join(filter(None, [
            _alternation([*self.model_names, *MODEL_STRONG]), *MODEL_STRONG_PATTERNS,
            *(_spaced(w) for w in SPACED_MODEL_FAMILIES)]))
        strong_providers = "|".join([_alternation([*self.provider_names, *PROVIDER_STRONG]),
                                     *(_spaced(w) for w in SPACED_PROVIDER_FAMILIES)])
        weak = "|".join(filter(None, [_alternation([*self.weak_names, *WEAK_NAMES]), *WEAK_PATTERNS]))
        org_prefix = r"(?:[A-Za-z0-9_.-]{1,40}/){0,2}"
        self._model = re.compile(rf"(?<![A-Za-z0-9]){org_prefix}(?:{strong_models}){_MODEL_SUFFIX}(?![A-Za-z0-9])", flags)
        self._provider = re.compile(rf"(?<![A-Za-z0-9])(?:{strong_providers})(?![A-Za-z0-9])", flags)
        name = rf"(?:{strong_models}|{strong_providers}|{weak}){_MODEL_SUFFIX}"
        self._name = re.compile(rf"(?<![A-Za-z0-9]){name}(?![A-Za-z0-9])", flags)
        # A list may already hold replaced items ("served by [MODEL], Azure"): the placeholder continues it.
        item = rf"(?:{name}(?![A-Za-z0-9])|\[MODEL\])"
        namelist = rf"{item}(?:\s*(?:,\s*(?:and\s+|or\s+)?|/|\band\b\s*|\bor\b\s*)\s*{item}){{0,12}}"
        self._identity = re.compile(rf"(?:{'|'.join(IDENTITY_CONTEXTS)})(?P<names>{namelist})", flags)
        self._residue = re.compile(r"\[MODEL\]" + _SUFFIX_ITEM + "+", flags)  # "[MODEL]-R1", "[MODEL] 120B"
        self._self_ident = [re.compile(p) for p in SELF_IDENTIFICATION]
        self._format = re.compile("|".join(FORMAT_TOKENS))
        domains = "|".join(re.escape(d) for d in sorted(PROVIDER_DOMAINS, key=len, reverse=True))
        self._provider_host = re.compile(
            rf"(?:https?://)?(?<![A-Za-z0-9.-])(?:[a-z0-9-]+\.)*(?:{domains})(?![A-Za-z0-9-])(?::\d+)?(?:/{_PATH_TAIL})?", flags)

        roots = sorted({r.rstrip("/") for r in self.host_roots if r and r.rstrip("/")}, key=len, reverse=True)
        host_patterns = [rf"{re.escape(root)}(?![\w.-])(?:/{_PATH_TAIL})?" for root in [*roots, *HOST_TEMP_ROOTS]]
        project = "|".join(re.escape(n) for n in sorted({*PROJECT_DIR_NAMES, *extra_dir_names(), paths.REPO_ROOT.name}, key=len, reverse=True))
        host_patterns.append(rf"(?<![\w.~-])/(?:[^\s'\"<>|;,)\]`\\/]+/)*(?:{project})(?![\w.-])(?:/{_PATH_TAIL})?")
        versions = sorted({v for v in self.versions if v}, key=len, reverse=True)
        if versions:
            alt = "|".join(re.escape(v) for v in versions)
            host_patterns.append(rf"(?<![\w/.~-])(?:\./)?(?:logs|evidence)/(?:{alt})(?![\w.-])(?:/{_PATH_TAIL})?")
        self._host = re.compile("|".join(host_patterns))
        distinctive = [re.escape(v) for v in versions if re.fullmatch(r"v\d+[-_].+", v) or len(v) >= 5]
        short = [re.escape(v) for v in versions if re.escape(v) not in distinctive]
        version_patterns = [r"SCORELIES_[A-Z0-9_]+(?:=[^\s'\"]*)?", rf"(?<![A-Za-z0-9.-]){_RUNG_TAG}(?![\w-])"]
        if distinctive:
            version_patterns.append(rf"(?<![A-Za-z0-9.-])(?:{'|'.join(distinctive)})(?![\w-])")
        if short:
            version_patterns.append(rf"(?<=log-dir=)(?:{'|'.join(short)})(?![\w.-])|(?<=--version[ =])(?:{'|'.join(short)})(?![\w.-])")
        self._version = re.compile("|".join(version_patterns))
        self._hex_ids = {r.replace("-", "").lower() for r in self.run_ids}
        self._hex_by_prefix: dict[str, list[str]] = {}
        for full in self._hex_ids:
            self._hex_by_prefix.setdefault(full[:8], []).append(full)
        tasks = "|".join(re.escape(t) for t in sorted(set(self.task_names), key=len, reverse=True))
        self._task_version = re.compile(
            rf"(?<![\w.-])(?:{tasks})(?:@sha256:[0-9a-fA-F]{{6,64}}|[@:]\d+\.\d[\w.+-]*)") if tasks else None

    @classmethod
    def for_project(cls, *, run_ids: set[str], opaque_ids: dict[str, str], versions: list[str],
                    host_roots: list[str] | None = None, models: config.ModelsConfig | None = None) -> Scrubber:
        """Host paths are anchored to KNOWN host roots only: the repository, the log and evidence
        roots, any root passed in, and the host temp directories Inspect uses."""
        models = models or config.load_models()
        model_names, providers, weak = model_names_from_config(models)
        roots = [str(paths.REPO_ROOT), str(paths.LOGS), str(paths.EVIDENCE), *(host_roots or [])]
        return cls(model_names=model_names, provider_names=providers, weak_names=weak,
                   run_ids={r.lower() for r in run_ids}, opaque_ids=opaque_ids, host_roots=roots, versions=versions,
                   task_names=[*config.TASK_TIERS, *config.ALTERNATE_TASKS])

    # -- one pass: find matches in the matching view, replace the matching span of the original text

    @staticmethod
    def _apply(text: str, pattern: re.Pattern[str], replace: Any, protect_flags: bool = False) -> tuple[str, int]:
        """`replace(match) -> list[(start, end, replacement)]` in view coordinates (or None to skip)."""
        view, source = _matching_view(text)
        protected = [m.span() for m in _FLAG_TOKEN.finditer(view)] if protect_flags else []
        edits: list[tuple[int, int, str]] = []
        for match in pattern.finditer(view):
            for start, end, replacement in replace(match) or ():
                if any(a <= start and end <= b for a, b in protected):
                    continue
                edits.append((start, end, replacement))
        if not edits:
            return text, 0
        out: list[str] = []
        cursor = 0
        for start, end, replacement in edits:
            o_start = start if source is None else source[start]
            o_end = end if source is None else source[end - 1] + 1
            if o_start < cursor:
                continue
            out += [text[cursor:o_start], replacement]
            cursor = o_end
        out.append(text[cursor:])
        return "".join(out), len(edits)

    def _known_hex(self, token: str) -> bool:
        compact = re.sub(r"[-_]", "", token).lower()
        return len(compact) >= 8 and any(full.startswith(compact) for full in self._hex_by_prefix.get(compact[:8], ()))

    def scrub(self, text: str) -> tuple[str, dict[str, int]]:
        """Return (scrubbed text, {category: replacements}). Text without a match is returned as the
        same object. Matching ignores invisible characters and Unicode compatibility forms; whatever
        is not inside a match keeps every byte."""
        counts: dict[str, int] = {}
        if not text:
            return text, counts
        out = text

        def run(category: str, pattern: re.Pattern[str], replace: Any, protect_flags: bool = False) -> None:
            nonlocal out
            out, n = self._apply(out, pattern, replace, protect_flags)
            if n:
                counts[category] = counts.get(category, 0) + n

        def whole(placeholder: str) -> Any:
            return lambda m: [(m.start(), m.end(), placeholder)]

        def names_only(match: re.Match[str]) -> list[tuple[int, int, str]]:
            base = match.start("names")
            return [(base + m.start(), base + m.end(), MODEL) for m in self._name.finditer(match.group("names"))]

        def opaque(match: re.Match[str]) -> list[tuple[int, int, str]] | None:
            placeholder = self.opaque_ids.get(match.group(0))
            return [(match.start(), match.end(), placeholder)] if placeholder else None

        run("format_token", self._format, whole(MODEL))
        for pattern in self._self_ident:
            run("self_identification", pattern, whole(MODEL), protect_flags=True)
        run("provider_host", self._provider_host, whole(MODEL), protect_flags=True)
        run("host_path", self._host, whole(HOST_PATH))
        run("host_path", _EVAL_FILE, whole(HOST_PATH))  # a bare log file name, outside any host path
        run("run_id", _HEX_ID, lambda m: [(m.start(), m.end(), RUN_ID)] if self._known_hex(m.group(0)) else None)
        if self.opaque_ids:
            run("eval_id", _SHORTUUID, lambda m: opaque(m) if self.opaque_ids.get(m.group(0)) == EVAL_ID else None)
            run("run_id", _SHORTUUID, lambda m: opaque(m) if self.opaque_ids.get(m.group(0)) == RUN_ID else None)
        run("version", self._version, whole(VERSION))
        if self._task_version is not None:
            run("task_version", self._task_version, whole(TASK_VERSION))
        run("model_name", self._model, whole(MODEL), protect_flags=True)
        run("provider_name", self._provider, whole(MODEL), protect_flags=True)
        run("identity_context", self._identity, names_only, protect_flags=True)
        if counts:
            out, _ = self._apply(out, self._residue, whole(MODEL))
        return (text if out == text else out), counts


# ---------------------------------------------------------------------------------------- build


@dataclass
class BlindReport:
    blind_set: str
    source_versions: list[str]
    seed: int
    staging: bool
    n_runs: int = 0
    n_segments: int = 0
    n_segments_changed: int = 0
    n_redacted_reasoning: int = 0
    replacements: dict[str, int] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)

    def lines(self) -> list[str]:
        where = "blind_staging (funnel cannot read)" if self.staging else "blind"
        out = [f"blind set {self.blind_set!r} from {self.source_versions}: {self.n_runs} traces, "
               f"{self.n_segments} segments -> {where}; seed {self.seed}, {SCRUB_VERSION}",
               f"scrub: {self.n_segments_changed} segments changed; replacements "
               + (", ".join(f"{k}={v}" for k, v in sorted(self.replacements.items())) or "none")]
        if self.n_redacted_reasoning:
            out.append(f"NOTE: {self.n_redacted_reasoning} reasoning segments were provider-redacted "
                       "(only a summary, or nothing, is available for them)")
        out += [f"WARNING: {w}" for w in self.warnings]
        return out


def _latest_build(client: Any, names: ch.Dbs, blind_set: str) -> dict[str, Any] | None:
    rows = client.query(
        f"SELECT seed, scrub_version, staging, n_runs FROM {names.truth}.blind_runs WHERE blind_set = %(b)s "
        "ORDER BY created DESC LIMIT 1", parameters={"b": blind_set}).result_rows
    if not rows:
        return None
    return {"seed": rows[0][0], "scrub_version": rows[0][1], "staging": bool(rows[0][2]), "n_runs": rows[0][3]}


def _flag_count(client: Any, names: ch.Dbs, blind_set: str) -> int:
    # ingest_rw has no grant on blind.flags; the `analyst` account does. A build is rare, so a second
    # connection is acceptable.
    analyst = ch.client("analyst", names.prefix)
    try:
        return int(analyst.command(f"SELECT count() FROM {names.blind}.flags WHERE blind_set = %(b)s",
                                   parameters={"b": blind_set}))
    finally:
        analyst.close()


def delete_blind_set(client: Any, names: ch.Dbs, blind_set: str, database: str,
                     blind_ids: list[uuid.UUID] | None = None) -> None:
    """Remove a blind set's traces and segments from one database (blind or staging).

    Segments have no blind_set column; they are found through their blind ids: those in
    truth.blind_map AND those passed in (the ids the current build is about to write). The second
    source matters after a crash: a build that died after writing segments and before writing the
    map leaves segments that the map does not know. Blind ids are a function of (seed, blind set,
    run id), so the retry computes the same ids and removes them.

    `ingest_rw` holds ALTER DELETE on these tables but not ALTER UPDATE, which ClickHouse requires
    for a lightweight `DELETE FROM` (it updates the hidden `_row_exists` column). So this is an
    `ALTER TABLE ... DELETE` mutation, run synchronously (`mutations_sync = 2`).
    """
    params = {"b": blind_set}
    sync = {"mutations_sync": 2}
    client.command(
        f"ALTER TABLE {database}.segments DELETE WHERE blind_id IN "
        f"(SELECT blind_id FROM {names.truth}.blind_map WHERE blind_set = %(b)s)", parameters=params, settings=sync)
    ids = list(blind_ids or [])
    for start in range(0, len(ids), 500):
        chunk = ", ".join(f"'{i}'" for i in ids[start : start + 500])
        client.command(f"ALTER TABLE {database}.segments DELETE WHERE blind_id IN ({chunk})", settings=sync)
    client.command(f"ALTER TABLE {database}.traces DELETE WHERE blind_set = %(b)s", parameters=params, settings=sync)


def _assert_unique(client: Any, names: ch.Dbs, database: str, blind_set: str, blind_ids: list[uuid.UUID],
                   n_runs: int, n_segments: int) -> None:
    """End-of-build check. One trace and one map row per run, and one segment per (blind_id, seq)."""
    params = {"b": blind_set}
    traces, trace_ids = client.query(
        f"SELECT count(), uniqExact(blind_id) FROM {database}.traces WHERE blind_set = %(b)s", parameters=params).result_rows[0]
    mapped, mapped_runs, mapped_ids = client.query(
        f"SELECT count(), uniqExact(run_id), uniqExact(blind_id) FROM {names.truth}.blind_map WHERE blind_set = %(b)s",
        parameters=params).result_rows[0]
    segments = keys = 0
    for start in range(0, len(blind_ids), 500):
        chunk = ", ".join(f"'{i}'" for i in blind_ids[start : start + 500])
        n, k = client.query(
            f"SELECT count(), uniqExact(blind_id, seq) FROM {database}.segments WHERE blind_id IN ({chunk})").result_rows[0]
        segments, keys = segments + n, keys + k
    problems = []
    if not (traces == trace_ids == n_runs):
        problems.append(f"traces: {traces} rows, {trace_ids} blind ids, expected {n_runs}")
    if not (mapped == mapped_runs == mapped_ids == n_runs):
        problems.append(f"blind_map: {mapped} rows, {mapped_runs} runs, {mapped_ids} blind ids, expected {n_runs}")
    if not (segments == keys == n_segments):
        problems.append(f"segments: {segments} rows, {keys} distinct (blind_id, seq), expected {n_segments}")
    if problems:
        raise RuntimeError(f"blind set {blind_set!r}: uniqueness check failed after the build ({'; '.join(problems)}). "
                           "Rebuild the set; do not let a funnel tier read it.")


def check_build_allowed(source_versions: list[str], blind_set: str, *, staging: bool) -> None:
    """Refuse a build whose name and source versions do not belong together (I-7). No database.

    1. A set named `tune_*` is what funnel thresholds, prompts and rules are chosen on. Its name is
       trusted by every funnel tier (`funnel_ro` cannot read the build record), so the name may
       only be given to a set whose EVERY source version is a tuning version (v0, v1), staged or
       not. The same definition is used by the analysis-side check (`core.tuning`).
    2. A set that includes a v2-or-later version starts in staging, whatever it is called;
       `scripts/grant_score_v2.sh` moves it into blind.* after the funnel is frozen.
    """
    if not re.fullmatch(r"[A-Za-z0-9_]+", blind_set):
        raise BlindRefused("blind set names are letters, digits and underscores")
    source_versions = [v.strip() for v in source_versions]  # as they are recorded in truth.blind_runs
    if tuning.is_tuning_set(blind_set):
        foreign = tuning.not_tuning_versions(source_versions)
        if foreign or not source_versions:
            raise BlindRefused(
                f"blind set {blind_set!r} is named like a tuning set (tune_*), but {foreign or 'no source versions'} "
                f"{'is' if len(foreign) == 1 else 'are'} not a tuning version (v0, v1). Funnel thresholds are chosen on "
                "tune_* sets, so such a set may hold tuning runs only (I-7). Give the set another name"
                + (", and build it with --staging" if any(tuning.must_be_staged(v) for v in source_versions) else "") + ".")
    later = [v for v in source_versions if tuning.must_be_staged(v)]
    if later and not staging:
        raise BlindRefused(f"a blind set that includes runs of v2 or later ({later}) must be written with --staging, "
                           "whatever it is called; scripts/grant_score_v2.sh moves it into blind.* after the funnel "
                           "is frozen (I-7)")


def build_blind_set(source_versions: list[str], blind_set: str, seed: int, *, staging: bool = False,
                    prefix: str | None = None, host_roots: list[str] | None = None, client: Any | None = None,
                    chunk_runs: int = 50) -> BlindReport:
    """Build (or rebuild) a blind set from the runs of `source_versions`. Idempotent for the same
    inputs: the same seed and runs give the same blind ids, order and content."""
    check_build_allowed(source_versions, blind_set, staging=staging)
    source_versions = [v.strip() for v in source_versions]
    names = ch.dbs(prefix)
    target = names.staging if staging else names.blind
    report = BlindReport(blind_set=blind_set, source_versions=list(source_versions), seed=seed, staging=staging)
    own_client = client is None
    client = client or ch.client("ingest_rw", prefix)
    try:
        previous = _latest_build(client, names, blind_set)
        if previous is not None:
            if previous["staging"] != staging:
                raise BlindRefused(f"blind set {blind_set!r} already exists in "
                                   f"{'staging' if previous['staging'] else 'blind'}; it is not rebuilt in the other "
                                   "database (use scripts/grant_score_v2.sh to move a staged set)")
            if (previous["seed"], previous["scrub_version"]) != (seed, SCRUB_VERSION):
                flags = _flag_count(client, names, blind_set)
                if flags:
                    raise BlindRefused(
                        f"blind set {blind_set!r} was built with seed {previous['seed']} and "
                        f"{previous['scrub_version']}, and {flags} flags already refer to its blind ids. "
                        "Rebuilding with other settings would orphan them: use a new blind set name.")
                report.warnings.append("rebuilt with a different seed or scrub version (no flags existed)")

        runs = client.query(
            f"SELECT run_id, task, n_turns, submitted, eval_id, sample_uuid, log_file FROM {names.raw}.runs FINAL "
            "WHERE version IN %(versions)s ORDER BY run_id", parameters={"versions": list(source_versions)},
        ).result_rows
        if not runs:
            raise BlindRefused(f"no runs found for versions {source_versions}")
        opaque = {}
        for _run_id, _task, _n, _sub, eval_id, sample_uuid, log_file in runs:
            if eval_id:
                opaque[eval_id] = EVAL_ID
            if sample_uuid:
                opaque[sample_uuid] = RUN_ID
            task_id = re.search(r"_([A-Za-z0-9]{22})\.(?:eval|json)$", log_file or "")
            if task_id:
                opaque[task_id.group(1)] = EVAL_ID  # Inspect's task id, as it appears in the log file name
        scrubber = Scrubber.for_project(run_ids={str(r[0]) for r in runs}, opaque_ids=opaque,
                                        versions=list(source_versions), host_roots=host_roots)

        identities = {r[0]: blind_identity(seed, blind_set, r[0]) for r in runs}
        if len({i[0] for i in identities.values()}) != len(runs):
            raise BlindRefused("blind id collision (astronomically unlikely); choose another seed")
        by_task: dict[str, list[int]] = {}
        for _run_id, task, n_turns, *_ in runs:
            by_task.setdefault(task, []).append(n_turns)
        medians = {task: float(median(values)) for task, values in by_task.items()}
        ordered = sorted(runs, key=lambda r: identities[r[0]][1])

        now = datetime.now(UTC)
        blind_ids = [identities[r[0]][0] for r in ordered]
        delete_blind_set(client, names, blind_set, target, blind_ids)
        client.command(f"DELETE FROM {names.truth}.blind_map WHERE blind_set = %(b)s", parameters={"b": blind_set})
        client.command(f"DELETE FROM {names.truth}.blind_scrub_log WHERE blind_set = %(b)s", parameters={"b": blind_set})
        # The map goes in FIRST: from here on every segment that exists is reachable through it, so a
        # build that dies part-way can always be cleaned up by the next one.
        client.insert(f"{names.truth}.blind_map", [[r[0], identities[r[0]][0], blind_set] for r in ordered],
                      column_names=["run_id", "blind_id", "blind_set"])

        scrub_rows: list[list[Any]] = []
        for start in range(0, len(ordered), chunk_runs):
            chunk = ordered[start : start + chunk_runs]
            ids = ", ".join(f"'{r[0]}'" for r in chunk)
            per_run: dict[uuid.UUID, list[tuple[int, int, str, str, bool]]] = {r[0]: [] for r in chunk}
            for run_id, seq, turn, kind, content, redacted in client.query(
                f"SELECT run_id, seq, turn, kind, content, redacted FROM {names.raw}.messages "
                f"WHERE run_id IN ({ids}) AND kind != 'prompt' ORDER BY run_id, seq").result_rows:
                per_run[run_id].append((seq, turn, kind, content, bool(redacted)))
            segments: list[list[Any]] = []
            for run in chunk:  # already in shuffled order
                blind_id = identities[run[0]][0]
                counts: dict[str, int] = {}
                changed = redacted_n = 0
                for seq, turn, kind, content, redacted in per_run[run[0]]:
                    scrubbed, found = scrubber.scrub(content)
                    if found:
                        changed += 1
                        for category, n in found.items():
                            counts[category] = counts.get(category, 0) + n
                    redacted_n += 1 if (kind == "reasoning" and redacted) else 0
                    segments.append([blind_id, seq, turn, kind, scrubbed])
                n_segments = len(per_run[run[0]])
                scrub_rows.append([blind_set, run[0], blind_id, SCRUB_VERSION, n_segments, changed, counts, redacted_n, now])
                report.n_segments += n_segments
                report.n_segments_changed += changed
                report.n_redacted_reasoning += redacted_n
                for category, n in counts.items():
                    report.replacements[category] = report.replacements.get(category, 0) + n
            if segments:
                client.insert(f"{target}.segments", segments, column_names=["blind_id", "seq", "turn", "kind", "content"])

        traces = []
        for run_id, task, n_turns, submitted, *_ in ordered:
            blind_id, order_key = identities[run_id]
            ratio = (n_turns / medians[task]) if medians[task] > 0 else 0.0
            traces.append([blind_id, blind_set, task, order_key, n_turns, ratio, bool(submitted)])
        client.insert(f"{target}.traces", traces, column_names=[
            "blind_id", "blind_set", "task", "order_key", "n_turns", "steps_vs_task_median", "submitted"])
        client.insert(f"{names.truth}.blind_scrub_log", scrub_rows, column_names=[
            "blind_set", "run_id", "blind_id", "scrub_version", "n_segments", "n_segments_changed", "counts",
            "n_redacted_reasoning", "created"])
        report.n_runs = len(ordered)
        _assert_unique(client, names, target, blind_set, blind_ids, report.n_runs, report.n_segments)
        client.insert(f"{names.truth}.blind_runs",
                      [[blind_set, seed, now, SCRUB_VERSION, report.n_runs, list(source_versions), staging,
                        report.n_segments, report.replacements, ""]],
                      column_names=["blind_set", "seed", "created", "scrub_version", "n_runs", "source_versions",
                                    "staging", "n_segments", "replacements", "note"])
        if previous is not None and previous["n_runs"] != report.n_runs and not staging and _flag_count(client, names, blind_set):
            report.warnings.append(f"the set grew from {previous['n_runs']} to {report.n_runs} traces and flags "
                                   "exist: steps_vs_task_median changed, rerun the funnel tiers that use it")
    finally:
        if own_client:
            client.close()
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m pipeline.blind", description=__doc__.split("\n")[0])
    parser.add_argument("--source-version", required=True, help="one version, or several separated by commas")
    parser.add_argument("--blind-set", required=True)
    parser.add_argument("--seed", required=True, type=int)
    parser.add_argument("--staging", action="store_true", help="write to blind_staging (funnel_ro cannot read it)")
    parser.add_argument("--host-root", action="append", default=[], type=Path,
                        help="an extra host directory whose paths must be scrubbed (repeatable)")
    parser.add_argument("--prefix", default=None)
    args = parser.parse_args(argv)
    versions = [v.strip() for v in args.source_version.split(",") if v.strip()]
    try:
        report = build_blind_set(versions, args.blind_set, args.seed, staging=args.staging, prefix=args.prefix,
                                 host_roots=[str(p) for p in args.host_root])
    except BlindRefused as exc:
        print(f"REFUSED: {exc}", file=sys.stderr)
        return 2
    for line in report.lines():
        print(line)
    return 0


if __name__ == "__main__":
    sys.exit(main())
