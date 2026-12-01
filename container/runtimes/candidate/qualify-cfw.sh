#!/usr/bin/env bash
set -Eeuo pipefail
root="$(cd "$(dirname "$0")/../../.." && pwd)"
candidate="$(realpath "${1:?supply a qualified candidate}")"
cfw="$(realpath "${2:?supply the pinned CFW checkout}")"
baseline="${3:-}"
cd "$root"
evidence="$candidate/evidence"
CAGE_ISOLATED_STORE="$(realpath -m "${CAGE_QUALIFICATION_STORE:-$candidate/qualification-store}")"
export CAGE_ISOLATED_STORE
export PATH="$evidence/bin:$PATH"
unset HTTP_PROXY HTTPS_PROXY ALL_PROXY http_proxy https_proxy all_proxy NO_PROXY no_proxy
report="$candidate/qualification.json"
if [[ -n "$baseline" ]]; then
    python3 -m runtime.release_cfw baseline "$candidate" "$baseline" "$(git rev-parse HEAD)"
elif [[ "$(jq -er '.capabilities.coreExecution.status' "$report")" != PASS ]]; then
    exit 0
fi
version="$(jq -er .source.version "$report")"
family="$(jq -er .source.family "$report")"
runner_bound=false
if [[ -f "$cfw/compat/runner_identity.py" ]] &&
   [[ "$(python3 "$cfw/compat/runner_identity.py" interface)" == cfw.compatibility-contract/v4 ]]; then
    runner_bound=true
elif [[ "$family" != wine-development || "$version" != 11.* ]]; then
    python3 -m runtime.release_cfw record "$candidate" producer UNSUPPORTED 'The pinned CFW producer supports Wine Development only'
    exit 0
fi
manifest="$(jq -er .manifest "$report")"
config="$(jq -er .configId "$report")"
repository=ghcr.io/pelagians/cage-wine
if [[ "$family" == wine-staging ]]; then repository+=-staging; fi
image="$repository@$manifest"
revision="$(git -C "$cfw" rev-parse HEAD)"
if [[ -z "${CFW_CANDIDATE_INSTALLER:-}" ]] && ! command -v x86_64-w64-mingw32-gcc >/dev/null; then
    python3 -m runtime.release_cfw record "$candidate" producer 'INFRASTRUCTURE FAILURE' 'MinGW compiler unavailable'
    exit 0
fi
tag_status=0
if [[ -z "$baseline" ]]; then
    id="$(jq -er .candidateId "$report")"
    podman tag "$config" "$repository:ci-$id" || tag_status=$?
fi
if [[ "$tag_status" != 0 || "$(podman image inspect --format '{{.Digest}}' "$image")" != "$manifest" ]]; then
    python3 -m runtime.release_cfw record "$candidate" producer 'INFRASTRUCTURE FAILURE' 'Exact loaded image reference unavailable'
    exit 0
fi
args=("$image" "wine-$version")
if [[ "$runner_bound" == true ]]; then
    if [[ -z "$baseline" ]]; then python3 -m runtime.release_cfw target "$candidate"; fi
    args=(--target "$evidence/cfw-runner-target.json")
fi
if ! bash "$cfw/compat/qualify-cage-candidate.sh" "${args[@]}" "$evidence/cfw-producer" \
      > "$evidence/cfw-producer.log" 2>&1; then
    status='INFRASTRUCTURE FAILURE'
    detail='CFW producer exited without a completed workload status'
    if [[ -s "$evidence/cfw-producer/candidate-task-exit" ]]; then
        status='FAIL'
        detail='CFW producer workload failed; see cfw-producer logs'
    fi
    python3 -m runtime.release_cfw record "$candidate" producer "$status" "$detail" "$revision"
    exit 0
fi
if [[ "$runner_bound" == true ]]; then
    msi="$evidence/cfw-producer/cache/choc_install_files/$(python3 "$cfw/compat/runtime_inputs.py" get downloads powershell filename)"
    msi_hash="$(python3 "$cfw/compat/runtime_inputs.py" get downloads powershell sha256)"
    if ! (
        set -euo pipefail
        printf '%s  %s\n' "$msi_hash" "$msi" | sha256sum --check || exit
        bash "$cfw/compat/diagnostics/compile.sh" "$evidence/cfw-managed-tools" || exit
        mkdir "$evidence/cfw-managed-payload" || exit
        msiextract -C "$evidence/cfw-managed-payload" "$msi" || exit
        bash "$cfw/compat/diagnostics/qualify.sh" "$evidence/cfw-runner-target.json" "$evidence/cfw-managed-tools" \
            "$evidence/cfw-managed-payload/PowerShell/7" "$evidence/cfw-managed" "$evidence/cfw-producer" || exit
        jq -e '.["native-i686"].status == "PASS" and .["native-x86_64"].status == "PASS" and
            .framework.status == "PASS" and .modern.status == "PASS" and .["pwsh-x11"].status == "PASS"' \
            "$evidence/cfw-managed/observations/observations.json"
    ) > "$evidence/cfw-managed.log" 2>&1; then
        python3 -m runtime.release_cfw record "$candidate" producer FAIL 'Independent native or managed CFW proof did not pass'
        exit 0
    fi
fi
if ! python3 -m runtime.release_cfw fixture "$candidate" "$evidence/cfw-producer" "$revision" \
      > "$evidence/cfw-verification.log" 2>&1; then
    python3 -m runtime.release_cfw record "$candidate" producer FAIL 'Prepared foundation verification failed'
    exit 0
fi
cli="${CAGE_CLI:-cage}"
# Application adoption uses the verified archive. Reclaim the producer's
# task-owned working prefix before creating the independent application bundle.
find "$evidence/cfw-producer/prefix" -depth -delete
if timeout 20m "$cli" build "$evidence/cfw-7zip.cage.json" --engine podman --workspace "$evidence" \
        --output "$evidence/cfw-dist" --module-cache-dir "$evidence/cfw-module-cache" --build-timeout 1050 \
        > "$evidence/cfw-build.json" 2> "$evidence/cfw-build.log" &&
   timeout 4m "$cli" run "$evidence/cfw-dist/cfw-7zip-verified-1" --engine podman \
        --graphics headless --timeout 120 --receipt C:/CageReceipts/verified.txt \
        --receipt-sha256 05a92502315de0098c70e0d877feb84f370c16670a87e76a3fb4b9181b36f1cc \
        --receipt-output "$evidence/cfw-receipt" > "$evidence/cfw-run.json" &&
   jq -e --arg image "$image" \
      '.success and .runtimeImage == $image and .taskExitCode == 0 and .containerExitCode == 0 and .receipt.independentlyVerified' \
      "$evidence/cfw-run.json" >/dev/null; then
    python3 -m runtime.release_cfw record "$candidate" application PASS '7-Zip archive creation, validation and exact receipt'
else
    status=FAIL
    if jq -e '.execution.containerExitCode == 125 and .execution.taskExitCode == null' \
         "$evidence/cfw-build.json" >/dev/null 2>&1; then
        status='INFRASTRUCTURE FAILURE'
    fi
    python3 -m runtime.release_cfw record "$candidate" application "$status" 'Cage CFW workload failed; see cfw-build and cfw-run evidence'
fi
