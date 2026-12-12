@echo off
REM Watch the board for 2 minutes without re-flashing (walk in front of the camera while it runs).
cd /d "%~dp0.."
python -u scripts\serial_monitor.py --minutes 2
pause
