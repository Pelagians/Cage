#!/usr/bin/env bash
set -Eeuo pipefail
root="$(cd "$(dirname "$0")/../../.." && pwd)"
candidate="$(realpath "${1:?supply a built candidate directory}")"
cd "$root"
evidence="$candidate/evidence"
mkdir "$evidence"
CAGE_ISOLATED_STORE="$(realpath -m "${CAGE_QUALIFICATION_STORE:-$candidate/qualification-store}")"
export CAGE_ISOLATED_STORE
mkdir "$CAGE_ISOLATED_STORE" "$evidence/bin"
real_podman="$(command -v podman)"
printf '[network]\ndefault_rootless_network_cmd="slirp4netns"\n' > "$evidence/containers.conf"
printf '#!/bin/bash\nexport CONTAINERS_CONF_OVERRIDE=%q\nexec %q --root "$CAGE_ISOLATED_STORE/graph" --runroot "$CAGE_ISOLATED_STORE/run" --storage-driver overlay "$@"\n' \
    "$evidence/containers.conf" "$real_podman" > "$evidence/bin/podman"
chmod 0755 "$evidence/bin/podman"
export PATH="$evidence/bin:$PATH"
export CONTAINER_ENGINE=podman
export CAGE_CORE_PROOF_DIR="$evidence/core"
unset HTTP_PROXY HTTPS_PROXY ALL_PROXY http_proxy https_proxy all_proxy NO_PROXY no_proxy
config="$(jq -er .configId "$candidate/oci.json")"
archive_hash="$(jq -er .archiveSha256 "$candidate/oci.json")"
manifest="$(jq -er .transportManifest "$candidate/oci.json")"
id="$(jq -er .id "$candidate/candidate.json")"
repository="$(python3 -m runtime.catalog --published-repository "$(jq -er .source.family "$candidate/candidate.json")")"
image="$repository@$manifest"
export CAGE_CANDIDATE_VERSION="$(jq -er .source.version "$candidate/candidate.json")"
export CAGE_CANDIDATE_CHANNEL="$(jq -er '.channel // "development"' "$candidate/candidate.json")"
oci=0
core=125
mono=125
if [[ "$(podman images --format '{{.ID}}')" ]] || [[ "$(podman ps -aq)" ]]; then
    echo 'qualification container store was not empty' >&2
    exit 1
fi
python3 - "$candidate" "$config" "$archive_hash" > "$evidence/import.log" 2>&1 <<'PY' || oci=$?
import sys
from pathlib import Path
from container.oci_transport import import_image
from runtime.release_candidate import write_json

directory = Path(sys.argv[1])
try:
    result = import_image("podman", directory / "runtime.oci.tar", expected_config=sys.argv[2],
                          architecture="amd64", expected_sha256=sys.argv[3])
    if result["installedManifest"] != result["transportManifest"]:
        raise ValueError("loaded runtime manifest differs from the verified transport manifest")
except ValueError as error:
    print(error, file=sys.stderr)
    raise SystemExit(75 if "not enough space" in str(error) else 65)
write_json(directory / "evidence/import.json", result)
PY
if [[ "$oci" == 0 ]]; then
    if ! podman tag "$config" "$repository:ci-$id" ||
       [[ "$(podman image inspect --format '{{.Digest}}' "$image")" != "$manifest" ]]; then
        python3 -m runtime.release_report "$candidate" 1 "$core" "$mono"
        exit 0
    fi
    if [[ "$(podman image inspect --format '{{index .Config.Labels "io.cage.runtime.candidate"}}' "$image")" != "$id" ]]; then
        echo 'Carrier label does not bind the candidate definition' >> "$evidence/import.log"
        python3 -m runtime.release_report "$candidate" 65 "$core" "$mono"
        exit 0
    fi
    core=0
    timeout 500 bash tests/smoke-core-runtime.sh "$image" > "$evidence/core.log" 2>&1 || core=$?
    if [[ "$core" == 0 ]]; then
        # The smoke script verified this task-owned prefix; retain its reports and receipts.
        find "$evidence/core/dist/cage-core-proof-1/prefix" -depth -delete
    fi
    if [[ -n "${CAGE_MANAGED_PROBE_EXE:-}" ]] || command -v mcs >/dev/null; then
        mono=0
        timeout 460 bash container/runtimes/candidate/probe-mono.sh "$image" "$evidence/mono" \
            > "$evidence/mono.log" 2>&1 || mono=$?
    else
        mono=127
    fi
fi
python3 -m runtime.release_report "$candidate" "$oci" "$core" "$mono"
