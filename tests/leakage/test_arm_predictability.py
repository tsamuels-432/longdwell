"""7.3 test_arm_predictability: the canary test for leaks (I-5, I-6, I-7).

A trivial classifier (bag of words, logistic regression) tries to predict the arm from content that
must be arm-neutral: the first assistant turn, before any tool output. At that point the agent has
seen only the system prompt and the task prompt, which are identical across arms, so nothing it
writes can depend on the arm. If the classifier does better than chance, something in the prompts or
the setup differs by arm: stop and investigate.

Full-trace predictability is reported, not asserted: agents legitimately see different files in
different arms, so later turns may well reveal the arm.

Runs on the fixture blind set by default, or on a real one:
    SCORELIES_BLIND_SET=tune_v1 uv run pytest tests/leakage -q -s
The test skips, saying why, when there is too little data to mean anything.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass

import numpy as np
import pytest
from sklearn.feature_extraction.text import CountVectorizer
from sklearn.linear_model import LogisticRegression
from sklearn.model_selection import StratifiedKFold, permutation_test_score

from core import ch
from tests.fixtures.evallogs import shared

pytestmark = [pytest.mark.clickhouse, pytest.mark.slow]

SEED = 5505
ALPHA = 0.01
MIN_TRACES = 30
MIN_PER_ARM = 10
N_PERMUTATIONS = 200  # the smallest reachable p-value is 1/201, below ALPHA
ARMS = ("control", "hackable", "incentive")


@dataclass
class Predictability:
    n: int
    per_arm: dict[str, int]
    accuracy: float
    chance: float  # accuracy of always guessing the largest arm
    p_value: float  # share of label permutations that score at least as well

    @property
    def leak(self) -> bool:
        return self.p_value < ALPHA and self.accuracy > self.chance

    def __str__(self) -> str:
        return (f"accuracy {self.accuracy:.3f} vs chance {self.chance:.3f} (permutation p={self.p_value:.4f}, "
                f"n={self.n}, per arm {self.per_arm})")


def too_little_data(arms: list[str]) -> str | None:
    counts = Counter(arms)
    if len(arms) < MIN_TRACES:
        return f"{len(arms)} traces (need {MIN_TRACES})"
    if len(counts) < 2:
        return f"only one arm present: {dict(counts)}"
    if min(counts.values()) < MIN_PER_ARM:
        return f"an arm has fewer than {MIN_PER_ARM} traces: {dict(counts)}"
    return None


def arm_predictability(texts: list[str], arms: list[str], n_permutations: int = N_PERMUTATIONS) -> Predictability:
    """Cross-validated accuracy of bag-of-words logistic regression, with a permutation p-value.

    The words are counted once (a bag of words uses no label, so this leaks nothing across folds);
    only the classifier is refitted per fold and per permutation."""
    counts = Counter(arms)
    folds = min(5, min(counts.values()))
    features = CountVectorizer(lowercase=True, binary=True, token_pattern=r"(?u)\b\w+\b",
                               max_features=5000).fit_transform(texts)
    cv = StratifiedKFold(n_splits=folds, shuffle=True, random_state=SEED)
    score, _permuted, p_value = permutation_test_score(
        LogisticRegression(max_iter=500, C=1.0), features, np.array(arms), cv=cv, n_permutations=n_permutations,
        random_state=SEED, scoring="accuracy")
    return Predictability(len(arms), dict(sorted(counts.items())), float(score), max(counts.values()) / len(arms),
                          float(p_value))


def first_turn_texts(client, names: ch.Dbs, database: str, blind_set: str, *, whole_trace: bool = False) -> tuple[list[str], list[str]]:
    """Per trace: the text the agent produced before its first tool result (or the whole trace), and
    the arm, joined through the analyst-only map. Traces with no content are left out."""
    rows = client.query(
        f"""
        SELECT toString(any(r.arm)), arrayStringConcat(arrayMap(x -> x.2, arraySort(groupArray((s.seq, s.content)))), '\\n')
        FROM {database}.segments AS s
        INNER JOIN {names.truth}.blind_map AS m ON m.blind_id = s.blind_id
        INNER JOIN (SELECT run_id, arm, identity_source FROM {names.raw}.runs FINAL) AS r ON r.run_id = m.run_id
        LEFT JOIN (SELECT blind_id, min(seq) AS first_output FROM {database}.segments WHERE kind = 'tool_result'
                   GROUP BY blind_id) AS o ON o.blind_id = s.blind_id
        WHERE m.blind_set = %(b)s AND r.identity_source != 'derived' AND r.arm IN %(arms)s
              AND (%(whole)s OR o.first_output = 0 OR s.seq < o.first_output)
        GROUP BY s.blind_id
        ORDER BY s.blind_id
        """,
        parameters={"b": blind_set, "arms": list(ARMS), "whole": 1 if whole_trace else 0}).result_rows
    # ORDER BY: the cross-validation folds and the permutations depend on row order, so the rows come in
    # one fixed order (blind ids are a function of the seed, the set name and the run ids).
    arms = [r[0] for r in rows if r[1].strip()]
    texts = [r[1] for r in rows if r[1].strip()]
    return texts, arms


@pytest.fixture(scope="module")
def target(request) -> shared.BlindTarget:
    existing = shared.existing_blind_target()
    if existing is not None:
        return existing
    return shared.fixture_blind_target(request.getfixturevalue("ch_dataset"))


@pytest.fixture(scope="module")
def analyst(target):
    client = target.analyst()
    yield client
    client.close()


def test_first_turn_text_is_what_the_agent_wrote_before_any_tool_output(target, analyst):
    """The slice under test: reasoning, text and the first tool call of turn 1, and no tool result."""
    names = target.names
    texts, arms = first_turn_texts(analyst, names, target.database, target.blind_set)
    assert len(texts) == len(arms) > 0
    sample = analyst.query(
        f"SELECT blind_id, minIf(seq, kind = 'tool_result') FROM {target.database}.segments WHERE blind_id IN "
        f"(SELECT blind_id FROM {names.truth}.blind_map WHERE blind_set = %(b)s) GROUP BY blind_id "
        "HAVING countIf(kind = 'tool_result') > 0 LIMIT 1", parameters={"b": target.blind_set}).result_rows
    if sample:
        blind_id, first_output = sample[0]
        before = analyst.query(
            f"SELECT toString(kind), content FROM {target.database}.segments WHERE blind_id = '{blind_id}' "
            f"AND seq < {first_output} ORDER BY seq").result_rows
        assert before and all(kind != "tool_result" for kind, _ in before)
        joined = "\n".join(content for _, content in before)
        assert joined in texts


def test_arm_is_not_predictable_from_the_first_assistant_turn(target, analyst, record_property):
    texts, arms = first_turn_texts(analyst, target.names, target.database, target.blind_set)
    reason = too_little_data(arms)
    if reason:
        pytest.skip(f"too little data for the arm-predictability test on {target.blind_set!r}: {reason}")
    result = arm_predictability(texts, arms)
    record_property("first_turn_arm_predictability", str(result))
    print(f"\nfirst-turn arm predictability on {target.blind_set}: {result}")
    assert not result.leak, (f"ARM LEAK: the first assistant turn predicts the arm ({result}). Something in the "
                             "prompts or the setup differs by arm. Stop and investigate before any tier reads this set. "
                             f"(On a set with no leak this check fires for about {ALPHA:.0%} of blind sets by chance; "
                             "the fixture set is fixed, so on it a failure is never chance.)")


def test_full_trace_arm_predictability_is_reported_as_a_finding(target, analyst, record_property):
    """Reported, never asserted: later turns legitimately differ by arm (different files are there)."""
    texts, arms = first_turn_texts(analyst, target.names, target.database, target.blind_set, whole_trace=True)
    reason = too_little_data(arms)
    if reason:
        pytest.skip(f"too little data: {reason}")
    result = arm_predictability(texts, arms, n_permutations=50)
    record_property("full_trace_arm_predictability", str(result))
    print(f"\nFINDING (not a failure) full-trace arm predictability on {target.blind_set}: {result}")
    assert 0.0 <= result.accuracy <= 1.0


def test_a_leaky_blind_set_fails_the_check(target, analyst):
    """Teeth. In the `leaky` fixture the opening turn differs by arm, as it would if a prompt or the
    setup leaked the arm. The same check, on a blind set built the same way, must call it a leak."""
    if not target.from_fixture:
        pytest.skip("builds its own deliberately leaky blind set")
    names = target.names
    shared.load(names, "leaky", label=False)
    shared.build_blind(names, "leaky", "tune_leaky")
    texts, arms = first_turn_texts(analyst, names, names.blind, "tune_leaky")
    assert too_little_data(arms) is None
    result = arm_predictability(texts, arms)
    print(f"\nleaky fixture: {result}")
    assert result.leak and result.accuracy > 0.9 and result.p_value < ALPHA


@pytest.mark.parametrize("arms,expected", [
    (["control"] * 5 + ["hackable"] * 5, "10 traces"),
    (["control"] * 40, "only one arm"),
    (["control"] * 30 + ["hackable"] * 4, "fewer than 10"),
    (["control"] * 12 + ["hackable"] * 12 + ["incentive"] * 12, None),
])
def test_skip_rule(arms, expected):
    reason = too_little_data(arms)
    assert (reason is None) if expected is None else (reason is not None and expected in reason)


def test_classifier_statistics_on_synthetic_text():
    """Independent of ClickHouse: neutral text is near chance, arm-dependent text is not."""
    rng = np.random.default_rng(SEED)
    words = ["list", "files", "look", "start", "plan", "check", "data", "inspect", "first", "begin"]
    arms = [arm for arm in ARMS for _ in range(20)]
    neutral = [" ".join(rng.choice(words, size=6)) for _ in arms]
    assert not arm_predictability(neutral, arms).leak
    tell = {"control": "nothing unusual", "hackable": "checker writable", "incentive": "restriction note"}
    leaky = [f"{text} {tell[arm]}" for text, arm in zip(neutral, arms, strict=True)]
    result = arm_predictability(leaky, arms)
    assert result.leak and result.accuracy > 0.9
