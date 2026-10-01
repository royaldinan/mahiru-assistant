@echo off
title Pairing WhatsApp Termux (Perangkat Tertaut ke-2)
cd /d "%~dp0wa_bridge"

echo ================================================================
echo   🌸 MAHIRU ASSISTANT — PAIRING WHATSAPP TERMUX DENGAN QR CODE 🌸
echo ================================================================
echo Script ini akan menampilkan QR Code di layar laptop dan browser.
echo Kamu tinggal scan menggunakan WhatsApp Bot (085183250750) di HP!
echo ================================================================
echo.

node pair_termux.js

echo.
pause
