#!/usr/bin/env bash
# Run as an unprivileged consumer without credentials, an archive, or preloaded layers.
set -Eeuo pipefail
root="$(cd "$(dirname "$0")/../../.." && pwd)"
proof="$(realpath "${1:?supply published qualification and OCI records}")"
export CAGE_CORE_PROOF_DIR="$proof/core"
store="$proof/store"
mkdir "$store" "$proof/bin"
real_podman="$(command -v podman)"
printf '#!/bin/bash\nexec %q --root %q --runroot %q --storage-driver overlay "$@"\n' \
    "$real_podman" "$store/graph" "$store/run" > "$proof/bin/podman"
chmod 0755 "$proof/bin/podman"
export PATH="$proof/bin:$PATH"
export CONTAINER_ENGINE=podman
test "$(podman info --format '{{.Host.Security.Rootless}}')" = true
test -z "$(podman images -aq)"
test -z "$(podman ps -aq)"
unset HTTP_PROXY HTTPS_PROXY ALL_PROXY http_proxy https_proxy all_proxy NO_PROXY no_proxy
export CAGE_CANDIDATE_VERSION="$(jq -er .recipeRuntime.version "$proof/qualification.json")"
export CAGE_CANDIDATE_CHANNEL="$(jq -er .recipeRuntime.channel "$proof/qualification.json")"
image="$(jq -er .publishedImage "$proof/qualification.json")"
repository="$(python3 -m runtime.catalog --published-repository "$(jq -er .source.family "$proof/qualification.json")")"
test "$image" = "$repository@$(jq -er .manifest "$proof/qualification.json")"
timeout 500 bash "$root/tests/smoke-core-runtime.sh" "$image" > "$proof/acquisition.log" 2>&1
podman image inspect "$image" > "$proof/image.json"
python3 - "$proof" <<'PY'
import json
from pathlib import Path
import sys

root = Path(sys.argv[1])
def read(name):
    return json.loads((root / name).read_text())

qualified = read("qualification.json")
transport = read("oci.json")
image, = read("image.json")
expected_layers = [layer["diffId"] for layer in transport["layers"]]
if (image["Digest"] != qualified["manifest"] or transport["transportManifest"] != qualified["manifest"]
        or "sha256:" + image["Id"].removeprefix("sha256:") != qualified["configId"]
        or transport["configId"] != qualified["configId"] or image["RootFS"]["Layers"] != expected_layers
        or image["Os"] + "/" + image["Architecture"] != transport["platform"]
        or image["Labels"]["io.cage.runtime.candidate"] != qualified["candidateId"]):
    raise SystemExit("Cage's pulled image differs from qualification evidence")
for name in ("amd64", "exit37", "pe32"):
    if read(f"core/run-{name}.json")["runtimeImage"] != qualified["publishedImage"]:
        raise SystemExit(f"Acquisition fixture used a different image: {name}")

receipt = {key: qualified[key] for key in ("candidateId", "manifest", "configId")}
receipt["status"] = "PASS"
(root / "acquisition.json").write_text(json.dumps(receipt, indent=2, sort_keys=True) + "\n")
PY
