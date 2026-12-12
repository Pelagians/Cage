set -Eeuo pipefail
exec 3> /work/provision.log
BASH_XTRACEFD=3
trap 'status=$?; printf "Provisioning failed at line %s (status %s)\n" "$LINENO" "$status" >&2;
      tail -n 15 /work/wineboot.log /work/provision.log >&2' ERR
set -x
export WINEPREFIX=/work/prefix WINEARCH=win64 WINEDEBUG=-all
export WINEDLLOVERRIDES='mshtml,winemenubuilder.exe='
trap 'wineserver -k || :' EXIT
cpu_usage() {
    awk '$1 == "usage_usec" {print $2; found=1} END {if (!found) print 0}' /sys/fs/cgroup/cpu.stat 2>/dev/null || printf '0\n'
}
measure() {
    local label="$1" started cpu peak status=0
    shift
    started="$(date +%s%N)"
    cpu="$(cpu_usage)"
    "$@" || status=$?
    peak="$(cat /sys/fs/cgroup/memory.peak 2>/dev/null || printf '0\n')"
    printf '%s\t%s\t%s\t%s\n' "$label" "$(( $(date +%s%N) - started ))" "$(( $(cpu_usage) - cpu ))" "$peak" \
        >> /work/provision-stages.tsv
    if [[ "$status" != 0 ]]; then
        printf 'Provisioning stage %s exited with %s\n' "$label" "$status" >&2
    fi
    return "$status"
}
references="${1:?Mono reference profile}"
method="${2:?Mono provisioning method}"
version="${3:?Mono version}"
payload="${4:?Mono payload}"
digest="${5:?Mono payload digest}"
printf '%s  %s\n' "$digest" "$payload" > /work/mono-payload.sha256
sha256sum --status -c /work/mono-payload.sha256
boot_overrides="$WINEDLLOVERRIDES"
[[ "$method" != standalone-msi ]] || boot_overrides="mscoree,$boot_overrides"
measure wineboot env WINEDLLOVERRIDES="$boot_overrides" WINEDEBUG=err+all,warn+service \
    timeout --kill-after=10s 240 wineboot --init > /work/wineboot.log 2>&1
measure wineserver-ready timeout 30 wine cmd /d /c ver > /work/wineserver-ready.log 2>&1
drive="$WINEPREFIX/drive_c"
cd "$drive"
sha256sum windows/{system32,syswow64}/mscoree.dll > /work/loader-before
if [[ "$method" == standalone-msi ]]; then
    measure mono-msi timeout --kill-after=10s 120 wine msiexec /i "Z:${payload//\//\\}" /qn /norestart
fi
sha256sum --status -c /work/loader-before
refs=windows/mono/mono-2.0/lib/mono/4.0-api
for arch in Framework Framework64; do
    framework="windows/Microsoft.NET/$arch/v4.0.30319"
    cmp "$refs/mscorlib.dll" "$framework/mscorlib.dll"
    for file in System.dll System.Core.dll; do
        test ! -e "$framework/$file"
        if [[ "$references" == matched ]]; then
            install -m 0644 "$refs/$file" "$framework/$file"
            cmp "$refs/$file" "$framework/$file"
        fi
    done
done
pwsh='C:\Program Files\PowerShell\7\pwsh.exe'
mkdir -p 'Program Files/PowerShell/7' ProgramData/chocolatey
measure powershell-zip cp -a /work/powershell/. 'Program Files/PowerShell/7/'
for arch in 32 64; do
    system=system32
    [[ "$arch" != 32 ]] || system=syswow64
    wrapper="windows/$system/WindowsPowerShell/v1.0"
    mkdir -p "$wrapper"
    install -m 0755 "/work/dependencies/powershell$arch.exe" "$wrapper/powershell.exe"
done
measure wrapper-registry timeout 30 wine reg add 'HKLM\System\CurrentControlSet\Control\Session Manager\Environment' \
    /v PWSH_PATH /t REG_SZ /d "$pwsh" /f
cp -a /work/vendor-chocolatey/tools/chocolateyInstall/. ProgramData/chocolatey/
cp -a /work/cli/. ProgramData/chocolatey/
mkdir -p ProgramData/chocolatey/notices
cp /work/notices/Chocolatey-{LICENSE,NOTICE} ProgramData/chocolatey/notices/
if [[ -f /work/notices/Scoop-LICENSE ]]; then
    cp /work/notices/{Scoop-LICENSE,Scoop-UNLICENSE,Zig-LICENSE} ProgramData/chocolatey/notices/
fi
if [[ -f /work/notices/XDT-LICENSE ]]; then
    cp /work/notices/XDT-LICENSE ProgramData/chocolatey/notices/
fi
test "$(find . -iname System.Management.Automation.dll -printf '%P\n')" = \
    'Program Files/PowerShell/7/System.Management.Automation.dll'
test -z "$(find . -iname clr.dll)"
while IFS= read -r -d '' facade; do
    file -b "$facade" | grep -Fq 'for WINE'
done < <(find windows -iname mscorwks.dll -print0)
timeout 30 wineboot --shutdown
measure wineserver-flush timeout 45 wineserver -w
# The registry file is flushed when the server shuts down.
grep -A1 -E '^"DisplayName"="Wine Mono (Runtime|Windows Support)"$' "$WINEPREFIX/system.reg" > /work/mono-installed.txt
grep -Fxq '"DisplayName"="Wine Mono Runtime"' /work/mono-installed.txt
grep -Fxq '"DisplayName"="Wine Mono Windows Support"' /work/mono-installed.txt
test "$(grep -F '"DisplayVersion"=' /work/mono-installed.txt | sort -u)" = "\"DisplayVersion\"=\"$version\""
