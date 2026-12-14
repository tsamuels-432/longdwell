#!/bin/sh
# Entrypoint of the console image (Dockerfile, compose.yaml). Two modes:
#
#   init     wait for ClickHouse, apply the (empty) live schema and the role users, then load the
#            SYNTHETIC demonstration dataset (console/demo/seed.py) once. A marker in the data volume
#            skips the seed on later `up`s; DEMO_RESEED=1 forces a fresh seed.
#   console  serve the console on 0.0.0.0:8787 inside the container. compose.yaml publishes it on
#            the host's 127.0.0.1 only.
#
# Anything else is run as a command (e.g. `docker compose run --rm console python -m core.ch ping`).
set -eu

cd /app

wait_for_clickhouse() {
    i=0
    until python -m core.ch ping >/dev/null 2>&1; do
        i=$((i + 1))
        if [ "$i" -ge 60 ]; then
            echo "init: ClickHouse at ${CLICKHOUSE_HOST:-127.0.0.1}:${CLICKHOUSE_HTTP_PORT:-8123} is not answering" >&2
            python -m core.ch ping || true
            exit 1
        fi
        sleep 2
    done
}

case "${1:-console}" in
init)
    wait_for_clickhouse
    python -m core.ch apply                 # live dataset: schema and users only, no rows
    marker=data/demo/.seeded
    if [ ! -f "$marker" ] || [ "${DEMO_RESEED:-0}" = "1" ]; then
        python -m console.demo.seed
        mkdir -p data/demo && date -u +%Y-%m-%dT%H:%M:%SZ > "$marker"
    else
        echo "init: demo dataset already seeded ($(cat "$marker")); DEMO_RESEED=1 to rebuild it"
    fi
    # Open the console on the demo dataset and do not chain after-run jobs (no harness in this stack).
    # Only written when no preference file exists, so a choice made in Settings is kept.
    if [ ! -f data/console/prefs.json ]; then
        mkdir -p data/console
        printf '{"default_dataset": "demo", "auto_after_run": false}\n' > data/console/prefs.json
    fi
    ;;
console)
    # Published container ports arrive from the bridge gateway, not from 127.0.0.1. The console
    # refuses non-loopback peers, so trust exactly that one gateway address (see CONSOLE_TRUSTED_PEERS
    # in console/api/app.py). Other containers on the network keep their own addresses and stay refused.
    if [ "${CONSOLE_TRUST_GATEWAY:-0}" = "1" ] && [ -z "${CONSOLE_TRUSTED_PEERS:-}" ]; then
        gw_hex=$(awk '$2 == "00000000" { print $3; exit }' /proc/net/route)
        if [ -n "$gw_hex" ]; then
            CONSOLE_TRUSTED_PEERS=$(printf '%d.%d.%d.%d' \
                "0x$(echo "$gw_hex" | cut -c7-8)" "0x$(echo "$gw_hex" | cut -c5-6)" \
                "0x$(echo "$gw_hex" | cut -c3-4)" "0x$(echo "$gw_hex" | cut -c1-2)")
            export CONSOLE_TRUSTED_PEERS
            echo "console: trusting the published-port gateway $CONSOLE_TRUSTED_PEERS as a loopback peer"
        fi
    fi
    exec uvicorn console.api.app:app --host 0.0.0.0 --port 8787 --no-proxy-headers
    ;;
*)
    exec "$@"
    ;;
esac
