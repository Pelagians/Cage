#!/usr/bin/env bash
# Run both guest widths in a disposable, offline ARM64 Wine image.
set -euo pipefail
image=${1:?expected local Wine image}
test "$(uname -m)" = aarch64
probes=$(realpath "$(dirname "$0")/probes")
work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT
for target in i686:32 x86_64:64; do
    "${target%:*}-w64-mingw32-gcc" -Wall -Wextra -Werror -s -Wl,--no-insert-timestamp \
        "$probes/fex_pages.c" -o "$work/pages${target#*:}.exe"
done
cp "$probes/fex_pages.py" "$work/"
timeout -k 10 180 podman run --rm --network none --pull never --userns keep-id \
    -v "$work:/tests:ro,Z" --entrypoint /bin/bash \
    -e WINEDEBUG=-all -i "$image" -seu <<'SH'
home=$(mktemp -d /tmp/cage-fex.XXXXXXXX)
export HOME="$home" WINEPREFIX="$home/pfx"
wine --version
wine wineboot --init </dev/null
wineserver -w
failed=0
for bits in 32 64; do
    log=$home/pages$bits.log
    (ulimit -f 32768; WINEDEBUG=-all,+virtual,+loaddll wine "/tests/pages$bits.exe") </dev/null >"$log" 2>&1 || {
        status=$?; tail -15 "$log"; exit "$status"
    }
    wineserver -w
    python3 /tests/fex_pages.py "$bits" "$log" || failed=1
done
exit "$failed"
SH
