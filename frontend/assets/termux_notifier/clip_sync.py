#!/usr/bin/env python3
"""
🌸 MAHIRU CLIPBOARD DAEMON (LAPTOP -> HP 100% OTOMATIS)
- Laptop -> HP: 100% Otomatis di background (Ctrl+C di laptop langsung paste di HP).
- HP -> Laptop: Via menu Android "Bagikan (Share) -> Termux" (Teks & Foto).
"""

import sys
import os
import time
import json
import threading
import urllib.request
import urllib.error
import subprocess

TERMUX_CLIP_SET = "/data/data/com.termux/files/usr/bin/termux-clipboard-set"
TERMUX_CLIP_GET = "/data/data/com.termux/files/usr/bin/termux-clipboard-get"
TERMUX_TOAST = "/data/data/com.termux/files/usr/bin/termux-toast"

LAPTOP_CLIP_URL = os.environ.get("LAPTOP_CLIP_URL", "http://100.89.31.33:8000/api/clipboard/text")

last_synced_text = ""
lock = threading.Lock()

def toast(msg: str):
    try:
        if os.path.exists(TERMUX_TOAST):
            subprocess.run([TERMUX_TOAST, "-s", msg], capture_output=True, timeout=3)
        else:
            subprocess.run(["termux-toast", "-s", msg], capture_output=True, timeout=3)
    except Exception:
        pass

def set_hp_clipboard(text: str) -> bool:
    if not text:
        return False
    try:
        cmd = [TERMUX_CLIP_SET] if os.path.exists(TERMUX_CLIP_SET) else ["termux-clipboard-set"]
        p = subprocess.Popen(cmd, stdin=subprocess.PIPE, text=True)
        p.communicate(input=text, timeout=3)
        return p.returncode == 0
    except Exception as e:
        return False

def pull_from_laptop_loop():
    """Tarik teks dari laptop ke HP secara real-time via Tailscale HTTP."""
    global last_synced_text
    
    # Ambil nilai awal dari laptop saat pertama kali start agar tidak spam toast
    try:
        req = urllib.request.Request(LAPTOP_CLIP_URL, method="GET")
        with urllib.request.urlopen(req, timeout=3) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            init_text = data.get("text", "")
            with lock:
                last_synced_text = init_text
    except Exception:
        pass

    print("🌸 Mahiru Laptop -> HP Clipboard Watcher aktif...")
    while True:
        try:
            req = urllib.request.Request(LAPTOP_CLIP_URL, method="GET")
            with urllib.request.urlopen(req, timeout=3) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                laptop_text = data.get("text", "")
                
                if laptop_text:
                    should_update = False
                    with lock:
                        if laptop_text != last_synced_text:
                            last_synced_text = laptop_text
                            should_update = True
                    
                    if should_update:
                        if set_hp_clipboard(laptop_text):
                            preview = (laptop_text[:30] + "...") if len(laptop_text) > 30 else laptop_text
                            toast(f"📋 Laptop -> HP: \"{preview}\"")
        except Exception:
            pass
        time.sleep(1.0)

def main():
    if len(sys.argv) > 1 and sys.argv[1] == "push":
        # Push manual jika dipanggil user
        try:
            cmd = [TERMUX_CLIP_GET] if os.path.exists(TERMUX_CLIP_GET) else ["termux-clipboard-get"]
            res = subprocess.run(cmd, capture_output=True, text=True, timeout=3)
            text = res.stdout.strip()
            if text:
                data = json.dumps({"text": text}).encode("utf-8")
                req = urllib.request.Request(
                    LAPTOP_CLIP_URL,
                    data=data,
                    headers={"Content-Type": "application/json"},
                    method="POST"
                )
                with urllib.request.urlopen(req, timeout=4) as response:
                    rjson = json.loads(response.read().decode("utf-8"))
                    if rjson.get("status"):
                        preview = (text[:30] + "...") if len(text) > 30 else text
                        toast(f"✨ Tersalin ke Laptop: \"{preview}\"")
                        print(f"✅ Teks tersalin: {preview}")
                        return
            toast("⚠️ Clipboard HP kosong.")
        except Exception as e:
            toast("❌ Gagal kirim ke laptop.")
        return

    print("🌸 Mahiru Clipboard Daemon Berjalan (Laptop -> HP Otomatis)...")
    pull_from_laptop_loop()

if __name__ == "__main__":
    main()
