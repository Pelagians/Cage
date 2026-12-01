#!/usr/bin/env bash
# Acceptance uses only the public producer release and public digest-pinned carrier.
set -Eeuo pipefail
root="$(cd "$(dirname "$0")/../../.." && pwd)"
tag="${1:?supply a CFW producer release tag}"
work="${2:?supply a new, short work directory}"
[[ "$tag" =~ ^cfw-foundation-v1-[a-f0-9]{64}$ ]]
mkdir "$work"
cd "$work"
work="$PWD"
unset GH_TOKEN GITHUB_TOKEN REGISTRY_AUTH_FILE HTTP_PROXY HTTPS_PROXY ALL_PROXY http_proxy https_proxy all_proxy NO_PROXY no_proxy
curl -fsSL --max-time 30 --max-filesize 262144 \
    "https://github.com/noahgiroux/CFW/releases/download/$tag/cfw-foundation.json" > release.json
expected="${tag#cfw-foundation-v1-}"
jq -e --arg tag "$tag" --arg digest "$expected" \
    '.publication.releaseTag == $tag and .profile.manifestSha256 == $digest' release.json >/dev/null
mkdir bin cache
printf '[network]\ndefault_rootless_network_cmd="slirp4netns"\n' > containers.conf
printf '#!/usr/bin/env bash\nexport CONTAINERS_CONF_OVERRIDE=%q\nexec %q --root %q --runroot %q --storage-driver overlay "$@"\n' \
    "$work/containers.conf" "$(command -v podman)" "$work/graph" "$work/run" > bin/podman
chmod 0755 bin/podman
export PATH="$work/bin:$PATH"
test "$(podman info --format '{{.Host.Security.Rootless}}')" = true
test -z "$(podman images -aq)"
test -z "$(podman ps -aq)"
test -z "$(find cache -mindepth 1 -print -quit)"

python3 - "$root/tests/fixtures/cage-cfw-7zip.cage.json" <<'PY'
import json
from pathlib import Path
import sys

recipe = json.loads(Path(sys.argv[1]).read_bytes())
target = json.loads(Path("release.json").read_bytes())["profile"]["runnerTarget"]
family = target["family"]
channel = {"wine-development": "development", "soda": "soda", "soda-experimental": "soda-experimental"}.get(family)
recipe["runtime"] = {"provider": "staging" if family == "wine-staging" else "wine",
                     "version": target["version"], "image": target["image"]}
if channel:
    recipe["runtime"]["channel"] = channel
recipe["desktop"] = {
    "id": "io.github.Pelagians.Cage.CFWReleaseProof", "name": "CFW release proof",
    "summary": "Verify a remotely adopted CFW foundation", "license": "LicenseRef-ProofFixture",
    "homepage": "https://github.com/Pelagians/Cage", "documentsDirectory": "Cage",
    "updates": {"profile": "cfw-release-proof/v1", "settings": [], "documents": []},
}
script = recipe["modules"][1]["mappings"][0]
guard = (r'reg query "HKCU\Software\Wine\DllOverrides" /v mscoree | '
         'findstr /r /c:"mscoree *REG_SZ *native *$" >NUL || exit /b 53\r\n')
script["content"] = script["content"].replace("@echo off\r\n", "@echo off\r\n" + guard, 1).replace(
    '>"C:\\CageReceipts\\verified.txt"', '>"C:\\cfw-state.txt" echo CFW_STATE_PERSISTED\r\n>"C:\\CageReceipts\\verified.txt"')
recipe["modules"][1]["mappings"].append({
    "target": "C:/restart-proof.cmd",
    "content": ("@echo off\r\n" + guard +
                r'findstr /x /c:"CFW_STATE_PERSISTED" C:\cfw-state.txt >NUL || exit /b 54' + "\r\n" +
                r'"C:\Program Files\7-Zip\7z.exe" t C:\cage-proof.7z >NUL || exit /b 55' + "\r\nexit /b 0\r\n"),
})
recipe["entrypoints"] = [{"id": "restart", "name": "Restart verification",
                          "executable": recipe["launch"]["entrypoint"], "args": ["/d", "/c", r"C:\restart-proof.cmd"]}]
Path("proof.cage.json").write_text(json.dumps(recipe))
PY

