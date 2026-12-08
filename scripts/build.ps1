$ErrorActionPreference = 'Stop'

$repoRoot = Split-Path -Parent $PSScriptRoot
Push-Location $repoRoot
try {
    $venvDir = Join-Path $repoRoot '.venv-build'
    if (-not (Test-Path $venvDir)) {
        Write-Host 'Creating clean Python 3.11 build venv...'
        $pyLauncher = Get-Command py -ErrorAction SilentlyContinue
        if ($pyLauncher) {
            & py -3.11 -m venv $venvDir
        }
        else {
            & python -m venv $venvDir
        }
        if ($LASTEXITCODE -ne 0) { throw "venv creation failed ($LASTEXITCODE)" }
    }

    $py = Join-Path $venvDir 'Scripts\python.exe'
    if (-not (Test-Path $py)) { throw "Build python not found at $py" }

    & $py -m pip install --upgrade pip
    if ($LASTEXITCODE -ne 0) { throw "pip upgrade failed ($LASTEXITCODE)" }

    & $py -m pip install -r requirements.txt -r requirements-dev.txt
    if ($LASTEXITCODE -ne 0) { throw "pip install failed ($LASTEXITCODE)" }

    & $py -m pytest -q
    if ($LASTEXITCODE -ne 0) { throw "pytest failed ($LASTEXITCODE)" }

    & $py -m ruff check .
    if ($LASTEXITCODE -ne 0) { throw "ruff check failed ($LASTEXITCODE)" }

    & $py -m ruff format --check .
    if ($LASTEXITCODE -ne 0) { throw "ruff format --check failed ($LASTEXITCODE)" }

    & $py -m PyInstaller --clean --noconfirm ArchitectureCodeAgent.spec
    if ($LASTEXITCODE -ne 0) { throw "PyInstaller build failed ($LASTEXITCODE)" }

    $exePath = Join-Path $repoRoot 'dist\ArchitectureCodeAgent.exe'
    if (-not (Test-Path $exePath)) { throw "Expected executable missing: $exePath" }

    $item = Get-Item $exePath
    $hash = (Get-FileHash $exePath -Algorithm SHA256).Hash
    $shaPath = Join-Path $repoRoot 'dist\SHA256.txt'
    Set-Content -Path $shaPath -Value "$hash  ArchitectureCodeAgent.exe" -Encoding ascii
    Write-Host "Built: $exePath ($($item.Length) bytes)"
    Write-Host "SHA256: $hash"
}
finally {
    Pop-Location
}
