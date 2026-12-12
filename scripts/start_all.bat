@echo off
REM Double-click to start SeatSaver (backend + website). Add "fake" to also run the fake camera:
REM   scripts\start_all.bat fake
REM   scripts\start_all.bat https     (fake camera + public HTTPS address for phone reminders)
cd /d "%~dp0.."
if /I "%1"=="https" (
  powershell -ExecutionPolicy Bypass -File scripts\start_all.ps1 -Fake -Https
) else if /I "%1"=="fake" (
  powershell -ExecutionPolicy Bypass -File scripts\start_all.ps1 -Fake
) else (
  powershell -ExecutionPolicy Bypass -File scripts\start_all.ps1
)
pause
