@echo off
title Hentikan Semua Layanan Mahiru
echo Menghentikan Mahiru Assistant (Port 8000, 8001, 8002, Node, ffmpeg)...

taskkill /F /IM ffmpeg.exe >nul 2>&1
if exist "%~dp0wa_bridge\wa_bridge.pid" (
    for /f "usebackq tokens=*" %%p in ("%~dp0wa_bridge\wa_bridge.pid") do (
        taskkill /F /PID %%p >nul 2>&1
    )
)
if exist "%~dp0backend\wa_bridge.pid" (
    for /f "usebackq tokens=*" %%p in ("%~dp0backend\wa_bridge.pid") do (
        taskkill /F /PID %%p >nul 2>&1
    )
)
powershell -NoProfile -Command "Get-CimInstance Win32_Process -Filter \"name = 'node.exe' and CommandLine like '%%server.js%%'\" | ForEach-Object { Stop-Process -Id $_.ProcessId -Force }" >nul 2>&1

for /f "tokens=5" %%a in ('netstat -aon ^| findstr ":8000" ^| findstr "LISTENING"') do (
    taskkill /F /PID %%a >nul 2>&1
)
for /f "tokens=5" %%a in ('netstat -aon ^| findstr ":8001" ^| findstr "LISTENING"') do (
    taskkill /F /PID %%a >nul 2>&1
)
for /f "tokens=5" %%a in ('netstat -aon ^| findstr ":8002" ^| findstr "LISTENING"') do (
    taskkill /F /PID %%a >nul 2>&1
)

echo Semua layanan Mahiru telah dihentikan.
timeout /t 2 >nul
