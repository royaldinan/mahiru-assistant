#!/data/data/com.termux/files/usr/bin/bash
set -e

echo "🌸 =========================================="
echo "   Memasang Mahiru 24/7 WA Notifier di Termux"
echo "=========================================="

termux-wake-lock 2>/dev/null || true

# 1. Update paket dan instal dependencies (OpenSSL, Python, Node.js, Termux API)
echo "[1/4] Memasang dependensi sistem Termux..."
pkg update -y
pkg install -y openssl libcurl curl nodejs-lts python termux-api

# 2. Siapkan direktori ~/mahiru_notifier
TARGET_DIR="$HOME/mahiru_notifier"
mkdir -p "$TARGET_DIR"
cd "$TARGET_DIR"

# 3. Unduh file dari backend laptop via Tailscale
echo "[2/4] Mengunduh modul pengingat dari laptop..."
BASE_URL="http://100.89.31.33:8000/static/assets/termux_notifier"

for file in package.json bridge.js pair.js notifier.py start.sh clip_sync.py share_handler.sh; do
    curl -s -O "$BASE_URL/$file" || python3 -c "import urllib.request; urllib.request.urlretrieve('$BASE_URL/$file', '$file')"
done
chmod +x start.sh share_handler.sh

# 4. Install dependensi Node.js minimal (Baileys + Express + Pino)
echo "[3/4] Menginstall dependensi WhatsApp Web (Baileys)..."
npm install --omit=dev --no-audit --no-fund

# 5. Cek apakah ada sesi auth_info_termux yang sudah dipairing di laptop
echo "[4/4] Memeriksa status sesi WhatsApp..."
mkdir -p "$TARGET_DIR/auth_info_termux"

# Coba ambil auth_info_termux.tar.gz dari laptop jika ada
curl -s -f -O "$BASE_URL/auth_info_termux.tar.gz" 2>/dev/null || python3 -c "import urllib.request; urllib.request.urlretrieve('$BASE_URL/auth_info_termux.tar.gz', 'auth_info_termux.tar.gz')" 2>/dev/null || true

if [ -f "auth_info_termux.tar.gz" ] && [ -s "auth_info_termux.tar.gz" ]; then
    echo "📦 Menemukan sesi auth yang sudah dipairing dari laptop. Mengekstrak..."
    tar -xzf auth_info_termux.tar.gz -C "$TARGET_DIR/auth_info_termux/" 2>/dev/null || true
    rm -f auth_info_termux.tar.gz
fi

if [ ! -f "$TARGET_DIR/auth_info_termux/creds.json" ]; then
    echo ""
    echo "======================================================"
    echo "📱 BELUM ADA SESI WHATSAPP TERTAUT UNTUK TERMUX"
    echo "======================================================"
    echo "Cara sangat mudah:"
    echo "1. Di LAPTOP, jalankan file: PAIR_TERMUX_DI_LAPTOP.bat"
    echo "2. Scan QR Code yang muncul di layar monitor laptop dengan WhatsApp Bot di HP!"
    echo "3. Setelah itu, jalankan ulang perintah ini di Termux."
    echo "======================================================"
    exit 1
fi

# 6. Jalankan background daemon
./start.sh

echo ""
echo "🌸 ======================================================"
echo "✅ BERHASIL! Mahiru WA Notifier 24/7 aktif di Termux HP!"
echo "   Pesan pengingat teks akan otomatis dikirimkan ke"
echo "   WhatsApp kamu (081286799319) walaupun laptop mati."
echo "======================================================"
