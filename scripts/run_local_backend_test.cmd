@echo off
set "TELEGRAM_BOT_TOKEN= "
set "BACKEND_PORT=8012"
set "SCRAPE_ACCOUNT_BATCH_SIZE=1"
set "MAX_TWEETS_PER_ACCOUNT=1"
set "PYTHONUNBUFFERED=1"
set "PYTHONIOENCODING=utf-8"
set "PY=%~dp0..\.venv\Scripts\python.exe"
if not exist "%PY%" set "PY=python"
"%PY%" main.py 1> data\local_backend_test_out.log 2> data\local_backend_test_err.log
