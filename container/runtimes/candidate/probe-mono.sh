#!/usr/bin/env bash
# Use a new offline prefix. Wine's normal addon loader must install Mono from the image.
set -Eeuo pipefail
image="${1:?supply the clean-store candidate image}"
output="$(realpath -m "${2:?supply a fresh evidence directory}")"
root="$(cd "$(dirname "$0")/../../.." && pwd)"
mkdir "$output"
if [[ -n "${CAGE_MANAGED_PROBE_EXE:-}" ]]; then
    cp "$CAGE_MANAGED_PROBE_EXE" "$output/Probe.exe"
else
    mcs -out:"$output/Probe.exe" "$root/tests/fixtures/cage-mono-probe.cs"
fi
name="cage-mono-$$"
trap 'podman rm --force --ignore "$name" >/dev/null 2>&1 || true' EXIT
read -r -d '' script <<'TASK' || true
set -Eeuo pipefail
unset LD_PRELOAD
export WINEPREFIX=/tmp/cage-mono-prefix WINEARCH=win64
mkdir "$WINEPREFIX"
DISPLAY="$(python3 /build-session.py)"
export DISPLAY
# Only Gecko is disabled. There is no manual MSI install in this probe.
export WINEDLLOVERRIDES=mshtml=
timeout 180 wineboot --init
timeout 60 wineserver -w
test -s "$WINEPREFIX/system.reg"
timeout 90 wine /proof/Probe.exe 'Z:\proof\managed.txt'
timeout 30 wineserver -w
printf 'CAGE_MONO_MANAGED_PASS\r\n' | cmp - /proof/managed.txt
printf '%s\n' 'CAGE_MONO_TASK_COMPLETE' > /proof/task.txt
TASK
encoded="$(printf '%s\n' "$script" | base64 -w0)"
timeout 420 podman run --rm --name "$name" --pull never --network none --userns=keep-id --user 0:0 \
    --http-proxy=false --image-volume ignore --shm-size 2g --pids-limit 512 \
    -e PUID="$(id -u)" -e PGID="$(id -g)" -e "CAGE_BUILD_SCRIPT_B64=$encoded" \
    -v "$output:/proof:Z" -v "$root/core/chocolatey/assets/build-session.py:/build-session.py:ro,Z" \
    "$image" > "$output/container.log" 2>&1
grep -Fx 'CAGE_MONO_TASK_COMPLETE' "$output/task.txt"
printf 'CAGE_MONO_MANAGED_PASS\r\n' | cmp - "$output/managed.txt"
