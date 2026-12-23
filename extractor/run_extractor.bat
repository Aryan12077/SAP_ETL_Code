@echo off
REM Runs the generic extractor with the PICFARE venv, e.g.
REM   extractor\run_extractor.bat --pipeline pl_xxxxxxxx [--dry-run] [--date-from 2026-10-01 --date-to 2026-10-31]
setlocal
for %%I in ("%~dp0..") do set "PICFARE_ROOT=%%~fI"
cd /d "%PICFARE_ROOT%"
"%PICFARE_ROOT%\venv\Scripts\python.exe" -m extractor.extractor %*
exit /b %ERRORLEVEL%
