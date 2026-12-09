param([switch]$Check, [switch]$Update)  # -Update: run by the Update button after switching to a new release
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
# Dependencies are reinstalled only when pyproject.toml changed since the last successful install.
$Stamp = Join-Path $Root ".venv\.hirondesk-dependencies"
# Everything in pyproject.toml but the version: a release that only bumps the version reinstalls nothing.
$Fingerprint = (& $EnvPython (Join-Path $Root "src\application_autopilot\dependency_fingerprint.py") (Join-Path $Root "pyproject.toml") | Out-String).Trim()
if ($Update -and $Fingerprint -and (Test-Path $Stamp) -and ((Get-Content $Stamp -Raw).Trim() -eq $Fingerprint)) {
    Write-Output "Dependencies unchanged."
} else {
    & $EnvPython -m pip install --upgrade pip
    if ($LASTEXITCODE -ne 0) { throw "pip could not be updated." }
    # Before the rename to Hirondesk the package was called "applypath": remove that name so only one remains.
    Remove-Item -Recurse -Force (Join-Path $Root "src\applypath.egg-info") -ErrorAction SilentlyContinue  # build metadata left by the old name
    # (checked in Python: redirecting pip's warnings would stop this script under ErrorActionPreference Stop)
    & $EnvPython -c "import importlib.metadata as m, sys; sys.exit(0 if any((d.metadata['Name'] or '').lower() == 'applypath' for d in m.distributions()) else 1)"
    if ($LASTEXITCODE -eq 0) { & $EnvPython -m pip uninstall -y applypath }
    & $EnvPython -m pip install -e ".[browser]"
    if ($LASTEXITCODE -ne 0) { throw "Hirondesk's dependencies could not be installed." }
    $env:PLAYWRIGHT_BROWSERS_PATH = Join-Path $Root ".playwright-browsers"
    & $EnvPython -m playwright install chromium
    Set-Content -Path $Stamp -Value $Fingerprint
}
if (-not $Update) { Write-Output "Hirondesk is installed. Start it with .\run.ps1" }

# Optional Desktop shortcut with the swallow icon: only with the user's consent, and only when someone can answer.
if (-not $Update -and [Environment]::UserInteractive -and -not [Console]::IsInputRedirected) {
    $Desktop = [Environment]::GetFolderPath("Desktop")
    $Shortcut = Join-Path $Desktop "Hirondesk.lnk"
    if ($Desktop -and -not (Test-Path $Shortcut)) {
        $Answer = Read-Host "Add a Hirondesk shortcut to your Desktop? [y/N]"
        if ($Answer -match "^[Yy]$") {
            try {
                $Link = (New-Object -ComObject WScript.Shell).CreateShortcut($Shortcut)
                $Link.TargetPath = Join-Path $env:SystemRoot "System32\WindowsPowerShell\v1.0\powershell.exe"
                $Link.Arguments = "-NoProfile -ExecutionPolicy Bypass -File `"$(Join-Path $Root 'run.ps1')`""
                $Link.WorkingDirectory = $Root
                $Link.IconLocation = Join-Path $Root "src\application_autopilot\resources\brand\hirondesk.ico"
                $Link.Description = "Start Hirondesk"
                $Link.Save()
                Write-Output "Shortcut added to your Desktop."
            } catch {
                Write-Output "Could not create the Desktop shortcut: $_"
            }
        }
    }
}
