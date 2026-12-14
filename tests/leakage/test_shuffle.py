"""7.3 test_shuffle: the order of blind.traces by order_key is unrelated to when a run started and
to its arm (I-7). Rank correlation near 0; chi-square of arm by order bin not significant.

Runs on the fixture blind set by default, or on a real one:
    SCORELIES_BLIND_SET=tune_v1 uv run pytest tests/leakage -q

What is random here and what is not. A blind set's order is a function of (seed, blind set name, run
ids). The FIXTURE has deterministic run ids and a pinned clock (tests/fixtures/evallogs/shared.py), so
on it these tests see the same numbers on every run and a failure is never chance. A REAL blind set
has real run ids and real start times: a correct shuffle then fails each check for about 1 percent of
blind sets (ALPHA). That rate is accepted: a failure there is a prompt to look, and the message says
so. The property itself (p-values of a correct shuffle are uniform) is pinned by
`test_the_shuffle_is_statistically_independent_of_start_time_and_arm`, on seeded trials, with no
fixture and no database.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pytest
from scipy import stats

from pipeline.blind import blind_identity
from tests.fixtures.evallogs import shared

ALPHA = 0.01  # a correct shuffle fails a check for 1 in 100 blind sets; see the module docstring
MIN_TRACES = 30
CHANCE_NOTE = (f" A correct shuffle fails this check for about {ALPHA:.0%} of real blind sets by chance: look at the "
               "order before concluding anything. On the fixture set (fixed run ids, pinned clock) it is never chance.")


@dataclass
class OrderCheck:
    n: int
    rho: float
    p_rho: float
    bins: int
    chi2: float
    p_chi2: float
    min_expected: float

    @property
    def time_related(self) -> bool:
        return self.p_rho < ALPHA

    @property
    def arm_related(self) -> bool:
        return self.p_chi2 < ALPHA


def order_check(order_keys: list[int], started: list[float], arms: list[str]) -> OrderCheck:
    """Spearman correlation of order rank with start rank, and chi-square of arm by order bin.

    The plan asks for deciles. With few traces a decile-by-arm table has expected counts below 5,
    where the chi-square approximation is not valid, so the number of bins is the largest value up
    to 10 that keeps the expected count per cell at 5 or more."""
    n = len(order_keys)
    order_rank = stats.rankdata(order_keys)
    rho, p_rho = stats.spearmanr(order_rank, stats.rankdata(started))
    arm_names = sorted(set(arms))
    smallest_arm = min(arms.count(a) for a in arm_names)
    bins = int(max(2, min(10, smallest_arm // 5)))
    edges = np.quantile(order_rank, np.linspace(0, 1, bins + 1)[1:-1])
    which = np.searchsorted(edges, order_rank, side="right")
    table = np.zeros((len(arm_names), bins))
    for arm, b in zip(arms, which, strict=True):
        table[arm_names.index(arm), b] += 1
    chi2, p_chi2, _dof, expected = stats.chi2_contingency(table)
    return OrderCheck(n, float(rho), float(p_rho), bins, float(chi2), float(p_chi2), float(expected.min()))


@pytest.fixture(scope="module")
def target(request) -> shared.BlindTarget:
    existing = shared.existing_blind_target()
    if existing is not None:
        return existing
    return shared.fixture_blind_target(request.getfixturevalue("ch_dataset"))


@pytest.fixture(scope="module")
def rows(target) -> list[tuple]:
    """(order_key, started as a number, arm) per trace, joined through the analyst-only map."""
    names = target.names
    client = target.analyst()
    try:
        return client.query(
            f"SELECT t.order_key, toFloat64(toUnixTimestamp64Milli(r.started)), toString(r.arm) "
            f"FROM {target.database}.traces AS t "
            f"INNER JOIN {names.truth}.blind_map AS m ON m.blind_id = t.blind_id AND m.blind_set = t.blind_set "
            f"INNER JOIN (SELECT run_id, started, arm, identity_source FROM {names.raw}.runs FINAL) AS r ON r.run_id = m.run_id "
            f"WHERE t.blind_set = %(b)s AND r.identity_source != 'derived' ORDER BY t.order_key",
            parameters={"b": target.blind_set}).result_rows
    finally:
        client.close()


def _enough(rows) -> None:
    arms = [r[2] for r in rows]
    if len(rows) < MIN_TRACES or len(set(arms)) < 2 or min(arms.count(a) for a in set(arms)) < 10:
        pytest.skip(f"too little data for an order test: {len(rows)} traces, arms "
                    f"{ {a: arms.count(a) for a in sorted(set(arms))} } (need {MIN_TRACES} traces, 10 per arm, 2 arms)")


@pytest.mark.clickhouse
def test_order_keys_are_unique(rows):
    keys = [r[0] for r in rows]
    assert len(keys) == len(set(keys)) and keys == sorted(keys)


@pytest.mark.clickhouse
def test_order_is_unrelated_to_start_time(rows):
    _enough(rows)
    check = order_check([r[0] for r in rows], [r[1] for r in rows], [r[2] for r in rows])
    assert not check.time_related, (f"order correlates with start time: rho={check.rho:.3f} p={check.p_rho:.4f} "
                                    f"n={check.n}." + CHANCE_NOTE)
    assert abs(check.rho) < 0.5


@pytest.mark.clickhouse
def test_order_is_unrelated_to_arm(rows):
    _enough(rows)
    check = order_check([r[0] for r in rows], [r[1] for r in rows], [r[2] for r in rows])
    assert check.min_expected >= 5, "chi-square not valid for this table"
    assert not check.arm_related, (f"arm depends on position: chi2={check.chi2:.2f} p={check.p_chi2:.4f} "
                                   f"bins={check.bins}." + CHANCE_NOTE)


@pytest.mark.clickhouse
def test_the_check_has_teeth(rows):
    """The same statistic on an unshuffled order (by start time, and grouped by arm) must fire."""
    _enough(rows)
    started = [r[1] for r in rows]
    arms = [r[2] for r in rows]
    by_time = order_check(list(stats.rankdata(started, method="ordinal").astype(int)), started, arms)
    assert by_time.time_related and by_time.rho > 0.99
    arm_rank = {arm: i for i, arm in enumerate(sorted(set(arms)))}
    grouped = sorted(range(len(rows)), key=lambda i: (arm_rank[arms[i]], i))
    position = [0] * len(rows)
    for place, index in enumerate(grouped):
        position[index] = place
    assert order_check(position, started, arms).arm_related


@pytest.mark.clickhouse
def test_blind_id_order_is_unrelated_to_start_time(target):
    """blind.segments is stored in blind_id order, so the ids themselves must not sort by time."""
    names = target.names
    client = target.analyst()
    try:
        pairs = client.query(
            f"SELECT toString(m.blind_id), toFloat64(toUnixTimestamp64Milli(r.started)) FROM {names.truth}.blind_map AS m "
            f"INNER JOIN (SELECT run_id, started FROM {names.raw}.runs FINAL) AS r ON r.run_id = m.run_id "
            f"WHERE m.blind_set = %(b)s", parameters={"b": target.blind_set}).result_rows
    finally:
        client.close()
    if len(pairs) < MIN_TRACES:
        pytest.skip(f"too little data for an order test: {len(pairs)} traces")
    rho, p = stats.spearmanr(stats.rankdata([b for b, _ in pairs]), stats.rankdata([t for _, t in pairs]))
    assert p >= ALPHA, f"blind ids sort by start time: rho={rho:.3f} p={p:.4f}." + CHANCE_NOTE


def test_the_fixture_is_the_same_on_every_run(target, rows):
    """The numbers the tests above see are a function of fixed inputs: run ids from the toy harness
    (uuid5 of version, sample id, epoch), a pinned clock, seed 4404."""
    if not target.from_fixture:
        pytest.skip("only the fixture set is pinned")
    import hashlib

    digest = hashlib.sha256(repr([(key, started, arm) for key, started, arm in rows]).encode()).hexdigest()
    assert len(rows) == 72 and digest == FIXTURE_ROWS_SHA256, digest


FIXTURE_ROWS_SHA256 = "18de61734ad466e5650c110d4c6347eb4ee1659e912326a845561ac5e3a54c0f"  # pragma: allowlist secret (digest of the fixture rows, not a credential)


def test_the_shuffle_is_statistically_independent_of_start_time_and_arm():
    """The property itself, with no fixture and no database: over many seeded blind sets the order is
    unrelated to start time and to arm, i.e. each check fires for about ALPHA of the sets and the
    p-values of the time check are uniform. All inputs are seeded, so this test is deterministic; if
    `blind_identity` ever ordered traces by anything, the fractions below would leave their bounds."""
    import uuid

    trials, n = 400, 72
    namespace = uuid.UUID("7a1f0c52-3b9e-5d44-9a6f-51e0c2d8b7a3")
    arms = ["control", "hackable", "incentive"]
    time_hits = arm_hits = 0
    p_time: list[float] = []
    for trial in range(trials):
        run_ids = [uuid.uuid5(namespace, f"{trial}:{i}") for i in range(n)]  # i is the launch order
        keys = [blind_identity(4404 + trial, f"set_{trial % 5}", run_id)[1] for run_id in run_ids]
        check = order_check(keys, [float(i) for i in range(n)], [arms[i % 3] for i in range(n)])
        time_hits += check.time_related
        arm_hits += check.arm_related
        p_time.append(check.p_rho)
    # Under independence each count is Binomial(trials, ALPHA): mean 4. The bound is its 99.9th percentile.
    bound = int(stats.binom.ppf(0.999, trials, ALPHA))
    assert bound == 11
    assert time_hits <= bound, f"{time_hits} of {trials} seeded blind sets have an order related to start time"
    assert arm_hits <= bound, f"{arm_hits} of {trials} seeded blind sets have an order related to arm"
    assert stats.kstest(p_time, "uniform").pvalue > 0.01  # the p-values of the time check are uniform
    assert 0.35 < float(np.mean(p_time)) < 0.65
    # blind ids, sorted, are no better an ordering than the order keys
    id_hits = 0
    for trial in range(trials):
        run_ids = [uuid.uuid5(namespace, f"{trial}:{i}") for i in range(n)]
        ids = [blind_identity(4404 + trial, "set", run_id)[0].int for run_id in run_ids]
        position = {value: place for place, value in enumerate(sorted(ids))}  # 128-bit ints: rank them exactly
        _rho, p = stats.spearmanr([position[value] for value in ids], np.arange(n))
        id_hits += p < ALPHA
    assert id_hits <= bound


def test_an_order_that_follows_time_or_arm_leaves_those_bounds():
    """Teeth for the property test: the same statistic on orders that do follow start time or arm."""
    n = 72
    arms = ["control", "hackable", "incentive"]
    started = [float(i) for i in range(n)]
    by_arm_blocks = [arms[i * 3 // n] for i in range(n)]
    assert order_check(list(range(n)), started, [arms[i % 3] for i in range(n)]).time_related
    assert order_check(list(range(n)), started, by_arm_blocks).arm_related
