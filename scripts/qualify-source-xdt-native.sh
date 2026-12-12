#!/usr/bin/env bash
# Private producer probe. The staged inputs must come from the reviewed source-XDT build.
set -euo pipefail
umask 077
stage="$1" store="$2" context="$3" receipt="$4" build="$5"
mode="${6:-cold}"
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
export FLATPAK_USER_DIR="$store"
case "$mode" in
    cold|resume) test ! -e "$stage/qualification" && test ! -e "$stage/proofs" ;;
    packages) test -s "$stage/proofs.json" && test -d "$stage/qualification/drive_c" ;;
    inputs) ;;
    *) exit 2 ;;
esac
test -s "$stage/shim-build/probe32.exe" && test -s "$stage/shim-build/probe64.exe"
(cd "$stage/xdt-feed"; sha256sum -c - <<'HASHES'
b8ad51b023bfdf6082a4469fb10ee52b2216305d7358f4d5df416189950a8bfc  cage-xdt-rebuilt-invalid.1.0.0.nupkg
6b767089bd4580b756c46271018e41660f4eb3219ae16b6c403af14c03830a8e  cage-xdt-rebuilt-malformed.1.0.0.nupkg
b81ba6b923fe7b7a36480ea0027f495b838b00e96031fb9750b10fa0f48b7185  cage-xdt-rebuilt-missing.1.0.0.nupkg
7e7b93a3dc82fd1cf8e72cb72a0cb2e5482959fed0c755380c5efae69ef141d4  cage-xdt-rebuilt-valid.1.0.0.nupkg
HASHES
)
sha256sum "$receipt" "$build" "$0"

