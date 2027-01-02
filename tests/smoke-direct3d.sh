#!/usr/bin/env bash
# Private test inputs only. Run inside an X11 session.
set -euo pipefail
root="$(cd "$(dirname "$0")/.." && pwd)"
export PYTHONPATH="$root"
if [[ ${1:-} == --release ]]; then
    cd "${2:?missing prepared work directory}"
    shift 2
    # The probe imports its checks from this checkout. Release commands use
    # the Cage executable installed by the Action.
    command -v cage
    export CAGE_REVISION_DIR="$PWD/revisions"
    exec python3 "$root/tests/probes/direct3d_revisions.py" --release "$@"
elif [[ ${1:-} == --prepare-release ]]; then
    work="${2:?missing work directory}"
    mkdir -p "$work"
    [[ -z "$(ls -A "$work")" ]] || { echo "Expected an empty work directory" >&2; exit 2; }
else
    workspace="${RUNNER_TEMP:-$root/.cage}"
    mkdir -p "$workspace"
    work="$(mktemp -d "$workspace/cage-direct3d.XXXXXX")"
fi
echo "Direct3D proof in $work"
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
    if [[ $(uname -m) == aarch64 ]]; then
        bash "$root/tests/smoke-fex-pages.sh" "$image"
    fi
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
    for round in 1 2; do python3 "$root/tests/probes/direct3d_check.py" "bundle/logs/run-$round.log"; done
    exit 0
elif [[ ${1:-} == --prepare-release ]]; then
    exec python3 "$root/tests/probes/direct3d_revisions.py" --prepare-release "${3:?missing revision}"
elif [[ ${1:-} == --revisions ]]; then
    shift
    export CAGE_REVISION_DIR="$work/revisions"
    exec python3 "$root/tests/probes/direct3d_revisions.py" "$@"
fi
python3 "$root/tests/probes/direct3d_recipe.py" > proof.json
target=oci
if [[ ${1:-} == --target ]]; then target=$2; shift 2; fi
bundle=dist/vulkanproof-1.0
if [[ $target == oci ]]; then
    args=()
    if [[ $# == 1 ]]; then args=(--runtime-image "$1"); fi
    python3 -m cage build proof.json --engine podman --workspace "$work" "${args[@]}" --output dist >build.json
    python3 -m cage run "$bundle" --graphics desktop --engine podman --network none \
        --renderer software --timeout 120 >run.json || { cat run.json; exit 1; }
    python3 -c 'import json; r=json.load(open("run.json")); print(r["stdout"], r["stderr"], sep="\n")' >run.log
else
    store="${CAGE_TEST_STORE:-$work/store}"
    python3 -m cage build proof.json --target "$target" --workspace "$work" \
        --flatpak-store "$store" --output dist >build.json
    export CAGE_RENDERER=software CAGE_GRAPHICS_DIAGNOSTICS=1
    case $target in
        flatpak)
            approval=()
            if [[ "$(uname -m)" == x86_64 ]]; then approval=(--multiarch-for local.cage.Direct3DQualification); fi
            python3 -m cage export flatpak "$bundle" "${approval[@]}" --flatpak-store "$store" --timeout 1800 \
                --output probe.flatpak >export.json
            export FLATPAK_USER_DIR="$store"
            branch=$(python3 -c 'import json; print(json.load(open("export.json"))["plan"]["target"]["branch"])')
            flatpak install --user --noninteractive -y --no-related --or-update flathub \
                "org.freedesktop.Platform.GL.default//$branch"
            flatpak install --user --noninteractive -y --no-deps --no-related "$work/probe.flatpak"
            cmd=(flatpak run --user --nodevice=dri local.cage.Direct3DQualification)
            ;;
        appimage)
            python3 -m cage export appimage "$bundle" --flatpak-store "$store" --allow-host-access \
                --tool-cache "${CAGE_TEST_TOOLS:-$work/tools}" --output probe.AppImage >export.json
            mkdir data cache extract
            export TMPDIR="$work/extract" APPIMAGE_EXTRACT_AND_RUN=1 XDG_DATA_HOME="$work/data" XDG_CACHE_HOME="$work/cache"
            cmd=(./probe.AppImage)
            ;;
        *) exit 2 ;;
    esac
    timeout -k 10 180 "${cmd[@]}" >run.log 2>&1 || { cat run.log; exit 1; }
fi
python3 "$root/tests/probes/direct3d_check.py" run.log
