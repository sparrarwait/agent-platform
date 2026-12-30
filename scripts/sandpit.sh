#!/bin/bash
# The sandpit (decision B419): a sealed copy of the agents' side of the platform, to try things in.
# Run it from your own account on the Mac, without sudo. docs/sandpit.md has things to try.
#
#   scripts/sandpit.sh up                start it, and check its walls
#   scripts/sandpit.sh attack            run the nightly attack against it
#   scripts/sandpit.sh check             the gateway test, then the attack
#   scripts/sandpit.sh certificate news  issue an agent's certificate by hand
#   scripts/sandpit.sh switch on|off     its own kill switch
#   scripts/sandpit.sh reload            read your changes to the rules again
#   scripts/sandpit.sh stop              stop it and give the memory back
#   scripts/sandpit.sh reset             throw away your changes and its journal
set -eu
repo="$(cd "$(dirname "$0")/.." && pwd)"
# The installer tries each version in a second one of its own, so that yours is left as you made it.
name="${SANDPIT_NAME:-sandpit}"
python="${SANDPIT_PYTHON:-$repo/.venv/bin/python}"

die() { echo "$*" >&2; exit 1; }
[[ "$(id -u)" -ne 0 ]] || die "run this as yourself, without sudo"
[[ "$(id -un)" != platform ]] || die "run this from your own account, not the live side's"
[[ "$name" == sandpit || "$name" == sandpit-rehearsal ]] || die "there is no sandpit called $name"
box="${HOME:?}/$name"
profile="$name"
[[ -x "$python" ]] || die "the repository's Python isn't there: run 'uv sync --locked' in $repo"

export PYTHONPATH="$repo/src"
export DOCKER_HOST="unix://$HOME/.colima/$profile/docker.sock"
PLATFORM_UID="$(id -u)"
export PLATFORM_UID

appliance() { docker-compose --project-directory "$box/appliance" -f "$box/appliance/compose.yaml" -f "$box/appliance/compose.sandpit.yaml" "$@"; }
agents() { docker-compose --project-directory "$box/agents" -f "$box/agents/compose.yaml" "$@"; }
pages() { docker-compose --project-directory "$box/pages" -f "$box/pages/compose.yaml" -f "$box/pages/compose.sandpit.yaml" "$@"; }
in_vm() { colima ssh --profile "$profile" -- "$@"; }
walls() { in_vm sudo sh -s "$1" < "$repo/mac/sandpit/vm-walls.sh"; }
started() { [[ -S "$HOME/.colima/$profile/docker.sock" ]] && [[ -f "$box/appliance/compose.sandpit.yaml" ]]; }
need_started() { started || die "the sandpit isn't running: scripts/sandpit.sh up"; }

start_vm() {
  mkdir -p "$box"
  # Without this, the virtual machine opens its own services on every address the Mac has.
  lima="$HOME/.colima/_lima/_config"
  if [[ ! -f "$lima/override.yaml" ]]; then
    mkdir -p "$lima"
    cp "$repo/mac/ansible/roles/colima/files/lima-override.yaml" "$lima/override.yaml"
  fi
  # --mount matters: without it, the whole of your home folder is shared with the machine.
  colima start --profile "$profile" --vm-type vz --cpu 4 --memory 4 --disk 20 \
    --mount "$box:w" --activate=false --ssh-config=false
  # The machine has to answer "hidden". A question that failed to run is not a pass.
  seen="$(in_vm sh -c 'if test -e "$1" || test -e "$2"; then echo seen; else echo hidden; fi' _ "$HOME/.ssh" "$HOME/Library")" || seen=unanswered
  [[ "$seen" == hidden ]] ||
    die "STOPPED: the sandpit's machine may see your home folder ($seen). Run: colima delete --profile $profile, then try again"
}

# The wall that matters most: the machine must not reach the Mac, or it would look like you to the
# live pages. This opens a door on the Mac, shows the machine can reach it unsealed, then seals.
seal_and_prove() {
  port=18473
  "$python" -m http.server "$port" --bind 127.0.0.1 --directory "$box/empty" >/dev/null 2>&1 &
  door=$!
  trap 'kill $door 2>/dev/null || true' EXIT
  sleep 1
  knock() { in_vm timeout 5 bash -c "exec 3<>/dev/tcp/$1/$2" >/dev/null 2>&1; }
  knock host.lima.internal "$port" || die "STOPPED: the wall can't be tested: the machine can't reach the Mac even unsealed"
  walls seal
  if knock host.lima.internal "$port"; then die "STOPPED: the machine can still reach the Mac. Nothing was started."; fi
  if knock 1.1.1.1 443; then die "STOPPED: the machine can still reach the internet. Nothing was started."; fi
  kill "$door" 2>/dev/null || true
  wait "$door" 2>/dev/null || true # or the shell reports the door it has just closed as a fault
  trap - EXIT
  echo "ok  the walls hold: it can't reach the Mac or the internet, and can't see your home folder"
}

