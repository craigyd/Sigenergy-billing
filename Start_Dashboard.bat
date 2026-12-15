@echo off
title Local Bill Dashboard
cd /d "%~dp0"

rem A local virtual environment, so this does not depend on whatever happens to
rem be installed globally, and so sharing the folder does not share a setup.
rem Written with Windows line endings and no multi-line blocks on purpose:
rem cmd mis-parses parenthesised blocks in a file saved with Unix line endings.

if exist ".venv\Scripts\python.exe" goto :run

echo First run: creating a local Python environment...
python -m venv .venv
if errorlevel 1 goto :nopython
".venv\Scripts\python.exe" -m pip install --upgrade pip
".venv\Scripts\python.exe" -m pip install -r requirements.txt
if errorlevel 1 goto :nodeps

:run
echo Starting the dashboard...
start "Bill Dashboard server" "%~dp0.venv\Scripts\python.exe" "%~dp0server.py"
rem A pause that works even when this is run from a shell, unlike timeout.
ping -n 4 127.0.0.1 >nul 2>&1
start "" "http://localhost:5000/"
exit /b 0

:nopython
echo.
echo Could not create the environment. Install Python 3.10 or newer from
echo python.org, tick "Add python.exe to PATH", then run this again.
pause
exit /b 1

:nodeps
echo.
echo Could not install Flask and pymodbus. The messages above say why.
pause
exit /b 1
