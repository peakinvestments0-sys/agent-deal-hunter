@echo off
title AGENT DEAL HUNTER - Florida Off-Market Pocket Finder
cd /d "%~dp0"
echo ========================================================
echo  STARTING AGENT DEAL HUNTER
echo  Realtor Off-Market and Pocket Listing Engine
echo ========================================================
echo.
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0start_app.ps1"
if errorlevel 1 (
    pause
    exit /b 1
)
start "" "http://127.0.0.1:8001"
