@echo off
title "Mahiru Assistant Server - Romance To-Do & Smart Reminder"
cd /d "%~dp0backend"

echo ================================================================
echo  MEMBERSIHKAN PROSES LAMA (PORT 8000, 8001, 8002, FFMPEG)...
echo ================================================================

:: 1. Hentikan ffmpeg yang mungkin mengunci kamera
taskkill /F /IM ffmpeg.exe >nul 2>&1

:: 2. Bersihkan proses port 8000, 8001, 8002 yang nyangkut
for /f "tokens=5" %%a in ('netstat -aon ^| findstr ":8000" ^| findstr "LISTENING"') do (
    taskkill /F /PID %%a >nul 2>&1
)
for /f "tokens=5" %%a in ('netstat -aon ^| findstr ":8001" ^| findstr "LISTENING"') do (
    taskkill /F /PID %%a >nul 2>&1
)
for /f "tokens=5" %%a in ('netstat -aon ^| findstr ":8002" ^| findstr "LISTENING"') do (
    taskkill /F /PID %%a >nul 2>&1
)

:: 3. Jalankan backend menggunakan Python venv yang lengkap dependensinya
if exist "C:\Users\User\AppData\Local\hermes\hermes-agent\venv\Scripts\python.exe" (
    "C:\Users\User\AppData\Local\hermes\hermes-agent\venv\Scripts\python.exe" main.py
) else (
    python main.py
)

if errorlevel 1 (
    echo.
    echo [Fallback] Mencoba Python default sistem...
    "C:\Users\User\AppData\Local\Programs\Python\Python314\python.exe" main.py
)

echo.
echo Server Mahiru dihentikan.
pause
