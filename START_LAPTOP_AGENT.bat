@echo off
title Mahiru Laptop Agent (RVC GPU & Remote Control)
cd /d "%~dp0laptop_agent"

echo ==================================================
echo   Menjalankan Mahiru Laptop Agent...
echo   (RVC GPU RTX 3050 & Remote Control Port 8002)
echo ==================================================

"../rvc_env/Scripts/python.exe" agent_server.py
pause
