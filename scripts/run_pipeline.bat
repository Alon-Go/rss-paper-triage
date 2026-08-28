@echo off
setlocal
cd /d "%~dp0\.."
set PYTHONIOENCODING=utf-8
set PY=.venv\Scripts\python.exe

if not exist "%PY%" (
    echo No .venv found. Run setup first:
    echo   python -m venv .venv
    echo   .venv\Scripts\python -m pip install -e .
    exit /b 1
)

%PY% -m rss_triage.cli run
if errorlevel 1 goto :error

echo Done.
exit /b 0

:error
echo Pipeline failed - see output above.
exit /b 1
