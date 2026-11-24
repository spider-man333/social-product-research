@echo off
rem 兼容旧入口：真正的逻辑在「启动采集.bat」，这里只做转调，避免两份脚本各自漂移。
pushd "%~dp0"
call "%~dp0启动采集.bat"
exit /b %errorlevel%
