$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $Root
$Streamlit = Join-Path $Root ".venv\Scripts\streamlit.exe"
if (-not (Test-Path $Streamlit)) { throw "ApplyPath is not installed yet. Run .\install.ps1 first." }
$env:PLAYWRIGHT_BROWSERS_PATH = Join-Path $Root ".playwright-browsers"
& $Streamlit run src/application_autopilot/web.py --server.address=127.0.0.1 --browser.gatherUsageStats=false
