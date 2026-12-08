param(
    [int]$Port = 8765,
    [switch]$NoOpen
)

$ErrorActionPreference = "Stop"
$RepoRoot = Split-Path -Parent $PSScriptRoot
Push-Location $RepoRoot
try {
    $Py = Join-Path $RepoRoot ".venv\Scripts\python.exe"
    if (-not (Test-Path $Py)) {
        $Py = "python"
    }
    $ArgsList = @("-m", "agent_app", "studio", "--port", "$Port")
    if ($NoOpen) {
        $ArgsList += "--no-open"
    }
    & $Py @ArgsList
} finally {
    Pop-Location
}
