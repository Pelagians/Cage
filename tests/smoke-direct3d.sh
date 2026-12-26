#!/usr/bin/env bash
# Private test inputs only. Run inside an X11 session with rootless Podman.
set -euo pipefail
root="$(cd "$(dirname "$0")/.." && pwd)"
workspace="${RUNNER_TEMP:-$root/.cage}"
mkdir -p "$workspace"
work="$(mktemp -d "$workspace/cage-direct3d.XXXXXX")"
echo "Direct3D proof in $work"
cd "$work"
export PYTHONPATH="$root"
x86_64-w64-mingw32-gcc -Wall -Wextra -Werror "$root/tests/probes/direct3d.c" \
    -o direct3d.exe -ld3d11 -ld3d12 -ldxgi
curl --fail --location --retry 3 -O https://github.com/doitsujin/dxvk/releases/download/v3.2.1/dxvk-3.2.1.tar.gz
curl --fail --location --retry 3 -O https://github.com/HansKristian-Work/vkd3d-proton/releases/download/v3.2/vkd3d-proton-3.2.tar.zst
python3 "$root/tests/probes/direct3d_recipe.py" > proof.json
args=()
if [[ $# == 1 ]]; then args=(--runtime-image "$1"); fi
python3 -m cage build proof.json --engine podman --workspace "$work" "${args[@]}" --output dist >build.json
python3 -m cage run dist/vulkanproof-1.0 --graphics desktop --engine podman --network none \
    --renderer software --timeout 120 > run.json || { cat run.json; exit 1; }
python3 - <<'PY'
import json
from pathlib import Path

run = json.loads(Path("run.json").read_text())
print(run["stdout"])
for marker in ("DXGI adapter: llvmpipe", "D3D11 red pixel + present OK", "D3D12 green pixel + present OK"):
    if marker not in run["stdout"]:
        raise SystemExit(f"Missing {marker}\n{run['stderr']}")
PY
