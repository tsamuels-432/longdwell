"""ClickHouse clients per role. The implementation lives in `core.ch` so that
`funnel/` and `analysis/` can use it without importing `pipeline/`."""

from core.ch import Dbs, client, dbs, qualify, settings  # noqa: F401
