@echo off
REM Double-click to start Real Estate Outreach on Windows.
cd /d "%~dp0"

set "PY=py -3"
where py >nul 2>nul
if errorlevel 1 goto trypython
goto havepython

:trypython
set "PY=python"
where python >nul 2>nul
if errorlevel 1 goto nopython
goto havepython

:nopython
echo Python is not installed. Get it from https://www.python.org/downloads/
echo During install, tick "Add python.exe to PATH", then double-click this file again.
pause
exit /b 1

:havepython
if exist ".venv\Scripts\python.exe" goto install
echo First run: setting things up, this takes a minute...
%PY% -m venv .venv
if errorlevel 1 goto failed

:install
".venv\Scripts\python.exe" -m pip install -q --upgrade pip >nul 2>nul
".venv\Scripts\python.exe" -m pip install -q -r requirements.txt
if errorlevel 1 goto failed
".venv\Scripts\python.exe" app.py
pause
exit /b 0

:failed
echo Setup failed. See the messages above.
pause
exit /b 1
