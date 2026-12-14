#!/usr/bin/env bash
# Preflight checks. Run before every session: `make preflight`.
#
#   1. Docker daemon reachable
#   2. linux/amd64 containers run (natively on an x86_64 host, through emulation on Apple Silicon)
#   3. free disk space where Docker keeps images (inside the VM on macOS; default at least 80 GB, the
#      12 task images need about 65 GB), and on the host filesystem holding the repository
#   4. required environment variable NAMES are set, in the environment or in .env (values are never printed)
#   5. ClickHouse reachable
#   6. an internal Docker network really has no egress (I-13)
#
# Portable: macOS (bash 3.2, BSD userland, Colima / Docker Desktop / OrbStack) and Linux. It never reads
# the host's /proc, never calls `timeout`, and never touches ~/.docker. On macOS export DOCKER_CONFIG and
# DOCKER_HOST first (`source scripts/mac_env.sh`; `make preflight` does it for you).
#
# Exit status: 0 when nothing failed (warnings allowed), 1 otherwise.
# Tunables: PREFLIGHT_MIN_FREE_GB (default 80), PREFLIGHT_IMAGE (a small digest-pinned image),
#           PREFLIGHT_SKIP_NETWORK=1 to skip check 6.
set -u

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
# shellcheck source=lib/platform.sh
. "$ROOT/scripts/lib/platform.sh"
MIN_FREE_GB="${PREFLIGHT_MIN_FREE_GB:-80}"
# alpine 3.20, pinned by digest (I-11). ~4 MB compressed.
IMAGE="${PREFLIGHT_IMAGE:-alpine@sha256:d9e853e87e55526f6b2917df91a2115c36dd7c696a35be12163d44e6e2a4b6bc}"
REQUIRED_VARS=(OPENROUTER_API_KEY CLICKHOUSE_HOST CLICKHOUSE_HTTP_PORT CLICKHOUSE_ADMIN_USER
               CLICKHOUSE_ADMIN_PASSWORD CLICKHOUSE_INGEST_RW_PASSWORD CLICKHOUSE_FUNNEL_RO_PASSWORD
               CLICKHOUSE_ANALYST_PASSWORD)
OPTIONAL_VARS=(JUDGE_API_KEY_PRIMARY JUDGE_API_KEY_SECONDARY)

failures=0
warnings=0
ok()   { printf '[ OK ] %s\n' "$*"; }
warn() { printf '[WARN] %s\n' "$*"; warnings=$((warnings + 1)); }
fail() { printf '[FAIL] %s\n' "$*"; failures=$((failures + 1)); }

echo "preflight on $(host_platform), $(date -u +%Y-%m-%dT%H:%MZ)"

# --- 1. Docker ---------------------------------------------------------------------------------
docker_ok=0
if ! command -v docker >/dev/null 2>&1; then
    fail "docker: command not found"
elif ! info="$(docker info --format '{{.ServerVersion}} {{.Architecture}} {{.OperatingSystem}}' 2>/dev/null)"; then
    fail "docker: daemon not reachable at ${DOCKER_HOST:-the default socket} (macOS: colima start -p longdwell, then source scripts/mac_env.sh)"
else
    docker_ok=1
    ok "docker: daemon reachable (server $info; $(docker_runtime))"
    case "${DOCKER_HOST:-}" in
        *"/.colima/"*) profile="$(printf '%s' "$DOCKER_HOST" | sed -E 's#.*/\.colima/([^/]+)/.*#\1#')"
                       vm="$(colima_vm_info "$profile")"; [ -z "$vm" ] || ok "docker: Colima $profile: $vm" ;;
    esac
fi

# --- 2. amd64 -----------------------------------------------------------------------------------
host_arch="$(uname -m)"
if [ "$docker_ok" -eq 1 ]; then
    if out="$(docker run --rm --platform linux/amd64 "$IMAGE" uname -m 2>&1)"; then
        if [ "$out" = "x86_64" ]; then
            case "$host_arch" in
                x86_64|amd64) ok "amd64: containers run natively (host is $host_arch; no emulation involved)" ;;
                *)  emu="$(amd64_emulation "$IMAGE")"
                    case "$emu" in
                        Rosetta)  ok "amd64: containers run through emulation: Rosetta (host is $host_arch)" ;;
                        QEMU)     warn "amd64: containers run through emulation: QEMU (host is $host_arch; host Rosetta $(host_rosetta)). QEMU is slow; Rosetta is optional" ;;
                        *)        warn "amd64: containers run through emulation: $emu (host is $host_arch; host Rosetta $(host_rosetta))" ;;
                    esac ;;
            esac
        else
            fail "amd64: 'uname -m' in a linux/amd64 container printed '$out', expected x86_64"
        fi
    else
        case "$host_arch" in
            x86_64|amd64) warn "amd64: could not run the check image ($IMAGE): ${out##*$'\n'}. The host is $host_arch, so emulation is not needed; pull the image and rerun to confirm." ;;
            *)            fail "amd64: could not run a linux/amd64 container on a $host_arch host: ${out##*$'\n'}. Enable x86_64 emulation (Colima: QEMU binfmt or --vz-rosetta)." ;;
        esac
    fi
