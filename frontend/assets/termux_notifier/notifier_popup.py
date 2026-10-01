#!/usr/bin/env python3
"""
🌸 Mahiru Termux Smart Popup Handler
- Menghilangkan tombol 'dummy' (semua baris adalah tombol aksi nyata dengan info tugas).
- Tunda (snooze) adaptif dinamis mengikuti Urgency Timeline Mahiru (bukan flat 1 jam).
- Bebas delay IPC agar layar langsung kembali 100% ke aplikasi sebelumnya (WhatsApp, YouTube, dll).
- Dilengkapi mode force/test agar tidak terblokir saat pengujian.
"""
import sys
import os
import json
import subprocess
import time
from datetime import datetime

BASE_DIR = os.path.expanduser("~/mahiru")
TASK_PREFS_FILE = os.path.join(BASE_DIR, "task_prefs.json")
GLOBAL_CONFIG_FILE = os.path.join(BASE_DIR, "global_config.json")
CACHE_FILE = os.path.expanduser("~/mahiru_tasks_cache.json")
STATE_FILE = os.path.expanduser("~/mahiru_notif_state.json")

def load_json(path, default):
    if os.path.exists(path):
        try:
            with open(path, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            pass
    return default

def save_json(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    try:
        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
    except Exception as e:
        print(f"Error saving {path}: {e}")

def get_adaptive_snooze(due_time_str: str, priority: int = 2):
    """Menghitung durasi tunda adaptif sesuai timeline urgensi Mahiru."""
    now = datetime.now()
    try:
        if "T" in due_time_str:
            due_dt = datetime.fromisoformat(due_time_str)
        elif ":" in due_time_str:
            h, m = map(int, due_time_str.split(":")[:2])
            due_dt = now.replace(hour=h, minute=m, second=0, microsecond=0)
        else:
            due_dt = now
    except Exception:
        due_dt = now

    diff_sec = (due_dt - now).total_seconds()
    p_mult = {4: 0.7, 3: 0.85, 2: 1.0, 1: 1.3}.get(priority, 1.0)

    if diff_sec <= 0:
        base = 2400 if abs(diff_sec) <= 3 * 3600 else 7200
        sec = max(900, int(base * p_mult))
        label = "40 Menit" if sec <= 2400 else "2 Jam"
    elif diff_sec <= 3600:
        sec = max(300, int(600 * p_mult))
        label = "10 Menit"
    elif diff_sec <= 6 * 3600:
        sec = max(1200, int(2400 * p_mult))
        label = "40 Menit"
    elif diff_sec <= 24 * 3600:
        sec = max(3600, int(9000 * p_mult))
        label = "2.5 Jam"
    else:
        sec = max(7200, int(28800 * p_mult))
        label = "8 Jam"

    return sec, label

def show_task_popup(task_id: str, title: str, due_time: str = "13:00", force_test: bool = False):
    prefs = load_json(TASK_PREFS_FILE, {})

    # Mode test: bersihkan snooze agar tidak terblokir
    if force_test:
        if task_id in prefs and "snooze_until" in prefs[task_id]:
            del prefs[task_id]["snooze_until"]
            save_json(TASK_PREFS_FILE, prefs)

    # 1. Cek konfigurasi global & per-task jika bukan force_test
    if not force_test:
        global_cfg = load_json(GLOBAL_CONFIG_FILE, {"popup_enabled": True})
        if not global_cfg.get("popup_enabled", True):
            os.system("termux-vibrate -d 500 2>/dev/null || true")
            return

        if prefs.get(task_id, {}).get("popup_disabled", False):
            os.system("termux-vibrate -d 500 2>/dev/null || true")
            return

        snooze_until = prefs.get(task_id, {}).get("snooze_until", 0)
        if time.time() < snooze_until:
            rem_min = int((snooze_until - time.time()) / 60)
            print(f"[Info] Tugas '{title}' sedang ditunda (sisa {rem_min} menit). Lewati popup.")
            return

    # Hitung tunda adaptif dinamis
    snooze_sec, snooze_label = get_adaptive_snooze(due_time)

    # Bunyikan getar
    os.system("termux-vibrate -d 250 2>/dev/null || true")

    # 2. Susun opsi dialog sheet MURNI TOMBOL AKSI NYATA (tidak ada tombol judul palsu!)
    opt_complete = f"✅ Selesaikan: {title} (Batas {due_time})"
    opt_snooze = f"⏳ Tunda {snooze_label} (Ikuti Urgensi)"
    opt_disable = f"🔕 Matikan Pop-up Task Ini"

    values = f"{opt_complete},{opt_snooze},{opt_disable}"

    cmd = [
        "termux-dialog", "sheet",
        "-t", f"🌸 Mahiru: {title}",
        "-v", values
    ]

    try:
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
        output = res.stdout.strip()
        if not output:
            return

        data = json.loads(output)
        selected_text = data.get("text", "")

        if "Selesaikan" in selected_text:
            tasks = load_json(CACHE_FILE, [])
            for t in tasks:
                if str(t.get("id")) == str(task_id):
                    t["status"] = "completed"
            save_json(CACHE_FILE, tasks)

            notif_state = load_json(STATE_FILE, {})
            if task_id in notif_state:
                notif_state[task_id]["completed"] = True
                save_json(STATE_FILE, notif_state)

            try:
                import urllib.request
                payload = json.dumps({"status": "completed"}).encode("utf-8")
                req = urllib.request.Request(
                    f"http://100.89.31.33:8000/api/tasks/{task_id}",
                    data=payload,
                    headers={"Content-Type": "application/json"},
                    method="PUT"
                )
                with urllib.request.urlopen(req, timeout=3) as r:
                    pass
            except Exception:
                pass

        elif "Tunda" in selected_text:
            if task_id not in prefs:
                prefs[task_id] = {}
            prefs[task_id]["snooze_until"] = time.time() + snooze_sec
            save_json(TASK_PREFS_FILE, prefs)

        elif "Matikan" in selected_text:
            if task_id not in prefs:
                prefs[task_id] = {}
            prefs[task_id]["popup_disabled"] = True
            save_json(TASK_PREFS_FILE, prefs)

    except Exception as e:
        print(f"Error popup: {e}")

if __name__ == "__main__":
    t_id = sys.argv[1] if len(sys.argv) > 1 else "21"
    t_name = sys.argv[2] if len(sys.argv) > 2 else "tes"
    t_due = sys.argv[3] if len(sys.argv) > 3 else "13:00"
    is_force = "--test" in sys.argv or "--force" in sys.argv
    show_task_popup(t_id, t_name, t_due, force_test=is_force)
