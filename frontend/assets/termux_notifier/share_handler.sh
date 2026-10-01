#!/data/data/com.termux/files/usr/bin/bash
# 🌸 MAHIRU UNIVERSAL SHARE TARGET (ANDROID -> LAPTOP CLIPBOARD)
# Menangani Teks & Gambar saat user memilih "Share / Bagikan -> Termux"

TARGET="$1"
LAPTOP_IP="100.89.31.33"
LAPTOP_TEXT_URL="http://${LAPTOP_IP}:8000/api/clipboard/text"
LAPTOP_IMG_URL="http://${LAPTOP_IP}:8000/api/clipboard/image"

TOAST_BIN="/data/data/com.termux/files/usr/bin/termux-toast"

toast() {
    if [ -x "$TOAST_BIN" ]; then
        "$TOAST_BIN" -s "$1" 2>/dev/null || true
    fi
}

if [ -z "$TARGET" ]; then
    echo "Penggunaan: $0 <file_atau_url>"
    exit 1
fi

# 1. Jika argumen adalah URL web langsung
if [[ "$TARGET" =~ ^https?:// ]]; then
    toast "Mengirim link ke laptop..."
    HTTP_CODE=$(curl -s -o /dev/null -w "%{http_code}" -X POST -H "Content-Type: application/json" -d "{\"text\":\"$TARGET\"}" "$LAPTOP_TEXT_URL" --max-time 4)
    if [ "$HTTP_CODE" = "200" ]; then
        toast "✨ Link disalin ke laptop! Siap Ctrl+V."
    else
        toast "❌ Gagal kirim ke laptop (Cek Tailscale)"
    fi
    exit 0
fi

# 2. Jika argumen adalah file (teks atau gambar)
if [ ! -f "$TARGET" ]; then
    # Jika bukan file, anggap string teks langsung
    toast "Mengirim teks ke laptop..."
    HTTP_CODE=$(curl -s -o /dev/null -w "%{http_code}" -X POST -H "Content-Type: application/json" -d "{\"text\":\"$TARGET\"}" "$LAPTOP_TEXT_URL" --max-time 4)
    if [ "$HTTP_CODE" = "200" ]; then
        toast "✨ Teks disalin ke laptop! Siap Ctrl+V."
    else
        toast "❌ Gagal kirim ke laptop (Cek Tailscale)"
    fi
    exit 0
fi

# Cek apakah file adalah gambar berdasarkan ekstensi atau mime
EXT="${TARGET##*.}"
EXT_LOWER=$(echo "$EXT" | tr '[:upper:]' '[:lower:]')

case "$EXT_LOWER" in
    jpg|jpeg|png|webp|bmp|gif)
        toast "Mengirim gambar ke laptop..."
        HTTP_CODE=$(curl -s -o /dev/null -w "%{http_code}" -X POST -F "image=@$TARGET" "$LAPTOP_IMG_URL" --max-time 6)
        if [ "$HTTP_CODE" = "200" ]; then
            toast "✨ Gambar disalin ke laptop! Siap Ctrl+V."
            echo "✅ Gambar berhasil disalin ke laptop!"
        else
            toast "❌ Gagal kirim gambar (Cek Tailscale)"
            echo "❌ Gagal kirim gambar. HTTP: $HTTP_CODE"
        fi
        ;;
    *)
        # Anggap file teks (misal hasil share pesan WA, link, atau catatan)
        CONTENT=$(cat "$TARGET" 2>/dev/null)
        if [ -n "$CONTENT" ]; then
            toast "Mengirim teks ke laptop..."
            PAYLOAD=$(python3 -c "import json, sys; print(json.dumps({'text': sys.stdin.read()}))" < "$TARGET")
            HTTP_CODE=$(curl -s -o /dev/null -w "%{http_code}" -X POST -H "Content-Type: application/json" -d "$PAYLOAD" "$LAPTOP_TEXT_URL" --max-time 4)
            if [ "$HTTP_CODE" = "200" ]; then
                toast "✨ Teks disalin ke laptop! Siap Ctrl+V."
                echo "✅ Teks berhasil disalin ke laptop!"
            else
                toast "❌ Gagal kirim teks (Cek Tailscale)"
                echo "❌ Gagal kirim teks. HTTP: $HTTP_CODE"
            fi
        else
            toast "⚠️ File kosong."
        fi
        ;;
esac
