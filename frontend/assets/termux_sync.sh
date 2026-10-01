#!/data/data/com.termux/files/usr/bin/bash

echo "🌸 =========================================="
echo "   Mahiru Shiina — 24/7 Smart Termux Daemon"
echo "   Permanent Pop-up & Hybrid Auto-Sync"
echo "=========================================="

termux-wake-lock 2>/dev/null || true

# 1. Pastikan paket termux-api dan python terpasang
echo "[1/4] Memeriksa paket Termux API & Python..."
pkg update -y
pkg install -y termux-api python

# 2. Siapkan folder ~/mahiru dan unduh modul terbaru
echo "[2/4] Mengunduh modul Mahiru terbaru dari laptop..."
TARGET_DIR="$HOME/mahiru"
mkdir -p "$TARGET_DIR"
cd "$TARGET_DIR"

BASE_URL="http://100.89.31.33:8000/static/assets/termux_notifier"
python3 -c "import urllib.request; urllib.request.urlretrieve('$BASE_URL/notifier.py', 'notifier.py')" 2>/dev/null || curl -s -O "$BASE_URL/notifier.py"
python3 -c "import urllib.request; urllib.request.urlretrieve('$BASE_URL/notifier_ctl.py', 'notifier_ctl.py')" 2>/dev/null || curl -s -O "$BASE_URL/notifier_ctl.py"
python3 -c "import urllib.request; urllib.request.urlretrieve('$BASE_URL/notifier_popup.py', 'notifier_popup.py')" 2>/dev/null || curl -s -O "$BASE_URL/notifier_popup.py"
python3 -c "import urllib.request; urllib.request.urlretrieve('$BASE_URL/clip_sync.py', 'clip_sync.py')" 2>/dev/null || curl -s -O "$BASE_URL/clip_sync.py"
python3 -c "import urllib.request; urllib.request.urlretrieve('$BASE_URL/share_handler.sh', 'share_handler.sh')" 2>/dev/null || curl -s -O "$BASE_URL/share_handler.sh"

chmod +x notifier.py notifier_ctl.py notifier_popup.py clip_sync.py share_handler.sh

# Pasang handler Android Share Target (Teks & Gambar -> Laptop Clipboard)
mkdir -p "$HOME/bin"
cp -f "$TARGET_DIR/share_handler.sh" "$HOME/bin/termux-file-editor" 2>/dev/null || true
cp -f "$TARGET_DIR/share_handler.sh" "$HOME/bin/termux-url-opener" 2>/dev/null || true
chmod +x "$HOME/bin/termux-file-editor" "$HOME/bin/termux-url-opener" 2>/dev/null || true

# 3. Pasang shortcut perintah praktis 'mahiru-popup' dan 'clip' di Termux
echo "[3/4] Memasang perintah pintas 'mahiru-popup' & 'clip'..."
BIN_DIR="/data/data/com.termux/files/usr/bin"
cat << 'EOF' > "$BIN_DIR/mahiru-popup"
#!/data/data/com.termux/files/usr/bin/bash
if [ -z "$1" ]; then
    echo "Penggunaan: mahiru-popup on | mahiru-popup off"
    exit 1
fi
python3 "$HOME/mahiru/notifier_ctl.py" global_popup "$1"
EOF
chmod +x "$BIN_DIR/mahiru-popup"

cat << 'EOF' > "$BIN_DIR/clip"
#!/data/data/com.termux/files/usr/bin/bash
python3 "$HOME/mahiru/clip_sync.py" push
EOF
chmod +x "$BIN_DIR/clip"

# Buat runner background start.sh
cat << 'EOF' > "$TARGET_DIR/start.sh"
#!/data/data/com.termux/files/usr/bin/bash
termux-wake-lock 2>/dev/null || true
pkill -f "python.*notifier.py" >/dev/null 2>&1 || true
pkill -f "python.*clip_sync.py" >/dev/null 2>&1 || true
sleep 0.5
nohup python3 -u "$HOME/mahiru/notifier.py" > "$HOME/mahiru/notifier.log" 2>&1 &
nohup python3 -u "$HOME/mahiru/clip_sync.py" > "$HOME/mahiru/clip_sync.log" 2>&1 &
echo "🌸 Mahiru Daemon & Universal Clipboard aktif di latar belakang."
EOF
chmod +x "$TARGET_DIR/start.sh"

# Pasang auto-start di ~/.bashrc agar selalu hidup otomatis
BASHRC="$HOME/.bashrc"
touch "$BASHRC"
if ! grep -q "start.sh" "$BASHRC"; then
    echo "" >> "$BASHRC"
    echo "# Auto-start Mahiru 24/7 Notifier & Clipboard Sync" >> "$BASHRC"
    echo "(pgrep -f 'python.*notifier.py' >/dev/null && pgrep -f 'python.*clip_sync.py' >/dev/null) || bash \$HOME/mahiru/start.sh" >> "$BASHRC"
fi

# Jalankan daemon sekarang
"$TARGET_DIR/start.sh"

echo ""
echo "🌸 ======================================================"
echo "✅ SISTEM MAHIRU 24/7 & UNIVERSAL CLIPBOARD AKTIF!"
echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
echo "1. Clipboard Teks (Laptop -> HP): Ctrl+C di laptop langsung masuk ke clipboard HP."
echo "2. Clipboard Teks (HP -> Laptop): Copy teks di HP lalu ketik 'clip' di Termux."
echo "3. Kirim Gambar (HP -> Laptop): Buka galeri HP -> Share -> Termux -> Gambar langsung siap di-Ctrl+V di laptop!"
echo "4. Auto-Scan 30 Detik: Setiap tugas baru di laptop otomatis tersinkron."
echo "5. Pop-up Murni: Tombol [Selesaikan], [Tunda Adaptif], [Matikan Pop-up]."
echo "======================================================"
