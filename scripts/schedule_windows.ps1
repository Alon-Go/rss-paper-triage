# Registers a daily Windows Task Scheduler task that runs the pipeline.
# Usage (PowerShell, from the repo root):   .\scripts\schedule_windows.ps1 -At 05:30
# Remove later with:                         Unregister-ScheduledTask -TaskName RSSPaperTriage
param([string]$At = "05:30", [string]$TaskName = "RSSPaperTriage")
$repo = Split-Path -Parent $PSScriptRoot
$bat = Join-Path $repo "scripts\run_pipeline.bat"
$action = New-ScheduledTaskAction -Execute "cmd.exe" -Argument "/c `"$bat`"" -WorkingDirectory $repo
$trigger = New-ScheduledTaskTrigger -Daily -At $At
# StartWhenAvailable: a run missed while the PC was off happens at the next boot; WakeToRun wakes a sleeping PC.
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -WakeToRun -ExecutionTimeLimit (New-TimeSpan -Hours 3)
Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger -Settings $settings -Force | Out-Null
Write-Host "Registered '$TaskName' daily at $At. Log: $repo\logs\run.log"
