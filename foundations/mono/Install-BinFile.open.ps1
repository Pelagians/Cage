    # Preserve the supplied path's case and pass the complete command as one
    # argument. The adapter stores it for Windows command-line parsing at launch.
    $path = [System.IO.Path]::GetFullPath($path)
    if ($path.StartsWith($nugetPath, [System.StringComparison]::OrdinalIgnoreCase)) {
        $path = '..\' + $path.Substring($nugetPath.Length)
    }
    $shimGenerator = Join-Path $nugetPath 'tools\shimgen.exe'
    $settings = [System.Diagnostics.ProcessStartInfo]::new($shimGenerator)
    $settings.UseShellExecute = $false
    $settings.CreateNoWindow = $true
    foreach ($argument in @('--output', $packageShimFileName, '--path', $path)) {
        $settings.ArgumentList.Add($argument)
    }
    if ($command) {
        $settings.ArgumentList.Add('--command')
        $settings.ArgumentList.Add($command)
    }
    if ($useStart) {
        $settings.ArgumentList.Add('--gui')
    }
    $process = [System.Diagnostics.Process]::Start($settings)
    try {
        $process.WaitForExit()
        if ($process.ExitCode -ne 0) {
            throw "Shim generation for '$name' failed with exit code $($process.ExitCode)."
        }
    }
    finally {
        $process.Dispose()
    }
    Write-Host "Added $packageShimFileName shim pointed to '$path'."
