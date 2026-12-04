#!/usr/bin/env bash
# Run from outside the source checkout, using an installed Cage and rootless Podman.
set -Eeuo pipefail
umask 077
family="${1:?runner family}"
output="${2:?new evidence directory}"
cache="${3:?private foundation cache}"
vendor="${4:?verified input directory}"
previous="${CAGE_MONO_PREVIOUS_PROOF:-}"
build_timeout="${CAGE_MONO_BUILD_TIMEOUT:-480}"
launch_timeout="${CAGE_MONO_LAUNCH_TIMEOUT:-180}"
[[ "$build_timeout" =~ ^[1-9][0-9]{0,3}$ && "$launch_timeout" =~ ^[1-9][0-9]{0,3}$ ]]
acquisition=(--foundation-offline)
[[ "${CAGE_MONO_ACQUIRE:-false}" != true ]] || acquisition=()
if [[ "$family" == soda-experimental && "${CAGE_INCLUDE_EXPERIMENTAL:-}" != true ]]; then
    echo 'Experimental requires CAGE_INCLUDE_EXPERIMENTAL=true' >&2
    exit 64
fi
mkdir "$output"
output="$(cd "$output" && pwd)"
opts=(--mono-foundation)
[[ "${CAGE_INCLUDE_EXPERIMENTAL:-}" != true ]] || opts+=(--include-experimental)
cage foundations "${opts[@]}" > "$output/constructions.json"
python3 - "$family" "$output" <<'PY'
import json
from pathlib import Path
import sys

from foundations.mono.producer import record

family, output = sys.argv[1], Path(sys.argv[2])
entries = json.loads((output / "constructions.json").read_bytes())["foundations"]
target, = [entry["target"] for entry in entries if entry["target"]["family"] == family]
channel = {"wine-development": "development", "soda": "soda", "soda-experimental": "soda-experimental"}.get(family)
for name, workload in record("workloads.json").items():
    recipe = workload["recipe"]
    recipe["runtime"] = {"provider": "staging" if family == "wine-staging" else "wine",
                         "version": target["version"], "image": target["image"],
                         "network": "none", "wineGraphics": "xwayland"}
    if channel:
        recipe["runtime"]["channel"] = channel
    (output / f"{name}.json").write_text(json.dumps(recipe, indent=2) + "\n")
    (output / f"{name}.receipt").write_text(workload["receipt"]["path"] + "\n" + workload["receipt"]["sha256"] + "\n")
PY
key="$(jq -er --arg family "$family" '.foundations[] | select(.target.family==$family) | .constructionSha256' \
    "$output/constructions.json")"
if [[ -n "$previous" && -d "$previous" ]] &&
    python3 -m foundations.mono.qualification_receipts check "$previous" "$family" "$key" &&
    python3 -m foundations.mono.qualification_receipts check-producer \
        "$output/constructions.json" "$cache" "$previous" "$family" "$key"; then
    jq -n --arg key "$key" '{constructionSha256:$key, status:"unchanged-qualified-inputs"}' \
        > "$output/selection.json"
    exit 0
fi
for app in 7zip jq; do
    /usr/bin/time -f '%e elapsed / %x exit' -o "$output/$app.time" \
        cage build "$output/$app.json" --mono-foundation --verified-chocolatey-inputs --engine podman \
        "${acquisition[@]}" --foundation-inputs "$vendor" --foundation-cache-dir "$cache" \
        --build-timeout "$build_timeout" --output "$output/bundles" > "$output/$app.build.json" 2> "$output/$app.build.log"
    bundle="$(jq -er '.bundle | select(. != "")' "$output/$app.build.json")"
    cp "$bundle/metadata/cfw-runtime-manifest.json" "$output/$app.foundation.json"
    cp "$bundle/metadata/chocolatey-package-evidence.json" "$output/$app.package.json"
    jq -e '.status == "passed" and (.requested | length > 0 and all(.[]; .verifiedBeforeExecution == true))' \
        "$output/$app.package.json" >/dev/null
    cp "$bundle/metadata/chocolatey-verified-inputs.json" "$output/$app.inputs.json"
    mapfile -t receipt < "$output/$app.receipt"
    for trial in 1 2; do
        directory="$output/$app-run-$trial"
        cage run "$bundle" --engine podman --network none --graphics headless --bounded --timeout "$launch_timeout" \
            --receipt "${receipt[0]}" --receipt-sha256 "${receipt[1]}" --receipt-output "$directory" \
            > "$directory.json" 2> "$directory.log"
        jq -e '.success and .receipt.independentlyVerified and
               ([.exitCode,.taskExitCode,.containerExitCode] == [0,0,0])' "$directory.json" >/dev/null
        if [[ "$app" == 7zip ]]; then
            7zz t "$directory/data.bin" > "$directory.archive-test"
            jq -j '.modules[1].mappings[0].content' "$output/$app.json" |
                cmp - <(7zz x -so "$directory/data.bin" input.txt)
        else
            printf '%s\n' '{"words":"Mono Chocolatey","sum":13}' | cmp - "$directory/data.bin"
        fi
    done
done
jq -e '.foundation.status == "cache-hit"' "$output/jq.build.json" >/dev/null
seven_zip="$(jq -er .bundle "$output/7zip.build.json")"
jq_app="$(jq -er .bundle "$output/jq.build.json")"
cmp "$seven_zip/metadata/cfw-runtime-manifest.json" "$jq_app/metadata/cfw-runtime-manifest.json"
python3 -m foundations.mono.qualification_receipts check-producer \
    "$output/constructions.json" "$cache" "$output" "$family" "$key"
test ! -e "$seven_zip/prefix/drive_c/ProgramData/chocolatey/lib/jq"
test ! -e "$jq_app/prefix/drive_c/ProgramData/chocolatey/lib/7zip.install"
jq -n --arg family "$family" --arg key "$key" \
    '{family:$family, constructionSha256:$key, publicWorkloads:"PASS"}' > "$output/local-qualification.json"
python3 -m foundations.mono.qualification_receipts write "$output"
