@echo off
chcp 65001 >nul
rem Start the Reddit collector web panel. Listens on 0.0.0.0:8787 when
rem config.json has "host": "0.0.0.0", so other machines on the LAN can open it.
cd /d "%~dp0"

rem 内网访问需要防火墙放行 8787。第一次运行时如果没放行，下面会提示。
netsh advfirewall firewall show rule name="Reddit Collector Panel (8787)" >nul 2>&1
if errorlevel 1 (
  echo.
  echo [提示] 防火墙尚未放行 8787，其它设备可能打不开。
  echo        以管理员身份运行一次： open-lan.ps1
  echo.
)

echo 本机地址:  http://127.0.0.1:8787
for /f "tokens=2 delims=:" %%a in ('ipconfig ^| findstr /c:"IPv4"') do (
  for /f "tokens=* delims= " %%b in ("%%a") do echo 内网地址:  http://%%b:8787
)
echo.

node src\index.mjs serve
pause
