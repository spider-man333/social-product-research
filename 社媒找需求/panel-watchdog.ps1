# Panel watchdog: owns "node src\index.mjs serve" lifecycle.
# If the panel exits (crash or killed), restarts it after 3 seconds and logs
# start/exit time, PID, exit code and log paths to watchdog.log here.
#
# Start:
#   powershell -NoProfile -ExecutionPolicy Bypass -File .\panel-watchdog.ps1
# Stop: create a file named watchdog.stop in this folder; the watchdog exits
#       after restarting the panel one last time, so service stays up.
# Restart panel: just Stop-Process the panel PID; the watchdog takes over.

$root = $PSScriptRoot
$log = Join-Path $root 'watchdog.log'
$stopFile = Join-Path $root 'watchdog.stop'

function Log([string]$msg) {
  Add-Content $log ("[{0}] {1}" -f (Get-Date -Format 'yyyy-MM-dd HH:mm:ss'), $msg)
}

# keep only the newest 20 rotated logs in TEMP
$old = Get-ChildItem (Join-Path $env:TEMP 'reddit-panel-*-20*.log') -ErrorAction SilentlyContinue |
  Sort-Object LastWriteTime -Descending | Select-Object -Skip 20
$old | Remove-Item -Force -ErrorAction SilentlyContinue

while ($true) {
  if (Test-Path $stopFile) {
    Log "watchdog.stop detected, watchdog exiting"
    break
  }

  # panel running (port listening): just observe, do not spawn a second one
  if (Get-NetTCPConnection -LocalPort 8787 -State Listen -ErrorAction SilentlyContinue) {
    Start-Sleep -Seconds 5
    continue
  }

  # port free: wait for the old process to fully release it, then start a new instance
  $deadline = (Get-Date).AddSeconds(30)
  while ((Get-NetTCPConnection -LocalPort 8787 -State Listen -ErrorAction SilentlyContinue) -and (Get-Date) -lt $deadline) {
    Start-Sleep -Milliseconds 500
  }

  $stamp = Get-Date -Format 'yyyyMMdd-HHmmss'
  $outLog = Join-Path $env:TEMP "reddit-panel-stdout-$stamp.log"
  $errLog = Join-Path $env:TEMP "reddit-panel-stderr-$stamp.log"
  $p = Start-Process -FilePath 'node' -ArgumentList @('src\index.mjs','serve') -WorkingDirectory $root -RedirectStandardOutput $outLog -RedirectStandardError $errLog -PassThru -WindowStyle Hidden
  Log "panel started PID=$($p.Id) stdout=$outLog stderr=$errLog"

  Wait-Process -Id $p.Id -ErrorAction SilentlyContinue
  $code = '?'
  try { $code = $p.ExitCode } catch {}
  Log "panel exited PID=$($p.Id) ExitCode=$code stderr=$errLog"
  Start-Sleep -Seconds 3
}
