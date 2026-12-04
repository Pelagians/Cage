$ErrorActionPreference = 'Stop'
$root = 'C:\Shim Lab'
$generator = 'C:\Shim Lab\shimgen.exe'
$env:CAGE_SHIM_PROBE = 'inherited'

function Invoke-Probe($file, [string[]]$arguments, $inputText = '') {
    $settings = [Diagnostics.ProcessStartInfo]::new($file)
    $settings.WorkingDirectory = "$root\cwd"
    $settings.RedirectStandardInput = $true
    $settings.RedirectStandardOutput = $true
    $settings.RedirectStandardError = $true
    foreach ($argument in $arguments) { $settings.ArgumentList.Add($argument) }
    $process = [Diagnostics.Process]::Start($settings)
    try {
        $out = $process.StandardOutput.ReadToEndAsync()
        $err = $process.StandardError.ReadToEndAsync()
        $process.StandardInput.Write($inputText)
        $process.StandardInput.Close()
        if (!$process.WaitForExit(20000)) { $process.Kill($true); throw "Timed out: $file" }
        [ordered]@{exit=$process.ExitCode; stdout=$out.Result.TrimEnd(); stderr=$err.Result.TrimEnd()}
    } finally { $process.Dispose() }
}

function Require($condition, $message) {
    if (!$condition) { throw $message }
}
$bin = "$root\bin\přeposlat.exe"
$argsToForward = @('', 'two words', 'backslash\', 'inner"quote')
$checks = [ordered]@{}
foreach ($bits in @(32,64)) {
    $gen = Invoke-Probe $generator @('-o', $bin, "--path=..\targets\spá ce-$bits.exe", '-c', 'fixed "fixed space"')
    Require ($gen.exit -eq 0) "Generation $bits failed: $($gen | ConvertTo-Json -Compress)"
    Require (!(Test-Path ([IO.Path]::ChangeExtension($bin, '.shim')))) 'Unexpected sidecar'
    $actual = Invoke-Probe $bin $argsToForward "Y"
    Require ($actual.exit -eq 4660 -and $actual.stdout -eq "STDOUT-$bits" -and $actual.stderr -eq "STDERR") `
        "Console $bits behavior: $($actual | ConvertTo-Json -Compress)"
    $checks["console$bits"] = $actual
}
$gui = "$root\bin\win.exe"
$gen = Invoke-Probe $generator @("--output=$gui", '-p', "$root\targets\window.exe", '-gui')
Require ($gen.exit -eq 0) 'GUI generation failed'
$actual = Invoke-Probe $gui @("$root\gui.txt")
Require ($actual.exit -eq 0 -and (Get-Content "$root\gui.txt" -Raw).Trim() -eq 'GUI-visible') 'GUI window proof failed'
$checks.gui = $actual
$actual = Invoke-Probe "$root\unconfigured.exe" @()
Require ($actual.exit -eq 1 -and $actual.stderr) 'Unconfigured launcher did not fail closed'
$checks.unconfigured = $actual
$before = (Get-FileHash $bin).Hash
$gen = Invoke-Probe $generator @('-o', $bin, '-p', "$root\targets\spá ce-64.exe", '-c', "first`nsecond")
Require ($gen.exit -eq 1 -and (Get-FileHash $bin).Hash -eq $before) 'Malformed command replaced valid launcher'
$checks.malformed = $gen
$gen = Invoke-Probe $generator @('-o', $bin, '-p', 'C:\does-not-exist.exe')
Require ($gen.exit -eq 1 -and (Get-FileHash $bin).Hash -eq $before) 'Missing target replaced valid launcher'
$checks.missing = $gen
$gen = Invoke-Probe $generator @('-o', $bin, '-p', "$root\targets\spá ce-64.exe")
Require ($gen.exit -eq 0) 'Replacement before cancellation test failed'
$settings = [Diagnostics.ProcessStartInfo]::new($bin)
$settings.WorkingDirectory = "$root\cwd"
$settings.ArgumentList.Add('--sleep')
$process = [Diagnostics.Process]::Start($settings)
try {
    foreach ($i in 1..60) {
        if (Test-Path "$root\cwd\sleep.started") { break }
        Start-Sleep -Milliseconds 100
    }
    $child = [int](Get-Content "$root\cwd\sleep.started")
    Require (!$process.HasExited) 'Shim did not wait for child'
    $process.Kill()
    Require ($process.WaitForExit(5000)) 'Could not stop shim'
    foreach ($i in 1..60) {
        if (!(Get-Process -Id $child -ErrorAction SilentlyContinue)) { break }
        Start-Sleep -Milliseconds 100
    }
    Require (!(Get-Process -Id $child -ErrorAction SilentlyContinue)) 'Child survived shim cancellation'
    Require (!(Test-Path "$root\cwd\sleep.finished")) 'Child completed despite cancellation'
    $checks.cancellation = $true
} finally {
    $process.Dispose()
}
[IO.File]::WriteAllText("$root\shim-receipt.json", ($checks | ConvertTo-Json -Depth 4))
