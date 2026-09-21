#!/data/data/com.termux/files/usr/bin/bash
set -e

echo "🌸 =========================================="
echo "   Memasang Mahiru Assistant 24/7 di HP   "
echo "   (Server Lokal + 9Router Antigravity)   "
echo "=========================================="

termux-wake-lock

# 1. Install dependencies dasar
echo "[1/5] Menginstall paket Linux dasar..."
pkg update -y
pkg install python nodejs ffmpeg wget unzip -y

# 2. Unduh bundle aplikasi Mahiru (termasuk sesi WA & 9Router Antigravity)
echo "[2/5] Mengunduh bundle Mahiru Assistant..."
# Backup sesi WA & database jika sebelumnya sudah ada
if [ -d ~/mahiru/wa_bridge/auth_info_baileys ]; then
    rm -rf /tmp/auth_backup_wa 2>/dev/null || true
    cp -rf ~/mahiru/wa_bridge/auth_info_baileys /tmp/auth_backup_wa 2>/dev/null || true
fi
if [ -f ~/mahiru/todo_app.db ]; then
    cp -f ~/mahiru/todo_app.db /tmp/todo_backup.db 2>/dev/null || true
fi

cd ~
mkdir -p mahiru && cd mahiru
wget -q --show-progress -O mahiru.zip "https://laptop-f9mtud9o.tailc4e1ca.ts.net/mahiru_termux.zip" || wget -q --show-progress -O mahiru.zip "https://laptop-f9mtud9o.tailc4e1ca.ts.net/static/assets/mahiru_termux.zip"
unzip -o -q mahiru.zip
rm mahiru.zip

# Restore sesi WA & DB jika sebelumnya sudah ada
if [ -d /tmp/auth_backup_wa ]; then
    mkdir -p ~/mahiru/wa_bridge/auth_info_baileys
    cp -rf /tmp/auth_backup_wa/* ~/mahiru/wa_bridge/auth_info_baileys/ 2>/dev/null || true
    rm -rf /tmp/auth_backup_wa
fi
if [ -f /tmp/todo_backup.db ]; then
    cp -f /tmp/todo_backup.db ~/mahiru/todo_app.db 2>/dev/null || true
    rm -f /tmp/todo_backup.db
fi

# 3. Setup data 9Router (Antigravity OAuth ferdinandmanurung899@gmail.com)
echo "[3/5] Memasang 9Router & Antigravity..."
mkdir -p ~/.9router/db
if [ -d "_9router" ]; then
    cp -rf _9router/* ~/.9router/
    rm -rf _9router
fi
npm install -g 9router

# 4. Install Python & Node modules
echo "[4/5] Menginstall modul Python & WhatsApp..."
PY_VER=$(python -c "import sys; print(f'{sys.version_info.major}{sys.version_info.minor}')" 2>/dev/null || echo "311")
pip install "https://laptop-f9mtud9o.tailc4e1ca.ts.net/pydantic_core-2.42.0-cp${PY_VER}-cp${PY_VER}-linux_aarch64.whl" 2>/dev/null || pip install pydantic-core --extra-index-url https://eutalix.github.io/android-pydantic-core/ || true
pip install fastapi uvicorn requests edge-tts pydantic pyyaml python-multipart aiofiles
cd wa_bridge && npm install --omit=dev && cd ..

# 5. Buat skrip start mandiri
echo "[5/5] Menyiapkan skrip startup..."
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
chmod +x ~/mahiru/pair.sh 2>/dev/null || true

grep -q "alias mahiru=" ~/.bashrc 2>/dev/null || echo 'alias mahiru="cd ~/mahiru && ./start.sh"' >> ~/.bashrc
grep -q "alias pair-wa=" ~/.bashrc 2>/dev/null || echo 'alias pair-wa="cd ~/mahiru && ./pair.sh"' >> ~/.bashrc

echo "=========================================="
echo "✅ PEMASANGAN / UPDATE TERMUX SELESAI!"
echo "=========================================="