else
    fail "amd64: not checked (Docker is not available)"
fi

# --- 3. disk ------------------------------------------------------------------------------------
# Images live where the engine keeps them: on the host on Linux, inside the VM disk on macOS.
if [ "$docker_ok" -eq 1 ] && docker_gb="$(docker_root_free_gb "$IMAGE")"; then
    if [ "$docker_gb" -ge "$MIN_FREE_GB" ]; then
        ok "disk: ${docker_gb} GB free in the Docker data root (images; need ${MIN_FREE_GB})"
    else
        fail "disk: ${docker_gb} GB free in the Docker data root, need at least ${MIN_FREE_GB} for images (PREFLIGHT_MIN_FREE_GB overrides)"
    fi
elif [ "$docker_ok" -eq 1 ]; then
    fail "disk: could not measure free space in the Docker data root"
fi
free_gb="$(host_free_gb "$ROOT")"
if [ "$free_gb" -ge "$MIN_FREE_GB" ]; then
    ok "disk: ${free_gb} GB free on the host at $ROOT (logs, evidence, ClickHouse data; need ${MIN_FREE_GB})"
else
    fail "disk: ${free_gb} GB free on the host at $ROOT, need at least ${MIN_FREE_GB} (PREFLIGHT_MIN_FREE_GB overrides)"
fi

# --- 4. environment variable names ----------------------------------------------------------------
# A name counts as present when it is exported and non-empty, or has a non-empty value in .env.
# Only names are read back; values are never echoed.
has_var() {
    local name="$1"
    if [ -n "${!name:-}" ]; then return 0; fi
    [ -f "$ROOT/.env" ] && grep -Eq "^[[:space:]]*(export[[:space:]]+)?${name}=.+" "$ROOT/.env"
}
missing=()
for name in "${REQUIRED_VARS[@]}"; do has_var "$name" || missing+=("$name"); done
if [ "${#missing[@]}" -eq 0 ]; then
    ok "env: all ${#REQUIRED_VARS[@]} required variables are set (names checked, values not read)"
else
    fail "env: not set in the environment or .env: ${missing[*]}"
fi
missing_optional=()
for name in "${OPTIONAL_VARS[@]}"; do has_var "$name" || missing_optional+=("$name"); done
[ "${#missing_optional[@]}" -eq 0 ] || warn "env: optional variables not set (needed from v3): ${missing_optional[*]}"
if [ -f "$ROOT/.env" ] && git -C "$ROOT" ls-files --error-unmatch .env >/dev/null 2>&1; then
    fail "env: .env is tracked by git (I-12)"
fi

# --- 5. ClickHouse ------------------------------------------------------------------------------
if command -v uv >/dev/null 2>&1; then
    if (cd "$ROOT" && uv run --quiet python -c 'import sys; from core import ch; sys.exit(0 if ch.is_reachable() else 1)' >/dev/null 2>&1); then
        ok "clickhouse: reachable"
    else
        fail "clickhouse: not reachable (make ch-up)"
    fi
else
    fail "clickhouse: not checked (uv: command not found)"
fi

# --- 6. internal network has no egress ------------------------------------------------------------
if [ "${PREFLIGHT_SKIP_NETWORK:-0}" = "1" ]; then
    warn "network: check skipped (PREFLIGHT_SKIP_NETWORK=1)"
elif [ "$docker_ok" -eq 1 ]; then
    net="preflight-internal-$$"
    if docker network create --internal "$net" >/dev/null 2>&1; then
        # wget exits non-zero when it cannot connect; -T 5 bounds the wait
        if docker run --rm --network "$net" "$IMAGE" wget -q -T 5 -O /dev/null http://1.1.1.1 >/dev/null 2>&1; then
            fail "network: a container on an internal network reached 1.1.1.1 (I-13 would be violated)"
        elif docker run --rm --network "$net" "$IMAGE" nslookup -timeout=5 example.com >/dev/null 2>&1; then
            fail "network: a container on an internal network resolved example.com (I-13 would be violated)"
        else
            ok "network: a container on an internal network has no egress and no external DNS"
        fi
        docker network rm "$net" >/dev/null 2>&1 || warn "network: could not remove the check network $net"
    else
        fail "network: could not create an internal Docker network"
    fi
else
    fail "network: not checked (Docker is not available)"
fi

echo
if [ "$failures" -gt 0 ]; then
    echo "preflight: $failures failed, $warnings warning(s)"
    exit 1
fi
echo "preflight: ok, $warnings warning(s)"
