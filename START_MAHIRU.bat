@echo off
title Mahiru Assistant - SATU SERVER LENGKAP (8000 + 8001 + 8002)
cd /d "%~dp0backend"

echo ================================================================
echo  MAHIRU SATU SERVER: Frontend 8000 + WA 8001 + Agent 8002
echo  Backend 8000 autostart 8001/8002 kalau belum nyala.
echo  JANGAN jalankan START_LAPTOP_AGENT.bat / node server.js manual.
echo ================================================================

:: 1. JANGAN blanket-kill ffmpeg — itu yang membunuh live-desktop stream
:: yang sedang jalan dan memicu reconnect-storm/freeze. Hanya bersihkan
:: ffmpeg gdigrab zombie (idle > 60 detik tanpa viewer) via python satu baris;
:: stream aktif dibiarkan hidup (stream reuse di agent_server.py).

:: 2. Bersihkan proses port 8000, 8001, 8002 yang nyangkut dan node server.js zombie
if exist "%~dp0..\wa_bridge\wa_bridge.pid" (
    for /f "usebackq tokens=*" %%p in ("%~dp0..\wa_bridge\wa_bridge.pid") do (
        taskkill /F /PID %%p >nul 2>&1
    )
)
if exist "%~dp0wa_bridge\wa_bridge.pid" (
    for /f "usebackq tokens=*" %%p in ("%~dp0wa_bridge\wa_bridge.pid") do (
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
timeout /t 2 /nobreak >nul

echo.
echo ================================================================
echo  🌸 MAHIRU ASSISTANT 24/7 & UNIVERSAL CLIPBOARD AKTIF!
echo ================================================================
echo  [FITUR CLIPBOARD DUA ARAH]:
echo   - HP -^> Laptop: Chat / Forward ke WA Mahiru "kirim ke laptop"
echo                   langsung otomatis masuk clipboard Windows (Ctrl+V)!
echo   - Laptop -^> HP: Tekan [Ctrl + Alt + C] di laptop kapan saja,
echo                   atau tap menu "Universal Clipboard" di APK!
echo                   Teks/gambar langsung meluncur ke WhatsApp HP kamu.
echo  [FITUR PENCARIAN & DERING]:
echo   - Di APK: Tab 'Remote' -^> Tombol 'Deringkan Laptop' / 'Cari HP'
echo ================================================================
echo.

echo.
echo  Menjalankan SATU server backend (frontend + autostart 8001/8002)...
echo  UI: http://localhost:8000
echo.

:: 3. Jalankan backend menggunakan Python venv yang lengkap dependensinya
set "PYTHONPATH="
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
