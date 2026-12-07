# Register the OPTIONAL ihaleGozlemevi-ingest-ai scheduled task for the CURRENT user. Idempotent (replaces the task).
# DO NOT REGISTER until Efe chooses manual downloads (spec owner, 2026-12-06):
#   powershell.exe -NoProfile -ExecutionPolicy Bypass -File "<repo>/scripts/register_ingest_task.ps1"
# Daily 21:45 local, scripts/run_ingest.ps1 (exits at once when <data>\inbox is empty; never contacts EKAP), limit 2 h,
# StartWhenAvailable + WakeToRun, Interactive logon, RunLevel Limited, battery allowed. Does not start the task.
# Saved as UTF-8 with BOM for Windows PowerShell 5.1.

$ErrorActionPreference = 'Stop'
$repo = Split-Path -Parent $PSScriptRoot
$fnm = Join-Path $env:USERPROFILE '.fnm\aliases\default'
$user = [System.Security.Principal.WindowsIdentity]::GetCurrent().Name

$cmd = "`$env:Path = '$fnm;' + `$env:Path; & '$(Join-Path $repo 'scripts\run_ingest.ps1')'; exit `$LASTEXITCODE"
$action = New-ScheduledTaskAction -Execute 'powershell.exe' -WorkingDirectory $repo `
    -Argument ('-NoProfile -ExecutionPolicy Bypass -Command "' + $cmd + '"')
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable `
    -MultipleInstances IgnoreNew -ExecutionTimeLimit (New-TimeSpan -Hours 2) -WakeToRun
$principal = New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Limited

$name = 'ihaleGozlemevi-ingest-ai'
Register-ScheduledTask -TaskName $name -Action $action -Trigger (New-ScheduledTaskTrigger -Daily -At '21:45') `
    -Settings $settings -Principal $principal -Force | Out-Null
Write-Host "registered $name"
Get-ScheduledTask -TaskName $name | ForEach-Object {
    $i = Get-ScheduledTaskInfo $_
    '{0,-30} {1,-8} next {2}  limit {3} wake {4}' -f $_.TaskName, $_.State, $i.NextRunTime, $_.Settings.ExecutionTimeLimit, $_.Settings.WakeToRun
}
