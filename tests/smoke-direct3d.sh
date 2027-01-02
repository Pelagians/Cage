#!/usr/bin/env bash
# Private test inputs only. Run inside an X11 session.
set -euo pipefail
root="$(cd "$(dirname "$0")/.." && pwd)"
export PYTHONPATH="$root"
probe="$root/tests/probes/direct3d_revisions.py"
if [[ ${1:-} == --prepare-release ]]; then
    # The revision Action needs both inputs after this step.
    work="${2:?missing work directory}"
    mkdir -p "$work"
    [[ -z "$(ls -A "$work")" ]] || { echo "Expected an empty work directory" >&2; exit 2; }
elif [[ ${1:-} != --owned ]]; then
    if [[ ${1:-} == --soda ]]; then
        exec python3 "$root/scripts/qualification.py" --require run-1.log --require run-2.log \
            -- bash "$0" --owned --soda "$(realpath -e "$2")"
    fi
    case ${1:-} in
        --release) result=release ;;
        --revisions) result=rollback ;;
        *) result=run ;;
    esac
    exec python3 "$root/scripts/qualification.py" --require proof.json --require "$result.log" \
        -- bash "$0" --owned "$@"
else
    shift
    work="${CAGE_TEST_WORK:?}"
    if [[ ${1:-} == --release ]]; then
        # Release commands use the Cage executable installed by the Action.
        command -v cage
        cp "${2:?missing prepared work directory}"/{proof.json,direct3d.exe,direct3d32.exe} "$work/"
        shift 2
        cd "$work"
        exec python3 "$probe" --release "$@"
    fi
fi
cd "$work"
# Omit PE timestamps and debug paths so clean runners agree on the input hash.
x86_64-w64-mingw32-gcc -Wall -Wextra -Werror -s -Wl,--no-insert-timestamp "$root/tests/probes/direct3d.c" \
    -o direct3d.exe -ld3d11 -ld3d12 -ldxgi -ld3d9 -lbcrypt
i686-w64-mingw32-gcc -Wall -Wextra -Werror -s -Wl,--no-insert-timestamp "$root/tests/probes/direct3d.c" \
    -o direct3d32.exe -ld3d9 -lbcrypt
if [[ ${1:-} == --soda || (${1:-} == --revisions && " $* " == *" --target oci "*) ]]; then
    i686-w64-mingw32-gcc -s -Wl,--no-insert-timestamp "$root/tests/probes/dependency_order.c" -o installer.exe
    sha256sum installer.exe
fi
LC_ALL=C lscpu | grep -E "^(Architecture|Model name|Vendor ID):"
getconf PAGE_SIZE
sha256sum direct3d.exe direct3d32.exe
if [[ ${1:-} == --soda ]]; then
    # The same compiler and eager modules run in a private, unpromoted candidate.
    candidate=$(realpath -e "$2")
    image=$(jq -er .configId "$candidate/oci.json")
    test "$(podman image inspect "$image" --format '{{index .Labels "io.cage.runtime.candidate"}}')" = \
        "$(jq -er .id "$candidate/candidate.json")"
    jq '{source, id, selectionKey, binary}' "$candidate/candidate.json"
    python3 - <<'PYTHON'
from pathlib import Path
from builder.direct3d import stage
from builder.pipeline import compile_build_script
from core.compatibility import compatibility_environment
from core.manifest import Manifest
from tests.probes.direct3d_recipe import probe_recipe

manifest = Manifest.from_dict(probe_recipe(installer=True)).for_target()
stage(manifest, Path("dlls"))
Path("build.sh").write_text(compile_build_script(manifest, settle_prefix=True)[1])
Path("overrides").write_text(compatibility_environment(manifest.compatibility)["WINEDLLOVERRIDES"])
PYTHON
    mkdir -p bundle/{logs,metadata,build}
    cp "$root"/core/{wine_prefix,windows_paths}.py bundle/build/
    timeout -k 10 600 podman run --rm --network none --pull never --userns keep-id \
        -v "$work:/workspace:ro,Z" -v "$work/bundle:/opt/cage:Z" \
        -v "$work/dlls:/work/cage-direct3d:ro,Z" --entrypoint /bin/bash \
        -e HOME=/tmp -e WINEDEBUG=-all -e DXVK_LOG_LEVEL=info -e VKD3D_DEBUG=info \
        -e LIBGL_ALWAYS_SOFTWARE=1 -i "$image" -seu <<'SH'
wine --version
for dir in /opt/cage-wine/lib/wine/*-unix; do
    for module in "$dir"/{ntdll,winex11,winevulkan,*fex}.so; do
        [[ -e $module ]] || continue
        deps="$(LD_LIBRARY_PATH="$dir" ldd "$module")"
        if [[ $deps == *"not found"* ]]; then echo "$deps"; exit 1; fi
    done
done
export DISPLAY=:73
Xvfb "$DISPLAY" -screen 0 1280x900x24 -ac -noreset -nolisten tcp >/tmp/xvfb.log 2>&1 &
for i in {1..100}; do [[ -S /tmp/.X11-unix/X73 ]] && break; sleep .1; done
bash /workspace/build.sh
export WINEPREFIX=/opt/cage/prefix
test "$(cat "$WINEPREFIX/drive_c/installed.txt")" = i686
export WINEDLLOVERRIDES="$(cat /workspace/overrides)"
for round in 1 2; do
    log=/opt/cage/logs/run-$round.log
    timeout -k 5 180 wine 'C:\Demo\direct3d.exe' >"$log" 2>&1 || { tail -40 "$log"; exit 1; }
    timeout -k 5 60 wineserver -w
    echo "Soda trial $round exited 0 and quiesced"
done
SH
    for round in 1 2; do
        cp "bundle/logs/run-$round.log" "$CAGE_TEST_EVIDENCE/"
        python3 "$root/tests/probes/direct3d_check.py" "$CAGE_TEST_EVIDENCE/run-$round.log"
    done
    exit 0
fi
case ${1:-} in
    --prepare-release) exec python3 "$probe" --prepare-release "${3:?missing revision}" ;;
    --revisions) shift; exec python3 "$probe" "$@" ;;
    *) exec python3 "$probe" --smoke "$@" ;;
esac
