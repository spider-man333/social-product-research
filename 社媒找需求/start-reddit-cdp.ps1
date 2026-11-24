# Start (or reuse) the debug Chrome. The profile directory is PERSISTENT and
# never cleared, so the Reddit login survives across runs.
#
# There are two ways to get the login into it, either is fine:
#   1. First time only: copy your real Chrome profile (this script does it if
#      the profile dir is empty), then log in once in the opened window.
#   2. Afterwards: every start reuses the same profile dir as-is.
#
# Run from PowerShell:
#   powershell -ExecutionPolicy Bypass -File .\start-reddit-cdp.ps1
#   powershell -ExecutionPolicy Bypass -File .\start-reddit-cdp.ps1 -ImportProfile

param(
  [int]$Port = 9222,
  [string]$ProfileName = 'Profile 1',
  [string]$WorkDir = (Join-Path $env:LOCALAPPDATA 'ChromeCDPProfile'),
  [string]$Url = 'https://www.reddit.com/',
  [switch]$ImportProfile
)

$ErrorActionPreference = 'Stop'
$chrome = 'C:\Program Files\Google\Chrome\Application\chrome.exe'
if (-not (Test-Path -LiteralPath $chrome)) { throw 'chrome.exe not found.' }

function Test-Port {
  try { return (Invoke-WebRequest -UseBasicParsing -Uri "http://127.0.0.1:$Port/json/version" -TimeoutSec 2).Content }
  catch { return $null }
}

if (Test-Port) {
  Write-Output "Debug port $Port already live. Reusing the running Chrome."
  exit 0
}

$profilePath = Join-Path $WorkDir $ProfileName
$hasCookies = Test-Path -LiteralPath (Join-Path $profilePath 'Network\Cookies')

if (-not $hasCookies) {
  if (-not $ImportProfile) {
    Write-Output "Profile dir is empty. Re-running with -ImportProfile to copy your Chrome login..."
    $ImportProfile = $true
  }
}

if ($ImportProfile) {
  $srcRoot = Join-Path $env:LOCALAPPDATA 'Google\Chrome\User Data'
  $srcProfile = Join-Path $srcRoot $ProfileName
  if (-not (Test-Path -LiteralPath $srcProfile)) { throw "Source profile not found: $srcProfile" }
  Write-Output "Copying $srcProfile -> $WorkDir (one-time; will NOT be cleared again)"
  New-Item -ItemType Directory -Force -Path $WorkDir | Out-Null
  $skip = @('Cache', 'Code Cache', 'GPUCache', 'GrShaderCache', 'ShaderCache',
            'DawnGraphiteCache', 'DawnWebGPUCache', 'Service Worker', 'DIPS')
  robocopy $srcProfile $profilePath /E /XD $skip /NFL /NDL /NJH /NJS /R:1 /W:1 | Out-Null
  robocopy $srcRoot $WorkDir 'Local State' /NFL /NDL /NJH /NJS /R:1 /W:1 | Out-Null
  if ($LASTEXITCODE -ge 8) { throw "robocopy failed: $LASTEXITCODE" }
  $localState = Join-Path $WorkDir 'Local State'
  if (Test-Path -LiteralPath $localState) {
    $json = Get-Content -LiteralPath $localState -Raw -Encoding UTF8 | ConvertFrom-Json
    $json.profile.last_used = $ProfileName
    $json.profile.last_active_profiles = @($ProfileName)
    $json | ConvertTo-Json -Depth 100 -Compress | Set-Content -LiteralPath $localState -Encoding UTF8
  }
}

Write-Output 'Launching Chrome with debug port ...'
Start-Process -FilePath $chrome -ArgumentList @(
  "--remote-debugging-port=$Port",
  "--user-data-dir=$WorkDir",
  "--profile-directory=$ProfileName",
  '--no-first-run',
  '--no-default-browser-check',
  $Url
) | Out-Null

for ($i = 0; $i -lt 80; $i++) {
  Start-Sleep -Milliseconds 500
  if (Test-Port) {
    Write-Output "OK. Debug port $Port is live."
    exit 0
  }
}
throw "Debug port $Port did not come up."
