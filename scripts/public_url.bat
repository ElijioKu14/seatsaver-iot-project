@echo off
REM One-time setup: a FIXED public https address for SeatSaver (Tailscale Funnel), so phones on any network
REM (mobile data, other Wi-Fi) can open the site and the table QR cards. The board stays on the PC's Wi-Fi.
REM Runs as Administrator (Windows asks). Safe to run again. "scripts\public_url.bat off" turns it off.
if /I "%1"=="off" (
  powershell -ExecutionPolicy Bypass -Command "Start-Process powershell -Verb RunAs -ArgumentList '-NoExit','-ExecutionPolicy','Bypass','-File','\"%~dp0public_url.ps1\"','off'"
) else (
  powershell -ExecutionPolicy Bypass -Command "Start-Process powershell -Verb RunAs -ArgumentList '-NoExit','-ExecutionPolicy','Bypass','-File','\"%~dp0public_url.ps1\"'"
)
