@echo off
setlocal
set "PY=%~dp0..\.venv\Scripts\python.exe"
if not exist "%PY%" set "PY=python"
"%PY%" "%~dp0dashboard_smoke_test.py" --run-pipeline --report "%~dp0..\data\reports\dashboard_smoke_latest.json"
endlocal
