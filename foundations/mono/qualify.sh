set -Eeuo pipefail
exec 3> /work/qualification.log
BASH_XTRACEFD=3
trap 'status=$?; tail -12 /work/qualification.log >&2;
      if [[ -n "${failed_probe:-}" && -f "$failed_probe" ]]; then tail -12 "$failed_probe" >&2; fi;
      exit "$status"' ERR
set -x
export WINEPREFIX=/work/qualification WINEARCH=win64 WINEDEBUG=-all
export WINEDLLOVERRIDES='mshtml,winemenubuilder.exe='
export ChocolateyInstall='C:\ProgramData\chocolatey'
export CAGE_RUN_ID
shim_provider="${1:?shim provider}"
CAGE_RUN_ID="$(python3 -c 'import uuid; print(uuid.uuid4().hex)')"
trap 'wineserver -k || :' EXIT
# Use a separate prefix so test packages, compiler outputs, receipts, and
# registry mutations never enter the sealed foundation.
cp -a --reflink=auto /work/prefix "$WINEPREFIX"
drive="$WINEPREFIX/drive_c"
mkdir "$drive/CageLab" /work/proofs
cd "$drive"
test -n "$DISPLAY"
xset q > /work/proofs/display.log
cat > CageLab/probe.ps1 <<'PS'
$ErrorActionPreference = 'Stop'
if ($PSVersionTable.PSVersion.ToString() -ne '7.6.5') { throw 'Unexpected PowerShell runtime' }
if ([Environment]::ProcessPath -ne 'C:\Program Files\PowerShell\7\pwsh.exe') { throw 'Wrong executable' }
if ($env:CAGE_MONO_TEST_PROFILE -ne $env:CAGE_MONO_EXPECT_PROFILE) { throw 'Unexpected profile behavior' }
$output = & "$env:WINDIR\System32\cmd.exe" /d /c 'echo NATIVE&exit /b 59'
if ($output -ne 'NATIVE' -or $LASTEXITCODE -ne 59) { throw 'Native process contract failed' }
[IO.File]::WriteAllText('C:\CageLab\pwsh.txt', $env:CAGE_RUN_ID)
exit 37
PS
printf '%s\r\n' '$env:CAGE_MONO_TEST_PROFILE = "profile-loaded"' > 'Program Files/PowerShell/7/profile.ps1'
for system in syswow64 system32; do
    status=0
    failed_probe="/work/proofs/$system.log"
    # Synchro 4.2.0 deliberately removes -NoProfile. Keep that observation
    # distinct from PowerShell's own profile flag handling.
    CAGE_MONO_EXPECT_PROFILE=profile-loaded timeout 65 wineconsole "C:\\windows\\$system\\WindowsPowerShell\\v1.0\\powershell.exe" \
        -NoProfile -File 'C:\CageLab\probe.ps1' > "$failed_probe" 2>&1 || status=$?
    [[ "$status" == 37 && "$(cat CageLab/pwsh.txt)" == "$CAGE_RUN_ID" ]]
    mv CageLab/pwsh.txt "/work/proofs/$system.receipt"
done
failed_probe=/work/proofs/profile.log
status=0
CAGE_MONO_EXPECT_PROFILE=profile-loaded timeout 65 wineconsole \
    'C:\Program Files\PowerShell\7\pwsh.exe' -File 'C:\CageLab\probe.ps1' \
    > /work/proofs/profile.log 2>&1 || status=$?
[[ "$status" == 37 && "$(cat CageLab/pwsh.txt)" == "$CAGE_RUN_ID" ]]
mv CageLab/pwsh.txt /work/proofs/profile.receipt
failed_probe=/work/proofs/no-profile.log
status=0
timeout 65 wineconsole 'C:\Program Files\PowerShell\7\pwsh.exe' -NoProfile -File 'C:\CageLab\probe.ps1' \
    > "$failed_probe" 2>&1 || status=$?
[[ "$status" == 37 && "$(cat CageLab/pwsh.txt)" == "$CAGE_RUN_ID" ]]
mv CageLab/pwsh.txt /work/proofs/no-profile.receipt
unset failed_probe
rm 'Program Files/PowerShell/7/profile.ps1'
choco='C:\ProgramData\chocolatey\choco.exe'
query() { timeout 75 wine "$choco" "$@" --allow-unofficial-build --limit-output; }
package() { timeout 130 wineconsole "$choco" "$@" -y --allow-unofficial-build --limit-output; }
WINEDEBUG=+mscoree,+loaddll MONO_LOG_LEVEL=debug MONO_LOG_MASK=asm \
    query --version > /work/proofs/version.log 2> /work/proofs/modules.log
version=2.7.4-research
[[ "$shim_provider" != scoop ]] || version=2.7.4-cage-scoop
cli_version="${2:-$version}"
tr -d '\r' < /work/proofs/version.log | grep -Fx "$cli_version"
grep -i 'mscoree.dll.*builtin' /work/proofs/modules.log
grep -i 'libmono-2.0' /work/proofs/modules.log
if grep -iE '(Loaded |Assembly Loader loaded assembly from location:).*(clr|mscorwks|System.Management.Automation)\.dll' \
    /work/proofs/modules.log; then
    echo 'Chocolatey loaded a prohibited Framework or PowerShell module' >&2
    exit 1
