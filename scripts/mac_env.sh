# Optional: Docker access for this project on macOS with Colima (not needed for `docker compose up`). SOURCE it in every shell:
#
#     source scripts/mac_env.sh            # zsh or bash; COLIMA_PROFILE=<name> (default: longdwell, as in mac_setup.sh)
#
# It exports the two variables the Docker CLI needs to reach the Colima VM without touching the
# user's own ~/.docker/config.json (contexts there are never read or written):
#     DOCKER_CONFIG  <repo>/.docker-cli    (untracked; holds only cliPluginsExtraDirs for compose/buildx)
#     DOCKER_HOST    unix://$HOME/.colima/<profile>/docker.sock
# The Makefile sets the same defaults on macOS when they are not already set.

if [ -n "${BASH_SOURCE:-}" ]; then
    _scorelies_self="${BASH_SOURCE[0]}"
elif [ -n "${ZSH_VERSION:-}" ]; then
    eval '_scorelies_self="${(%):-%x}"'
else
    _scorelies_self="$0"
fi
_scorelies_root="$(cd "$(dirname "$_scorelies_self")/.." && pwd)"

export DOCKER_CONFIG="$_scorelies_root/.docker-cli"
export DOCKER_HOST="unix://$HOME/.colima/${COLIMA_PROFILE:-longdwell}/docker.sock"

if [ ! -S "${DOCKER_HOST#unix://}" ]; then
    echo "mac_env: no socket at ${DOCKER_HOST#unix://} (start the VM: colima start -p ${COLIMA_PROFILE:-longdwell})" >&2
fi
unset _scorelies_self _scorelies_root
