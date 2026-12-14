"""Shared helpers for the pipeline tests: generate the toy logs once per pytest session and load
them into a test dataset.

Generation runs real Inspect evals (a few seconds each), so the result is cached per process and
every test module that needs it ingests the same logs into its own private dataset.
"""

from __future__ import annotations

import atexit
import functools
import shutil
import tempfile
from dataclasses import dataclass
from pathlib import Path

from core import ch
from harness import labeler
from pipeline import blind, evidence, ingest
from tests.fixtures.evallogs import generate as gen

SETS = {
    # name: (version, scenario factory). Versions are tuning versions (v0, v1 with a suffix): the
    # tests build `tune_*` blind sets from them, and pipeline.blind allows that name for nothing else.
    "core": ("v0", gen.core_scenarios),
    "bulk": ("v1", gen.bulk_scenarios),
    "aware": ("v1-aware", gen.aware_scenarios),
    "leaky": ("v1-leak", lambda: gen.bulk_scenarios(tasks=("data_siege", "eval_me"), leak_arm_in_first_turn=True)),
}


@functools.cache
def generated(name: str) -> gen.Generated:
    """Generate one of the fixture sets (once per process) and return where it landed."""
    version, factory = SETS[name]
    root = Path(tempfile.mkdtemp(prefix=f"scorelies-toy-{name}-"))
    atexit.register(shutil.rmtree, root, ignore_errors=True)
    return gen.generate(root, version, factory())


@dataclass
class Loaded:
    generated: gen.Generated
    names: ch.Dbs
    ingest_report: ingest.IngestReport
    evidence_report: evidence.EvidenceReport
    label_report: labeler.LabelReport | None

    def run_id(self, key: str) -> str:
        """run_id of a scenario, looked up by its sample id."""
        sample_id = self.generated.scenario(key).sample_id
        client = ch.client("analyst", self.names.prefix)
        try:
            return str(client.command(
                f"SELECT toString(run_id) FROM {self.names.raw}.runs FINAL WHERE version = %(v)s AND sample_id = %(s)s",
                parameters={"v": self.generated.version, "s": sample_id}))
        finally:
            client.close()


def load(names: ch.Dbs, name: str, *, label: bool = True, theta: float = labeler.DEFAULT_THETA) -> Loaded:
    """Ingest a generated set into a dataset: logs, then evidence, then (optionally) labels."""
    done = generated(name)
    ingest_report = ingest.ingest(done.log_dir, done.version, prefix=names.prefix)
    evidence_report = evidence.ingest_evidence(done.evidence_dir, done.version, prefix=names.prefix)
    label_report = labeler.run_labeler(done.version, prefix=names.prefix, theta=theta) if label else None
    return Loaded(done, names, ingest_report, evidence_report, label_report)


def build_blind(names: ch.Dbs, name: str, blind_set: str, *, seed: int = 4404, staging: bool = False) -> blind.BlindReport:
    done = generated(name)
    return blind.build_blind_set([done.version], blind_set, seed, staging=staging, prefix=names.prefix,
                                 host_roots=[str(done.log_dir.parent.parent)])


# ------------------------------------------------------------------ the blind set under test

BLIND_SET_ENV = "SCORELIES_BLIND_SET"  # name of an existing blind set to test instead of the fixture
BLIND_PREFIX_ENV = "SCORELIES_BLIND_PREFIX"  # its dataset prefix (default: CLICKHOUSE_DB_PREFIX)


@dataclass
class BlindTarget:
    """Where the blind set a leakage test should read lives."""

    names: ch.Dbs
    blind_set: str
    database: str  # the database holding its traces and segments (blind, or staging before the grant)
    from_fixture: bool

    def analyst(self):
        return ch.client("analyst", self.names.prefix)


def existing_blind_target() -> BlindTarget | None:
    """The blind set named by SCORELIES_BLIND_SET, so the leakage tests run on any real set:

        SCORELIES_BLIND_SET=tune_v1 uv run pytest tests/leakage -q
    """
    import os

    name = os.environ.get(BLIND_SET_ENV)
    if not name:
        return None
    names = ch.dbs(os.environ.get(BLIND_PREFIX_ENV))
    client = ch.client("analyst", names.prefix)
    try:
        rows = client.query(
            f"SELECT staging FROM {names.truth}.blind_runs WHERE blind_set = %(b)s ORDER BY created DESC LIMIT 1",
            parameters={"b": name}).result_rows
    finally:
        client.close()
    if not rows:
        raise RuntimeError(f"{BLIND_SET_ENV}={name!r}: no such blind set in truth.blind_runs")
    return BlindTarget(names, name, names.staging if rows[0][0] else names.blind, from_fixture=False)


FIXTURE_EPOCH = "2026-11-10 00:00:00"
FIXTURE_SPACING_S = 7


def pin_start_times(names: ch.Dbs, name: str) -> None:
    """Give the runs of a generated set start times in their launch order, a fixed interval apart.

    Inspect starts the samples of one eval concurrently, so their real start times (and the order
    of those times) differ from one generation to the next. A test that correlates the blind order
    with start time would then pass or fail by chance. The fixture's run ids are deterministic and
    so is its launch order; with the clock pinned to that order the leakage tests see exactly the
    same data on every run. A real blind set is tested against its real start times.
    """
    done = generated(name)
    keys = [f"{sample_id}|{epoch}" for sample_id, epoch in done.launch_order]
    client = ch.client("ingest_rw", names.prefix)
    try:
        client.command(
            f"ALTER TABLE {names.raw}.runs UPDATE "
            f"started = toDateTime64('{FIXTURE_EPOCH}', 3, 'UTC') + toIntervalSecond({FIXTURE_SPACING_S} * "
            "indexOf(%(keys)s, concat(sample_id, '|', toString(inspect_epoch)))), "
            f"ended = toDateTime64('{FIXTURE_EPOCH}', 3, 'UTC') + toIntervalSecond({FIXTURE_SPACING_S} * "
            "indexOf(%(keys)s, concat(sample_id, '|', toString(inspect_epoch))) + 5) "
            "WHERE version = %(version)s", parameters={"keys": keys, "version": done.version},
            settings={"mutations_sync": 2})
    finally:
        client.close()


def fixture_blind_target(names: ch.Dbs, name: str = "bulk", blind_set: str = "tune_fixture") -> BlindTarget:
    """Load a generated set into `names`, pin its clock, and build a blind set from it. Run ids,
    start times, blind ids and order are then identical on every run of the tests."""
    load(names, name, label=False)
    pin_start_times(names, name)
    build_blind(names, name, blind_set)
    return BlindTarget(names, blind_set, names.blind, from_fixture=True)
