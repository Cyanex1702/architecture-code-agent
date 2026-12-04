$ErrorActionPreference = 'Stop'

$repoRoot = Split-Path -Parent $PSScriptRoot
Push-Location $repoRoot
try {
    $exePath = Join-Path $repoRoot 'dist\ArchitectureCodeAgent.exe'
    if (-not (Test-Path $exePath)) {
        throw "Executable not found: $exePath. Run scripts/build.ps1 first."
    }

    $tempReport = Join-Path ([System.IO.Path]::GetTempPath()) ("aca-selftest-" + [Guid]::NewGuid().ToString('N') + ".json")
    $proc = $null
    try {
        $proc = Start-Process -FilePath $exePath -ArgumentList @('--self-test', $tempReport) -PassThru
        $exited = $proc.WaitForExit(45000)
        if (-not $exited) {
            try { $proc.Kill() } catch {}
            throw "Packaged executable self-test timed out after 45 seconds."
        }
        $proc.Refresh()
        if ($proc.ExitCode -ne 0) {
            throw "Packaged executable self-test exited with code $($proc.ExitCode)."
        }
        if (-not (Test-Path $tempReport)) {
            throw "Self-test did not produce report at $tempReport"
        }
        $report = Get-Content -Path $tempReport -Raw -Encoding UTF8 | ConvertFrom-Json
        if (-not $report.ok) {
            throw "Self-test reported ok=false: $($report | ConvertTo-Json -Compress)"
        }
        Write-Host "Smoke self-test PASSED (version=$($report.version)):"
        Write-Host ($report | ConvertTo-Json -Depth 4)
    }
    finally {
        if (Test-Path $tempReport) {
            Remove-Item $tempReport -Force -ErrorAction SilentlyContinue
        }
    }
}
finally {
    Pop-Location
}
