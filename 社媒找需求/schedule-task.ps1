# Register / remove a Windows Scheduled Task that runs one collection and exits.
# The task reuses the persistent profile dir — it never clears the login.
# Usage:
#   powershell -ExecutionPolicy Bypass -File schedule-task.ps1 -Minutes 60
#   powershell -ExecutionPolicy Bypass -File schedule-task.ps1 -Remove

param(
  [int]$Minutes = 0,
  [switch]$Remove,
  [string]$TaskName = 'RedditUrlCollector'
)

$ErrorActionPreference = 'Stop'
$here = Split-Path -Parent $MyInvocation.MyCommand.Path

if ($Remove) {
  Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false -ErrorAction SilentlyContinue | Out-Null
  Write-Output "Removed scheduled task: $TaskName"
  exit 0
}

if ($Minutes -le 0) { throw 'Minutes must be > 0.' }

$node = (Get-Command node -ErrorAction Stop).Source
$action = New-ScheduledTaskAction -Execute $node -Argument 'src\index.mjs once' -WorkingDirectory $here
$trigger = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(1) `
  -RepetitionInterval (New-TimeSpan -Minutes $Minutes) `
  -RepetitionDuration ([TimeSpan]::MaxValue)
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
  -StartWhenAvailable -ExecutionTimeLimit (New-TimeSpan -Hours 1)

Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger `
  -Settings $settings -Description 'Collect Reddit post URLs via CDP (keeps login profile)' -Force | Out-Null

Write-Output "Scheduled task '$TaskName' created: runs every $Minutes minute(s)."
Write-Output "Make sure the debug Chrome is running (start-reddit-cdp.ps1) before the first fire."
