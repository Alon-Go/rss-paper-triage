@echo off
rem Daily entry point for Windows Task Scheduler. Safe to run without activating the venv.
rem Output is appended to logs\run.log.
setlocal
cd /d "%~dp0\.."
set PYTHONIOENCODING=utf-8
set PY=.venv\Scripts\python.exe
if not exist logs mkdir logs

if not exist "%PY%" (
    echo No .venv found. Run setup first ^(see HOWTO.md^): >> logs\run.log
    echo   python -m venv .venv ^&^& .venv\Scripts\python -m pip install -e ".[audio]" >> logs\run.log
    exit /b 1
)

echo ===== %DATE% %TIME% ===== >> logs\run.log
"%PY%" -m rss_triage.cli run >> logs\run.log 2>&1
exit /b %ERRORLEVEL%
