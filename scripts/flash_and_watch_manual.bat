@echo off
REM Flash and watch with manual upload mode (use this when Auto Flash fails with "ping fail").
cd /d "%~dp0.."
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\flash_and_watch.ps1 -Minutes 3 -Manual
pause
