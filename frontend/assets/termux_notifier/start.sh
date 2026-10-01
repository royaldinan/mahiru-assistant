#!/data/data/com.termux/files/usr/bin/bash
DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$DIR"

termux-wake-lock 2>/dev/null || true

# Matikan proses lama jika ada
pkill -f "node bridge.js" 2>/dev/null || true
pkill -f "python notifier.py" 2>/dev/null || true
pkill -f "python clip_sync.py" 2>/dev/null || true
sleep 1

# Siapkan integrasi share target dan shortcut clipboard
mkdir -p "$HOME/bin"
cp -f share_handler.sh "$HOME/bin/termux-file-editor" 2>/dev/null || true
chmod +x "$HOME/bin/termux-file-editor" 2>/dev/null || true

# Alias 'clip' untuk kirim teks HP -> Laptop instan
if ! grep -q "alias clip=" "$HOME/.bashrc" 2>/dev/null; then
    echo "alias clip='python3 $DIR/clip_sync.py push'" >> "$HOME/.bashrc"
fi

echo "🌸 Menjalankan Mahiru WA Lite Bridge (Port 8005)..."
nohup node bridge.js > bridge.log 2>&1 &

echo "🌸 Menjalankan Mahiru 24/7 Notifier (Python)..."
nohup python3 -u notifier.py > notifier.log 2>&1 &

echo "📋 Menjalankan Mahiru Universal Clipboard Sync (Laptop <-> HP)..."
nohup python3 -u clip_sync.py > clip_sync.log 2>&1 &

sleep 2
echo "✅ Layanan Mahiru 24/7 & Universal Clipboard aktif di latar belakang!"
echo "   - Salin di laptop (Ctrl+C) -> otomatis masuk ke clipboard HP"
echo "   - Share gambar dari galeri HP ke Termux -> langsung siap Ctrl+V di laptop"
echo "   - Kirim teks dari HP ke laptop: ketik 'clip'"
