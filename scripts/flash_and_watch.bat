@echo off
REM Flash and watch in one go (setup, upload to the AMB82-mini (port found automatically), 3-minute serial log). Log: tests\logs\flash-run.log
cd /d "%~dp0.."
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\flash_and_watch.ps1 -Minutes 3
echo.
echo Finished. Log: tests\logs\flash-run.log
pause