fi
query feature list > /work/proofs/features.log
grep -qi '^powershellHost|disabled' /work/proofs/features.log
grep -qi '^allowGlobalConfirmation|disabled' /work/proofs/features.log
status=0
query feature enable -n=powershellHost > /work/proofs/enable.log 2>&1 || status=$?
[[ "$status" == 1 ]]

fixture_inputs=()
[[ "$shim_provider" != scoop ]] || fixture_inputs=(/work/shim-build)
python3 /work/fixture.py CageLab/feed "${fixture_inputs[@]}"
source='C:\CageLab\feed'
query search cageresearch.app --exact --all-versions -s "$source" > /work/proofs/search.log
grep -q '^cageresearch.app|1.0.0' /work/proofs/search.log
grep -q '^cageresearch.app|2.0.0' /work/proofs/search.log
package install cageresearch.app --version 1.0.0 -s "$source"
query list > /work/proofs/installed.log
grep -q '^cageresearch.app|1.0.0' /work/proofs/installed.log
grep -q '^cageresearch.dependency|1.0.0' /work/proofs/installed.log
timeout 30 wine reg query 'HKCU\Software\CageChocolateyResearch' /v Installed > /work/proofs/registry.log
grep -Fq "$CAGE_RUN_ID" /work/proofs/registry.log
test "$(cat CageLab/sentinel.txt)" = "$CAGE_RUN_ID"
package uninstall cageresearch.app
package uninstall cageresearch.dependency
test ! -e CageLab/sentinel.txt
if timeout 30 wine reg query 'HKCU\Software\CageChocolateyResearch' /v Installed; then exit 1; fi
status=0
package install cageresearch.failure --version 1.0.0 -s "$source" || status=$?
[[ "$status" == 1 && "$(cat CageLab/expected-failure.txt)" == "$CAGE_RUN_ID" ]]
printf '%s\n' "$status" > /work/proofs/normalized-failure.status
printf '%s\r\n' '@echo off' \
    "\"$choco\" install cageresearch.explicitfailure --version 1.0.0 -s \"$source\" -y --allow-unofficial-build" \
    'set "rc=%errorlevel%"' '>C:\CageLab\status.txt echo %rc%' 'exit /b %rc%' > CageLab/failure.cmd
status=0
timeout 100 wineconsole cmd /d /c 'C:\CageLab\failure.cmd' || status=$?
[[ "$status" == 37 && "$(tr -d '\r' < CageLab/status.txt)" == 37 ]]
query list > /work/proofs/after.log
test ! -s /work/proofs/after.log
cp CageLab/{installed.json,uninstalled.json,status.txt} /work/proofs/
python3 - <<'PY'
import json, os
from pathlib import Path
installed = json.loads(Path("CageLab/installed.json").read_bytes())
removed = json.loads(Path("CageLab/uninstalled.json").read_bytes())
assert installed["runId"] == removed["runId"] == os.environ["CAGE_RUN_ID"]
assert installed["nativeExit"] == 59 and installed["pwsh"] == "7.6.5" and installed["version"] == "1.0.0"
assert installed["inProcess"] is None and removed["removed"]
PY
if [[ "$shim_provider" == legacy ]]; then
    for platform in x86 x64; do
        compiler=Framework64
        [[ "$platform" != x86 ]] || compiler=Framework
        printf '%s\n' 'using System.Linq; class Probe { static int Main() { return new [] {37}.First(); } }' > CageLab/compiler.cs
        timeout 65 wine "C:\\windows\\Microsoft.NET\\$compiler\\v4.0.30319\\csc.exe" \
            /nologo /platform:"$platform" /out:"C:\\CageLab\\managed-$platform.exe" 'C:\CageLab\compiler.cs'
        status=0
        timeout 40 wine "C:\\CageLab\\managed-$platform.exe" || status=$?
        [[ "$status" == 37 ]]
    done
    cat > CageLab/shim-target.cs <<'CS'
using System;
class Probe {
    static int Main(string[] args) {
        if (args.Length != 1 || args[0] != Environment.GetEnvironmentVariable("CAGE_RUN_ID")) return 51;
        Console.WriteLine("SHIMMED:" + args[0]);
        return 0;
    }
}
CS
    timeout 65 wine 'C:\windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe' /nologo /platform:x64 \
        '/out:C:\CageLab\shim-target.exe' 'C:\CageLab\shim-target.cs'
    framework=windows/Microsoft.NET/Framework64/v4.0.30319
    mv "$framework/System.dll" "$framework/System.Core.dll" CageLab/
    status=0
    timeout 65 wine 'C:\ProgramData\chocolatey\tools\shimgen.exe' \
        --path='C:\CageLab\shim-target.exe' --output='C:\CageLab\shim-negative.exe' \
        > /work/proofs/shimgen-negative.log 2>&1 || status=$?
    mv CageLab/System.dll CageLab/System.Core.dll "$framework/"
    [[ "$status" == 1 && ! -e CageLab/shim-negative.exe ]]
    grep -Fq 'CS0006' /work/proofs/shimgen-negative.log
    grep -Fq 'System.Core.dll' /work/proofs/shimgen-negative.log
    target='C:\CageLab\shim-target.exe'
    expected_exit=0
    expected_output="SHIMMED:$CAGE_RUN_ID"