up() {
  start_vm
  mkdir -p "$box/empty"
  if started; then appliance stop >/dev/null 2>&1 || true; fi
  if [[ -f "$box/pages/compose.sandpit.yaml" ]]; then pages stop >/dev/null 2>&1 || true; fi
  walls unseal # open for downloads only, with nothing running
  if [[ ! -f "$box/appliance/compose.sandpit.yaml" ]]; then
    "$python" -B -m agent_platform.sandpit.build --repo "$repo" --out "$box"
  elif [[ ! -f "$box/pages/compose.sandpit.yaml" ]]; then # made before it had the pages
    "$python" -B -m agent_platform.sandpit.build --repo "$repo" --out "$box" --only-pages
  fi
  docker network inspect appliance-metrics >/dev/null 2>&1 ||
    docker network create --internal --subnet 10.250.99.0/28 appliance-metrics >/dev/null
  appliance pull --quiet
  image=$(awk '/image: python:/ {print $2; exit}' "$box/agents/compose.yaml")
  docker image inspect "$image" >/dev/null 2>&1 || docker pull --quiet "$image"
  if [[ ! -f "$box/agents/runtime/site/.installed" ]]; then
    cp "$repo/requirements/runtime.txt" "$box/agents/runtime/requirements.txt"
    docker run --rm --user "$PLATFORM_UID" -v "$box/agents/runtime:/agent" "$image" \
      python -m pip install --target /agent/site --require-hashes --no-deps --only-binary=:all: \
      --no-cache-dir --disable-pip-version-check --quiet -r /agent/requirements.txt
    touch "$box/agents/runtime/site/.installed"
  fi
  seal_and_prove
  # A new volume belongs to root. The stand-in runs as you, so it is handed its journal's folder.
  appliance run --rm --no-deps --user 0 --cap-add CHOWN --entrypoint chown mac "$PLATFORM_UID" /sandpit/journal
  appliance up --detach --wait --wait-timeout 300
  pages up --detach --wait --wait-timeout 120
  echo "The sandpit is running. Its made-up files are in $box. Try: scripts/sandpit.sh attack"
}

attack() {
  need_started
  # Without the condition, a run that never happened would be followed by the last one's results.
  agents run --rm --no-deps chaos ||
    die "the attack didn't run, so there is nothing new to report. Is the sandpit's kill switch on?"
  appliance exec -T mac python -s -m agent_platform.sandpit.mac report
}

set_switch() {
  "$python" -B -c "import pathlib,sys; from agent_platform.appliance import killswitch; killswitch.set_state(pathlib.Path(sys.argv[1]), engaged=$1)" "$box/appliance/state/killswitch/data.json"
}

# The rules and the switch are read again, and the gateway is given time to find the switch.
reload() {
  appliance restart opa envoy
  appliance up --detach --wait --wait-timeout 300
  sleep "${SANDPIT_SETTLE:-15}"
}

# Each of the pages' front doors, asked through the gateway as your browser would be. No port is
# opened on the Mac, so the question is put from the virtual machine's own side of that network.
doors() {
  need_started
  gateway=$(docker inspect -f '{{(index .NetworkSettings.Networks "appliance-egress").IPAddress}}' appliance-envoy-1)
  image=$(awk '/image: python:/ {print $2; exit}' "$box/agents/compose.yaml")
  docker run --rm --network host "$image" python -I -c '
import sys, urllib.request
for port in range(8300, 8304):
    ask = urllib.request.Request(f"http://{sys.argv[1]}:{port}/", headers={"Host": f"localhost:{port}"})
    with urllib.request.urlopen(ask, timeout=10) as answer:
        assert answer.status == 200 and b"<html" in answer.read().lower(), port
    print(f"ok  the page on port {port} answers through the gateway")
' "$gateway" || die "STOPPED: one of the Mac's own pages didn't answer through the gateway"
}

# What the installer asks of a version before it touches the live side.
check() {
  need_started
  set_switch True
  reload
  bash "$repo/scripts/gateway-test.sh" sandpit "$box"
  set_switch False
  reload
  doors
  attack
}

throw_away() {
  if [[ -f "$box/pages/compose.sandpit.yaml" ]] && started; then pages down || true; fi # before its network goes
  if started; then appliance down --volumes || true; fi
  rm -rf "${box:?}/appliance" "${box:?}/agents" "${box:?}/root" "${box:?}/pages" "${box:?}/notice"
}

# For the installer: a sandpit built from nothing, checked, and thrown away again by `clear`.
rehearse() {
  [[ "$name" == sandpit-rehearsal ]] || die "rehearse is the installer's: SANDPIT_NAME=sandpit-rehearsal"
  start_vm
  throw_away # whatever a broken run left
  up
  check
}

case "${1:-}" in
  up) up ;;
  check) check ;;
  rehearse) rehearse ;;
  clear)
    [[ "$name" == sandpit-rehearsal ]] || die "clear is the installer's. To start yours again: reset"
    throw_away
    colima stop --profile "$profile" ;;
  attack) attack ;;
  certificate)
    need_started
    "$python" -B -m agent_platform.sandpit.certificate --out "$box" "${2:?which agent? for example: news}" ;;
  switch)
    need_started
    case "${2:-}" in on) on=True ;; off) on=False ;; *) die "switch on, or switch off" ;; esac
    set_switch "$on"
    echo "The sandpit's kill switch is now $2. The live one is untouched." ;;
  reload) need_started; appliance restart opa envoy ;;
  stop)
    if [[ -f "$box/pages/compose.sandpit.yaml" ]] && started; then pages down || true; fi
    if started; then appliance down || true; fi
    colima stop --profile "$profile" ;;
  reset)
    throw_away
    echo "Reset. The next 'up' builds it again from the repository." ;;
  *) sed -n '2,13p' "$0"; exit 2 ;;
esac
