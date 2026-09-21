#!/data/data/com.termux/files/usr/bin/bash
set -e

echo "🌸 [1/4] Mematikan proses lama..."
pkill -f "node server.js" 2>/dev/null || true
pkill -f "uvicorn main:app" 2>/dev/null || true
sleep 1

echo "🌸 [2/4] Mengunduh sesi WhatsApp dari laptop..."
curl -# -L "http://100.89.31.33:8000/wa_auth.zip" -o ~/wa_auth.zip

echo "🌸 [3/4] Memasang konfigurasi..."
curl -s "http://100.89.31.33:8000/server.js" -o ~/mahiru/wa_bridge/server.js
rm -rf ~/mahiru/wa_bridge/auth_info_baileys
unzip -q -o ~/wa_auth.zip -d ~/mahiru/wa_bridge/
rm -f ~/wa_auth.zip

echo "🌸 [4/4] Menjalankan Mahiru 24/7..."
cd ~/mahiru && ./start.sh
