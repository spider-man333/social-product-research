@echo off
pushd "%~dp0"
set PYTHONIOENCODING=utf-8
set CHROME_VERSION=156.0.8078.47
if exist ".venv\Scripts\python.exe" (set "PY=.venv\Scripts\python.exe") else (set "PY=python")
echo ==========================================
echo  STEP 1: Chrome will open - log in there.
echo  STEP 2: Collection starts automatically.
echo ==========================================
"%PY%" browser_capture.py
if errorlevel 1 goto fail
"%PY%" make_config.py
if errorlevel 1 goto fail
"%PY%" main.py collect-products --config config.json --markets "1055398:1063252:1063280:17874221011,1055398:1063252:1063268:362533011:17874236011,1055398:284507:13162311:13218891:367232011:409672" --csv data/products_1055398.csv --db data/markets.db
if errorlevel 1 goto fail
echo.
echo === ALL DONE ===
pause
exit /b 0
:fail
echo.
echo === FAILED - please send the error to Claude ===
pause
exit /b 1
