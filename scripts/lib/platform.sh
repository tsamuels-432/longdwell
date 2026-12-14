# Shared host / Docker platform probes for preflight.sh, arch_check.sh and mac_setup.sh.
# Source it; it defines functions only. Portable: macOS (bash 3.2, BSD userland) and Linux.
# Nothing here reads the host's /proc, calls `timeout`, or touches ~/.docker.

# "macOS arm64", "Linux x86_64", ...
host_platform() {
    local os
    case "$(uname -s)" in
        Darwin) os="macOS" ;;
        Linux)  os="Linux" ;;
        *)      os="$(uname -s)" ;;
    esac
    printf '%s %s' "$os" "$(uname -m)"
}

# Host-side Rosetta 2 on macOS arm64: "installed", "not installed", or "n/a".
host_rosetta() {
    if [ "$(uname -s)" != "Darwin" ] || [ "$(uname -m)" != "arm64" ]; then
        printf 'n/a'
    elif /usr/bin/arch -x86_64 /usr/bin/true >/dev/null 2>&1; then
        printf 'installed'
    else
        printf 'not installed'
    fi
}

# Which Docker runtime the CLI is talking to, from the socket path / server info.
docker_runtime() {
    local host="${DOCKER_HOST:-}" os
    os="$(docker info --format '{{.OperatingSystem}}' 2>/dev/null)"
    case "$host" in
        *"/.colima/"*) printf 'Colima (profile %s, %s)' "$(printf '%s' "$host" | sed -E 's#.*/\.colima/([^/]+)/.*#\1#')" "$os" ;;
        *orbstack*)    printf 'OrbStack (%s)' "$os" ;;
        *)             case "$os" in
                           "Docker Desktop") printf 'Docker Desktop' ;;
                           *)                printf '%s' "${os:-unknown}" ;;
                       esac ;;
    esac
}

# A Colima profile's VM settings from its config file (read-only), e.g.
# "vmType vz, mountType virtiofs, rosetta true, 8 CPU, 16 GiB RAM, 200 GiB disk". Empty when absent.
colima_vm_info() {
    local cfg="${COLIMA_HOME:-$HOME/.colima}/$1/colima.yaml"
    [ -f "$cfg" ] || return 0
    awk -F': *' '
        /^vmType:/    {vm=$2}  /^mountType:/ {mt=$2}  /^rosetta:/ {ro=$2}
        /^cpu:/       {cpu=$2} /^memory:/    {mem=$2} /^disk:/    {disk=$2}
        END {printf "vmType %s, mountType %s, rosetta %s, %s CPU, %s GiB RAM, %s GiB disk", vm, mt, ro, cpu, mem, disk}
    ' "$cfg"
}

# How linux/amd64 binaries run inside the Docker engine, read from the engine's binfmt_misc
# table through a privileged throwaway container (the host's own /proc is never read).
# Prints one of: "native", "Rosetta", "QEMU", "Rosetta and QEMU both registered", "none", "unknown".
# $1 = a small digest-pinned image (multi-arch).
amd64_emulation() {
    local image="$1" arch table
    arch="$(docker info --format '{{.Architecture}}' 2>/dev/null)"
    case "$arch" in
        x86_64|amd64) printf 'native'; return 0 ;;
    esac
    if ! table="$(docker run --rm --privileged "$image" sh -c '
        d=/proc/sys/fs/binfmt_misc
        [ -e "$d/status" ] || mount -t binfmt_misc binfmt_misc "$d" 2>/dev/null
        for f in "$d"/*; do
            case "${f##*/}" in register|status) continue ;; esac
            [ -f "$f" ] || continue
            state=$(head -1 "$f")
            interp=$(sed -n "s/^interpreter //p" "$f")
            echo "${f##*/} $state $interp"
        done' 2>/dev/null)"; then
        printf 'unknown'
        return 0
    fi
    local rosetta=0 qemu=0
    printf '%s\n' "$table" | grep -Eiq '^[^ ]*rosetta[^ ]* enabled|^[^ ]+ enabled .*rosetta' && rosetta=1
    printf '%s\n' "$table" | grep -Eq '^qemu-x86_64 enabled' && qemu=1
    if [ "$rosetta" -eq 1 ] && [ "$qemu" -eq 1 ]; then printf 'Rosetta and QEMU both registered'
    elif [ "$rosetta" -eq 1 ]; then printf 'Rosetta'
    elif [ "$qemu" -eq 1 ]; then printf 'QEMU'
    else printf 'none'
    fi
}

# Free space, in whole GB, where the Docker engine keeps images (inside the VM on macOS), measured
# from a throwaway container that mounts the engine's data root read-only. $1 = image.
docker_root_free_gb() {
    local image="$1" root kb
    root="$(docker info --format '{{.DockerRootDir}}' 2>/dev/null)" || return 1
    [ -n "$root" ] || return 1
    kb="$(docker run --rm -v "$root:/dockerroot:ro" "$image" df -Pk /dockerroot 2>/dev/null | awk 'NR==2 {print $4}')"
    [ -n "$kb" ] || return 1
    printf '%s' "$((kb / 1024 / 1024))"
}

# Free space, in whole GB, of the filesystem holding $1 (POSIX df; works with BSD and GNU).
host_free_gb() {
    local kb
    kb="$(df -Pk "$1" | awk 'NR==2 {print $4}')"
    printf '%s' "$((kb / 1024 / 1024))"
}
