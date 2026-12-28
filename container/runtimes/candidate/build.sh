#!/usr/bin/env bash
# Runs on an isolated, rootless worker. Its sole writable host mount is the input directory.
set -Eeuo pipefail
root="$(cd "$(dirname "$0")/../../.." && pwd)"
candidate="$(realpath "${1:?supply a prepared candidate directory}")"
cd "$root"
base="$(jq -er .baseImage "$candidate/inputs.json")"
config="$(jq -er .baseConfig "$candidate/inputs.json")"
snapshot="$(jq -er .debianSnapshot "$candidate/inputs.json")"
snapshot_hash="$(jq -er .debianInReleaseSha256 "$candidate/inputs.json")"
mapfile -t packages < <(jq -er '.debianPackages[]' "$candidate/inputs.json")
version="$(jq -er .source.version "$candidate/inputs.json")"
tag="$(jq -er .source.tag "$candidate/inputs.json")"
revision="$(jq -er .source.sourceRevision "$candidate/inputs.json")"
format="$(jq -er .format "$candidate/inputs.json")"
test "$(podman info --format '{{.Host.Security.Rootless}}')" = true
platform="$(jq -er .source.platform "$candidate/inputs.json")"
certs=()
case "$platform/$(uname -m)" in
    linux/amd64/x86_64) ;;
    linux/arm64/aarch64)
        # The minimal ARM base has the Debian signing keyring but no TLS roots.
        cp -L /etc/ssl/certs/ca-certificates.crt "$candidate/roots.crt"
        certs=(--volume "$candidate/roots.crt:/etc/ssl/certs/ca-certificates.crt:ro,Z") ;;
    *) echo "Candidate requires a native $platform worker" >&2; exit 1 ;;
esac
podman pull --platform "$platform" "$base"
test "$(podman image inspect "$base" --format '{{.Id}}')" = "${config#sha256:}"
name="cage-dependency-resolution-$(basename "$candidate")-$$"
trap 'podman rm --force --ignore "$name" >/dev/null 2>&1 || true' EXIT
timeout 15m podman run --rm --name "$name" --pull never --userns=keep-id --user 0:0 \
    --security-opt no-new-privileges --pids-limit 256 --http-proxy=false \
    "${certs[@]}" --image-volume ignore --entrypoint /bin/bash \
    --volume "$candidate/context/inputs:/inputs:Z" \
    --volume "$root/container/runtimes/candidate/resolve-debs.sh:/resolve-debs.sh:ro,Z" \
    "$base" /resolve-debs.sh "$snapshot" "$snapshot_hash" "${packages[@]}"
python3 -m runtime.release_candidate finalize "$candidate"
id="$(jq -er .id "$candidate/candidate.json")"
timeout 25m podman build --target "${platform#linux/}" --pull=never --format oci --network none --http-proxy=false \
    --volume "$candidate/context/inputs:/inputs:ro,Z" \
    --build-arg "BASE_IMAGE=$base" --build-arg "CANDIDATE_ID=$id" \
    --build-arg "SOURCE_REVISION=$revision" --build-arg "WINE_VERSION=$version" \
    --build-arg "UPSTREAM_TAG=$tag" \
    --build-arg "PRODUCER_FORMAT=$format" --build-arg "INSTALL_PACKAGES=${packages[*]}" \
    --iidfile "$candidate/config-id" "$candidate/context"
image="$(cat "$candidate/config-id")"
[[ "$image" == sha256:* ]] || image="sha256:$image"
python3 - "$candidate" "$image" "${platform#linux/}" <<'PY'
import sys
from pathlib import Path
from container.oci_transport import export_image
from runtime.release_candidate import write_json

destination = Path(sys.argv[1])
result = export_image("podman", sys.argv[2], destination / "runtime.oci.tar",
                      expected_config=sys.argv[2], architecture=sys.argv[3])
write_json(destination / "oci.json", result)
PY
