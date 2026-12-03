param([switch]$Check)
$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $Root
$PythonCommand = $null
$PythonArgs = @()
if (Get-Command py -ErrorAction SilentlyContinue) {
    & py -3 -c "import sys; raise SystemExit(0 if sys.version_info >= (3,11) else 1)"
    if ($LASTEXITCODE -eq 0) { $PythonCommand = "py"; $PythonArgs = @("-3") }
}
if (-not $PythonCommand -and (Get-Command python -ErrorAction SilentlyContinue)) {
    & python -c "import sys; raise SystemExit(0 if sys.version_info >= (3,11) else 1)"
    if ($LASTEXITCODE -eq 0) { $PythonCommand = "python" }
}
if (-not $PythonCommand -and -not $Check -and (Get-Command winget -ErrorAction SilentlyContinue)) {
    & winget install --id Python.Python.3.11 --exact --silent --accept-package-agreements --accept-source-agreements
    if (Get-Command py -ErrorAction SilentlyContinue) {
        & py -3.11 -c "import sys; raise SystemExit(0 if sys.version_info >= (3,11) else 1)"
        if ($LASTEXITCODE -eq 0) { $PythonCommand = "py"; $PythonArgs = @("-3.11") }
    }
}
if (-not $PythonCommand) { throw "Python 3.11 or newer is required. Install it, then rerun this script." }
if ($Check) {
    Write-Output "Python 3.11 or newer: available"
    if (Test-Path ".venv\Scripts\python.exe") { Write-Output "Project environment: available" } else { Write-Output "Project environment: missing" }
    if (Test-Path ".venv\Scripts\streamlit.exe") { Write-Output "Dashboard dependency: available" } else { Write-Output "Dashboard dependency: missing" }
    exit 0
}
if (-not (Test-Path ".venv\Scripts\python.exe")) { & $PythonCommand @PythonArgs -m venv .venv }
$EnvPython = Join-Path $Root ".venv\Scripts\python.exe"
& $EnvPython -m pip install --upgrade pip
& $EnvPython -m pip install -e ".[browser]"
$env:PLAYWRIGHT_BROWSERS_PATH = Join-Path $Root ".playwright-browsers"
& $EnvPython -m playwright install chromium
Write-Output "ApplyPath is installed. Start it with .\run.ps1"
