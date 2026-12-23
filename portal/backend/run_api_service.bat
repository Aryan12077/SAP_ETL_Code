@echo off
REM Starts the portal API (with the built-in scheduler) for the "SAP Portal API" scheduled task:
REM no window, output appended to logs\api_service.log. Use run_api.bat when you start it by hand.
setlocal
cd /d "%~dp0"
for %%I in ("%~dp0..\..") do set "PICFARE_ROOT=%%~fI"
set "PY=%PICFARE_ROOT%\venv\Scripts\python.exe"
if not exist logs mkdir logs
if not exist "%PY%" (
  echo %date% %time% PICFARE venv not found: "%PY%" >> logs\api_service.log
  exit /b 1
)
set "PORTAL_SCHEDULER=1"
if not defined PORTAL_API_PORT set "PORTAL_API_PORT=8010"
set "PYTHONIOENCODING=utf-8"
echo %date% %time% Starting portal API (PICFARE root %PICFARE_ROOT%) >> logs\api_service.log
"%PY%" -m uvicorn portal_api.main:app --host 127.0.0.1 --port %PORTAL_API_PORT% >> logs\api_service.log 2>&1
echo %date% %time% Portal API stopped with exit code %ERRORLEVEL% >> logs\api_service.log
exit /b %ERRORLEVEL%
