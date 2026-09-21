#!/data/data/com.termux/files/usr/bin/bash
set -e

DIR="$( cd "$( dirname "${BASH_SOURCE[0]}" )" >/dev/null 2>&1 && pwd )"
cd "$DIR/wa_bridge"

# Pastikan tidak ada proses node lain yang sedang memakai port atau sesi auth
pkill -f "node server.js" 2>/dev/null || true
pkill -f "node pair.js" 2>/dev/null || true
sleep 1

# Jalankan skrip pairing interaktif
node pair.js "$@"
