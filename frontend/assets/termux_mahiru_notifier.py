#!/usr/bin/env python3
"""
🌸 MAHIRU SHIINA - 24/7 INDEPENDENT TERMUX NOTIFIER
Berjalan mandiri di Termux Android tanpa membebani baterai/RAM.
Bekerja 100% offline saat laptop mati berdasarkan cache lokal tugas.
"""

import os
import json
import time
import urllib.request
from datetime import datetime, timedelta

LAPTOP_URL = "http://100.89.31.33:8000/api/tasks"
CACHE_FILE = os.path.expanduser("~/mahiru_tasks_cache.json")
STATE_FILE = os.path.expanduser("~/mahiru_notif_state.json")

def send_android_notification(task_id: int, title: str, content: str, urgency: str = "normal"):
    """Mengirim notifikasi native Android via Termux API"""
    try:
        priority = "max" if urgency == "urgent" else "high"
        cmd = [
            "termux-notification",
            "--id", f"mahiru_task_{task_id}_{urgency}",
            "--title", f"🌸 Mahiru Shiina • {title}",
            "--content", content,
            "--priority", priority,
            "--sound",
            "--vibrate", "500,200,500" if urgency == "urgent" else "400,200",
            "--action", f"termux-toast '{title}'"
        ]
        os.system(" ".join(cmd))
        print(f"[{datetime.now().strftime('%H:%M:%S')}] Notifikasi terkirim: {title} ({urgency})")
    except Exception as e:
        print(f"Error sending notification: {e}")

def load_cache():
    if os.path.exists(CACHE_FILE):
        try:
            with open(CACHE_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            pass
    return []

def save_cache(tasks):
    try:
        with open(CACHE_FILE, "w", encoding="utf-8") as f:
            json.dump(tasks, f, ensure_ascii=False, indent=2)
    except Exception as e:
        print(f"Error saving cache: {e}")

def load_notif_state():
    if os.path.exists(STATE_FILE):
        try:
            with open(STATE_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            pass
    return {}

def save_notif_state(state):
    try:
        with open(STATE_FILE, "w", encoding="utf-8") as f:
            json.dump(state, f, ensure_ascii=False, indent=2)
    except Exception as e:
        print(f"Error saving state: {e}")

def sync_from_laptop():
    """Mengunduh tugas terbaru dari laptop jika laptop sedang menyala"""
    try:
        req = urllib.request.Request(LAPTOP_URL, headers={"User-Agent": "MahiruTermux/2.0"})
        with urllib.request.urlopen(req, timeout=4) as res:
            if res.status == 200:
                data = json.loads(res.read().decode("utf-8"))
                save_cache(data)
                print(f"[{datetime.now().strftime('%H:%M:%S')}] Berhasil sinkronisasi {len(data)} tugas dari laptop!")
                return True
    except Exception:
        # Laptop offline / tidak terjangkau - tidak apa-apa, pakai cache lokal
        pass
    return False

def check_deadlines_and_notify():
    tasks = load_cache()
    if not tasks:
        return

    notif_state = load_notif_state()
    now = datetime.now()

    for t in tasks:
        if t.get("status") == "completed":
            continue

        task_id = str(t.get("id"))
        title = t.get("title", "Tugas")
        keperluan = t.get("keperluan", "")
        due_str = t.get("due_date", "")
        if not due_str or len(due_str) < 16:
            continue

        try:
            # Parse due date (format: 2026-09-22T18:00:00 atau 2026-09-22T18:00)
            clean_due = due_str[:16]
            due_dt = datetime.strptime(clean_due, "%Y-%m-%dT%H:%M")
        except Exception:
            continue

        diff_seconds = (due_dt - now).total_seconds()
        diff_hours = diff_seconds / 3600.0

        if task_id not in notif_state:
            notif_state[task_id] = []

        # 1. H-24 Jam
        if 23.0 <= diff_hours <= 24.5 and "h24" not in notif_state[task_id]:
            msg = f"Besok jam {due_dt.strftime('%H:%M')} ada deadline: {title}! {keperluan} Jangan lupa ya sayang~ 💕"
            send_android_notification(task_id, "Pengingat H-1", msg, urgency="normal")
            notif_state[task_id].append("h24")

        # 2. H-3 Jam
        elif 2.5 <= diff_hours <= 3.5 and "h3" not in notif_state[task_id]:
            msg = f"Tinggal 3 jam lagi untuk: {title}! Yuk mulai dicicil ya Ferdinand-kun~ 🌸"
            send_android_notification(task_id, "Tinggal 3 Jam!", msg, urgency="normal")
            notif_state[task_id].append("h3")

        # 3. H-1 Jam
        elif 0.8 <= diff_hours <= 1.2 and "h1" not in notif_state[task_id]:
            msg = f"Perhatian! 1 jam lagi deadline: {title}! Semangat, Mahiru temani di sini! ✨"
            send_android_notification(task_id, "Tinggal 1 Jam!", msg, urgency="urgent")
            notif_state[task_id].append("h1")

        # 4. Deadline Tiba (0 hingga -30 menit)
        elif -0.5 <= diff_hours <= 0.2 and "due" not in notif_state[task_id]:
            msg = f"WAKTU HABIS! Tugas '{title}' deadline sekarang ({due_dt.strftime('%H:%M')}). Segera kumpulkan ya sayang! 🚨"
            send_android_notification(task_id, "DEADLINE SEKARANG!", msg, urgency="urgent")
            notif_state[task_id].append("due")

    save_notif_state(notif_state)

def main():
    print("🌸 ==================================================")
    print("   MAHIRU SHIINA 24/7 NOTIFIER RUNNING IN TERMUX    ")
    print("   Notifikasi tetap aktif walaupun laptop mati!     ")
    print("==================================================")
    
    os.system("termux-wake-lock 2>/dev/null || true")
    sync_from_laptop()
    
    last_sync = time.time()
    while True:
        try:
            # Sync dari laptop tiap 2 menit jika laptop online
            if time.time() - last_sync > 120:
                sync_from_laptop()
                last_sync = time.time()
                
            check_deadlines_and_notify()
        except Exception as e:
            print(f"Loop error: {e}")
            
        time.sleep(30)

if __name__ == "__main__":
    main()
