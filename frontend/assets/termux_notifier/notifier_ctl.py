#!/usr/bin/env python3
"""
🌸 Mahiru Termux Notification Controller
Mengelola pengaturan snooze, toggle pop-up per task, dan switch pop-up global (100% lokal & offline).
"""
import sys
import os
import json
import time

BASE_DIR = os.path.expanduser("~/mahiru")
TASK_PREFS_FILE = os.path.join(BASE_DIR, "task_prefs.json")
GLOBAL_CONFIG_FILE = os.path.join(BASE_DIR, "global_config.json")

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

def toast(msg):
    os.system(f"termux-toast '{msg}' 2>/dev/null || true")

def main():
    if len(sys.argv) < 2:
        print("Penggunaan:")
        print("  notifier_ctl.py snooze <task_id> <seconds>    - Tunda pengingat task")
        print("  notifier_ctl.py disable_popup <task_id>       - Matikan banner pop-up untuk task ini")
        print("  notifier_ctl.py enable_popup <task_id>        - Nyalakan banner pop-up untuk task ini")
        print("  notifier_ctl.py global_popup on|off           - Matikan/Nyalakan semua pop-up di HP")
        sys.exit(1)

    cmd = sys.argv[1].lower()

    if cmd == "snooze":
        if len(sys.argv) < 4:
            print("Error: task_id dan seconds dibutuhkan")
            sys.exit(1)
        task_id = str(sys.argv[2])
        seconds = int(sys.argv[3])
        prefs = load_json(TASK_PREFS_FILE, {})
        if task_id not in prefs:
            prefs[task_id] = {}
        snooze_until = time.time() + seconds
        prefs[task_id]["snooze_until"] = snooze_until
        save_json(TASK_PREFS_FILE, prefs)
        hours = seconds / 3600
        msg = f"🌸 Mahiru: Tugas #{task_id} ditunda selama {hours:.1f} jam ya sayang~"
        print(msg)
        toast(msg)

    elif cmd == "disable_popup":
        if len(sys.argv) < 3:
            print("Error: task_id dibutuhkan")
            sys.exit(1)
        task_id = str(sys.argv[2])
        prefs = load_json(TASK_PREFS_FILE, {})
        if task_id not in prefs:
            prefs[task_id] = {}
        prefs[task_id]["popup_disabled"] = True
        save_json(TASK_PREFS_FILE, prefs)
        msg = f"🌸 Mahiru: Pop-up untuk tugas #{task_id} dimatikan (hanya suara/getar)."
        print(msg)
        toast(msg)

    elif cmd == "enable_popup":
        if len(sys.argv) < 3:
            print("Error: task_id dibutuhkan")
            sys.exit(1)
        task_id = str(sys.argv[2])
        prefs = load_json(TASK_PREFS_FILE, {})
        if task_id in prefs:
            prefs[task_id]["popup_disabled"] = False
            save_json(TASK_PREFS_FILE, prefs)
        msg = f"🌸 Mahiru: Pop-up untuk tugas #{task_id} diaktifkan kembali!"
        print(msg)
        toast(msg)

    elif cmd == "complete":
        if len(sys.argv) < 3:
            print("Error: task_id dibutuhkan")
            sys.exit(1)
        task_id = str(sys.argv[2])
        # 1. Update cache lokal di Termux
        tasks = load_json(os.path.expanduser("~/mahiru_tasks_cache.json"), [])
        for t in tasks:
            if str(t.get("id")) == task_id:
                t["status"] = "completed"
        save_json(os.path.expanduser("~/mahiru_tasks_cache.json"), tasks)

        # 2. Hapus dari notif_state agar tidak diingatkan lagi
        notif_state = load_json(os.path.expanduser("~/mahiru_notif_state.json"), {})
        if task_id in notif_state:
            notif_state[task_id]["completed"] = True
            save_json(os.path.expanduser("~/mahiru_notif_state.json"), notif_state)

        # 3. Sinkronisasi ke laptop jika laptop sedang online via Tailscale
        try:
            import urllib.request
            payload = json.dumps({"status": "completed"}).encode("utf-8")
            req = urllib.request.Request(
                f"http://100.89.31.33:8000/api/tasks/{task_id}",
                data=payload,
                headers={"Content-Type": "application/json"},
                method="PUT"
            )
            with urllib.request.urlopen(req, timeout=3) as res:
                pass
        except Exception:
            pass

        # 4. Hapus notifikasi yang sedang aktif di layar
        os.system(f"termux-notification-remove mahiru_task_{task_id} 2>/dev/null || true")

        msg = f"🌸 Hebat! Tugas #{task_id} sudah ditandai selesai! Mahiru bangga sama kamu~ ✨"
        print(msg)
        toast(msg)

    elif cmd == "global_popup":
        if len(sys.argv) < 3:
            print("Error: on atau off dibutuhkan")
            sys.exit(1)
        state = sys.argv[2].lower() in ("on", "1", "true", "yes")
        config = load_json(GLOBAL_CONFIG_FILE, {})
        config["popup_enabled"] = state
        save_json(GLOBAL_CONFIG_FILE, config)
        status_text = "DIAKTIFKAN (Banner Muncul)" if state else "DIMATIKAN (Hanya Suara/Getar)"
        msg = f"🌸 Mahiru: Pop-up layar global {status_text}."
        print(msg)
        toast(msg)

    else:
        print(f"Perintah tidak dikenal: {cmd}")

if __name__ == "__main__":
    main()