python3 - "$stage" "$receipt" "$build" "$here/../foundations/mono/source-xdt-chain-lock.json" "$here/../foundations/mono" <<'PY'
import hashlib, json, sys
from pathlib import Path
stage, receipt, build, lock, mono = map(Path, sys.argv[1:])
def digest(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()
def require(condition, reason):
    if not condition:
        raise SystemExit(reason)
def stage_script(name, data):
    path = stage / name
    if path.exists():
        require(path.is_file() and not path.is_symlink() and path.read_bytes() == data,
                f"existing stage script changed: {name}")
    else:
        with path.open('xb') as out:
            out.write(data)
plan = json.loads(receipt.read_bytes())['plan']
build = json.loads(build.read_bytes())
require(build['dependencyLockSha256'] == digest(lock), "source chain lock changed")
require(plan['target']['architecture'] == 'x86_64' and plan['target']['graphics'] == 'x11',
        "requires the reviewed native x86_64 X11 receipt")
dependencies = plan['foundation']['construction']['dependencies']
for key in ('chocolatey', 'mono', 'powershell', 'synchro32', 'synchro64'):
    spec = dependencies[key]
    filename = spec['filename']
    require(Path(filename).name == filename and digest(stage / 'dependencies' / filename) == spec['sha256'],
            f"native provisioning dependency changed: {key}")
for filename, expected in build['assemblies'].items():
    require(Path(filename).name == filename and digest(stage / 'cli' / filename) == expected,
            f"rebuilt assembly changed: {filename}")
locked = json.loads(lock.read_bytes())
require(digest(stage / 'cli/Microsoft.Web.XmlTransform.dll') == locked['xdtAssemblySha256'], "source XDT changed")
require(digest(stage / 'cli/tools/shimgen.exe') == locked['openShimSha256'], "open shim changed")
for name in ('provision.sh', 'fixture.py'):
    stage_script(name, (mono / name).read_bytes())
qualify = (mono / 'qualify.sh').read_text()
version = 'version=2.7.4-cage-scoop'
display = 'xset q > /work/proofs/display.log'
require(qualify.count(version) == qualify.count(display) == 1, "unexpected shared qualification script")
stage_script('qualify-native-source-xdt.sh', qualify.replace(version, 'version=2.7.4-cage-source-xdt').replace(
    display, """python3 - <<'X11' > /work/proofs/display.log
import ctypes
x11 = ctypes.CDLL('libX11.so.6')
x11.XOpenDisplay.restype = ctypes.c_void_p
assert x11.XOpenDisplay(None), 'private X11 display unavailable'
print('private X11 connected')
X11""").encode())
PY
if [[ "$mode" == inputs ]]; then
    printf 'Pinned staging inputs verified; no execution credit\n'
    exit 0
fi
test -n "${DISPLAY:-}" && test -n "${XAUTHORITY:-}"

commits="$(jq -er '.plan.foundation.construction.targetCommits | select(length == 3) | to_entries[] | [.key,.value] | @tsv' "$receipt")"
while IFS=$'\t' read -r ref commit; do
    [[ "$(flatpak info --user --show-commit "$ref")" == "$commit" ]]
done <<< "$commits"

sandbox=(flatpak build --readonly --die-with-parent --unshare=network --share=ipc --socket=x11
    --env=PATH=/app/bin:/usr/bin --env=HOME=/work/home
    "--bind-mount=/work=$stage" "$context")
"${sandbox[@]}" bash -ec '
printf "wine-version %s\n" "$(wine --version)"
for tool in wine wineboot winepath wineconsole wineserver; do
    printf "%s " "$tool"; sha256sum "$(readlink -f "$(command -v "$tool")")"
done
find /app/lib/wine -name "ntdll.*" -type f -print0 | sort -z | xargs -0 -r sha256sum
' > "$stage/runtime-observation.txt"
jq -er '.plan.foundation.construction.loaderInventory[]' "$receipt" | cmp - "$stage/runtime-observation.txt"

read -r references method version msi digest < <(
    jq -er '.plan.foundation.construction.componentLocks | [.monoReferences,.mono.method,.mono.version,.mono.path,.mono.sha256] | @tsv' "$receipt")
if [[ "$mode" == cold ]]; then
    test ! -e "$stage/prefix"
    "${sandbox[@]}" bash /work/provision.sh "$references" "$method" "$version" "$msi" "$digest"
else
    test -d "$stage/prefix/drive_c"
    test "$(cat "$stage/mono-payload.sha256")" = "$digest  $msi"
fi
python3 - "$stage" "$build" <<'PY'
import hashlib, json, sys
from pathlib import Path
stage, build = map(Path, sys.argv[1:])
install = stage / 'prefix/drive_c/ProgramData/chocolatey'
assemblies = json.loads(build.read_bytes())['assemblies']
for name, expected in assemblies.items():
    assert hashlib.sha256((install / name).read_bytes()).hexdigest() == expected
assert list((stage / 'prefix').rglob('Microsoft.Web.XmlTransform.dll')) == [install / 'Microsoft.Web.XmlTransform.dll']
PY
if [[ "$mode" != packages ]]; then
    "${sandbox[@]}" bash /work/qualify-native-source-xdt.sh scoop
fi

"${sandbox[@]}" bash -ec '
export WINEPREFIX=/work/qualification WINEARCH=win64 WINEDEBUG=-all
export ChocolateyInstall="C:\ProgramData\chocolatey"
trap "wineserver -k || true" EXIT
cd "$WINEPREFIX/drive_c"
mkdir -p XdtFeed
cp /work/xdt-feed/*.nupkg XdtFeed/
for case in valid invalid missing malformed; do
  package=cage-xdt-rebuilt-$case
  MONO_LOG_LEVEL=debug MONO_LOG_MASK=asm timeout -k 5 120 wineconsole \
    "C:\ProgramData\chocolatey\choco.exe" install "$package" \
    --allow-unofficial-build --use-system-powershell --version 1.0.0 --source "C:\XdtFeed" --limit-output -y \
    > "/work/proofs/xdt-$case.log" 2>&1
  python3 - "$case" "ProgramData/chocolatey/lib/$package/tools/settings.config" <<'"'"'PY'"'"'
from pathlib import Path
import sys
from xml.etree.ElementTree import parse
case, filename = sys.argv[1:]
path = Path(filename)
if case == "missing":
    assert not path.exists()
else:
    expected = ([("match", "changed"), ("match", "changed"), ("insert", "new")] if case == "valid"
                else [("match", "1"), ("match", "2"), ("remove", "3")])
    assert [(node.get("key"), node.get("value")) for node in parse(path).findall("./appSettings/add")] == expected
    Path(f"/work/proofs/xdt-{case}.config").write_bytes(path.read_bytes())
print(f"{case}: passed")
PY
  timeout -k 5 30 wineserver -w
done
grep -F "looking for Microsoft.Web.XmlTransform, Version=0.0.0.0, Culture=neutral, PublicKeyToken=null" /work/proofs/xdt-valid.log
grep -F "C:\ProgramData\chocolatey\Microsoft.Web.XmlTransform.dll" /work/proofs/xdt-valid.log
'
