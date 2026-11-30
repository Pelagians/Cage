#!/usr/bin/env bash
# Run the public case, receipt, status and read-only document fixture on a selected carrier.
set -euo pipefail
image="${1:?supply the exact candidate Wine image}"
cage_cli="${CAGE_CLI:-cage}"
engine="${CONTAINER_ENGINE:-podman}"
root="$(cd "$(dirname "$0")/.." && pwd)"
workspace="$(mktemp -d "${RUNNER_TEMP:-${TMPDIR:-/tmp}}/cage-core-proof.XXXXXX")"
echo "Cage core proof evidence: $workspace"
cd "$workspace"
printf '%s\n' "Cage case fixture" > payload.txt
printf 'CAGE_CASE_OK\r\n' > stale.txt
printf '%s\n' "granted bytes" > "Résumé Δ.txt"
printf '%s\n' "not granted" > not-granted.txt
# cmd.exe batch parsing expects CRLF, independent of checkout settings.
sed 's/\r\?$/\r/' "$root/tests/fixtures/cage-core-case.cmd" > probe.cmd
python3 - "$image" > case.cage.json <<'PY'
import json
import sys

exe = "C:/WINDOWS/System32/cmd.exe"
args = ["/d", "/c", r"C:\probe.cmd"]
print(json.dumps({
    "schemaVersion": "cage.app/v0", "name": "cage-core-proof", "version": "1",
    "runtime": {"provider": "wine", "version": "11.0", "image": sys.argv[1]},
    "compatibility": {"arch": "win64"},
    "modules": [
        {"type": "files", "mappings": [
            {"source": "probe.cmd", "target": "C:/Probe.cmd"},
            {"source": "payload.txt", "target": "C:/Case Proof/canonical.txt"},
            {"source": "payload.txt", "target": r"C:\case proof\MIXED name.txt"},
            {"source": "stale.txt", "target": "C:/CageReceipts/TOKEN.txt"},
        ]},
        {"type": "check", "file": {"path": "C:/CASE PROOF/mixed Name.txt", "exists": True}},
    ],
    "launch": {"entrypoint": exe, "args": [*args, "0"]},
    "entrypoints": [{"id": "exit37", "name": "Negative control", "executable": exe, "args": [*args, "37"]}],
}))
PY
"$cage_cli" build case.cage.json --engine "$engine" --workspace "$workspace" \
    --output "$workspace/dist" --module-cache-dir "$workspace/module-cache" --build-timeout 180 > build.json
bundle="$workspace/dist/cage-core-proof-1"
"$cage_cli" bundle verify "$bundle" > bundle.json
test -s "$bundle/prefix/system.reg"
test -s "$bundle/prefix/user.reg"
test -s "$bundle/prefix/userdef.reg"
test -f "$bundle/prefix/drive_c/Case Proof/MIXED name.txt"
test ! -e "$bundle/prefix/drive_c/case proof"
hash="$(sha256sum stale.txt | cut -d' ' -f1)"
for code in 0 37; do
    args=()
    if [[ "$code" == 37 ]]; then args+=(--entrypoint exit37); fi
    rc=0
    "$cage_cli" run "$bundle" --engine "$engine" --graphics headless --timeout 75 \
         --receipt C:/CageReceipts/token.txt --receipt-sha256 "$hash" \
         --receipt-output "$workspace/receipt-$code" "${args[@]}" "$workspace/Résumé Δ.txt" \
         > "run-$code.json" || rc=$?
    test "$rc" -eq "$code"
    cmp stale.txt "receipt-$code/data.bin"
done
python3 - <<'PY'
import json
from pathlib import Path

first, second = (json.loads(Path(f"run-{code}.json").read_text()) for code in (0, 37))
assert first["executionId"] != second["executionId"]
for code, result in ((0, first), (37, second)):
    assert result["taskExitCode"] == result["exitCode"] == code, result
    assert result["success"] == (code == 0), result
    assert result["receipt"]["independentlyVerified"], result
    assert "CAGE_CORE_TASK_COMPLETE" in result["applicationStdout"], result
PY