cage build proof.cage.json --engine podman --module-cache-dir "$work/cache" \
    --output "$work/dist" --build-timeout 1800 > build.json
bundle="$work/dist/cfw-7zip-verified-1"
cage bundle verify "$bundle" > bundle.json
jq -e --slurpfile release release.json \
    '.modules[0].install.runtimeArtifact == $release[0].profile' "$bundle/manifest.cage.json" >/dev/null
image="$(jq -er .profile.wineImage release.json)"
podman image inspect "$image" > image.json
jq -e --slurpfile entry release.json \
    '.[0] | .Digest == ($entry[0].profile.wineImage | split("@")[1]) and
     (.Id | sub("^sha256:"; "")) == ($entry[0].profile.runnerTarget.configId | sub("^sha256:"; ""))' image.json >/dev/null
test ! -e "$bundle/prefix/drive_c/cfw-state.txt"
receipt_hash=05a92502315de0098c70e0d877feb84f370c16670a87e76a3fb4b9181b36f1cc
cage run "$bundle" --engine podman --graphics headless --timeout 120 \
    --receipt C:/CageReceipts/verified.txt --receipt-sha256 "$receipt_hash" --receipt-output "$work/receipt" > run.json
printf '%s  receipt/data.bin\n' "$receipt_hash" | sha256sum -c
jq -e '.receipt.independentlyVerified' run.json >/dev/null
cage run "$bundle" --engine podman --graphics headless --bounded --timeout 120 --state-dir "$work/state" > first-start.json
cage run "$bundle" --engine podman --graphics headless --bounded --timeout 120 --state-dir "$work/state" \
    --entrypoint restart > restart.json
for run in run.json first-start.json restart.json; do
    jq -e --arg image "$image" \
        '.runtimeImage == $image and .success and .exitCode == 0 and .containerExitCode == 0 and .taskExitCode == 0' \
        "$run" >/dev/null
done
test -z "$(podman ps -aq)"

cache="$work/cache/cfw-runtime/$expected"
mkdir negative
jq '.runtime.image |= sub("[0-9a-f]{64}$"; "0000000000000000000000000000000000000000000000000000000000000000")' \
    proof.cage.json > negative/digest.cage.json
if cage plan negative/digest.cage.json > negative/digest.log 2>&1; then exit 1; fi
grep -F 'No published CFW foundation matches' negative/digest.log
printf 'tampered\n' > negative/bad.tgz
printf '{}\n' > negative/bad-manifest.json
if python3 "$cache/runtime_artifact.py" manifest-fields "$cache/runtime-profile.json" negative/bad-manifest.json \
    > negative/manifest.log 2>&1; then exit 1; fi
grep -Fi 'manifest' negative/manifest.log
if python3 "$cache/runtime_artifact.py" verify-extract "$cache/runtime-profile.json" "$cache/cfw-runtime-manifest.json" \
    "$cache/runtime.json" negative/bad.tgz negative/prefix > negative/archive.log 2>&1; then exit 1; fi
grep -F 'archive does not match manifest' negative/archive.log
loader=$(jq -er '.runnerBinding.observed.programs.wine.path | sub("/bin/[^/]+$"; "/lib/wine/i386-windows/ntdll.dll")' \
    "$cache/cfw-runtime-manifest.json")
if podman run --rm --network none --pull never --read-only --entrypoint /usr/bin/python3 \
    -e "CAGE_RUNTIME_IMAGE=$image" -v "$cache:/proof:ro" -v "$work/negative/bad.tgz:$loader:ro" "$image" \
    /proof/runtime_artifact.py verify-extract /proof/runtime-profile.json /proof/cfw-runtime-manifest.json \
    /proof/runtime.json /proof/cfw-runtime-prefix.tar.gz /tmp/must-not-exist > negative/loader.log 2>&1; then exit 1; fi
grep -F 'runner module differs from the bound producer' negative/loader.log
test ! -e negative/prefix
test -z "$(podman ps -aq)"
jq -n --arg image "$image" --arg manifest "$expected" --arg receipt "$receipt_hash" \
    '{status:"PASS",image:$image,foundationManifestSha256:$manifest,applicationReceiptSha256:$receipt,
      restart:"PASS",negativeControls:"PASS",containerCleanup:"PASS"}' > acquisition.json
