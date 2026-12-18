#!/usr/bin/env bash
# Admission check for the dedicated, authorized Linux x86_64 Mono worker.
set -euo pipefail
umask 077

state="${1:?private qualification state directory}"
scratch="${2:?job scratch directory}"
fail() { printf 'Mono worker admission: %s\n' "$*" >&2; exit 1; }

[[ "$(uname -sm)" == 'Linux x86_64' && "$(id -u)" != 0 ]] || fail 'requires non-root Linux x86_64'
for tool in 7zz curl jq podman python3 xz flock; do
    command -v "$tool" >/dev/null || fail "missing tool: $tool"
done
[[ "$state" == /* && "$(realpath -e "$state")" == "$state" && -O "$state" ]] ||
    fail 'state must be an absolute, canonical directory owned by the worker'
[[ -d "$state" && "$(stat -c %a "$state")" == 700 ]] || fail 'state mode must be 0700'
for name in vendor wheelhouse; do
    [[ -d "$state/$name" && ! -L "$state/$name" && -O "$state/$name" ]] ||
        fail "$name must be a real, worker-owned directory under state"
done
[[ "$(podman info --format '{{.Host.Security.Rootless}}')" == true ]] || fail 'Podman must be rootless'
graph="$(podman info --format '{{.Store.GraphRoot}}')"
[[ -d "$graph" && -O "$graph" ]] || fail 'Podman graph must be owned by the worker'
[[ -d "$scratch" && -O "$scratch" ]] || fail 'scratch must be owned by the worker'

# Sum reservations for directories on the same filesystem. Checking each
# path independently could admit a 32 GiB volume for 48 GiB of work.
declare -A required=() paths=()
for spec in state:32 graph:12 scratch:4; do
    name="${spec%:*}"
    path="${!name}"
    device="$(stat -c %d "$path")"
    required[$device]=$(( ${required[$device]:-0} + ${spec#*:} ))
    paths[$device]="$path"
done
for device in "${!required[@]}"; do
    path="${paths[$device]}"
    free="$(df -B1 --output=avail "$path" | tail -1)"
    (( free >= required[$device] * 1024**3 )) ||
        fail "$path needs ${required[$device]} GiB free for its combined reservations"
done
(( $(awk '/^MemAvailable:/ {print $2}' /proc/meminfo) >= 16 * 1024**2 )) ||
    fail 'requires 16 GiB available memory'
(( $(nproc) >= 4 )) || fail 'requires four available CPUs'

# Test execution directly instead of changing the worker's mount policy.
for path in "$state" "$scratch"; do
    probe="$(mktemp "$path/.cage-exec-probe.XXXXXX")"
    trap 'rm -f -- "$probe"' EXIT
    printf '#!/bin/sh\nexit 0\n' > "$probe"
    chmod 700 "$probe"
    "$probe" || fail "execution is unavailable in $path"
    rm -f -- "$probe"
    trap - EXIT
done
