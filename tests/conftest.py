"""Shared fixtures.

`ch_dataset` gives each test module its own throwaway ClickHouse dataset (prefixed databases and
users), so tests can run in parallel with each other and with the live and demo datasets without
ever touching real rows (I-3).
"""

from __future__ import annotations

import os

# Pin BLAS / OpenMP to one thread BEFORE numpy, scipy or scikit-learn load. The permutation and
# bootstrap tests are CPU-bound; with default threading they oversubscribe a shared machine and the
# suite takes several times longer for the same result.
for _var in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS", "VECLIB_MAXIMUM_THREADS"):
    os.environ.setdefault(_var, "1")

import shutil  # noqa: E402
import subprocess  # noqa: E402
import sys  # noqa: E402
import uuid  # noqa: E402
from pathlib import Path  # noqa: E402

import pytest  # noqa: E402

from core import ch  # noqa: E402


def _docker_available() -> bool:
    if not shutil.which("docker"):
        return False
    try:
        return subprocess.run(["docker", "info"], capture_output=True, timeout=20).returncode == 0
    except Exception:
        return False


@pytest.fixture(scope="session")
def clickhouse_up() -> bool:
    return ch.is_reachable()


@pytest.fixture(scope="session")
def docker_up() -> bool:
    return _docker_available()


@pytest.fixture(autouse=True)
def _skip_by_marker(request: pytest.FixtureRequest) -> None:
    if request.node.get_closest_marker("clickhouse") and not request.getfixturevalue("clickhouse_up"):
        pytest.skip("ClickHouse is not reachable (make ch-up)")
    if request.node.get_closest_marker("docker") and not request.getfixturevalue("docker_up"):
        pytest.skip("Docker daemon is not available")
    if request.node.get_closest_marker("paid") and os.environ.get("SCORELIES_ALLOW_PAID") != "1":
        pytest.skip("paid test (never run by make test)")


@pytest.fixture(scope="module")
def ch_dataset(clickhouse_up: bool):
    """A fresh prefixed dataset with schema and role users. Dropped afterwards."""
    if not clickhouse_up:
        pytest.skip("ClickHouse is not reachable (make ch-up)")
    # Reachable as some role is not enough: creating a dataset needs the admin account. Console jobs
    # that need no admin (e.g. test:fast) run without its password, so skip rather than error there.
    try:
        ch.client("admin").close()
    except RuntimeError as exc:
        pytest.skip(f"ClickHouse admin account not available in this environment ({str(exc)[:60]})")
    prefix = f"t{uuid.uuid4().hex[:10]}_"
    ch.apply_schema(prefix)
    ch.apply_users(prefix)
    try:
        yield ch.Dbs(prefix)
    finally:
        ch.drop_dataset(prefix)


@pytest.fixture()
def repo_root():
    from core import paths

    return paths.REPO_ROOT


@pytest.fixture(autouse=True)
def _no_real_dotenv_key(monkeypatch: pytest.MonkeyPatch) -> None:
    """scripts/run_set.py falls back to the repo's .env for OPENROUTER_API_KEY. No test may pick up the
    owner's real key that way: point the fallback at a file that does not exist (tests that need the
    fallback point it at a fake .env of their own)."""
    module = sys.modules.get("scripts.run_set")
    if module is not None:
        monkeypatch.setattr(module, "ENV_FILE", Path("/nonexistent/scorelies-tests/.env"))

