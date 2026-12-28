#!/usr/bin/env bash
# One release per dispatch. The public Action handles all revision operations.
set -euo pipefail
case "$STAGE" in
    baseline) revision=1 ;;
    update|repeat) revision=2 ;;
    *) exit 2 ;;
esac
branch="cage-revisions-qa-$GITHUB_SHA"
work="$RUNNER_TEMP/ledger"
mirror="$RUNNER_TEMP/rehearsal.git"

case "$1" in
    prepare)
        if ! command -v x86_64-w64-mingw32-gcc >/dev/null || ! command -v i686-w64-mingw32-gcc >/dev/null; then
            sudo apt-get update
            sudo apt-get install -y gcc-mingw-w64-x86-64 gcc-mingw-w64-i686
        fi
        bash tests/smoke-direct3d.sh --prepare-release "$work" "$revision"
        sha256sum "$work/direct3d.exe" "$work/direct3d32.exe" "$work/proof.json"
        ;;
    mirror)
        # Give the single-job hook and topic-branch publisher a real, disposable
        # Git remote. Only the main-only writer may advance the upstream QA ref.
        git init -q --bare "$mirror"
        if [[ $STAGE != baseline ]]; then
            git -C "$mirror" fetch --no-tags "$(git remote get-url origin)" "refs/heads/$branch:refs/heads/$branch"
        fi
        git remote add rehearsal "$mirror"
        ;;
    check-plan)
        jq -e --argjson revision "$revision" '.appRevision == $revision' <<<"$PLAN"
        base=$(jq -r '.baseCommit // empty' <<<"$PLAN")
        if [[ $STAGE == baseline ]]; then
            test -z "$base"
        else
            previous=$(git show "$base:ledger.json" | jq -er --arg key "$(jq -r .key <<<"$PLAN")" '.records[$key].appRevision')
            if [[ $STAGE == update ]]; then test "$previous" = 1; else test "$previous" = 2; fi
        fi
        ;;
    build)
        jq -e --argjson plan "$PLAN" '. == $plan' "$CAGE_REVISION_PLAN"
        args=()
        if [[ "$TARGET" == oci ]]; then args+=("$LOCAL_IMAGE"); fi
        openbox >"$RUNNER_TEMP/openbox.log" 2>&1 &
        bash tests/smoke-direct3d.sh --release "$work" "$revision" --target "$TARGET" "${args[@]}"
        echo "$TARGET=passed" >> "$GITHUB_OUTPUT"
        ;;
    bundle)
        test "$(git -C "$mirror" rev-parse "refs/heads/$branch")" = "$COMMIT"
        if [[ $STAGE == repeat ]]; then
            test "$CHANGED" = false
            test "$COMMIT" = "$(jq -r .baseCommit <<<"$PLAN")"
        else
            test "$CHANGED" = true
            test "$(git -C "$mirror" show -s --format=%P "$COMMIT")" = "$(jq -r '.baseCommit // empty' <<<"$PLAN")"
        fi
        git -C "$mirror" bundle create "$RUNNER_TEMP/ledger.bundle" "refs/heads/$branch"
        ;;
    *) exit 2 ;;
esac
