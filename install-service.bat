@echo off
title Install Electricity Bill Dashboard service
cd /d "%~dp0"

rem Must run elevated: registering and starting a service needs administrator rights.
net session >nul 2>&1
if errorlevel 1 goto :notadmin

if not exist ".venv\Scripts\python.exe" goto :novenv

echo [1/6] Making sure the service support package is installed...
".venv\Scripts\python.exe" -m pip install --quiet pywin32
if errorlevel 1 goto :nopywin32
".venv\Scripts\python.exe" ".venv\Scripts\pywin32_postinstall.py" -install -quiet >nul 2>&1

echo [2/6] Putting the Python DLLs beside the service program...
rem The service runs as LocalSystem, which cannot see a Python installed under
rem your own user folder. Without these beside pythonservice.exe it never
rem loads, and Windows reports only "did not respond in a timely fashion".
".venv\Scripts\python.exe" service_dlls.py
if errorlevel 1 goto :nodlls

echo [3/6] Registering the service...
sc query SigenBillDashboard >nul 2>&1
if errorlevel 1 goto :fresh
".venv\Scripts\python.exe" service.py --startup auto update
if errorlevel 1 goto :failed
goto :registered
:fresh
".venv\Scripts\python.exe" service.py --startup auto install
if errorlevel 1 goto :failed
:registered

echo [4/6] Telling the service where to find Python and its packages...
rem The service program does not read the venv's own settings, so without
rem this it loads Python and then fails with "No module named servicemanager".
".venv\Scripts\python.exe" service_dlls.py --environment
if errorlevel 1 goto :noenv

echo [5/6] Stopping any copy started by hand, so the service can take over...
rem Two copies would fight over the lock, and the service would see the lock
rem taken and stop - which looks exactly like it failing to start.
sc stop SigenBillDashboard >nul 2>&1
powershell -NoProfile -Command "$s = '%~dp0server.py'; Get-CimInstance Win32_Process -Filter \"Name='python.exe'\" | Where-Object { $_.CommandLine -and $_.CommandLine.IndexOf($s, [StringComparison]::OrdinalIgnoreCase) -ge 0 } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force }"
ping -n 3 127.0.0.1 >nul 2>&1

echo [6/6] Starting it and checking it actually came up...
".venv\Scripts\python.exe" service.py start
ping -n 9 127.0.0.1 >nul 2>&1
sc query SigenBillDashboard | find "RUNNING" >nul
if errorlevel 1 goto :notrunning
powershell -NoProfile -Command "try { $null = Invoke-WebRequest http://127.0.0.1:5000/settings -UseBasicParsing -TimeoutSec 10; exit 0 } catch { exit 1 }"
if errorlevel 1 goto :notserving

echo.
echo Done, and checked: the service is running and the dashboard is answering.
echo It now starts with Windows, whether or not you log in.
echo Open http://localhost:5000/
pause
exit /b 0

:notadmin
echo.
echo This has to run as administrator.
echo Right-click install-service.bat and choose "Run as administrator".
pause
exit /b 1

:novenv
echo.
echo No .venv folder yet. Run Start_Dashboard.bat once first - it builds one.
pause
exit /b 1

:nopywin32
echo.
echo Could not install pywin32. The messages above say why.
pause
exit /b 1

:nodlls
echo.
echo Could not copy the Python DLLs beside the service. The messages above say why.
pause
exit /b 1

:noenv
echo.
echo Could not set the service's environment. The messages above say why.
pause
exit /b 1

:failed
echo.
echo The service could not be registered. The messages above say why.
pause
exit /b 1

:notrunning
echo.
echo The service is registered but did not stay running.
sc query SigenBillDashboard
if exist "data\service.log" goto :showlog
echo No data\service.log - it failed before reaching Python.
echo Windows records why in the Application event log, under "Python Service".
pause
exit /b 1

:notserving
echo.
echo The service is running but the dashboard is not answering on port 5000.
:showlog
echo --- last lines of data\service.log ---
powershell -NoProfile -Command "Get-Content data\service.log -Tail 15"
pause
exit /b 1
