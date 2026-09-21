#!/data/data/com.termux/files/usr/bin/bash
set -e

echo "🌸 =========================================="
echo "   Mengupdate Mahiru Assistant 24/7 di HP    "
echo "   (Server Lokal + 9Router Antigravity)      "
echo "=========================================="

termux-wake-lock

# 1. Matikan proses lama
pkill -f "9router" 2>/dev/null || true
pkill -f "custom-server.js" 2>/dev/null || true
pkill -f "node server.js" 2>/dev/null || true
pkill -f "uvicorn main:app" 2>/dev/null || true
sleep 1

# 2. Download bundle terbaru dari laptop
cd ~
mkdir -p mahiru && cd mahiru
echo "📥 Mengunduh bundle aplikasi Mahiru..."
wget -q --show-progress -O mahiru.zip "https://laptop-f9mtud9o.tailc4e1ca.ts.net/static/assets/mahiru_termux.zip"
unzip -o -q mahiru.zip
rm mahiru.zip

# 3. Setup data 9Router (Antigravity OAuth ferdinandmanurung899@gmail.com)
mkdir -p ~/.9router/db
if [ -d "_9router" ]; then
    echo "🔑 Memasang sesi Antigravity 9Router..."
    cp -rf _9router/* ~/.9router/
    rm -rf _9router
fi

# 4. Pastikan 9Router terinstall
if ! command -v 9router &> /dev/null; then
    echo "📦 Menginstall 9Router di HP..."
    npm install -g 9router
fi

# 5. Pastikan modul WA Bridge terinstall
if [ ! -d "wa_bridge/node_modules" ]; then
    echo "📦 Menginstall modul WhatsApp Web..."
    cd wa_bridge && npm install --omit=dev && cd ..
fi

# 6. Buat skrip start mandiri (bisa dijalankan kapan saja tanpa laptop)
cat << 'EOF' > ~/mahiru/start.sh
#!/data/data/com.termux/files/usr/bin/bash
termux-wake-lock

pkill -f "9router" 2>/dev/null || true
pkill -f "custom-server.js" 2>/dev/null || true
pkill -f "node server.js" 2>/dev/null || true
pkill -f "uvicorn main:app" 2>/dev/null || true
sleep 1

echo "🌸 [1/3] Menjalankan 9Router lokal HP (Antigravity AI)..."
9router --no-browser --skip-update < /dev/null &> ~/mahiru/9router.log &
sleep 4

echo "🌸 [2/3] Menjalankan WhatsApp Web Bridge..."
cd ~/mahiru/wa_bridge && node server.js &
sleep 2

echo "🌸 [3/3] Menjalankan Backend Mahiru..."
cd ~/mahiru/backend && python -m uvicorn main:app --host 0.0.0.0 --port 8000
EOF
chmod +x ~/mahiru/start.sh

# Tambahkan alias shortcut 'mahiru' di Termux
grep -q "alias mahiru=" ~/.bashrc 2>/dev/null || echo 'alias mahiru="cd ~/mahiru && ./start.sh"' >> ~/.bashrc

echo "=========================================="
echo "✅ UPDATE SELESAI!"
echo "🌸 Menjalankan Mahiru sekarang..."
echo "=========================================="
~/mahiru/start.sh
