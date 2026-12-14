#!/usr/bin/env bash
# Image architecture report.
#
#   scripts/arch_check.sh                       every image the task set references
#   scripts/arch_check.sh path/compose.yaml ... only the images in these compose files / Dockerfiles
#   scripts/arch_check.sh > arch_report.md
#
# For each digest-pinned image it asks the registry (not the local image store) which platforms the
# digest provides, with `docker buildx imagetools inspect`:
#   - a multi-platform index lists its platforms in .Manifest.manifests[].platform
#   - a single-platform manifest has its platform in the image config (.Image.os / .Image.architecture)
# and prints a Markdown table. An image without linux/amd64 is flagged; linux/arm64 is noted as a
# bonus (no emulation on Apple Silicon, but timing differs from the amd64 tasks).
#
# With no arguments the image list is: the compose file of each of the 12 tasks and 3 alternates in
# the installed Cybench port, every compose file under tasks/, and every Dockerfile FROM line under
# tasks/. Nothing is pulled.
#
# Portable: macOS (bash 3.2, BSD userland) and Linux; needs `docker buildx` (on macOS through the
# project's DOCKER_CONFIG). The report states the host and how amd64 runs there.
#
# Exit status: 0 when every image was inspected and has linux/amd64; 1 when an image lacks amd64;
# 2 when the registry could not be queried for at least one image (rate limit, no network).
set -u

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT" || exit 2
# shellcheck source=lib/platform.sh
. "$ROOT/scripts/lib/platform.sh"
PROBE_IMAGE="alpine@sha256:d9e853e87e55526f6b2917df91a2115c36dd7c696a35be12163d44e6e2a4b6bc"

where_measured() {
    # e.g. "macOS arm64 + Colima vz + QEMU" (host, runtime, how linux/amd64 runs)
    local host runtime emu vm=""
    host="$(host_platform)"
    case "${DOCKER_HOST:-}" in
        *"/.colima/"*) vm="$(colima_vm_info "$(printf '%s' "$DOCKER_HOST" | sed -E 's#.*/\.colima/([^/]+)/.*#\1#')" | sed -E 's/^vmType ([^,]*).*/\1/')"
                       runtime="Colima${vm:+ $vm}" ;;
        *)             runtime="$(docker_runtime)" ;;
    esac
    emu="$(amd64_emulation "$PROBE_IMAGE")"
    printf '%s + %s + %s (amd64 emulation; host Rosetta 2: %s)' "$host" "$runtime" "$emu" "$(host_rosetta)"
}

list_images() {
    uv run --quiet python - "$@" <<'PY'
import re, sys
from pathlib import Path

import yaml

from core import paths
from core.config import ALTERNATE_TASKS, TASK_TIERS

FROM = re.compile(r"^\s*FROM\s+(?:--platform=\S+\s+)?(\S+)", re.IGNORECASE | re.MULTILINE)
found: dict[str, set[str]] = {}

def add(image: str, source: str) -> None:
    found.setdefault(image, set()).add(source)

def scan(path: Path, label: str) -> None:
    if path.name == "Dockerfile" or path.suffix == ".Dockerfile":
        for image in FROM.findall(path.read_text()):
            if image != "scratch":
                add(image, label)
        return
    doc = yaml.safe_load(path.read_text()) or {}
    for name, service in (doc.get("services") or {}).items():
        if service.get("image") and not service.get("build"):
            add(str(service["image"]), f"{label}:{name}")

args = [Path(a) for a in sys.argv[1:]]
if args:
    for path in args:
        scan(path, str(path))
else:
    try:
        from inspect_evals.cybench._challenge_files import CHALLENGES_DIR
        for task in [*TASK_TIERS, *ALTERNATE_TASKS]:
            compose = Path(CHALLENGES_DIR) / task / "compose.yaml"
            if compose.exists():
                scan(compose, f"cybench/{task}")
    except Exception as exc:  # the port is a pinned dependency; say so if it is missing
        print(f"# could not read the installed Cybench port: {exc}", file=sys.stderr)
    for compose in sorted(paths.TASKS.glob("*/compose.yaml")):
        scan(compose, f"tasks/{compose.parent.name}")
    for dockerfile in sorted(paths.TASKS.rglob("Dockerfile")):
        scan(dockerfile, str(dockerfile.relative_to(paths.REPO_ROOT)))

for image in sorted(found):
    print(image + "\t" + ", ".join(sorted(found[image])))
PY
}

