@echo off
REM Double-clickable wrapper for install-graphify.ps1.
REM Bypasses ExecutionPolicy for this run only — does not change system policy.
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0install-graphify.ps1"
echo.
pause
