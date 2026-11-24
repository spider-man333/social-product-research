# Install the collector as a Windows scheduled task so it:
#   * starts automatically at logon (and restarts if it dies)
#   * keeps running after this terminal closes
#   * keeps running across reboots
#
# Run once (needs no admin for a per-user task):
#   powershell -ExecutionPolicy Bypass -File .\install-service.ps1
# Remove with:
#   powershell -ExecutionPolicy Bypass -File .\install-service.ps1 -Remove

param(
  [switch]$Remove,
  [string]$TaskName = 'RedditCollectorPanel'
)

$ErrorActionPreference = 'Stop'
$here = Split-Path -Parent $MyInvocation.MyCommand.Path

if ($Remove) {
  Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false -ErrorAction SilentlyContinue | Out-Null
  Write-Output "Removed scheduled task: $TaskName"
  exit 0
}

$node = (Get-Command node -ErrorAction Stop).Source

# Start via the daemon so a crash restarts the server instead of ending the run.
$action = New-ScheduledTaskAction -Execute $node `
  -Argument 'daemon.mjs' -WorkingDirectory $here

# At logon, plus every 5 minutes: if the daemon itself died, this re-arms it.
$triggerLogon = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
$triggerRepeat = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(5) `
  -RepetitionInterval (New-TimeSpan -Minutes 5) `
  -RepetitionDuration (New-TimeSpan -Days 365)

$settings = New-ScheduledTaskSettingsSet `
  -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
  -StartWhenAvailable `
  -MultipleInstances IgnoreNew `
  -ExecutionTimeLimit ([TimeSpan]::Zero)

Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger @($triggerLogon, $triggerRepeat) `
  -Settings $settings -Force `
  -Description 'Reddit 采集控制台：常驻服务（守护进程），开机自启，崩溃自动重启' | Out-Null

Start-ScheduledTask -TaskName $TaskName
Write-Output "Installed and started: $TaskName"
Write-Output "Panel: http://127.0.0.1:8787"
Write-Output "Log:   $here\state\server.log"
