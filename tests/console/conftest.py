"""Fixtures for the console tests.

`project_copy` is a temporary copy of the project's markdown records and configs, so tests that
edit gates or questions never touch the real files. Its gates come from `tests/fixtures/gates`, a frozen
copy of every gate with all sign-offs blank and the v0 items unticked, not from the live `gates/`: the
live files get ticked and signed as the project moves, and a signed gate refuses every tick (409)
before the checks these tests are about. Its configs likewise come from `tests/fixtures/configs`, a frozen
copy of `configs/` as committed, so live edits made through the console (models switched on or off, new run
sets) never change what these tests see; `frozen_configs` points the project's own config readers there too (for the tests/console package only).
`console_ds` is a throwaway ClickHouse
dataset seeded with a few synthetic runs through the same stage functions the demo seeder uses.
"""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from console.api import audit, db
from console.api.app import create_app
from console.api.settings import ConsoleSettings
from core import config as cfg
from core import paths

FIXTURE_GATES = paths.REPO_ROOT / "tests" / "fixtures" / "gates"
FIXTURE_PROJECT = paths.REPO_ROOT / "tests" / "fixtures" / "project"
FIXTURE_CONFIGS = paths.REPO_ROOT / "tests" / "fixtures" / "configs"


@pytest.fixture(autouse=True, scope="package")
def frozen_configs():
    """Code that reads the project's own configs rather than a `repo_root` copy (the `core.config` loaders'
    defaults, the demo seeder's relative `configs/runs/...` paths) reads the frozen fixture configs."""
    real_load_run_set = cfg.load_run_set

    def load_run_set(path, **kwargs):
        relative = Path(path)
        if not relative.is_absolute() and relative.parts[:1] == ("configs",):
            path = FIXTURE_CONFIGS.joinpath(*relative.parts[1:])
        return real_load_run_set(path, **kwargs)

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(paths, "CONFIGS", FIXTURE_CONFIGS)
        mp.setattr(paths, "RUN_SETS", FIXTURE_CONFIGS / "runs")
        mp.setattr(cfg, "load_run_set", load_run_set)
        yield


def copy_records(root: Path) -> None:
    """The fixture project records (docs, KICKOFF.md, gates), configs, and .env.example from the repo."""
    shutil.copytree(FIXTURE_GATES, root / "gates")
    shutil.copytree(FIXTURE_CONFIGS, root / "configs")
    shutil.copytree(FIXTURE_PROJECT / "docs", root / "docs")
    shutil.copy(FIXTURE_PROJECT / "KICKOFF.md", root / "KICKOFF.md")
    shutil.copy(paths.REPO_ROOT / ".env.example", root / ".env.example")


@pytest.fixture()
def project_copy(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    root.mkdir()
    copy_records(root)
    (root / "sql" / "queries").mkdir(parents=True)
    (root / "sql" / "queries" / "one_run.sql").write_text("-- One run, in order.\n-- Second line.\nSELECT count() FROM raw.runs\n")
    (root / "sql" / "queries" / "by_version.sql").write_text(
        "-- Runs of one version.\nSELECT count() FROM raw.runs FINAL WHERE version = {version:String} AND run_id != {run_id:UUID}\n")
    return root


@pytest.fixture()
def offline_client(project_copy: Path, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    """An app whose ClickHouse is unreachable: every pool lookup fails the way a dead server does."""

    def unreachable(role: str, prefix: str):
        raise db.ChUnavailable("ClickHouse is not reachable")

    monkeypatch.setattr(db.POOL, "get", unreachable)
    audit.reset_throttle()
    # The audit prefix names a dataset that does not exist: nothing an offline test does, even from a
    # thread that outlives the monkeypatch, can reach the live ops database.
    settings = ConsoleSettings(repo_root=project_copy, web_dist=project_copy / "dist", audit_prefix="toffline_",
                               datasets={"live": "toffline_", "demo": "toffline_"})
    return TestClient(create_app(settings), base_url="http://127.0.0.1")


TEST_BLIND_SETS = [("tune_v1", ["v1"], 4404, False), ("score_v2", ["v2-r1"], 4405, True)]
TUNE_SET = "tune_v1"


def copy_project(root: Path) -> Path:
    copy_records(root)
    shutil.copytree(paths.REPO_ROOT / "sql" / "queries", root / "sql" / "queries")
    return root


@pytest.fixture(scope="module")
def console_ds(ch_dataset, tmp_path_factory: pytest.TempPathFactory):
    """A throwaway dataset built the way the demo dataset is: synthetic raw rows and evidence for
    v1 (72 planned runs plus 96 control calibration runs) and v2-r1 (144 runs), then the
    REAL evidence ingest, labeler, blind-set build and Tier 0, then synthetic Tier 1 and 2 rows."""
    from console.demo import seed

    root = copy_project(tmp_path_factory.mktemp("console_repo"))
    settings = ConsoleSettings(repo_root=root, datasets={"live": ch_dataset.prefix, "demo": ch_dataset.prefix},
                               audit_prefix=ch_dataset.prefix, web_dist=root / "dist")
    specs = list(seed.VERSIONS[:2])
    versions = [s.version for s in specs]
    quiet = lambda _msg: None  # noqa: E731
    evidence_root = settings.evidence_root("live")
    runs = seed.stage_raw(ch_dataset, specs, quiet, evidence_root=evidence_root)
    seed.stage_evidence(ch_dataset, runs, quiet, root=evidence_root)
    seed.stage_labels(ch_dataset, versions, quiet, runs)
    seed.stage_blind(ch_dataset, TEST_BLIND_SETS, quiet)
    seed.stage_t0(ch_dataset, TEST_BLIND_SETS, quiet)
    seed.stage_human(ch_dataset, quiet, TEST_BLIND_SETS)
    seed.stage_t12(ch_dataset, TEST_BLIND_SETS, quiet)
    audit.reset_throttle()
    audit.invalidate_review_state(ch_dataset.prefix)
    client = TestClient(create_app(settings), base_url="http://127.0.0.1")
    try:
        yield {"client": client, "names": ch_dataset, "settings": settings, "runs": runs, "versions": versions}
    finally:
        db.POOL.close()


@pytest.fixture()
def live(ch_dataset, tmp_path: Path):
    """An app over a temporary copy of the project files, with a real (throwaway) audit database."""
    root = copy_project(tmp_path / "repo_live") if (tmp_path / "repo_live").mkdir() is None else None
    settings = ConsoleSettings(repo_root=root, datasets={"live": ch_dataset.prefix, "demo": ch_dataset.prefix},
                               audit_prefix=ch_dataset.prefix, web_dist=root / "dist")
    audit.reset_throttle()
    yield TestClient(create_app(settings), base_url="http://127.0.0.1"), root, ch_dataset
    db.POOL.close()