else
    cp /work/mono-probes/*.exe CageLab/
    for platform in x86 x64; do
        bits=64
        [[ "$platform" != x86 ]] || bits=32
        status=0
        timeout 45 wine "C:\\CageLab\\mono-$platform.exe" "$CAGE_RUN_ID" \
            > "/work/proofs/mono-$platform.log" || status=$?
        [[ "$status" == 37 ]]
        tr -d '\r' < "/work/proofs/mono-$platform.log" | grep -Fx "MONO:$bits:$CAGE_RUN_ID"
    done
    target='C:\CageLab\mono-x64.exe'
    expected_exit=37
    expected_output="MONO:64:$CAGE_RUN_ID"
fi
timeout 65 wine 'C:\ProgramData\chocolatey\tools\shimgen.exe' \
    --path="$target" --output='C:\CageLab\shim.exe' > /work/proofs/shimgen.log 2>&1
run_shim() {
    printf '%s\r\n' '@echo off' "$2 > C:\\CageLab\\shim-output.log" 'exit /b %errorlevel%' > CageLab/run-shim.cmd
    timeout 45 "$1" cmd /d /c 'C:\CageLab\run-shim.cmd'
}
status=0
run_shim wineconsole "C:\\CageLab\\shim.exe $CAGE_RUN_ID" || status=$?
[[ "$status" == "$expected_exit" ]]
cp CageLab/shim-output.log /work/proofs/shim.log
tr -d '\r' < /work/proofs/shim.log | grep -Fx "$expected_output"
if [[ "$shim_provider" == scoop ]]; then
    status=0
    run_shim wine "C:\\CageLab\\shim.exe $CAGE_RUN_ID" || status=$?
    [[ "$status" == 37 ]]
    cp CageLab/shim-output.log /work/proofs/shim-headless.log
    tr -d '\r' < /work/proofs/shim-headless.log | grep -Fx "$expected_output"
    bin=ProgramData/chocolatey/bin
    for version in 1.0.0 2.0.0; do
        verb=install
        bits=32
        if [[ "$version" == 2.0.0 ]]; then
            verb=upgrade
            bits=64
        fi
        package "$verb" cageresearch.shims --version "$version" -s "$source" > "/work/proofs/shim-$verb.log"
        test ! -e "$bin/helper.exe"
        for name in automatic cage-helper; do
            args=
            [[ "$name" != automatic ]] || args='--package "space argument"'
            status=0
            run_shim wineconsole "C:\\ProgramData\\chocolatey\\bin\\$name.exe $args" || status=$?
            [[ "$status" == 37 ]]
            cp CageLab/shim-output.log "/work/proofs/shim-$name-$version.log"
            tr -d '\r' < "/work/proofs/shim-$name-$version.log" | grep -Fx "PACKAGE-$bits"
        done
    done
    package uninstall cageresearch.shims > /work/proofs/shim-uninstall.log
    test ! -e "$bin/automatic.exe"
    test ! -e "$bin/cage-helper.exe"
    test -z "$(find "$bin" \( -iname '*.shim' -o -iname '*.tmp' \) -print)"
fi
if [[ "$cli_version" == 2.7.4-cage-source-xdt ]]; then
    failed_probe=/work/proofs/source-xdt.log
    MONO_LOG_LEVEL=debug MONO_LOG_MASK=asm package install cageresearch.xdt --version 1.0.0 -s "$source" \
        > /work/proofs/source-xdt.log 2>&1
    python3 - <<'PY'
from xml.etree.ElementTree import parse
config = parse("ProgramData/chocolatey/lib/cageresearch.xdt/tools/settings.config")
assert config.find("./appSettings/add").attrib == {"key": "probe", "value": "after"}
PY
    grep -F "Microsoft.Web.XmlTransform, Version=0.0.0.0, Culture=neutral, PublicKeyToken=null" /work/proofs/source-xdt.log
    grep -F "Assembly Loader loaded assembly from location: 'C:\\ProgramData\\chocolatey\\Microsoft.Web.XmlTransform.dll'." /work/proofs/source-xdt.log
    package uninstall cageresearch.xdt > /work/proofs/source-xdt-uninstall.log
    test ! -e ProgramData/chocolatey/lib/cageresearch.xdt
    unset failed_probe
fi
timeout 30 wineboot --shutdown
timeout 60 wineserver -w
proofs='"wineMono":true,"pwsh":true,"synchroX86":true,"synchroX64":true,"featurePolicy":true,"chocolateyLifecycle":true,"shimgen":true,"noNativeFramework":true'
if [[ "$cli_version" == 2.7.4-cage-source-xdt ]]; then
    proofs+=',"sourceXdt":true'
fi
printf '{%s}\n' "$proofs" > /work/proofs.json
