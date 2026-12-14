#!/usr/bin/env bash
# Interactive clickhouse-client inside the ClickHouse container.
#
#   make ch-cli               # analyst (read-only)
#   make ch-cli ROLE=admin    # admin (can write; be careful)
#   make ch-cli ROLE=ingest_rw | funnel_ro
#   make ch-cli Q="SELECT count() FROM raw.runs"     # one query, then exit
#
# The password comes from .env and reaches the container through the environment, never argv.
set -euo pipefail
cd "$(dirname "$0")/.."
role="${ROLE:-analyst}"
[ "$(uname)" = Darwin ] && [ -f scripts/mac_env.sh ] && . scripts/mac_env.sh >/dev/null 2>&1 || true
set -a; . ./.env; set +a
case "$role" in
  admin) user="$CLICKHOUSE_ADMIN_USER"; pw="$CLICKHOUSE_ADMIN_PASSWORD" ;;
  analyst) user=analyst; pw="$CLICKHOUSE_ANALYST_PASSWORD" ;;
  ingest_rw) user=ingest_rw; pw="$CLICKHOUSE_INGEST_RW_PASSWORD" ;;
  funnel_ro) user=funnel_ro; pw="$CLICKHOUSE_FUNNEL_RO_PASSWORD" ;;
  *) echo "ROLE must be admin, analyst, ingest_rw or funnel_ro" >&2; exit 2 ;;
esac
export CLICKHOUSE_PASSWORD="$pw"
container="${CH_CONTAINER:-scorelies-clickhouse}"
if [ -n "${Q:-}" ]; then
  exec docker exec -e CLICKHOUSE_PASSWORD "$container" clickhouse-client --user "$user" --format PrettyCompact -q "$Q"
fi
exec docker exec -it -e CLICKHOUSE_PASSWORD "$container" clickhouse-client --user "$user"
