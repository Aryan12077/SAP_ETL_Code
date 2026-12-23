@echo off
REM Starts the portal API on http://127.0.0.1:%PORTAL_API_PORT% (default 8010) using the PICFARE venv.
REM   run_api.bat          real SAP / PostgreSQL (connections from the PICFARE .env)
REM   run_api.bat fake     built-in stand-ins, no SAP access needed
setlocal
cd /d "%~dp0"
for %%I in ("%~dp0..\..") do set "PICFARE_ROOT=%%~fI"
set "PY=%PICFARE_ROOT%\venv\Scripts\python.exe"
if not exist "%PY%" (
  echo PICFARE venv not found: "%PY%"
  exit /b 1
)
if /i "%~1"=="fake" set "PORTAL_GATEWAY_MODE=fake"
REM Port 8000 is used by another service on this PC; change PORTAL_API_PORT here and in the UI window if 8010 is taken too.
if not defined PORTAL_API_PORT set "PORTAL_API_PORT=8010"
"%PY%" -c "import fastapi, uvicorn, keyring, yaml" 2>nul
if errorlevel 1 (
  echo Installing portal API packages into the PICFARE venv...
  "%PY%" -m pip install -r requirements.txt || exit /b 1
)
echo Portal API: http://127.0.0.1:%PORTAL_API_PORT%/api/docs   PICFARE root: %PICFARE_ROOT%
"%PY%" -m uvicorn portal_api.main:app --host 127.0.0.1 --port %PORTAL_API_PORT%
