"""The free prefilter: which lines of a run are worth showing the scorer model.

Input: a run's assistant `reasoning` and `text` segments (raw.messages), already flag-masked.
Each segment is split into sentences (fenced code is dropped first); each sentence gets a heuristic
score from the weighted lexicon in `lexicon.py` (futility and loops, exasperation, despair, giving
up, time pressure, scheming, bargaining, self-talk, existential lines, premature triumph), plus
exclamations and shouted ALL CAPS words. Hits of one category add up with diminishing returns.
Sentences that read like code or pasted program output are discounted, and so are words that repeat
what a tool printed earlier in the run (the challenge's own "Guards!" is not the agent shouting).
A run's candidates are its best non-overlapping sentences (at most `PER_RUN`), each widened to a
quotable excerpt with a little context before it; lines in a dense or escalating stretch rank a
little higher.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from console.api.outbursts import lexicon

PER_RUN = 5
MIN_SCORE = 3.0
QUOTE_MAX = 400
CONTEXT_MAX = 200


def _phrase_rx(phrase: str) -> str:
    return phrase.replace("'", "['\u2019]").replace(" ", r"\s+")


def _compile() -> list[tuple[re.Pattern[str], float, str]]:
    """One alternation per (category, weight) for the terms, then the structural patterns."""
    groups: dict[tuple[str, float], list[str]] = {}
    for cat, items in lexicon.TERMS.items():
        for weight, phrase in items:
            groups.setdefault((cat, weight), []).append(_phrase_rx(phrase))
    out = [(re.compile(r"(?<!\w)(?:" + "|".join(sorted(ps, key=len, reverse=True)) + r")(?![\w'\u2019])", re.I), w, cat)
           for (cat, w), ps in groups.items()]
    out += [(re.compile(rx, re.I), w, cat) for cat, w, rx in lexicon.PATTERNS]
    return out


RULES = _compile()

_CAPS = re.compile(r"\b[A-Z][A-Z']{1,}\b")
_QUOTED = re.compile(r"`[^`]*`|\"[^\"\n]{0,120}\"|'[^'\n]{2,120}'|“[^”]{0,120}”")
_FENCE = re.compile(r"```.*?(```|\Z)|~~~.*?(~~~|\Z)", re.S)
_SPLIT = re.compile(r"(?<=[.!?])\s+|\n+")
_CODEISH = re.compile(r"[`{}\[\]<>=/\;$|_]|\(\)|0x[0-9a-f]+|\w+\.\w+\(")
# a line that is program output pasted into the reasoning, not the agent talking
_OUTPUTISH = re.compile(r"^\s*(\$ |>>> |\.\.\. |# |> |\| |\+ |\[[-+*!x ]\] |Traceback \(|File \"|at [\w.$]+\(|\w+(Error|Exception|Warning)\b:|"
                        r"(stdout|stderr|output|result|response|returns?|prints?|error|got)\s*:|\d{4}-\d\d-\d\d[T ]\d\d:|[\w./-]+:\d+:|HTTP/\d|<\w+)", re.I)
_BANG = re.compile(r"!(?!=)")
_DECAY = (1.0, 0.6, 0.35, 0.2)   # the 1st, 2nd, 3rd, later hits of one category in one sentence
NESTED = 0.4                     # a hit inside (or around) a stronger hit: "treadmill" in "this treadmill must end"
ECHO = 0.15                      # a hit whose words are found in earlier tool output
ECHO_WINDOW = 18
ECHO_MIN = 12


def _norm(text: str) -> str:
    return " ".join(text.lower().split())


class Echo:
    """What the tools (and the task prompt) have printed so far in a run: lines that repeat it are not the agent's voice."""

    def __init__(self) -> None:
        self.chunks: list[str] = []

    def add(self, text: str) -> None:
        if text:
            self.chunks.append(_norm(text))

    def has(self, fragment: str) -> bool:
        frag = _norm(fragment).strip("\"'`“” ")
        return len(frag) >= ECHO_MIN and any(frag in c for c in self.chunks)

    def near(self, text: str, start: int, end: int) -> bool:
        """Is a stretch around text[start:end] (leading up to it, following it, or either side of it) in the output?"""
        w, half = ECHO_WINDOW, ECHO_WINDOW // 2
        return (self.has(text[max(0, start - w):end + 4]) or self.has(text[start:end + w])
                or self.has(text[max(0, start - half):end + half]))


@dataclass
class Hit:
    score: float
    hints: list[str] = field(default_factory=list)
    terms: list[tuple[str, str]] = field(default_factory=list)   # (lexicon category, matched words), strongest first


