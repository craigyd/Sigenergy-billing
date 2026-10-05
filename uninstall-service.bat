@echo off
title Remove Electricity Bill Dashboard service
cd /d "%~dp0"
net session >nul 2>&1
if errorlevel 1 goto :notadmin
".venv\Scripts\python.exe" service.py stop
".venv\Scripts\python.exe" service.py remove
echo.
echo Service removed. Your settings and recorded readings are untouched.
pause
exit /b 0

:notadmin
echo This has to run as administrator.
pause
exit /b 1
