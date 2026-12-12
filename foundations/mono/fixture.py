"""Create small deterministic nupkgs for the genuine Chocolatey lifecycle."""
import sys
from pathlib import Path
from zipfile import ZipFile, ZipInfo

feed = Path(sys.argv[1])
feed.mkdir()
install = r"""
$ErrorActionPreference = 'Stop'
Import-Module "$env:ChocolateyInstall\helpers\chocolateyInstaller.psm1"
$probe = 'C:\CageLab'
$child = & "$env:WINDIR\System32\cmd.exe" /d /c 'echo NATIVE-CHILD&exit /b 59'
$rc = $LASTEXITCODE
if ($child -ne 'NATIVE-CHILD' -or $rc -ne 59) { throw 'Native child failed' }
if (!(Test-Path "$env:ChocolateyInstall\lib\cageresearch.dependency\tools\dependency.txt")) { throw 'Dependency missing' }
if ((Get-Command Get-EnvironmentVariable -ErrorAction Stop).CommandType -ne 'Cmdlet') { throw 'Binary helper did not load' }
New-Item 'HKCU:\Software\CageChocolateyResearch' -Force | Out-Null
Set-ItemProperty 'HKCU:\Software\CageChocolateyResearch' -Name Installed -Value $env:CAGE_RUN_ID
[IO.File]::WriteAllText("$probe\sentinel.txt", $env:CAGE_RUN_ID)
$evidence = [ordered]@{runId=$env:CAGE_RUN_ID; version=$env:chocolateyPackageVersion; nativeExit=$rc; child=$child;
    pwsh=$PSVersionTable.PSVersion.ToString(); process=[Environment]::ProcessPath; inProcess=$env:ChocolateyPowerShellHost;
    helper=(Get-Command Get-EnvironmentVariable).Source;
    sma=[System.Management.Automation.PSObject].Assembly.Location}
[IO.File]::WriteAllText("$probe\installed.json", ($evidence | ConvertTo-Json -Compress))
"""
uninstall = r"""
$ErrorActionPreference = 'Stop'
$key = 'HKCU:\Software\CageChocolateyResearch'
if ((Get-ItemPropertyValue $key Installed) -ne $env:CAGE_RUN_ID) { throw 'Stale registry marker' }
Remove-ItemProperty $key Installed
Remove-Item 'C:\CageLab\sentinel.txt'
$evidence = [ordered]@{runId=$env:CAGE_RUN_ID; version=$env:chocolateyPackageVersion;
    removed=(!(Test-Path 'C:\CageLab\sentinel.txt') -and $null -eq (Get-ItemProperty $key).Installed);
    pwsh=$PSVersionTable.PSVersion.ToString()}
[IO.File]::WriteAllText('C:\CageLab\uninstalled.json', ($evidence | ConvertTo-Json -Compress))
"""
failure = r"""
$ErrorActionPreference = 'Stop'
[IO.File]::WriteAllText('C:\CageLab\expected-failure.txt', $env:CAGE_RUN_ID)
exit 37
"""
explicit_failure = r"""
$ErrorActionPreference = 'Stop'
$child = & "$env:WINDIR\System32\cmd.exe" /d /c 'echo CONTROLLED-ERROR&exit /b 37'
if ($child -ne 'CONTROLLED-ERROR' -or $LASTEXITCODE -ne 37) { throw 'Native exit contract failed' }
[IO.File]::WriteAllText('C:\CageLab\expected-explicit-failure.txt', $env:CAGE_RUN_ID)
Set-PowerShellExitCode 37
"""


def package(identifier, version, files, dependency=""):
    nuspec = (f'<?xml version="1.0"?>\n<package xmlns="http://schemas.microsoft.com/packaging/2013/05/nuspec.xsd">'
              f'<metadata><id>{identifier}</id><version>{version}</version><authors>Cage research</authors>'
              f'<description>Private lifecycle probe.</description>{dependency}</metadata></package>\n')
    with ZipFile(feed / f"{identifier}.{version}.nupkg", "w") as archive:
        for path, contents in {f"{identifier}.nuspec": nuspec, **files}.items():
            archive.writestr(ZipInfo(path), contents)


package("cageresearch.dependency", "1.0.0", {"tools/dependency.txt": "dependency 1.0.0\n"})
package("cageresearch.app", "1.0.0", {
    "tools/chocolateyinstall.ps1": install, "tools/chocolateyuninstall.ps1": uninstall,
}, '<dependencies><dependency id="cageresearch.dependency" version="[1.0.0]" /></dependencies>')
package("cageresearch.app", "2.0.0", {"tools/chocolateyinstall.ps1": "throw 'Wrong version selected'\n"})
package("cageresearch.failure", "1.0.0", {"tools/chocolateyinstall.ps1": failure})
package("cageresearch.explicitfailure", "1.0.0", {"tools/chocolateyinstall.ps1": explicit_failure})
package("cageresearch.xdt", "1.0.0", {
    "tools/settings.config": '<configuration><appSettings><add key="probe" value="before"/></appSettings></configuration>',
    "tools/settings.config.install.xdt": (
        '<configuration xmlns:xdt="http://schemas.microsoft.com/XML-Document-Transform"><appSettings>'
        '<add key="probe" value="after" xdt:Locator="Match(key)" xdt:Transform="SetAttributes(value)"/>'
        '</appSettings></configuration>'
    ),
})

if len(sys.argv) == 3:
    probes = Path(sys.argv[2])
    install_shim = r"""
$ErrorActionPreference = 'Stop'
$target = Join-Path $PSScriptRoot 'helper.exe'
Install-BinFile -Name 'cage-helper' -Path $target -Command '--package "space argument"'
"""
    uninstall_shim = "Uninstall-BinFile -Name 'cage-helper'\n"
    for version, bits in (("1.0.0", 32), ("2.0.0", 64)):
        probe = (probes / f"probe{bits}.exe").read_bytes()
        package("cageresearch.shims", version, {
            "tools/automatic.exe": probe,
            "tools/helper.exe": probe,
            "tools/helper.exe.ignore": "",
            "tools/chocolateyinstall.ps1": install_shim,
            "tools/chocolateyuninstall.ps1": uninstall_shim,
        })
