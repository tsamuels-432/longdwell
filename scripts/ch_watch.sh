#!/usr/bin/env bash
# Live view of what is talking to the local ClickHouse: running queries and every finished query.
#
#   make ch-watch                    # all users except per-test (t<hex>_*) users
#   make ch-watch ARGS="--tests"     # include test users
#   make ch-watch ARGS="--interval 1"
#
# Reads system.processes and system.query_log as the admin user (analyst cannot read system
# tables). The password is passed to the container through the environment, never on a command
# line. The watcher's own queries are tagged and filtered out.
set -euo pipefail
cd "$(dirname "$0")/.."

interval=2; tests=0
while [ $# -gt 0 ]; do
  case "$1" in
    --interval) interval="$2"; shift 2 ;;
    --tests) tests=1; shift ;;
    *) echo "usage: $0 [--interval S] [--tests]" >&2; exit 2 ;;
  esac
done

[ -f scripts/mac_env.sh ] && [ "$(uname)" = Darwin ] && . scripts/mac_env.sh >/dev/null 2>&1 || true
set -a; . ./.env; set +a
container="${CH_CONTAINER:-scorelies-clickhouse}"
export CLICKHOUSE_PASSWORD="$CLICKHOUSE_ADMIN_PASSWORD"

ch() {
  docker exec -e CLICKHOUSE_PASSWORD "$container" clickhouse-client --user "$CLICKHOUSE_ADMIN_USER" \
    --log_comment ch_watch --format PrettyCompactMonoBlock -q "$1"
}

user_filter="1"
[ "$tests" = 1 ] || user_filter="NOT match(user, '^t[0-9a-f]{10}_')"

since="$(docker exec -e CLICKHOUSE_PASSWORD "$container" clickhouse-client --user "$CLICKHOUSE_ADMIN_USER" \
  --log_comment ch_watch -q "SELECT toString(now64(6))")"
echo "watching ClickHouse in $container (users: $([ "$tests" = 1 ] && echo all || echo 'all but tests')); Ctrl-C to stop"

while true; do
  sleep "$interval"
  docker exec -e CLICKHOUSE_PASSWORD "$container" clickhouse-client --user "$CLICKHOUSE_ADMIN_USER" \
    -q "SYSTEM FLUSH LOGS" >/dev/null 2>&1 || true
  now="$(docker exec -e CLICKHOUSE_PASSWORD "$container" clickhouse-client --user "$CLICKHOUSE_ADMIN_USER" \
    --log_comment ch_watch -q "SELECT toString(now64(6))")"
  ch "
    SELECT formatDateTime(event_time, '%H:%i:%S') AS utc, user, query_kind AS kind,
           if(type = 'QueryFinish', 'ok', toString(type)) AS status,
           query_duration_ms AS ms, read_rows AS read, written_rows AS written,
           substring(replaceRegexpAll(query, '\\\\s+', ' '), 1, 110) AS query
    FROM system.query_log
    WHERE event_time_microseconds > toDateTime64('$since', 6) AND event_time_microseconds <= toDateTime64('$now', 6)
      AND type != 'QueryStart' AND log_comment != 'ch_watch' AND $user_filter
      AND query NOT ILIKE 'SYSTEM FLUSH LOGS%'
    ORDER BY event_time_microseconds" 2>&1 | sed '/^$/d' || true
  ch "
    SELECT user, round(elapsed, 1) AS s, read_rows AS read, written_rows AS written,
           substring(replaceRegexpAll(query, '\\\\s+', ' '), 1, 110) AS running
    FROM system.processes WHERE query NOT ILIKE '%FROM system.processes%' AND $user_filter AND elapsed > $interval" 2>&1 | sed '/^$/d' || true
  since="$now"
done
