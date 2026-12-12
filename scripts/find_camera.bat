@echo off
REM Finds which camera sensor the AMB82-mini has (tries each one). Takes 3 min per sensor.
cd /d "%~dp0.."
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\find_camera.ps1
pause
