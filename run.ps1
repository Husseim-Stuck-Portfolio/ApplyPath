$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $Root
$Streamlit = Join-Path $Root ".venv\Scripts\streamlit.exe"
if (-not (Test-Path $Streamlit)) { throw "Hirondesk is not installed yet. Run .\install.ps1 first." }
# Already running? Reopen it instead of starting a second copy (which also left old tabs behind).
$Url = & (Join-Path $Root ".venv\Scripts\python.exe") -m application_autopilot.launcher
if ($LASTEXITCODE -eq 0 -and $Url) {
    Write-Output "Hirondesk is already running at $Url - opening it in your browser."
    Start-Process $Url
    exit 0
}
$env:PLAYWRIGHT_BROWSERS_PATH = Join-Path $Root ".playwright-browsers"
$Options = @("--server.address=127.0.0.1", "--browser.gatherUsageStats=false")
# After an update: no new browser tab (the page that started the update reloads itself), same port as before.
if ($env:HIRONDESK_NO_BROWSER) { $Options += "--server.headless=true" }
if ($env:HIRONDESK_PORT) { $Options += "--server.port=$($env:HIRONDESK_PORT)" }
& $Streamlit run src/application_autopilot/web.py @Options
