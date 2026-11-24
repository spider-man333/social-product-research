@echo off
chcp 65001 >nul
cd /d "%~dp0"
rem 深挖采集：优先用 .venv 里的 python，没有就退回 PATH 里的 python
if exist ".venv\Scripts\python.exe" (
  set "PY=.venv\Scripts\python.exe"
) else (
  set "PY=python"
)
"%PY%" deepdive_browser.py %*
echo.
pause
