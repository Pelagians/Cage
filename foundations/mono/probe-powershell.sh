drive="$WINEPREFIX/drive_c"
mkdir "$drive/CageLab" /work/proofs
cd "$drive"
test -n "$DISPLAY"
# The Flatpak SDK supplies libX11 without xset.
python3 - <<'X11' > /work/proofs/display.log
import ctypes
x11 = ctypes.CDLL("libX11.so.6")
x11.XOpenDisplay.restype = ctypes.c_void_p
if not x11.XOpenDisplay(None):
    raise SystemExit("private X11 display unavailable")
print("X11 display connected")
X11
cat > CageLab/probe.ps1 <<'PS'
param([string]$Probe = 'no arguments')
$ErrorActionPreference = 'Stop'
if ($Probe -cne $env:CAGE_EXPECT_ARGUMENT) { throw 'Argument boundary changed' }
if ($PSVersionTable.PSVersion.ToString() -ne '7.6.5') { throw 'Unexpected PowerShell runtime' }
if ([Environment]::ProcessPath -ne 'C:\Program Files\PowerShell\7\pwsh.exe') { throw 'Wrong executable' }
if ($env:CAGE_MONO_TEST_PROFILE -ne $env:CAGE_MONO_EXPECT_PROFILE) { throw 'Unexpected profile behavior' }
$output = & "$env:WINDIR\System32\cmd.exe" /d /c 'echo NATIVE&exit /b 59'
if ($output -ne 'NATIVE' -or $LASTEXITCODE -ne 59) { throw 'Native process contract failed' }
[IO.File]::WriteAllText('C:\CageLab\pwsh.txt', $env:CAGE_RUN_ID)
exit 37
PS
export CAGE_EXPECT_ARGUMENT='two words'
printf '%s\r\n' '$env:CAGE_MONO_TEST_PROFILE = "profile-loaded"' > 'Program Files/PowerShell/7/profile.ps1'
probe_pwsh() {
    local label=$1 status=0
    shift
    failed_probe="/work/proofs/$label.log"
    timeout 65 wineconsole "$@" > "$failed_probe" 2>&1 || status=$?
    if [[ "$status" != 37 || "$(cat CageLab/pwsh.txt)" != "$CAGE_RUN_ID" ]]; then
        echo "$label returned $status" >&2
        tail -c 500 "$failed_probe" >&2
        return 1
    fi
    mv CageLab/pwsh.txt "/work/proofs/$label.receipt"
}
# Synchro 4.2.0 deliberately strips -NoProfile. Check direct pwsh separately.
for system in syswow64 system32; do
    wrapper="C:\\windows\\$system\\WindowsPowerShell\\v1.0\\powershell.exe"
    # Synchro joins all arguments after -File into a single path.
    CAGE_MONO_EXPECT_PROFILE=profile-loaded probe_pwsh "$system" "$wrapper" -NoProfile \
        -Command "& 'C:\CageLab\probe.ps1' -Probe 'two words'; exit \$LASTEXITCODE"
done
pwsh='C:\Program Files\PowerShell\7\pwsh.exe'
CAGE_MONO_EXPECT_PROFILE=profile-loaded probe_pwsh profile "$pwsh" -File 'C:\CageLab\probe.ps1' -Probe 'two words'
probe_pwsh no-profile "$pwsh" -NoProfile -File 'C:\CageLab\probe.ps1' -Probe 'two words'
unset CAGE_EXPECT_ARGUMENT
unset failed_probe
rm 'Program Files/PowerShell/7/profile.ps1'
