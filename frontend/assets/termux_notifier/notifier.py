#!/usr/bin/env python3
"""
🌸 MAHIRU SHIINA — 24/7 HYBRID TERMUX NOTIFIER (WHATSAPP + NATIVE ANDROID)
- Mengirim notifikasi teks resmi WhatsApp langsung ke nomor pribadi Ferdinand (081286799319).
- Sinkronisasi otomatis dari laptop via Tailscale (100.89.31.33:8000).
- Smart Failover: Hanya mengirim saat laptop OFFLINE (mencegah pesan ganda).
- 100% Python Standard Library (tanpa perlu pip install).
"""

import os
import sys
import time
import json
import urllib.request
import urllib.error
import subprocess
from datetime import datetime, timedelta

LAPTOP_URL = "http://100.89.31.33:8000/api/tasks"
SETTINGS_URL = "http://100.89.31.33:8000/api/settings"
BRIDGE_URL = "http://127.0.0.1:8005/send"
BRIDGE_STATUS_URL = "http://127.0.0.1:8005/status"

CACHE_FILE = os.path.expanduser("~/mahiru_tasks_cache.json")
STATE_FILE = os.path.expanduser("~/mahiru_notif_state.json")
CONFIG_FILE = os.path.expanduser("~/mahiru_termux_config.json")
TASK_PREFS_FILE = os.path.expanduser("~/mahiru/task_prefs.json")
GLOBAL_CONFIG_FILE = os.path.expanduser("~/mahiru/global_config.json")

DEFAULT_TARGET_PHONE = "081286799319"

def log(msg: str):
    print(f"[{datetime.now().strftime('%H:%M:%S')}] {msg}", flush=True)