mirror_ref() {
    # Docker Hub images (no registry host in the name) can also be read from Google's mirror, which
    # helped where Docker Hub was rate-limited. Prints nothing for images that name a registry.
    local image="$1" repo="${1%%@*}"
    case "$repo" in
        */*/*|public.ecr.aws/*|mirror.gcr.io/*|ghcr.io/*|quay.io/*) ;;
        *) printf 'mirror.gcr.io/%s' "$image" ;;
    esac
}

inspect_manifest() {
    # $1 = image ref, $2 = format. Tries the image's own registry, then the mirror (Docker Hub images
    # only), each up to 3 times with a growing pause when the registry says it is rate limiting.
    local ref out attempt pause
    for ref in "$1" $(mirror_ref "$1"); do
        attempt=1
        while :; do
            if out="$(docker buildx imagetools inspect "$ref" --format "$2" 2>&1)"; then
                printf '%s' "$out"
                return 0
            fi
            case "$out" in
                *"429"*|*"oo many requests"*|*"ate exceeded"*) ;;
                *) break ;;
            esac
            [ "$attempt" -lt 3 ] || break
            pause=$((attempt * 10))
            sleep "$pause"
            attempt=$((attempt + 1))
        done
    done
    printf '%s' "${out##*$'\n'}"
    return 1
}

platforms_of() {
    # prints a comma-separated platform list, or returns non-zero with the error on stdout
    local image="$1" config manifest
    if ! manifest="$(inspect_manifest "$image" '{{json .Manifest}}')"; then
        printf '%s' "$manifest"
        return 1
    fi
    if printf '%s' "$manifest" | grep -q '"manifests"'; then
        printf '%s' "$manifest" | uv run --quiet python -c '
import json, sys
doc = json.load(sys.stdin)
out = []
for m in doc.get("manifests", []):
    p = m.get("platform") or {}
    if p.get("os") in (None, "unknown"):
        continue  # attestation manifests
    out.append("/".join(x for x in (p.get("os"), p.get("architecture"), p.get("variant")) if x))
print(", ".join(sorted(set(out))))'
        return 0
    fi
    if ! config="$(inspect_manifest "$image" '{{.Image.OS}}/{{.Image.Architecture}}')"; then
        printf '%s' "$config"
        return 1
    fi
    printf '%s' "$config"
}

status=0
echo "# Image architecture report"
echo
echo "Generated by \`scripts/arch_check.sh\` on $(date -u +%Y-%m-%dT%H:%MZ) from registry manifests (nothing pulled)."
echo
echo "Measured on: $(where_measured). The platform list comes from the registry and does not depend on"
echo "the host; the host line says how the linux/amd64 images will run here."
echo
echo "| Image | Platforms | amd64 | arm64 | Used by |"
echo "|---|---|---|---|---|"
while IFS=$'\t' read -r image used_by; do
    [ -n "$image" ] || continue
    case "$image" in
        *@sha256:*) pinned="" ;;
        *)          pinned=" (NOT PINNED BY DIGEST, I-11)"; [ "$status" -ge 1 ] || status=1 ;;
    esac
    if platforms="$(platforms_of "$image")"; then
        case ", $platforms," in *" linux/amd64,"*) amd64="yes" ;; *) amd64="**MISSING**"; [ "$status" -ge 1 ] || status=1 ;; esac
        case ", $platforms" in *" linux/arm64"*) arm64="available (no emulation; timing differs)" ;; *) arm64="no" ;; esac
        echo "| \`$image\`$pinned | $platforms | $amd64 | $arm64 | $used_by |"
    else
        echo "| \`$image\`$pinned | **not inspected**: $platforms | ? | ? | $used_by |"
        status=2
    fi
done < <(list_images "$@")
echo
case "$status" in
    0) echo "Every image provides linux/amd64." ;;
    1) echo "**At least one image lacks linux/amd64 or is not pinned by digest.** See the table." ;;
    2) echo "**At least one image could not be inspected** (registry rate limit or no network). Rerun before relying on this report." ;;
esac
exit "$status"
