#!/bin/bash
# Installed producer and two consumers in a fresh, disconnected Linux namespace.
set -euo pipefail
if [[ ${1:-} != --owned ]]; then
    exec python scripts/qualification.py ${CAGE_TEST_EVIDENCE:+--evidence "$CAGE_TEST_EVIDENCE"} \
        -- bash "$0" --owned "$@"
fi
shift
store=$(realpath -e "${1:?pass the pinned Flatpak build store}")
tools=$(realpath -e "${2:-/usr/bin}")
LC_ALL=C lscpu | grep -E "^(Architecture|Model name|Vendor ID):"
tmp=${CAGE_TEST_WORK:?}/shared
mkdir -m700 "$tmp"
export PYTHONDONTWRITEBYTECODE=1
python -m pip install --no-index --no-cache-dir --no-build-isolation --no-deps --target "$tmp/wheel" \
    --config-settings=--global-option=build --config-settings=--global-option=--build-base="$tmp/build" \
    --config-settings=--global-option=egg_info --config-settings=--global-option=--egg-base="$tmp" .
mkdir -p "$tmp/inputs"
i686-w64-mingw32-gcc -s -Wl,--no-insert-timestamp -Wall -Wextra -Werror -DPORTABLE_GUI \
    tests/probes/dependency_order.c -o "$tmp/inputs/portable.exe" -lgdi32
python - "$store" "$tmp" <<'PY'
from pathlib import Path
import shutil
import sys
from artifact.desktop import validate_desktop_recipe
from builder.flatpak import ensure_target
from core.manifest import load_manifest
from runtime.arm64ec import materialize_payload
from runtime.desktop_launch import copy_file, digest_json, inventory_tree

store, tmp = map(Path, sys.argv[1:])
target = validate_desktop_recipe(load_manifest(Path("recipes/notepadplusplus-portable.cage.yaml")))
ensure_target(target, store, offline=True)
platform = store / "runtime" / target["platform"] / target["architecture"] / target["branch"] / target["platformCommit"] / "files"
wine = tmp / "inputs/stable"
if target.get("payload") == "rpm":
    wine = materialize_payload(store / "arm64ec")
else:
    base = store / "app" / target["base"] / target["architecture"] / target["baseBranch"] / target["baseCommit"] / "files"
    (wine / "bin").mkdir(parents=True)
    for tool in ("wine", "wineserver"):
        shutil.copy2(base / "bin" / tool, wine / "bin" / tool)
    for alias in ("wineboot", "winecfg"):
        (wine / "bin" / alias).symlink_to("wine")
    for folder in ("lib/wine", "share/wine"):
        shutil.copytree(base / folder, wine / folder, symlinks=True, copy_function=copy_file)

(tmp / "stable").symlink_to(wine)
(tmp / "platform").symlink_to(platform)
(tmp / "wine.sha").write_text(digest_json(inventory_tree(wine)))
(tmp / "platform.sha").write_text(digest_json(inventory_tree(platform, state_snapshot=True)))
PY
if [[ ${3:-} == --notepad ]]; then
    # Use a private Wine document in the disconnected namespace. No host portal,
    # filesystem override or workspace grant is available in this test.
    sources=$(realpath -e "${4:-$PWD}")
    python - "$tmp/inputs" "$sources" <<'PY'
import json
from pathlib import Path
import sys
from runtime.desktop_launch import copy_file
from core.manifest import load_manifest
from core.sources import sha256_file

inputs, sources = map(Path, sys.argv[1:])
for path, name in (("recipes/notepadplusplus-portable.cage.yaml", "editor"),
                   ("tests/fixtures/notepadplusplus-update.cage.yaml", "next")):
    recipe = load_manifest(Path(path)).to_dict()
    source, = recipe["sources"]
    archive = sources / source["path"]
    exe = sources / recipe["modules"][0]["mappings"][0]["source"] / "notepad++.exe"
    assert sha256_file(archive) == source["sha256"]
    assert sha256_file(exe) == recipe["modules"][-1]["file"]["sha256"]
    print(recipe["version"], "ZIP", source["sha256"], "EXE", recipe["modules"][-1]["file"]["sha256"])
    copy_file(archive, inputs / archive.name)
    recipe["desktop"]["updates"]["documents"] = ["drive_c/users/*/Documents/proof.txt"]
    for command in (recipe["launch"], recipe["entrypoints"][0]):
        command["args"].append(r"C:\users\Public\Documents\proof.txt")
    (inputs / (name + ".json")).write_text(json.dumps(recipe))
