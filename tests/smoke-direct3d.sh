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
uname -m
getconf PAGE_SIZE
sha256sum direct3d.exe direct3d32.exe
if [[ ${1:-} == --prepare-release ]]; then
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