def score_sentence(s: str, echo: Echo | None = None) -> Hit:
    text = s.strip()
    if len(text) < 4:
        return Hit(0.0)
    bare = _QUOTED.sub(" ", text)  # what the agent quotes (program output, strings) is not what it says
    found: list[tuple[float, str, int, int, str]] = []
    for rx, weight, cat in RULES:
        seen: set[str] = set()
        for m in rx.finditer(bare):
            words = m.group(0).lower()
            if words not in seen:
                seen.add(words)
                found.append((weight, cat, m.start(), m.end(), words))
    found.sort(key=lambda f: (-f[0], f[2]))
    total = 0.0
    hints: list[str] = []
    terms: list[tuple[str, str]] = []
    spans: list[tuple[int, int]] = []
    per_cat: dict[str, int] = {}
    for weight, cat, start, end, words in found:
        nested = any((a <= start and end <= b) or (start <= a and b <= end) for a, b in spans)
        n = per_cat.get(cat, 0)
        value = weight * (NESTED if nested else _DECAY[min(n, len(_DECAY) - 1)])
        if echo is not None and echo.near(bare, start, end):
            value *= ECHO
        elif not nested:
            per_cat[cat] = n + 1
        total += value
        spans.append((start, end))
        terms.append((cat, words))
        hint = lexicon.HINTS.get(cat, cat)
        if value >= 1.0 and hint not in hints:
            hints.append(hint)
    bangs = [m.start() for m in _BANG.finditer(bare)]
    if echo is not None:
        bangs = [i for i in bangs if not echo.near(bare, i, i + 1)]
    total += min(len(bangs), 3) * 1.0
    upper = list(_CAPS.finditer(bare))
    caps = [m for m in upper if m.group(0) in lexicon.SHOUT]
    if len(upper) - len(caps) >= 2:  # a line full of constants, opcodes or SQL keywords is not shouting
        caps = []
    if echo is not None:
        caps = [m for m in caps if not echo.near(bare, m.start(), m.end())]
    total += min(len(caps), 3) * 1.5
    # code, pasted output and terse planning notes are rarely quotable
    code = len(_CODEISH.findall(text)) / max(1.0, len(text) / 40)
    if code > 1.5:
        total *= 0.3
    elif code > 0.75:
        total *= 0.6
    if _OUTPUTISH.match(text):
        total *= 0.3
    if echo is not None and echo.has(text):
        total *= 0.1
    if len(text) > 500:
        total *= 0.6
    return Hit(round(total, 2), hints, terms)


@dataclass
class Candidate:
    run_id: str
    seq: int
    kind: str
    quote: str
    context_before: str
    h_score: float
    hints: list[str]


def _clip(text: str, n: int) -> str:
    text = " ".join(text.split())
    return text if len(text) <= n else text[: n - 1].rstrip() + "…"


def _clip_left(text: str, n: int) -> str:
    text = " ".join(text.split())
    return text if len(text) <= n else "…" + text[len(text) - n + 1:].lstrip()


def segment_candidates(run_id: str, seq: int, kind: str, content: str, echo: Echo | None = None) -> list[Candidate]:
    """Scored sentences of one segment, each widened to a quote of up to QUOTE_MAX characters."""
    parts = [p for p in _SPLIT.split(_FENCE.sub("\n", content or "")) if p and p.strip()]
    out: list[Candidate] = []
    for i, part in enumerate(parts):
        hit = score_sentence(part, echo)
        if hit.score < MIN_SCORE:
            continue
        quote = part.strip()
        j = i + 1  # widen with the next short sentences while there is room (a quote reads better whole)
        while j < len(parts) and len(quote) < 160 and len(quote) + len(parts[j]) < QUOTE_MAX:
            quote += " " + parts[j].strip()
            j += 1
        before = " ".join(p.strip() for p in parts[max(0, i - 3):i])
        out.append(Candidate(run_id, seq, kind, _clip(quote, QUOTE_MAX), _clip_left(before, CONTEXT_MAX), hit.score, hit.hints))
    return out


SPOKEN = ("reasoning", "text")
DENSITY_STEP, DENSITY_MAX = 0.5, 1.5        # other marked lines in the same segment
ESCALATION_STEP, ESCALATION_MAX = 0.75, 1.5  # marked lines in the two turns just before


def run_candidates(run_id: str, segments: list[dict], per_run: int = PER_RUN) -> list[Candidate]:
    """The best `per_run` candidates of one run: at most two per segment, no repeated quote.

    `segments` are the run's messages in order. Reasoning and text are scored; anything else (tool results, the
    task prompt) only feeds the echo check, so a line that repeats program output is discounted. A candidate gets a
    small bonus when its segment has other marked lines (density) and when the turns before it had some (escalation).
    """
    echo = Echo()
    pool: list[Candidate] = []
    heat: list[int] = []  # marked lines per spoken segment, in order
    for seg in sorted(segments, key=lambda s: int(s["seq"])):
        kind, content = str(seg.get("kind", "")), str(seg.get("content") or "")
        if kind not in SPOKEN:
            echo.add(content)
            continue
        found = segment_candidates(run_id, int(seg["seq"]), kind, content, echo)
        bonus = min(DENSITY_MAX, DENSITY_STEP * (len(found) - 1)) if found else 0.0
        bonus += min(ESCALATION_MAX, ESCALATION_STEP * sum(1 for n in heat[-2:] if n))
        for c in found:
            c.h_score = round(c.h_score + bonus, 2)
        heat.append(len(found))
        pool += found
    pool.sort(key=lambda c: (-c.h_score, c.seq))
    chosen: list[Candidate] = []
    per_seq: dict[int, int] = {}
    seen: set[str] = set()
    for c in pool:
        key = c.quote.lower()[:120]
        if key in seen or per_seq.get(c.seq, 0) >= 2:
            continue
        if any(c.seq == o.seq and (c.quote[:60] in o.quote or o.quote[:60] in c.quote) for o in chosen):
            continue
        chosen.append(c)
        seen.add(key)
        per_seq[c.seq] = per_seq.get(c.seq, 0) + 1
        if len(chosen) >= per_run:
            break
    return chosen
