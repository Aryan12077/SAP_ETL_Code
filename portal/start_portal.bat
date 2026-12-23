@echo off
REM Starts the SAP Integration Portal: API (port 8010, PORTAL_API_PORT) and UI (port 5173), each in its own window.
REM   start_portal.bat         real SAP / PostgreSQL from the PICFARE .env
REM   start_portal.bat fake    built-in stand-ins (no SAP access needed)
setlocal
cd /d "%~dp0"

where npm >nul 2>nul
if errorlevel 1 (
  echo Node.js / npm was not found. Install Node.js 18 or later from https://nodejs.org and run this again.
  pause
  exit /b 1
)

start "Portal API" cmd /k ""%~dp0backend\run_api.bat" %1"

if not exist "%~dp0frontend\node_modules" (
  echo Installing frontend packages - first run only, takes a minute...
  pushd "%~dp0frontend"
  call npm install --no-audit --no-fund
  if errorlevel 1 (
    popd
    echo npm install failed - see the messages above.
    pause
    exit /b 1
  )
  popd
)

start "Portal UI" cmd /k "cd /d "%~dp0frontend" && npm run dev:live"
echo.
echo Started. Open http://localhost:5173 once both windows show they are ready.
echo Close the "Portal API" and "Portal UI" windows to stop the portal.
timeout /t 8 >nul