def dur_str(diff_sec: float) -> str:
    diff_sec = abs(diff_sec)
    d = int(diff_sec // 86400)
    h = int((diff_sec % 86400) // 3600)
    m = int((diff_sec % 3600) // 60)
    if d > 0:
        return f"{d} hari {h} jam"
    elif h > 0:
        return f"{h} jam {m} menit"
    else:
        return f"{m} menit"

def get_smart_urgency_profile(due_dt: datetime, priority: int = 2) -> dict:
    now = datetime.now()
    diff_sec = (due_dt - now).total_seconds()
    
    p_mult = 1.0
    if priority == 4: p_mult = 0.4
    elif priority == 3: p_mult = 0.7
    elif priority == 1: p_mult = 1.5

    if diff_sec < 0:
        overdue_str = dur_str(diff_sec)
        base_interval = 2400 if abs(diff_sec) <= 3 * 3600 else 7200
        return {
            "stage": "OVERDUE",
            "interval_seconds": max(900, int(base_interval * p_mult)),
            "time_label": f"Terlewat {overdue_str} lalu!",
            "headline": f"💔 Tuh kan terlewat sejak {overdue_str}... Sayang bandel banget sih! 🧸",
            "stage_title": "Mahiru Merajuk / Tugas Terlewat 🥺",
            "recommendation": (
                f"Hmph! Tenggat waktunya sudah lewat sejak {overdue_str}... Padahal Mahiru udah ingatkan berkali-kali. "
                f"Sayang kenapa sih? Sekarang cepat selesaikan dan kumpulkan ya, Mahiru tungguin di sini sampai tuntas. Pokoknya jangan ditunda lagi! 😤"
            )
        }
    elif diff_sec <= 3600:
        rem_str = dur_str(diff_sec)
        return {
            "stage": "CRITICAL",
            "interval_seconds": max(300, int(600 * p_mult)),
            "time_label": f"Tersisa {rem_str} lagi",
            "headline": f"🚨 SAYANG!! WAKTU TINGGAL {rem_str.upper()} LAGI!! BURUAN!! 😱",
            "stage_title": "Mahiru Panik & Alarm Menit Terakhir 🚨",
            "recommendation": (
                f"Astaga sayang, gawat banget ini!! Tinggal hitungan menit ({rem_str})! "
                f"Tolong singkirkan semuanya, jangan pikirin yang lain dulu! Kumpulkan dan beresin sekarang juga! "
                f"Jangan bikin Mahiru panik dan sedih ya sayang, buruan selesaikan detik ini! 😭💨"
            )
        }
    elif diff_sec <= 6 * 3600:
        rem_str = dur_str(diff_sec)
        return {
            "stage": "URGENT",
            "interval_seconds": max(1200, int(2400 * p_mult)),
            "time_label": f"Tersisa {rem_str} lagi",
            "headline": f"😣 Ih sayang! Kok belum selesai juga sih?! Tinggal {rem_str} lagi lho...",
            "stage_title": "Mahiru Mulai Ngambek / Mepet Waktu 😣",
            "recommendation": (
                f"Mahiru mulai cemas nih... Batas waktunya tinggal {rem_str}! "
                f"Jangan scroll sosmed atau nunda-nunda lagi ya sayang. Ayo fokus kerjain sekarang sampai beres. "
                f"Kalau sampai nggak keburu, Mahiru ngambek beneran lho! 😤"
            )
        }
    elif diff_sec <= 24 * 3600:
        rem_str = dur_str(diff_sec)
        return {
            "stage": "TODAY",
            "interval_seconds": max(3600, int(10800 * p_mult)),
            "time_label": f"Tersisa {rem_str}",
            "headline": f"✨ Sayang, hari ini batas waktu tugas ini ya! ({rem_str} lagi)",
            "stage_title": "Mahiru — Batas Waktu Hari Ini ✨",
            "recommendation": (
                f"Hari ini tugasnya harus beres ya sayang. Waktu tersisa {rem_str}. "
                f"Mahiru tahu sayang pasti mampu, yuk siapkan waktu dan fokus selesaikan sebelum malam. "
                f"Nanti kalau sudah beres, sayang bisa istirahat tenang tanpa kepikiran tugas! Semangat sayangku~ 💕"
            )
        }
    elif diff_sec <= 72 * 3600:
        rem_str = dur_str(diff_sec)
        return {
            "stage": "APPROACHING",
            "interval_seconds": max(14400, int(28800 * p_mult)),
            "time_label": f"Tersisa {rem_str}",
            "headline": f"🍵 Sayang, gimana progres tugas ini? Tinggal {rem_str} lagi...",
            "stage_title": "Mahiru — Cek Progres Sayang 🍵",
            "recommendation": (
                f"Batas waktunya tinggal {rem_str} lagi. Jangan sampai nanti mepet ya sayang. "
                f"Pastikan sudah dicicil minimal separuhnya. Jangan lupa makan yang bergizi dan jangan begadang ya, "
                f"Mahiru selalu jagain sayang dari sini~ 🌸"
            )
        }
    else:
        rem_str = dur_str(diff_sec)
        return {
            "stage": "FAR_AHEAD",
            "interval_seconds": max(43200, int(86400 * p_mult)),
            "time_label": f"Tersisa {rem_str}",
            "headline": f"🌸 Sayang, ada tugas yang masih santai untuk dicicil ya~",
            "stage_title": "Mahiru — Pengingat Santai 🌸",
            "recommendation": (
                f"Waktunya masih cukup longgar ({rem_str} lagi). Sayang jangan terlalu diforsir ya. "
                f"Kalau senggang bisa mulai dicicil sedikit demi sedikit sambil minum teh. Mahiru temani terus kok~ 💕"
            )
        }

def load_json(filepath: str, default):
    if os.path.exists(filepath):
        try:
            with open(filepath, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            pass
    return default

def save_json(filepath: str, data):
    try:
        with open(filepath, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
    except Exception as e:
        log(f"Error saving {filepath}: {e}")

def get_target_phone() -> str:
    cfg = load_json(CONFIG_FILE, {})
    return cfg.get("wa_phone") or DEFAULT_TARGET_PHONE

def sync_from_laptop() -> bool:
    """Mengambil tugas dan konfigurasi terbaru dari laptop jika menyala"""
    try:
        req = urllib.request.Request(LAPTOP_URL, headers={"User-Agent": "MahiruTermux247/1.0"})
        with urllib.request.urlopen(req, timeout=2.5) as res:
            if res.status == 200:
                tasks = json.loads(res.read().decode("utf-8"))
                save_json(CACHE_FILE, tasks)
                
                # Coba ambil settings untuk nomor telepon terbaru
                try:
                    s_req = urllib.request.Request(SETTINGS_URL, headers={"User-Agent": "MahiruTermux247/1.0"})
                    with urllib.request.urlopen(s_req, timeout=2.0) as s_res:
                        if s_res.status == 200:
                            settings = json.loads(s_res.read().decode("utf-8"))
                            if settings.get("wa_phone"):
                                cfg = load_json(CONFIG_FILE, {})
                                cfg["wa_phone"] = settings["wa_phone"].strip()
                                save_json(CONFIG_FILE, cfg)
                except Exception:
                    pass
                return True
    except Exception:
        pass
    return False

def send_wa_message(target: str, message: str) -> bool:
    """Mengirim pesan via Mahiru WA Lite Bridge di Termux (Port 8005)"""
    try:
        payload = json.dumps({"target": target, "message": message}).encode("utf-8")
        req = urllib.request.Request(
            BRIDGE_URL,
            data=payload,
            headers={"Content-Type": "application/json"}
        )
        with urllib.request.urlopen(req, timeout=10) as res:
            if res.status == 200:
                data = json.loads(res.read().decode("utf-8"))
                if data.get("status"):
                    log(f"✅ Pesan WA berhasil dikirim ke {target}!")
                    return True
                else:
                    log(f"⚠️ Bridge WA merespons error: {data.get('error')}")
    except Exception as e:
        log(f"⚠️ Gagal menghubung ke WA Bridge lokal (port 8005): {e}")
    return False

def send_android_popup(title: str, content: str, urgency: str = "normal", task_id: str = None, due_time_str: str = ""):
    """Kirim notifikasi native status bar Android via Termux API dengan action buttons (Tunda & Matikan Pop-up)"""
    try:
        global_config = load_json(GLOBAL_CONFIG_FILE, {"popup_enabled": True})
        global_popup_enabled = global_config.get("popup_enabled", True)

        prefs = load_json(TASK_PREFS_FILE, {})
        task_pref = prefs.get(task_id, {}) if task_id else {}
        is_task_popup_disabled = task_pref.get("popup_disabled", False)

        if global_popup_enabled and not is_task_popup_disabled:
            priority = "max"
        else:
            priority = "default"

        # Jalankan Pop-up Dialog Sheet di layar jika tidak dimatikan
        if not is_task_popup_disabled and global_popup_enabled and task_id:
            popup_py = os.path.expanduser("~/mahiru/notifier_popup.py")
            if os.path.exists(popup_py):
                subprocess.Popen(["python3", popup_py, str(task_id), str(title), str(due_time_str or "13:00")])

        cmd = [
            "termux-notification",
            "--id", f"mahiru_task_{task_id}" if task_id else "mahiru_status",
            "--title", title,
            "--content", content,
            "--priority", priority,
            "--sound",
            "--vibrate", "500,200,500" if urgency == "urgent" else "400,200"
        ]

        if task_id:
            ctl_path = os.path.expanduser("~/mahiru/notifier_ctl.py")
            # Tombol 1: Tunda 1 Jam
            cmd.extend([
                "--button1", "⏳ Tunda 1 Jam",
                "--button1-action", f"python3 {ctl_path} snooze {task_id} 3600"
            ])
            # Tombol 2: Matikan / Nyalakan Pop-up Banner Task Ini
            if is_task_popup_disabled:
                cmd.extend([
                    "--button2", "🔔 Nyalakan Pop-up",
                    "--button2-action", f"python3 {ctl_path} enable_popup {task_id}"
                ])
            else:
                cmd.extend([
                    "--button2", "🔕 Matikan Pop-up",
                    "--button2-action", f"python3 {ctl_path} disable_popup {task_id}"
                ])
            # Tombol 3: Selesaikan Tugas
            cmd.extend([
                "--button3", "✅ Selesaikan",
                "--button3-action", f"python3 {ctl_path} complete {task_id}"
            ])

        subprocess.run(cmd, capture_output=True, timeout=5)
    except Exception as e:
        log(f"Error popup: {e}")

def evaluate_and_notify(is_laptop_online: bool = False):
    tasks = load_json(CACHE_FILE, [])
    if not tasks:
        return

    notif_state = load_json(STATE_FILE, {})
    now = datetime.now()
    target_phone = get_target_phone()

    priority_map = {
        1: "P1 - Santai 🌸",
        2: "P2 - Sedang ✨",
        3: "P3 - Penting ⚡",
        4: "P4 - DARURAT 🔥"
    }

    for t in tasks:
        # Abaikan tugas yang sudah selesai
        if t.get("status") == "completed":
            continue

        task_id = str(t.get("id"))
        title = t.get("title", "Tugas")
        keperluan = t.get("keperluan") or "-"
        theme = t.get("theme") or "-"
        notes = t.get("notes") or "Tidak ada catatan tambahan."
        p_val = t.get("priority", 2)
        p_label = priority_map.get(p_val, "P2 - Sedang ✨")

        due_str = t.get("due_date", "")
        if not due_str or len(due_str) < 16:
            continue

        # Cek apakah task sedang dalam masa Tunda (Snooze)
        prefs = load_json(TASK_PREFS_FILE, {})
        snooze_until = prefs.get(task_id, {}).get("snooze_until", 0)
        if time.time() < snooze_until:
            continue

        try:
            clean_due = due_str[:16]
            due_dt = datetime.strptime(clean_due, "%Y-%m-%dT%H:%M")
            due_formatted = due_dt.strftime("%d %b %Y jam %H:%M")
        except Exception:
            continue

        profile = get_smart_urgency_profile(due_dt, priority=p_val)
        curr_stage = profile["stage"]
        interval_sec = profile["interval_seconds"]

        task_record = notif_state.get(task_id, {})
        last_stage = task_record.get("stage")
        last_time = task_record.get("timestamp", 0)

        should_send = False
        if not last_stage:
            should_send = True
        elif last_stage != curr_stage:
            # Transisi ke stage baru yang lebih genting
            should_send = True
        elif (time.time() - last_time) >= interval_sec:
            # Interval pengingat pada stage yang sama telah lewat
            should_send = True

        if should_send:
            # Format pesan Mahiru resmi
            wa_message = (
                f"🌸 *[MAHIRU ASSISTANT — {profile['stage_title']}]*\n"
                f"━━━━━━━━━━━━━━━━━━━━━━━━\n"
                f"{profile['headline']}\n\n"
                f"📌 *Tugas:* {title}\n"
                f"🎯 *Keperluan:* {keperluan}\n"
                f"🏷️ *Tema:* {theme} | ⚡ *Prioritas:* {p_label}\n"
                f"⏰ *Batas Waktu:* {due_formatted} WIB\n"
                f"⏳ *Status:* {profile['time_label']}\n"
                f"📝 *Catatan:* {notes}\n\n"
                f"💌 *Pesan dari Mahiru:*\n"
                f"\"{profile['recommendation']}\"\n"
                f"━━━━━━━━━━━━━━━━━━━━━━━━\n"
                f"✨ _Buka aplikasi Mahiru di HP/Laptop untuk centang selesai ya sayang!_"
            )

            log(f"⏰ [Trigger Pengingat] {title} ({curr_stage} - {profile['time_label']})")

            # 1. Kirim Pesan Teks WhatsApp (Hanya jika laptop offline agar tidak duplikat dengan laptop)
            if not is_laptop_online:
                send_wa_message(target_phone, wa_message)

            # 2. Kirim Notifikasi Native & Pop-up Layar HP Mahiru
            urgency = "urgent" if curr_stage in ("CRITICAL", "OVERDUE", "URGENT") else "normal"
            notif_title = f"🌸 {title} ({p_label})"
            notif_summary = f"⏳ {profile['time_label']} | Batas: {due_formatted}\n🎯 Keperluan: {keperluan}\n💬 {profile['headline']}"
            send_android_popup(notif_title, notif_summary, urgency=urgency, task_id=task_id, due_time_str=due_str)

            # Perbarui state
            notif_state[task_id] = {
                "stage": curr_stage,
                "timestamp": time.time(),
                "title": title
            }
            save_json(STATE_FILE, notif_state)

def check_emergency_phone_alarm():
    laptop_ip = "100.89.31.33"
    try:
        r = requests.get(f"http://{laptop_ip}:8000/api/phone/alarm_status", timeout=2.0)
        if r.status_code == 200:
            d = r.json()
            if d.get("active"):
                log("🚨 [EMERGENCY ALARM TRIGGERED] Phone ringing loudly!")
                os.system("termux-volume ring 15 2>/dev/null || true")
                os.system("termux-volume music 15 2>/dev/null || true")
                os.system("termux-tts-speak 'Ferdinand sayang! Hapemu lagi dicari! Ferdinand sayang!' 2>/dev/null || true")
                os.system("termux-vibrate -f -d 1500 2>/dev/null || true")
                cmd = [
                    "termux-notification",
                    "--id", "mahiru_find_phone",
                    "--title", "🚨 MAHIRU MENCARI HP KAMU! 📱🔔",
                    "--content", "Ferdinand sayang! Hapemu sedang dibunyikan dari laptop!",
                    "--priority", "high",
                    "--sound",
                    "--vibrate", "1000,500,1000,500"
                ]
                subprocess.run(cmd, capture_output=True, timeout=5)
    except Exception:
        pass

def main():
    log("==================================================")
    log("🌸 MAHIRU SHIINA — 24/7 HYBRID TERMUX NOTIFIER")
    log("   Smart Pop-up & Pengingat Tugas di HP Ferdinand")
    log("==================================================")

    # Wake-lock agar Android tidak menidurkan proses
    os.system("termux-wake-lock 2>/dev/null || true")

    while True:
        try:
            check_emergency_phone_alarm()
            laptop_online = sync_from_laptop()
            if laptop_online:
                log("⚡ [Laptop Online] Sinkronisasi tugas berhasil dari 100.89.31.33:8000.")
                evaluate_and_notify(is_laptop_online=True)
            else:
                log("💤 [Laptop Offline] Mahiru Termux 24/7 mandiri menjaga pengingat tugas.")
                evaluate_and_notify(is_laptop_online=False)
        except Exception as e:
            log(f"Error in main loop: {e}")

        # Pengecekan berkala
        for _ in range(6):
            time.sleep(5)
            check_emergency_phone_alarm()

if __name__ == "__main__":
    main()
