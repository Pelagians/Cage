#!/bin/bash
# Installed producer and two consumers in a fresh, disconnected Linux namespace.
set -euo pipefail
store=$(realpath -e "${1:?pass the pinned Flatpak build store}")
tools=$(realpath -e "${2:-/usr/bin}")
tmp=$(mktemp -d)
trap 'rm -rf -- "$tmp"' EXIT
python -m pip install --no-build-isolation --no-deps --target "$tmp/wheel" .
mkdir -p "$tmp/inputs/stable"/{bin,lib,share}
python - "$store" "$tmp" <<'PY'
from pathlib import Path
import shutil
import sys
from artifact.desktop import desktop_target
from builder.flatpak import ensure_target
from runtime.desktop_launch import digest_json, inventory_tree

store, tmp = map(Path, sys.argv[1:])
target = desktop_target()
ensure_target(target, store, offline=True)
base = store / "app" / target["base"] / "x86_64" / target["baseBranch"] / target["baseCommit"] / "files"
platform = store / "runtime" / target["platform"] / "x86_64" / target["branch"] / target["platformCommit"] / "files"
wine = tmp / "inputs/stable"
for tool in ("wine", "wineserver"):
    shutil.copy2(base / "bin" / tool, wine / "bin" / tool)
for alias in ("wineboot", "winecfg"):
    (wine / "bin" / alias).symlink_to("wine")
for folder in ("lib/wine", "share/wine"):
    shutil.copytree(base / folder, wine / folder, symlinks=True)
(tmp / "platform").symlink_to(platform)
(tmp / "wine.sha").write_text(digest_json(inventory_tree(wine)))
(tmp / "platform.sha").write_text(digest_json(inventory_tree(platform, state_snapshot=True)))
PY
mask=()
for path in /etc/flatpak /usr/share/flatpak/{remotes,preinstall}.d; do
    if [[ -d $path ]]; then mask+=(--tmpfs "$path"); fi
done
# Flatpak 1.14 binds these five paths unconditionally. Keep them empty.
bwrap --unshare-user --unshare-net --unshare-pid --unshare-ipc --die-with-parent \
    --ro-bind /usr /usr --ro-bind /etc /etc --symlink usr/bin /bin --symlink usr/lib64 /lib64 \
    --symlink usr/lib /lib "${mask[@]}" --proc /proc --dev /dev --dir /tmp --dir /run \
    --dir /sys/block --dir /sys/bus --dir /sys/class --dir /sys/dev --dir /sys/devices \
    --dir /var/lib/flatpak --dir /var/tmp --dir /work --chdir /work \
    --ro-bind "$(realpath -e "$tmp/platform")" /platform --ro-bind "$tmp/inputs" /inputs \
    --ro-bind "$tools" /tools --ro-bind "$tmp/wheel" /wheel --ro-bind scripts/test-shared-flatpak.py /test.py \
    --clearenv --setenv PYTHONPATH /wheel --setenv PATH /usr/bin --setenv LANG C.UTF-8 \
    --setenv HOME /work/home --setenv DISPLAY :87 --setenv PYTHONDONTWRITEBYTECODE 1 \
    --setenv PLATFORM_DIGEST "$(cat "$tmp/platform.sha")" --setenv STABLE_DIGEST "$(cat "$tmp/wine.sha")" \
    python3 -u /test.py
