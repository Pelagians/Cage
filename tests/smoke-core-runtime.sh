#!/usr/bin/env bash
# Run the public case, receipt, status and read-only document fixture on a selected carrier.
set -euo pipefail
root="$(cd "$(dirname "$0")/.." && pwd)"
if [[ ${1:-} != --owned ]]; then
    args=(--require build.json --require bundle.json)
    for test_case in amd64 exit37 pe32; do
        args+=(--require "run-$test_case.json" --require "receipt-$test_case/receipt.json" --require "receipt-$test_case/data.bin")
    done
    if [[ -n "${CAGE_CORE_PROOF_DIR:-}" ]]; then
        mkdir "$CAGE_CORE_PROOF_DIR"
        args+=(--evidence "$CAGE_CORE_PROOF_DIR")
    fi
    exec python3 "$root/scripts/qualification.py" "${args[@]}" -- bash "$0" --owned "$@"
fi
shift
image="${1:?supply the exact candidate Wine image}"
cage_cli="${CAGE_CLI:-cage}"
engine="${CONTAINER_ENGINE:-podman}"
workspace="${CAGE_TEST_WORK:?}"
evidence="${CAGE_TEST_EVIDENCE:?}"
cd "$workspace"
printf '%s\n' "Cage case fixture" > payload.txt
printf 'CAGE_CASE_OK\r\n' > stale.txt
printf '%s\n' "granted bytes" > "Résumé Δ.txt"
printf '%s\n' "not granted" > not-granted.txt
# cmd.exe batch parsing expects CRLF, independent of checkout settings.
sed 's/\r\?$/\r/' "$root/tests/fixtures/cage-core-case.cmd" > probe.cmd
python3 - "$image" "${CAGE_CANDIDATE_VERSION:-}" "${CAGE_CANDIDATE_CHANNEL:-}" > case.cage.json <<'PY'
import json
import sys

exe = "C:/WINDOWS/System32/cmd.exe"
args = ["/d", "/c", r"C:\probe.cmd"]
cwd = r"C:\cASe pROOf"
runtime = {"provider": "wine", "version": sys.argv[2] or "11.0", "image": sys.argv[1]}
if sys.argv[2]:
    runtime["channel"] = sys.argv[3]
print(json.dumps({
    "schemaVersion": "cage.app/v0", "name": "cage-core-proof", "version": "1",
    "runtime": runtime,
    "compatibility": {"arch": "win64"},
    "modules": [
        {"type": "files", "mappings": [
            {"source": "probe.cmd", "target": "C:/Probe.cmd"},
            {"source": "payload.txt", "target": "C:/Case Proof/canonical.txt"},
            {"source": "payload.txt", "target": r"C:\case proof\MIXED name.txt"},
            {"source": "stale.txt", "target": "C:/CageReceipts/TOKEN.txt"},
        ]},
        {"type": "check", "file": {"path": "C:/CASE PROOF/mixed Name.txt", "exists": True}},
        {"type": "registry", "changes": [
            {"action": "set", "key": r"HKCU\Software\CageCoreProof", "name": "Persisted",
             "type": "dword", "value": 37},
        ]},
    ],
    "launch": {"entrypoint": exe, "args": [*args, "0", "AMD64"], "workingDirectory": cwd},
    "entrypoints": [
        {"id": "exit37", "name": "Negative control", "executable": exe,
         "args": [*args, "37", "AMD64"], "workingDirectory": cwd},
        {"id": "pe32", "name": "PE32 control", "executable": "C:/windows/syswow64/cmd.exe",
         "args": [*args, "0", "x86"], "workingDirectory": cwd},
    ],
}))
PY
cp case.cage.json "$evidence/"
"$cage_cli" build case.cage.json --engine "$engine" --workspace "$workspace" \
    --output "$workspace/dist" --module-cache-dir "$workspace/module-cache" --timeout 180 > "$evidence/build.json"
bundle="$workspace/dist/cage-core-proof-1"
"$cage_cli" bundle verify "$bundle" > "$evidence/bundle.json"
test -s "$bundle/prefix/system.reg"
test -s "$bundle/prefix/user.reg"
test -s "$bundle/prefix/userdef.reg"
test -f "$bundle/prefix/drive_c/Case Proof/MIXED name.txt"
test ! -e "$bundle/prefix/drive_c/case proof"
hash="$(sha256sum stale.txt | cut -d' ' -f1)"
for test_case in amd64 exit37 pe32; do
    args=()
    code=0
    if [[ "$test_case" != amd64 ]]; then args+=(--entrypoint "$test_case"); fi
    if [[ "$test_case" == exit37 ]]; then code=37; fi
    rc=0
    "$cage_cli" run "$bundle" --engine "$engine" --graphics headless --timeout 75 \
         --receipt C:/CageReceipts/token.txt --receipt-sha256 "$hash" \
         --receipt-output "$evidence/receipt-$test_case" "${args[@]}" "$workspace/Résumé Δ.txt" \
         > "$evidence/run-$test_case.json" || rc=$?
    test "$rc" -eq "$code"
    cmp stale.txt "$evidence/receipt-$test_case/data.bin"
    cmp "Résumé Δ.txt" <(printf '%s\n' "granted bytes")
done
python3 - "$evidence" <<'PY'
import json
from pathlib import Path
import sys
from compat.static_analysis import pe_file_machine

evidence = Path(sys.argv[1])

for path, machine in (("system32", 0x8664), ("syswow64", 0x14c)):
    assert pe_file_machine(Path(f"dist/cage-core-proof-1/prefix/drive_c/windows/{path}/cmd.exe")) == machine
ids = set()
build = json.loads((evidence / "build.json").read_text())
assert build["execution"]["success"]
assert build["execution"]["taskExitCode"] == build["execution"]["containerExitCode"] == 0
for name, code in (("amd64", 0), ("exit37", 37), ("pe32", 0)):
    result = json.loads((evidence / f"run-{name}.json").read_text())
    ids.add(result["executionId"])
    assert result["taskExitCode"] == result["exitCode"] == code, result
    assert result["containerExitCode"] == 0, result
    assert result["success"] == (code == 0), result
    assert result["receipt"]["independentlyVerified"], result
    assert "CAGE_CORE_TASK_COMPLETE" in result["applicationStdout"], result
assert len(ids) == 3
PY
