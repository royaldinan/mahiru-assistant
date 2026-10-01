@echo off
title Kirim Clipboard Laptop ke WhatsApp HP
curl -s -X POST http://127.0.0.1:8000/api/clipboard/send-to-wa
echo.
echo [OK] Selesai! Isi clipboard laptop telah dikirim ke WhatsApp HP.
timeout /t 2 >nul
