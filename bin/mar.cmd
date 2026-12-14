@echo off
setlocal
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"
set "SCRIPT_DIR=%~dp0"
python "%SCRIPT_DIR%..\tools\mar.py" %*
exit /b %ERRORLEVEL%
