@echo off
setlocal
cd /d "%~dp0"

rem Prefer the Python 3.11 launcher on Windows; fall back to python on PATH.
set "PY=py -3.11"
py -3.11 -c "import sys" >nul 2>nul
if errorlevel 1 set "PY=python"

if not exist .venv (
  %PY% -m venv .venv || goto :err
)
call .venv\Scripts\activate.bat
python -m pip install -q -r requirements.txt || goto :err
if not exist .env (
  if exist .env.example copy /y .env.example .env >nul
  echo [!] .env created from .env.example - fill in your AMAP keys, then rerun.
)
set PYTHONUTF8=1
python -m backend.app.main
goto :eof
:err
echo Setup failed.
exit /b 1
