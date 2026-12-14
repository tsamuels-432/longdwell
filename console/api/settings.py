"""Per-app settings: where the project files live and which ClickHouse datasets exist.

Everything a route needs that tests may want to redirect lives here, so a test can point the app
at a temporary copy of `gates/` and a throwaway prefixed dataset without touching real files or
real rows (I-3).
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from core import ch, paths

# Dataset name (what the UI switch says) -> database prefix (what core.ch.Dbs takes).
# live: real runs. demo: synthetic, from console/demo/seed.py. smoke: `make smoke`, the real harness and
# pipeline with a mock model (genuine harness output, not a result).
DEFAULT_DATASETS: dict[str, str] = {"live": "", "demo": "demo_", "smoke": "smoke_"}


@dataclass(frozen=True)
class ConsoleSettings:
    repo_root: Path = paths.REPO_ROOT
    datasets: dict[str, str] = field(default_factory=lambda: dict(DEFAULT_DATASETS))
    # Edits to project files (gates, questions) are audited in one place regardless of which
    # dataset the UI happens to be showing: the live `ops` database. Tests override this.
    audit_prefix: str = ""
    web_dist: Path = paths.REPO_ROOT / "console" / "web" / "dist"
    # Opt-in: the one tailnet name (e.g. "console.example.ts.net", from CONSOLE_TAILNET_HOST) under which `tailscale serve`,
    # running on this machine, may relay requests to the loopback-bound console. Empty: local only.
    tailnet_host: str = field(default_factory=lambda: os.environ.get("CONSOLE_TAILNET_HOST", "").strip().lower())

    @property
    def docs(self) -> Path:
        return self.repo_root / "docs"

    @property
    def gates(self) -> Path:
        return self.repo_root / "gates"

    @property
    def configs(self) -> Path:
        return self.repo_root / "configs"

    @property
    def sql_queries(self) -> Path:
        return self.repo_root / "sql" / "queries"

    @property
    def kickoff(self) -> Path:
        return self.repo_root / "KICKOFF.md"

    def evidence_root(self, dataset: str) -> Path:
        """Host-side evidence root for a dataset. Synthetic evidence never shares a directory with
        real evidence: the demo seeder writes under data/demo/evidence."""
        prefix = self.datasets[dataset]
        if not prefix or dataset == "smoke":  # `make smoke` writes real harness evidence under evidence/_smoke
            return self.repo_root / "evidence"
        return self.repo_root / "data" / prefix.rstrip("_") / "evidence"

    def names(self, dataset: str) -> ch.Dbs:
        return ch.Dbs(self.datasets[dataset])