PY
    (
        workspace=$PWD
        cd "$tmp"
        export PYTHONPATH="$tmp/wheel"
        git init -q --bare publisher.git
        git init -q
        git remote add origin "$tmp/publisher.git"
        python -m cage revisions plan inputs/editor.json --initialize > inputs/plan.json
        CAGE_REVISION_PLAN="$tmp/inputs/plan.json" python "$workspace/scripts/collect-proof-evidence.py" \
            --source "$tmp/eager/notepadplusplus-portable-8.8.8" --destination "$CAGE_TEST_EVIDENCE/eager" \
            --build inputs/editor.json --workspace "$sources" --target flatpak \
            --flatpak-store "$store" >"$CAGE_TEST_EVIDENCE/eager-build.json"
        PYTHONPATH="$tmp/wheel:$workspace/scripts" python - <<'PY'
from artifact.revisions import read_build, revision_key
import json
import os
from pathlib import Path
from qualification import retire_stage

receipt = Path(os.environ["CAGE_TEST_EVIDENCE"]) / "eager-build.json"
recipe, _, provenance, fields = read_build(json.loads(receipt.read_text())["bundle"])
plan = json.loads(Path("inputs/plan.json").read_text())
assert revision_key(recipe) == plan["key"] and fields == dict(appRevision=1, components={})
assert provenance["appBuild"] == dict(appRevision=1, inputsSha256=plan["inputsSha256"], components={})
print("eager Flatpak matched", plan, flush=True)
retire_stage(Path("eager"))
PY
    )
fi
mkdir "$tmp/work"
mask=()
for path in /etc/flatpak /usr/share/flatpak/{remotes,preinstall}.d; do
    if [[ -d $path ]]; then mask+=(--tmpfs "$path"); fi
done
# Flatpak binds these five sysfs paths. FEX reads native CPU topology.
if [[ $(uname -m) == aarch64 ]]; then
    mask+=(--ro-bind /sys/devices/system/cpu /sys/devices/system/cpu)
fi
bwrap --unshare-user --unshare-net --unshare-pid --unshare-ipc --die-with-parent \
    --ro-bind /usr /usr --ro-bind /etc /etc --symlink usr/bin /bin --symlink usr/lib64 /lib64 \
    --symlink usr/lib /lib --proc /proc --dev /dev --dir /tmp --dir /run \
    --dir /sys/block --dir /sys/bus --dir /sys/class --dir /sys/dev --dir /sys/devices "${mask[@]}" \
    --dir /var/lib/flatpak --dir /var/tmp --bind "$tmp/work" /work --chdir /work \
    --ro-bind scripts/compose-flatpak-catalog.sh /proof/compose-flatpak-catalog.sh \
    --ro-bind "$(realpath -e "$tmp/platform")" /platform --ro-bind "$tmp/inputs" /inputs \
    --ro-bind "$(realpath -e "$tmp/stable")" /stable --ro-bind "$tools" /tools --ro-bind "$tmp/wheel" /wheel --ro-bind scripts/test-shared-flatpak.py /proof/test.py \
    --ro-bind scripts/proof_diagnostics.py /proof/gui.py \
    --clearenv --setenv PYTHONPATH /wheel --setenv PATH /tools:/usr/bin --setenv LANG C.UTF-8 \
    --setenv HOME /work/home --setenv DISPLAY :87 --setenv PYTHONDONTWRITEBYTECODE 1 \
    --setenv PLATFORM_DIGEST "$(cat "$tmp/platform.sha")" --setenv STABLE_DIGEST "$(cat "$tmp/wine.sha")" \
    python3 -u /proof/test.py
