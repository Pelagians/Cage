#!/usr/bin/env bash
# Run on an authorized private worker with Cage installed. Nothing is published.
set -Eeuo pipefail
umask 077
family="${1:?runner family required}"
inputs="$(realpath "${2:?directory of authorized originals required}")"
authorization="$(realpath "${3:?local use authorization required}")"
work="$(realpath -m "${4:?new short proof directory required}")"
cage="${CAGE_CLI:-cage}"
podman="$(command -v podman)"
runroot="$work/run"
test "${#runroot}" -le 50
mkdir "$work"
cd "$work"
mkdir bin
printf '#!/usr/bin/env bash\nexec %q --root %q --runroot %q --storage-driver overlay "$@"\n' \
    "$podman" "$work/graph" "$runroot" > bin/podman
chmod 0755 bin/podman
export PATH="$work/bin:$PATH"
test "$(podman info --format '{{.Host.Security.Rootless}}')" = true
test -z "$(podman images -aq)"
test -z "$(podman ps -aq)"
test ! -e "$work/foundations"
"$cage" foundations --include-experimental > definitions.json
python3 - "$family" <<'PY'
import json
from pathlib import Path
import sys

plans = json.loads(Path("definitions.json").read_bytes())["foundations"]
target, = (item["target"] for item in plans if item["target"]["family"] == sys.argv[1])
channel = {"wine-development": "development", "soda": "soda", "soda-experimental": "soda-experimental"}.get(sys.argv[1])
runtime = {"provider": "staging" if sys.argv[1] == "wine-staging" else "wine",
           "version": target["version"], "image": target["image"]}
if channel:
    runtime["channel"] = channel
registry = (r'reg query "HKCU\Software\Wine\DllOverrides" /v mscoree | '
            'findstr /r /c:"mscoree *REG_SZ *native *$" >NUL || exit /b 53')
create = [
    "@echo off", registry,
    r'"C:\Program Files\7-Zip\7z.exe" a C:\proof.7z C:\input.txt >NUL || exit /b 51',
    r'"C:\Program Files\7-Zip\7z.exe" t C:\proof.7z >NUL || exit /b 52',
    r'>"C:\state.txt" echo managed-state',
    r'if not exist "C:\CageReceipts" mkdir "C:\CageReceipts"',
    r'>"C:\CageReceipts\verified.txt" echo CFW_7ZIP_PASS', "exit /b 0",
]
restart = [
    "@echo off", registry, r'findstr /x /c:"managed-state" C:\state.txt >NUL || exit /b 54',
    r'"C:\Program Files\7-Zip\7z.exe" t C:\proof.7z >NUL || exit /b 55', "exit /b 0",
]
command = r"C:\windows\system32\cmd.exe"
for name in ("first", "second"):
    recipe = {
        "schemaVersion": "cage.app/v0", "name": name, "version": "1", "runtime": runtime,
        "build": {"network": "bridge"},
        "desktop": {"id": "io.github.Pelagians.Cage.LocalFoundationProof", "name": name,
                    "summary": "Local foundation proof", "license": "LicenseRef-ProofFixture",
                    "homepage": "https://github.com/Pelagians/Cage", "documentsDirectory": "Cage",
                    "updates": {"profile": "local-cfw-proof/v1", "settings": [], "documents": []}},
        "modules": [{"type": "chocolatey", "install": {"packages": ["7zip.install"]}},
                    {"type": "files", "mappings": [
                        {"target": "C:/input.txt", "content": "Synthetic archive input\r\n"},
                        {"target": "C:/create.cmd", "content": "\r\n".join(create) + "\r\n"},
                        {"target": "C:/restart.cmd", "content": "\r\n".join(restart) + "\r\n"},
                    ]}],
        "launch": {"entrypoint": command, "args": ["/d", "/c", r"C:\create.cmd"]},
        "entrypoints": [{"id": "restart", "name": "Restart check", "executable": command,
                         "args": ["/d", "/c", r"C:\restart.cmd"]}],
    }
    Path(name + ".json").write_text(json.dumps(recipe))
PY

common=(--engine podman --build-timeout 5400 --local-foundation --foundation-cache-dir "$work/foundations")
started=$SECONDS
"$cage" build first.json "${common[@]}" --foundation-inputs "$inputs" --foundation-authorization "$authorization" > cold.json
cold_seconds=$((SECONDS - started))
jq -e '.execution.success and .foundation.status == "constructed"' cold.json >/dev/null
first="$(jq -er .bundle cold.json)"
receipt=05a92502315de0098c70e0d877feb84f370c16670a87e76a3fb4b9181b36f1cc
"$cage" run "$first" --engine podman --graphics headless --timeout 120 \
    --receipt C:/CageReceipts/verified.txt --receipt-sha256 "$receipt" --receipt-output "$work/receipt" > first-run.json
jq -e '.success and .receipt.independentlyVerified and .taskExitCode == 0 and .containerExitCode == 0' first-run.json
printf '%s  receipt/data.bin\n' "$receipt" | sha256sum --check
"$cage" run "$first" --engine podman --graphics headless --bounded --timeout 120 --state-dir "$work/first-state" > first-state.json
"$cage" run "$first" --engine podman --graphics headless --bounded --timeout 120 --state-dir "$work/first-state" \
    --entrypoint restart > restart.json
jq -e '.success and .taskExitCode == 0 and .containerExitCode == 0' restart.json

# No authorization or inputs are provided to the second build; only a verified
# cache hit can succeed. Foundation acquisition is offline, package install is not.
started=$SECONDS
"$cage" build second.json "${common[@]}" --foundation-offline > warm.json
warm_seconds=$((SECONDS - started))
jq -e '.execution.success and .foundation.status == "cache-hit"' warm.json
second="$(jq -er .bundle warm.json)"
jq -e --slurpfile original "$first/manifest.cage.json" \
    '.modules[0].install.runtimeArtifact == $original[0].modules[0].install.runtimeArtifact' "$second/manifest.cage.json"
rc=0
"$cage" run "$second" --engine podman --graphics headless --bounded --timeout 120 --state-dir "$work/second-state" \
    --entrypoint restart > second-state.json || rc=$?
test "$rc" -eq 54
jq -e '.taskExitCode == 54 and .containerExitCode == 0' second-state.json
test ! -e "$first/prefix/drive_c/state.txt" && test ! -e "$second/prefix/drive_c/state.txt"
test -z "$(podman ps -aq)"
jq -n --arg family "$family" --slurpfile cold cold.json --slurpfile warm warm.json \
    --argjson coldBuildSeconds "$cold_seconds" --argjson warmBuildSeconds "$warm_seconds" \
    '{runnerFamily:$family, producer:"PASS", consumer:"PASS", publication:"LOCAL ONLY",
      cold:$cold[0].foundation, warm:$warm[0].foundation, coldBuildSeconds:$coldBuildSeconds, warmBuildSeconds:$warmBuildSeconds,
      restart:"PASS", isolation:"PASS", cleanup:"PASS"}' > qualification.json
