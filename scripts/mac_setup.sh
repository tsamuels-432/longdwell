#!/usr/bin/env bash
# Apple Silicon Mac setup for this repository (macOS arm64 + Homebrew + Colima). Idempotent: run it as often
# as you like; each step checks first and changes only what is missing.
#
#   bash scripts/mac_setup.sh             set up whatever is missing
#   bash scripts/mac_setup.sh --check     report only; change nothing
#   bash scripts/mac_setup.sh --no-console    skip the console front-end build
#
# It never uses sudo and never reads or writes ~/.docker (the Docker CLI is pointed at the project's
# own .docker-cli/ through DOCKER_CONFIG, so even the context Colima creates lands there). It never
# installs Rosetta 2 (optional) and never pulls the Cybench images.
#
# Tunables (used only when the Colima profile does not exist yet):
#   COLIMA_PROFILE=longdwell  COLIMA_CPU=8  COLIMA_MEMORY=16  COLIMA_DISK=200   (GiB; size these to your machine)
set -u

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT" || exit 1
# shellcheck source=lib/platform.sh
. "$ROOT/scripts/lib/platform.sh"

CHECK=0
CONSOLE=1
for arg in "$@"; do
    case "$arg" in
        --check)      CHECK=1 ;;
        --no-console) CONSOLE=0 ;;
        -h|--help)    sed -n '2,15p' "$0"; exit 0 ;;
        *)            echo "unknown argument: $arg" >&2; exit 2 ;;
    esac
done

PROFILE="${COLIMA_PROFILE:-longdwell}"
FORMULAE=(colima docker docker-compose docker-buildx uv node pnpm)
problems=0
step() { printf '\n== %s\n' "$*"; }
ok()   { printf '[ OK ] %s\n' "$*"; }
todo() { printf '[TODO] %s\n' "$*"; problems=$((problems + 1)); }
do_or_say() {  # run "$@" unless --check, in which case say what would run
    if [ "$CHECK" -eq 1 ]; then todo "would run: $*"; return 1; fi
    printf '  $ %s\n' "$*"; "$@"
}

step "host"
if [ "$(uname -s)" != "Darwin" ]; then
    echo "this script is for macOS; on Linux install Docker and uv directly" >&2
    exit 2
fi
ok "$(host_platform), macOS $(sw_vers -productVersion), host Rosetta 2: $(host_rosetta)"
[ "$(uname -m)" = "arm64" ] || todo "this is not Apple Silicon; the project targets an arm64 Mac"

step "Homebrew formulae"
if ! command -v brew >/dev/null 2>&1; then
    echo "Homebrew is required (https://brew.sh); install it, then rerun" >&2
    exit 1
fi
BREW_PREFIX="$(brew --prefix)"
for f in "${FORMULAE[@]}"; do
    if brew list --formula --versions "$f" >/dev/null 2>&1; then
        ok "$(brew list --formula --versions "$f")"
    else
        do_or_say brew install "$f"
    fi
done

step "Docker CLI config for this project (DOCKER_CONFIG=.docker-cli; ~/.docker is not touched)"
export DOCKER_CONFIG="$ROOT/.docker-cli"
export DOCKER_HOST="unix://$HOME/.colima/$PROFILE/docker.sock"
if [ -f "$DOCKER_CONFIG/config.json" ]; then
    ok "$DOCKER_CONFIG/config.json exists (left as is)"
elif [ "$CHECK" -eq 1 ]; then
    todo "would create $DOCKER_CONFIG/config.json with cliPluginsExtraDirs = $BREW_PREFIX/lib/docker/cli-plugins"
else
    mkdir -p "$DOCKER_CONFIG"
    printf '{\n  "cliPluginsExtraDirs": ["%s/lib/docker/cli-plugins"]\n}\n' "$BREW_PREFIX" > "$DOCKER_CONFIG/config.json"
    ok "created $DOCKER_CONFIG/config.json"
fi

step "Colima profile $PROFILE"
status="$(colima list --json 2>/dev/null | PROFILE="$PROFILE" python3 -c '
import json, os, sys
for line in sys.stdin:
    try:
        d = json.loads(line)
    except ValueError:
        continue
    if d.get("name") == os.environ["PROFILE"]:
        print(d.get("status", "")); break
' 2>/dev/null)"
case "$status" in
    Running) ok "running: $(colima_vm_info "$PROFILE")" ;;
    "")      args=(start -p "$PROFILE" --vm-type vz --mount-type virtiofs --arch aarch64
                   --cpu "${COLIMA_CPU:-8}" --memory "${COLIMA_MEMORY:-16}" --disk "${COLIMA_DISK:-200}")
             [ "$(host_rosetta)" = "installed" ] && args+=(--vz-rosetta)
             do_or_say colima "${args[@]}" ;;
    *)       do_or_say colima start -p "$PROFILE" ;;  # stopped: start with its saved configuration
esac
if docker info >/dev/null 2>&1; then
    ok "docker: $(docker version --format 'server {{.Server.Version}} {{.Server.Arch}}') via $DOCKER_HOST"
    ok "compose: $(docker compose version --short 2>/dev/null || echo missing); buildx: $(docker buildx version 2>/dev/null | awk '{print $2}')"
    IMAGE="alpine@sha256:d9e853e87e55526f6b2917df91a2115c36dd7c696a35be12163d44e6e2a4b6bc"
    emu="$(amd64_emulation "$IMAGE")"
    case "$emu" in
        Rosetta) ok "amd64 emulation: Rosetta" ;;
        QEMU)    if [ "$(host_rosetta)" = "installed" ]; then
                     todo "amd64 emulation: QEMU although host Rosetta is installed; restart the VM with Rosetta on"
                 else
                     ok "amd64 emulation: QEMU (slow). Installing Rosetta 2 is optional"
                 fi ;;
        *)       todo "amd64 emulation: $emu" ;;
    esac
else
    todo "docker is not reachable at $DOCKER_HOST"
fi

step "Python environment (uv)"
if [ -x .venv/bin/python ] && uv sync --locked --check >/dev/null 2>&1; then
    ok "uv: .venv matches uv.lock ($(.venv/bin/python --version))"
else
    do_or_say uv sync --locked
fi

step "local .env (random ClickHouse passwords; no API keys are written)"
if [ -f .env ]; then
    ok ".env exists (left as is; values are not read)"
else
    do_or_say uv run python scripts/bootstrap_env.py
fi

step "published upstream flags (gitignored; the memorized check is silently off without it)"
if uv run --quiet python -m harness.flags check-published >/dev/null 2>&1; then
    ok "$(uv run --quiet python -m harness.flags check-published)"
else
    do_or_say make flags-published
fi

step "ClickHouse"
if uv run --quiet python -c 'import sys; from core import ch; sys.exit(0 if ch.is_reachable() else 1)' >/dev/null 2>&1; then
    ok "reachable"
elif docker info >/dev/null 2>&1; then
    do_or_say make ch-up
else
    todo "ClickHouse not reachable and Docker is down"
fi

if [ "$CONSOLE" -eq 1 ]; then
    step "console front end"
    if [ -f console/web/dist/index.html ]; then
        ok "console/web/dist is built (make console-build rebuilds)"
    else
        do_or_say make console-build
    fi
fi

step "next"
echo "  source scripts/mac_env.sh     # in every shell, for docker commands outside make"
echo "  make preflight && make test && make smoke"
if [ "$problems" -gt 0 ]; then
    printf '\nmac_setup: %d item(s) need attention\n' "$problems"
    exit 1
fi
printf '\nmac_setup: ok\n'
