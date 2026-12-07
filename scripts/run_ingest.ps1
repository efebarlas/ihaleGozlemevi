# İhale Gözlemevi: ingest bulletin files dropped into <data>\inbox\ (offline; never contacts EKAP; works while BLOCKED).
# Run by the optional ihaleGozlemevi-ingest-ai task (scripts/register_ingest_task.ps1; register only once Efe chooses
# manual downloads). Does nothing when the inbox is empty. Otherwise runs `python -m ihale ingest` through
# run_daily.ps1, so logging, the data-dir guard and exit codes are the same: 0 ok, 1 error, 6 D1 budget, 8 audit.
# Saved as UTF-8 with BOM so Windows PowerShell 5.1 reads the non-ASCII repo path correctly.

$ErrorActionPreference = 'Stop'
$pointer = Join-Path $env:USERPROFILE '.ihaleGozlemevi-data-dir'
if ($env:IHALE_DATA_DIR) { $dataDir = $env:IHALE_DATA_DIR }
elseif (Test-Path -LiteralPath $pointer) { $dataDir = ([System.IO.File]::ReadAllText($pointer)).Trim() }
else { $dataDir = Join-Path $env:USERPROFILE 'ihaleGozlemevi-data' }
$inbox = Join-Path $dataDir 'inbox'
$files = @(Get-ChildItem -LiteralPath $inbox -File -ErrorAction SilentlyContinue)
if ($files.Count -eq 0) { exit 0 }
& (Join-Path $PSScriptRoot 'run_daily.ps1') ingest
exit $LASTEXITCODE
