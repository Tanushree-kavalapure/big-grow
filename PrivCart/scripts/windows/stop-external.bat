@echo off
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0stop-external.ps1" %*
pause
