# 让「社媒找需求」面板可以在内网访问。
#
# 需要管理员权限：右键「以管理员身份运行」，或在普通 PowerShell 里执行
#   powershell -ExecutionPolicy Bypass -File .\open-lan.ps1
# 它会自己请求提权（会弹一次 UAC 确认框）。
#
# 做的事：
#   1. 放行 TCP 8787 入站（当前网络是「公用」时 Profile 要包含 Public，否则规则不生效）
#   2. 打印本机内网地址，直接用手机/另一台电脑打开
#   3. -Remove 参数可撤销规则

param(
  [switch]$Remove,
  [int]$Port = 8787
)

$ErrorActionPreference = 'Stop'
$ruleName = "Reddit Collector Panel ($Port)"

# 没提权就用管理员身份重新跑自己
$isAdmin = (New-Object Security.Principal.WindowsPrincipal(
  [Security.Principal.WindowsIdentity]::GetCurrent()
)).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)

if (-not $isAdmin) {
  Write-Host "需要管理员权限，正在请求提权…" -ForegroundColor Yellow
  $args2 = @('-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', "`"$PSCommandPath`"", '-Port', $Port)
  if ($Remove) { $args2 += '-Remove' }
  Start-Process powershell -Verb RunAs -ArgumentList $args2
  exit
}

if ($Remove) {
  $existing = Get-NetFirewallRule -DisplayName $ruleName -ErrorAction SilentlyContinue
  if ($existing) {
    Remove-NetFirewallRule -DisplayName $ruleName
    Write-Host "已删除防火墙规则：$ruleName" -ForegroundColor Green
  } else {
    Write-Host "没有找到规则：$ruleName" -ForegroundColor Yellow
  }
  Read-Host "按回车退出"
  exit
}

# 当前网络类型决定 Profile：公用网络必须显式包含 Public，否则放行不生效
$profiles = @('Domain', 'Private')
$cats = @()
try { $cats = (Get-NetConnectionProfile | Select-Object -ExpandProperty NetworkCategory) } catch {}
if ($cats -contains 'Public') { $profiles += 'Public' }

$existing = Get-NetFirewallRule -DisplayName $ruleName -ErrorAction SilentlyContinue
if ($existing) {
  Set-NetFirewallRule -DisplayName $ruleName -Enabled True -Profile ($profiles -join ',') -Action Allow
  Write-Host "已更新已有规则：$ruleName" -ForegroundColor Green
} else {
  New-NetFirewallRule -DisplayName $ruleName -Direction Inbound -Protocol TCP `
    -LocalPort $Port -Action Allow -Profile ($profiles -join ',') `
    -Description "社媒找需求 Web 面板内网访问" | Out-Null
  Write-Host "已添加防火墙规则：$ruleName（Profile: $($profiles -join ',')）" -ForegroundColor Green
}

Write-Host ""
Write-Host "内网访问地址：" -ForegroundColor Cyan
$ips = Get-NetIPAddress -AddressFamily IPv4 |
  Where-Object { $_.IPAddress -notlike '127.*' -and $_.IPAddress -notlike '169.254.*' }
foreach ($ip in $ips) {
  Write-Host ("  http://{0}:{1}" -f $ip.IPAddress, $Port) -ForegroundColor White
}
Write-Host ""
Write-Host "提示：面板进程必须保持运行（node src\index.mjs serve）。" -ForegroundColor Gray
Write-Host "撤销：powershell -ExecutionPolicy Bypass -File .\open-lan.ps1 -Remove" -ForegroundColor Gray
Read-Host "按回车退出"
