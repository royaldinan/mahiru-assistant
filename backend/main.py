import os
import sys
import time
import json
import socket
import sqlite3
import threading
import requests
import asyncio
import base64
import subprocess
import yaml
import edge_tts
from datetime import datetime, timedelta
from typing import Optional, List
from fastapi import FastAPI, HTTPException, BackgroundTasks, Request, Form, File, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
APP_DIR = os.path.dirname(BASE_DIR)
DB_PATH = os.path.join(APP_DIR, "todo_app.db")
FRONTEND_DIR = os.path.join(APP_DIR, "frontend")
AUDIO_DIR = os.path.join(FRONTEND_DIR, "audio")
os.makedirs(AUDIO_DIR, exist_ok=True)

app = FastAPI(title="Mahiru Assistant API — Romance To-Do & Companion Reminder")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

def get_local_ip():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(('8.8.8.8', 80))
        ip = s.getsockname()[0]
    except Exception:
        ip = '127.0.0.1'
    finally:
        s.close()
    return ip

def get_tailscale_ip():
    import subprocess
    try:
        res = subprocess.run(["tailscale", "ip", "-4"], capture_output=True, text=True, timeout=2)
        ip = res.stdout.strip()
        if ip and ip.startswith("100."):
            return ip
    except Exception:
        pass
    return None

def get_server_ips():
    ts_ip = get_tailscale_ip()
    loc_ip = get_local_ip()
    return {
        "tailscale_ip": ts_ip,
        "local_ip": loc_ip,
        "primary_ip": ts_ip if ts_ip else loc_ip,
        "port": 8000
    }

def get_db():
    conn = sqlite3.connect(DB_PATH, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    return conn

def init_db():
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS tasks (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        title TEXT NOT NULL,
        keperluan TEXT,
        theme TEXT NOT NULL DEFAULT 'Kuliah',
        priority INTEGER NOT NULL DEFAULT 2, -- 1: Rendah, 2: Sedang, 3: Tinggi, 4: Darurat
        due_date TEXT NOT NULL,              -- YYYY-MM-DDTHH:MM
        notes TEXT,
        status TEXT NOT NULL DEFAULT 'pending', -- 'pending', 'completed'
        remind_wa INTEGER NOT NULL DEFAULT 1,
        remind_discord INTEGER NOT NULL DEFAULT 1,
        last_reminded TEXT,
        last_reminder_stage TEXT,
        reminder_count INTEGER NOT NULL DEFAULT 0,
        created_at TEXT NOT NULL,
        completed_at TEXT
    )
    """)

    cursor.execute("""
    CREATE TABLE IF NOT EXISTS settings (
        key TEXT PRIMARY KEY,
        value TEXT
    )
    """)

    cursor.execute("""
    CREATE TABLE IF NOT EXISTS chat_history (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        source TEXT NOT NULL,
        sender TEXT NOT NULL,
        content TEXT NOT NULL,
        action TEXT,
        mood TEXT,
        created_at TEXT NOT NULL
    )
    """)

    default_settings = {
        "discord_webhook_url": "",
        "wa_phone": "081286799319",
        "wa_apikey": "3h1y8s7tTsMTHuNhxNuE",
        "wa_provider": "fonnte",
        "wa_custom_url": "",
        "reminder_interval_mins": "30",
        "remind_before_mins": "15"
    }
    for k, v in default_settings.items():
        cursor.execute("INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)", (k, v))

    conn.commit()
    conn.close()

init_db()

# PYDANTIC MODELS
class TaskCreate(BaseModel):
    title: str
    keperluan: Optional[str] = ""
    theme: Optional[str] = "Kuliah"
    priority: Optional[int] = 2
    due_date: str
    notes: Optional[str] = ""
    remind_wa: Optional[bool] = True
    remind_discord: Optional[bool] = True

class TaskUpdate(BaseModel):
    title: Optional[str] = None
    keperluan: Optional[str] = None
    theme: Optional[str] = None
    priority: Optional[int] = None
    due_date: Optional[str] = None
    notes: Optional[str] = None
    status: Optional[str] = None
    remind_wa: Optional[bool] = None
    remind_discord: Optional[bool] = None

class SettingsUpdate(BaseModel):
    discord_webhook_url: Optional[str] = None
    wa_phone: Optional[str] = None
    wa_apikey: Optional[str] = None
    wa_provider: Optional[str] = None
    wa_custom_url: Optional[str] = None
    reminder_interval_mins: Optional[str] = None
    remind_before_mins: Optional[str] = None

# MAHIRU SMART ADAPTIVE REMINDER ENGINE
def get_smart_urgency_profile(due_dt: datetime, priority: int = 2):
    """
    Menghitung stage urgensi, interval dinamis, tone Mahiru (sayang/ngambek),
    warna Discord romance, dan dialog khas Mahiru Shiina.
    """
    now = datetime.now()
    diff_sec = (due_dt - now).total_seconds()

    p_mult = {4: 0.7, 3: 0.85, 2: 1.0, 1: 1.3}.get(priority, 1.0)

    def dur_str(s):
        s = int(abs(s))
        d = s // 86400
        h = (s % 86400) // 3600
        m = (s % 3600) // 60
        if d > 0:
            return f"{d} hari {h} jam"
        elif h > 0:
            return f"{h} jam {m} menit"
        else:
            return f"{m} menit"

    if diff_sec < 0:
        # OVERDUE (Terlewat) — Mahiru Merajuk / Ngambek Berat
        overdue_str = dur_str(diff_sec)
        base_interval = 2400 if abs(diff_sec) <= 3 * 3600 else 7200
        interval = int(base_interval * p_mult)
        return {
            "stage": "OVERDUE",
            "mood": "merajuk",
            "expression_img": "/static/assets/mahiru_merajuk.jpg",
            "interval_seconds": max(900, interval),
            "diff_seconds": diff_sec,
            "time_label": f"Terlewat {overdue_str} lalu!",
            "headline": f"💔 Tuh kan terlewat sejak {overdue_str}... Sayang bandel banget sih! 🧸",
            "stage_title": "Mahiru Merajuk / Tugas Terlewat 🥺",
            "discord_color": 0x9F1239, # Deep Plum Rose
            "mention": "@here",
            "recommendation": (
                f"Hmph! Tenggat waktunya sudah lewat sejak {overdue_str}... Padahal Mahiru udah ingatkan berkali-kali. "
                f"Sayang kenapa sih? Sekarang cepat selesaikan dan kumpulkan ya, Mahiru tungguin di sini sampai tuntas. Pokoknya jangan ditunda lagi! 😤"
            )
        }
    elif diff_sec <= 3600:
        # CRITICAL (< 1 jam) — Mahiru Panik Imut & Ngambek Desak
        rem_str = dur_str(diff_sec)
        interval = int(600 * p_mult) # 10 menit
        return {
            "stage": "CRITICAL",
            "mood": "panic",
            "expression_img": "/static/assets/mahiru_shock.jpg",
            "interval_seconds": max(300, interval),
            "diff_seconds": diff_sec,
            "time_label": f"Tersisa {rem_str} lagi",
            "headline": f"🚨 SAYANG!! WAKTU TINGGAL {rem_str.upper()} LAGI!! BURUAN!! 😱",
            "stage_title": "Mahiru Panik & Alarm Menit Terakhir 🚨",
            "discord_color": 0xE11D48, # Vivid Rose Alert
            "mention": "@everyone" if priority >= 3 else "@here",
            "recommendation": (
                f"Astaga sayang, gawat banget ini!! Tinggal hitungan menit ({rem_str})! "
                f"Tolong singkirkan semuanya, jangan pikirin yang lain dulu! Kumpulkan dan beresin sekarang juga! "
                f"Jangan bikin Mahiru panik dan sedih ya sayang, buruan selesaikan detik ini! 😭💨"
            )
        }
    elif diff_sec <= 6 * 3600:
        # URGENT (1 s/d 6 jam) — Mahiru Mulai Ngambek & Pout
        rem_str = dur_str(diff_sec)
        interval = int(2400 * p_mult) # 40 menit
        return {
            "stage": "URGENT",
            "mood": "pouting",
            "expression_img": "/static/assets/mahiru_pout.jpg",
            "interval_seconds": max(1200, interval),
            "diff_seconds": diff_sec,
            "time_label": f"Tersisa {rem_str} lagi",
            "headline": f"😣 Ih sayang! Kok belum selesai juga sih?! Tinggal {rem_str} lagi lho...",
            "stage_title": "Mahiru Mulai Ngambek / Mepet Waktu 😣",
            "discord_color": 0xF43F5E, # Rose Red Pout
            "mention": "@here",
            "recommendation": (
                f"Mahiru mulai cemas nih... Batas waktunya tinggal {rem_str}! "
                f"Jangan scroll sosmed atau nunda-nunda lagi ya sayang. Ayo fokus kerjain sekarang sampai beres. "
                f"Kalau sampai nggak keburu, Mahiru ngambek beneran lho! 😤"
            )
        }
    elif diff_sec <= 24 * 3600:
        # TODAY (6 s/d 24 jam) — Mahiru Hari-H Semangat
        rem_str = dur_str(diff_sec)
        interval = int(10800 * p_mult) # 3 jam
        return {
            "stage": "TODAY",
            "mood": "earnest",
            "expression_img": "/static/assets/mahiru_caring.jpg",
            "interval_seconds": max(3600, interval),
            "diff_seconds": diff_sec,
            "time_label": f"Tersisa {rem_str}",
            "headline": f"✨ Sayang, hari ini batas waktu tugas ini ya! ({rem_str} lagi)",
            "stage_title": "Mahiru — Batas Waktu Hari Ini ✨",
            "discord_color": 0xFB923C, # Warm Coral Gold
            "mention": "@here" if priority >= 3 else "",
            "recommendation": (
                f"Hari ini tugasnya harus beres ya sayang. Waktu tersisa {rem_str}. "
                f"Mahiru tahu sayang pasti mampu, yuk siapkan waktu dan fokus selesaikan sebelum malam. "
                f"Nanti kalau sudah beres, sayang bisa istirahat tenang tanpa kepikiran tugas! Semangat sayangku~ 💕"
            )
        }
    elif diff_sec <= 72 * 3600:
        # APPROACHING (1 s/d 3 hari) — Mahiru Cek Progres & Perhatian
        rem_str = dur_str(diff_sec)
        interval = int(28800 * p_mult) # 8 jam
        return {
            "stage": "APPROACHING",
            "mood": "caring",
            "expression_img": "/static/assets/mahiru_caring.jpg",
            "interval_seconds": max(14400, interval),
            "diff_seconds": diff_sec,
            "time_label": f"Tersisa {rem_str}",
            "headline": f"🍵 Sayang, gimana progres tugas ini? Tinggal {rem_str} lagi...",
            "stage_title": "Mahiru — Cek Progres Sayang 🍵",
            "discord_color": 0xFBBF24, # Warm Honey Amber
            "mention": "",
            "recommendation": (
                f"Batas waktunya tinggal {rem_str} lagi. Jangan sampai nanti mepet ya sayang. "
                f"Pastikan sudah dicicil minimal separuhnya. Jangan lupa makan yang bergizi dan jangan begadang ya, "
                f"Mahiru selalu jagain sayang dari sini~ 🌸"
            )
        }
    else:
        # FAR_AHEAD (> 3 hari) — Mahiru Santai & Lembut
        rem_str = dur_str(diff_sec)
        interval = int(86400 * p_mult) # 24 jam
        return {
            "stage": "FAR_AHEAD",
            "mood": "gentle",
            "expression_img": "/static/assets/mahiru_welcome.jpg",
            "interval_seconds": max(43200, interval),
            "diff_seconds": diff_sec,
            "time_label": f"Tersisa {rem_str}",
            "headline": f"🌸 Sayang, ada tugas yang masih santai untuk dicicil ya~",
            "stage_title": "Mahiru — Pengingat Santai 🌸",
            "discord_color": 0xF472B6, # Soft Sakura Pink
            "mention": "",
            "recommendation": (
                f"Waktunya masih cukup longgar ({rem_str} lagi). Sayang jangan terlalu diforsir ya. "
                f"Kalau senggang bisa mulai dicicil sedikit demi sedikit sambil minum teh. Mahiru temani terus kok~ 💕"
            )
        }

# DISCORD NOTIFICATION DISPATCHER
MAHIRU_AVATAR_PUBLIC = "https://cdn.myanimelist.net/images/characters/3/624218.jpg"

def send_discord_notification(webhook_url: str, task: dict, profile: Optional[dict] = None, is_test: bool = False):
    if not webhook_url or not webhook_url.startswith("https://discord.com/api/webhooks/"):
        return False, "URL Webhook Discord tidak valid"

    priority_map = {
        1: ("P1 - Santai", "🌸"),
        2: ("P2 - Sedang", "✨"),
        3: ("P3 - Penting", "⚡"),
        4: ("P4 - DARURAT", "🔥")
    }
    p_label, p_icon = priority_map.get(task.get("priority", 2), ("P2 - Sedang", "✨"))

    if is_test:
        payload = {
            "username": "Mahiru Shiina 💕",
            "avatar_url": MAHIRU_AVATAR_PUBLIC,
            "content": "🌸 **Halo sayang! Mahiru sudah terhubung ke channel Discord kamu~**",
            "embeds": [{
                "title": "💖 Koneksi Mahiru Assistant Berhasil!",
                "description": (
                    "Mulai sekarang, Mahiru bakal setia nemenin dan ngingetin sayang tentang semua tugas dan jadwal penting di channel ini.\n\n"
                    "Jangan sampai dibikin ngambek ya sayang, kerjakan tugasnya tepat waktu! Nanti Mahiru kasih hadiah pujian deh~ 🥰"
                ),
                "color": 0xF472B6,
                "fields": [
                    {"name": "Status Asisten", "value": "🌸 Standby Menemani Sayang", "inline": True},
                    {"name": "Waktu Sinkron", "value": datetime.now().strftime("%d %b %Y %H:%M:%S WIB"), "inline": True}
                ],
                "footer": {
                    "text": "Mahiru Assistant • Menemani & menyemangati sayang setiap saat 💕",
                    "icon_url": MAHIRU_AVATAR_PUBLIC
                }
            }]
        }
    else:
        try:
            due_dt = datetime.fromisoformat(task["due_date"])
            due_formatted = due_dt.strftime("%d %b %Y jam %H:%M WIB")
        except Exception:
            due_dt = datetime.now()
            due_formatted = str(task.get("due_date"))

        if not profile:
            profile = get_smart_urgency_profile(due_dt, priority=task.get("priority", 2))

        mention_str = f"{profile['mention']} " if profile.get('mention') else ""

        payload = {
            "username": "Mahiru Shiina 💕",
            "avatar_url": MAHIRU_AVATAR_PUBLIC,
            "content": f"{mention_str}**[{profile['stage_title']}]**\n{profile['headline']}",
            "embeds": [{
                "title": f"{p_icon} {task.get('title')}",
                "description": (
                    f"💌 **Pesan dari Mahiru:**\n"
                    f"> *\"{profile['recommendation']}\"*\n\n"
                    f"📝 **Catatan:**\n{task.get('notes') or 'Tidak ada catatan tambahan.'}"
                ),
                "color": profile["discord_color"],
                "fields": [
                    {"name": "🎯 Keperluan", "value": task.get("keperluan") or "-", "inline": True},
                    {"name": "🏷️ Tema", "value": task.get("theme") or "-", "inline": True},
                    {"name": "⚡ Prioritas", "value": f"{p_icon} {p_label}", "inline": True},
                    {"name": "⏰ Batas Waktu", "value": due_formatted, "inline": True},
                    {"name": "⏳ Status Sisa Waktu", "value": f"**{profile['time_label']}**", "inline": True}
                ],
                "footer": {
                    "text": "Mahiru Assistant • Buka aplikasi di HP/Laptop untuk centang selesai ya sayang 💕",
                    "icon_url": MAHIRU_AVATAR_PUBLIC
                }
            }]
        }

    try:
        res = requests.post(webhook_url, json=payload, timeout=10)
        if res.status_code in [200, 204]:
            return True, "Berhasil dikirim ke Discord via Mahiru Assistant!"
        return False, f"Discord error ({res.status_code}): {res.text[:100]}"
    except Exception as e:
        return False, f"Gagal koneksi Discord: {str(e)}"

# WHATSAPP NOTIFICATION DISPATCHER (FONNTE & CALLMEBOT)
def send_whatsapp_notification(phone: str, apikey: str, task: dict, profile: Optional[dict] = None, provider: str = "fonnte", custom_url: str = "", is_test: bool = False):
    if not phone:
        return False, "Nomor WhatsApp belum diisi"

    clean_phone = phone.replace("+", "").replace("-", "").replace(" ", "").strip()
    if clean_phone.startswith("08"):
        clean_phone = "628" + clean_phone[2:]

    priority_map = {
        1: "P1 - Santai 🌸",
        2: "P2 - Sedang ✨",
        3: "P3 - Penting ⚡",
        4: "P4 - DARURAT 🔥"
    }
    p_label = priority_map.get(task.get("priority", 2), "P2 - Sedang ✨")

    if is_test:
        msg = (
            "🌸 *[MAHIRU ASSISTANT — WHATSAPP STANDBY]*\n"
            "━━━━━━━━━━━━━━━━━━━━━━━━\n"
            "✅ *Halo sayang! Mahiru sudah terhubung!*\n\n"
            "Mulai sekarang, Mahiru bakal ingetin semua tugas dan deadline sayang lewat WhatsApp ini.\n"
            "Kalau tugasnya masih santai, Mahiru ingatkan lembut... tapi kalau mepet, Mahiru bisa ngambek lho! 😤💕\n"
            "━━━━━━━━━━━━━━━━━━━━━━━━\n"
            "✨ _Semangat terus ya sayangku!_"
        )
    else:
        try:
            due_dt = datetime.fromisoformat(task["due_date"])
            due_formatted = due_dt.strftime("%d %b %Y jam %H:%M WIB")
        except Exception:
            due_dt = datetime.now()
            due_formatted = str(task.get("due_date"))

        if not profile:
            profile = get_smart_urgency_profile(due_dt, priority=task.get("priority", 2))

        msg = (
            f"🌸 *[MAHIRU ASSISTANT — {profile['stage_title']}]*\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"{profile['headline']}\n\n"
            f"📌 *Tugas:* {task.get('title')}\n"
            f"🎯 *Keperluan:* {task.get('keperluan') or '-'}\n"
            f"🏷️ *Tema:* {task.get('theme') or '-'} | ⚡ *Prioritas:* {p_label}\n"
            f"⏰ *Batas Waktu:* {due_formatted}\n"
            f"⏳ *Status:* {profile['time_label']}\n"
            f"📝 *Catatan:* {task.get('notes') or '-'}\n\n"
            f"💌 *Pesan dari Mahiru:*\n"
            f"\"{profile['recommendation']}\"\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"✨ _Buka aplikasi Mahiru di HP/Laptop untuk centang selesai ya sayang!_"
        )

    if provider == "local":
        try:
            res = requests.post("http://127.0.0.1:8001/send", json={"target": clean_phone, "message": msg}, timeout=10)
            data = res.json()
            if data.get("status"):
                return True, "Berhasil dikirim via WhatsApp Web Lokal!"
            return False, f"WA Bridge: {data.get('error', 'Gagal kirim')}"
        except Exception as e:
            return False, f"Koneksi WA Bridge error: Pastikan WA Web Lokal aktif ({str(e)})"

    elif provider == "fonnte":
        if not apikey:
            return False, "Token Fonnte belum diisi"
        url = "https://api.fonnte.com/send"
        headers = {"Authorization": apikey}
        payload = {
            "target": clean_phone,
            "message": msg
        }
        try:
            res = requests.post(url, headers=headers, data=payload, timeout=12)
            try:
                res_json = res.json()
            except Exception:
                return False, f"Fonnte error ({res.status_code}): {res.text[:100]}"
            if res_json.get("status") is True:
                return True, "Berhasil dikirim ke WhatsApp via Fonnte!"
            return False, f"Fonnte: {res_json.get('reason', res.text[:100])}"
        except Exception as e:
            return False, f"Koneksi Fonnte error: {str(e)}"

    elif provider == "callmebot":
        if not apikey:
            return False, "API Key CallMeBot belum diisi"
        url = "https://api.callmebot.com/whatsapp.php"
        params = {
            "phone": clean_phone,
            "text": msg,
            "apikey": apikey
        }
        try:
            res = requests.get(url, params=params, timeout=12)
            if "Message queued" in res.text or "ok" in res.text.lower() or res.status_code == 200:
                return True, "Berhasil dikirim ke WhatsApp via CallMeBot!"
            return False, f"CallMeBot: {res.text[:100]}"
        except Exception as e:
            return False, f"Koneksi CallMeBot error: {str(e)}"

    return False, "Provider WhatsApp tidak dikenali"

# SMART ADAPTIVE BACKGROUND WORKER
def reminder_worker():
    while True:
        try:
            conn = get_db()
            cursor = conn.cursor()
            cursor.execute("SELECT key, value FROM settings")
            settings = {row["key"]: row["value"] for row in cursor.fetchall()}

            discord_webhook = settings.get("discord_webhook_url", "").strip()
            wa_phone = settings.get("wa_phone", "").strip()
            wa_apikey = settings.get("wa_apikey", "").strip()
            wa_provider = settings.get("wa_provider", "fonnte")
            wa_custom_url = settings.get("wa_custom_url", "")

            cursor.execute("SELECT * FROM tasks WHERE status = 'pending'")
            tasks = [dict(row) for row in cursor.fetchall()]

            now = datetime.now()

            for t in tasks:
                try:
                    due_dt = datetime.fromisoformat(t["due_date"])
                except Exception:
                    continue

                profile = get_smart_urgency_profile(due_dt, priority=t.get("priority", 2))
                current_stage = profile["stage"]
                dynamic_interval = profile["interval_seconds"]

                last_reminded_str = t.get("last_reminded")
                last_stage = t.get("last_reminder_stage")

                should_remind = False

                if not last_reminded_str:
                    should_remind = True
                elif last_stage != current_stage:
                    # Instant transition alert when stage elevates!
                    should_remind = True
                else:
                    try:
                        last_reminded_dt = datetime.fromisoformat(last_reminded_str)
                        if (now - last_reminded_dt).total_seconds() >= dynamic_interval:
                            should_remind = True
                    except Exception:
                        should_remind = True

                if should_remind:
                    sent_any = False
                    if t.get("remind_wa", 1) and wa_phone:
                        ok, _ = send_whatsapp_notification(wa_phone, wa_apikey, t, profile=profile, provider=wa_provider, custom_url=wa_custom_url, is_test=False)
                        if ok:
                            sent_any = True

                    if t.get("remind_discord", 1) and discord_webhook:
                        ok_d, _ = send_discord_notification(discord_webhook, t, profile=profile, is_test=False)
                        if ok_d:
                            sent_any = True

                    if sent_any:
                        cursor.execute("""
                        UPDATE tasks SET
                            last_reminded = ?,
                            last_reminder_stage = ?,
                            reminder_count = reminder_count + 1
                        WHERE id = ?
                        """, (now.isoformat(), current_stage, t["id"]))
                        conn.commit()

            conn.close()
        except Exception as err:
            print(f"[Mahiru Sentinel Worker Error]: {err}")

        time.sleep(30)

worker_thread = threading.Thread(target=reminder_worker, daemon=True)
worker_thread.start()

def ensure_wa_bridge_running():
    time.sleep(1)
    try:
        r = requests.get("http://127.0.0.1:8001/status", timeout=1)
        if r.status_code == 200:
            return
    except Exception:
        pass

    bridge_dir = os.path.join(APP_DIR, "wa_bridge")
    server_js = os.path.join(bridge_dir, "server.js")
    if os.path.exists(server_js):
        try:
            print("[Mahiru] Memulai WhatsApp Web Bridge lokal di port 8001...")
            subprocess.Popen(["node", "server.js"], cwd=bridge_dir, shell=True)
        except Exception as e:
            print("[Mahiru] Gagal memulai WA bridge:", e)

bridge_thread = threading.Thread(target=ensure_wa_bridge_running, daemon=True)
bridge_thread.start()

# API ROUTES

@app.get("/api/ping")
def ping():
    return {"status": "ok", "message": "Mahiru is awake! 🌸", "timestamp": time.time()}

@app.get("/api/ips")
def get_ips():
    return get_server_ips()

@app.get("/api/tasks")
def list_tasks(theme: Optional[str] = None, status: Optional[str] = None, priority: Optional[int] = None, search: Optional[str] = None):
    conn = get_db()
    cursor = conn.cursor()
    query = "SELECT * FROM tasks WHERE 1=1"
    params = []

    if theme and theme.strip().lower() not in ["all", "semua", ""]:
        query += " AND theme = ?"
        params.append(theme.strip())
    if status and status.strip().lower() not in ["all", "semua", ""]:
        query += " AND status = ?"
        params.append(status.strip())
    if priority and priority > 0:
        query += " AND priority = ?"
        params.append(priority)
    if search and search.strip():
        query += " AND (title LIKE ? OR keperluan LIKE ? OR notes LIKE ?)"
        term = f"%{search.strip()}%"
        params.extend([term, term, term])

    query += " ORDER BY status ASC, due_date ASC"
    cursor.execute(query, params)
    tasks = [dict(row) for row in cursor.fetchall()]

    for t in tasks:
        try:
            due_dt = datetime.fromisoformat(t["due_date"])
            prof = get_smart_urgency_profile(due_dt, priority=t.get("priority", 2))
            t["urgency_stage"] = prof["stage"]
            t["urgency_label"] = prof["time_label"]
            t["urgency_headline"] = prof["headline"]
            t["mahiru_mood"] = prof["mood"]
            t["expression_img"] = prof["expression_img"]
        except Exception:
            t["urgency_stage"] = "NORMAL"
            t["urgency_label"] = "Normal"
            t["urgency_headline"] = ""
            t["mahiru_mood"] = "gentle"
            t["expression_img"] = "/static/assets/mahiru_welcome.jpg"

    conn.close()
    return tasks

@app.post("/api/tasks")
def create_task(task_data: TaskCreate, background_tasks: BackgroundTasks):
    conn = get_db()
    cursor = conn.cursor()
    now_iso = datetime.now().isoformat()

    cursor.execute("""
    INSERT INTO tasks (title, keperluan, theme, priority, due_date, notes, remind_wa, remind_discord, created_at)
    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
    """, (
        task_data.title,
        task_data.keperluan,
        task_data.theme,
        task_data.priority,
        task_data.due_date,
        task_data.notes,
        1 if task_data.remind_wa else 0,
        1 if task_data.remind_discord else 0,
        now_iso
    ))
    task_id = cursor.lastrowid
    conn.commit()

    cursor.execute("SELECT * FROM tasks WHERE id = ?", (task_id,))
    new_task = dict(cursor.fetchone())
    conn.close()

    return new_task

@app.put("/api/tasks/{task_id}")
def update_task(task_id: int, task_data: TaskUpdate):
    conn = get_db()
    cursor = conn.cursor()

    cursor.execute("SELECT * FROM tasks WHERE id = ?", (task_id,))
    row = cursor.fetchone()
    if not row:
        conn.close()
        raise HTTPException(status_code=404, detail="Tugas tidak ditemukan")

    data = task_data.model_dump(exclude_unset=True)
    if "status" in data and data["status"] == "completed":
        data["completed_at"] = datetime.now().isoformat()
    elif "status" in data and data["status"] == "pending":
        data["completed_at"] = None

    if "remind_wa" in data:
        data["remind_wa"] = 1 if data["remind_wa"] else 0
    if "remind_discord" in data:
        data["remind_discord"] = 1 if data["remind_discord"] else 0

    fields = [f"{k} = ?" for k in data.keys()]
    values = list(data.values())
    values.append(task_id)

    if fields:
        cursor.execute(f"UPDATE tasks SET {', '.join(fields)} WHERE id = ?", values)
        conn.commit()

    cursor.execute("SELECT * FROM tasks WHERE id = ?", (task_id,))
    updated = dict(cursor.fetchone())
    conn.close()
    return updated

@app.delete("/api/tasks/{task_id}")
def delete_task(task_id: int):
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute("DELETE FROM tasks WHERE id = ?", (task_id,))
    conn.commit()
    conn.close()
    return {"success": True, "message": "Tugas berhasil dihapus"}

@app.post("/api/tasks/{task_id}/remind_now")
def trigger_instant_reminder(task_id: int):
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute("SELECT * FROM tasks WHERE id = ?", (task_id,))
    task = cursor.fetchone()
    if not task:
        conn.close()
        raise HTTPException(status_code=404, detail="Tugas tidak ditemukan")

    task = dict(task)
    cursor.execute("SELECT key, value FROM settings")
    settings = {row["key"]: row["value"] for row in cursor.fetchall()}
    conn.close()

    try:
        due_dt = datetime.fromisoformat(task["due_date"])
    except Exception:
        due_dt = datetime.now()

    profile = get_smart_urgency_profile(due_dt, priority=task.get("priority", 2))
    results = {}

    discord_url = settings.get("discord_webhook_url", "")
    if discord_url:
        d_ok, d_msg = send_discord_notification(discord_url, task, profile=profile, is_test=False)
        results["discord"] = {"success": d_ok, "message": d_msg}

    wa_phone = settings.get("wa_phone", "")
    wa_apikey = settings.get("wa_apikey", "")
    wa_provider = settings.get("wa_provider", "fonnte")
    wa_custom_url = settings.get("wa_custom_url", "")
    if wa_phone:
        w_ok, w_msg = send_whatsapp_notification(wa_phone, wa_apikey, task, profile=profile, provider=wa_provider, custom_url=wa_custom_url, is_test=False)
        results["whatsapp"] = {"success": w_ok, "message": w_msg}

    return results

@app.get("/api/settings")
def get_settings():
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute("SELECT key, value FROM settings")
    settings = {row["key"]: row["value"] for row in cursor.fetchall()}
    conn.close()
    return settings

@app.post("/api/settings")
def save_settings(settings_data: SettingsUpdate):
    conn = get_db()
    cursor = conn.cursor()
    data = settings_data.model_dump(exclude_unset=True)
    for k, v in data.items():
        cursor.execute("""
        INSERT INTO settings (key, value) VALUES (?, ?)
        ON CONFLICT(key) DO UPDATE SET value = excluded.value
        """, (k, v or ""))
    conn.commit()
    conn.close()
    return {"success": True, "message": "Pengaturan tersimpan"}

@app.post("/api/test/discord")
def test_discord_webhook():
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute("SELECT value FROM settings WHERE key = 'discord_webhook_url'")
    row = cursor.fetchone()
    conn.close()

    webhook_url = row["value"] if row else ""
    if not webhook_url:
        raise HTTPException(status_code=400, detail="URL Webhook Discord belum diisi!")

    ok, msg = send_discord_notification(webhook_url, {}, is_test=True)
    if not ok:
        raise HTTPException(status_code=400, detail=msg)
    return {"success": True, "message": msg}

@app.post("/api/test/whatsapp")
def test_whatsapp_message():
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute("SELECT key, value FROM settings")
    settings = {row["key"]: row["value"] for row in cursor.fetchall()}
    conn.close()

    phone = settings.get("wa_phone", "")
    apikey = settings.get("wa_apikey", "")
    provider = settings.get("wa_provider", "fonnte")
    custom_url = settings.get("wa_custom_url", "")

    if not phone:
        raise HTTPException(status_code=400, detail="Nomor WhatsApp belum diisi!")

    ok, msg = send_whatsapp_notification(phone, apikey, {}, provider=provider, custom_url=custom_url, is_test=True)
    if not ok:
        raise HTTPException(status_code=400, detail=msg)
    return {"success": True, "message": msg}

@app.get("/api/fonnte/device")
def get_fonnte_device_status():
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute("SELECT value FROM settings WHERE key = 'wa_apikey'")
    row = cursor.fetchone()
    conn.close()
    apikey = row["value"] if row else ""
    if not apikey:
        return {"status": False, "device_status": "disconnect", "reason": "Token belum diatur"}
    try:
        r = requests.post("https://api.fonnte.com/device", headers={"Authorization": apikey}, timeout=10)
        return r.json()
    except Exception as e:
        return {"status": False, "device_status": "error", "reason": str(e)}

@app.get("/api/fonnte/qr")
def get_fonnte_qr_code():
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute("SELECT value FROM settings WHERE key = 'wa_apikey'")
    row = cursor.fetchone()
    conn.close()
    apikey = row["value"] if row else ""
    if not apikey:
        raise HTTPException(status_code=400, detail="Token belum diatur")
    try:
        r = requests.post("https://api.fonnte.com/qr", headers={"Authorization": apikey}, data={"type": "qr"}, timeout=10)
        return r.json()
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

# MAHIRU ASSISTANT COMPANION & STATUS ENDPOINTS
@app.get("/api/mahiru/status")
def get_mahiru_companion_status():
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute("SELECT * FROM tasks WHERE status = 'pending' ORDER BY due_date ASC")
    pending_tasks = [dict(row) for row in cursor.fetchall()]
    cursor.execute("SELECT COUNT(*) FROM tasks WHERE status = 'completed'")
    completed_count = cursor.fetchone()[0]
    conn.close()

    if not pending_tasks:
        if completed_count > 0:
            return {
                "mood": "cheerful",
                "expression_img": "/static/assets/mahiru_cheerful.jpg",
                "avatar_img": "/static/assets/mahiru_avatar.png",
                "badge": "Semua Beres! 🥰",
                "dialogue": "Semua tugas sayang sudah selesai! Hebat banget, Mahiru bangga deh sama kamu~ Sekarang waktunya istirahat ya sayang, mau kubuatin teh hangat? 🍵💕",
                "quote_jp": "よく頑張りましたね、えらいえらい！",
                "pending_count": 0,
                "urgent_count": 0,
                "overdue_count": 0
            }
        else:
            return {
                "mood": "gentle",
                "expression_img": "/static/assets/mahiru_welcome.jpg",
                "avatar_img": "/static/assets/mahiru_avatar.png",
                "badge": "Siap Menemani 🌸",
                "dialogue": "Halo sayang! Hari ini ada tugas atau rencana apa saja? Yuk catat di sini, biar Mahiru yang jagain dan ingatkan ya~ 💕",
                "quote_jp": "今日も一日、無理せず頑張りましょうね。",
                "pending_count": 0,
                "urgent_count": 0,
                "overdue_count": 0
            }

    most_urgent_task = None
    min_diff = float("inf")
    urgent_count = 0
    overdue_count = 0

    for t in pending_tasks:
        try:
            due_dt = datetime.fromisoformat(t["due_date"])
            diff = (due_dt - datetime.now()).total_seconds()
            if diff < 0:
                overdue_count += 1
            elif diff <= 6 * 3600:
                urgent_count += 1

            if diff < min_diff:
                min_diff = diff
                most_urgent_task = (t, diff, due_dt)
        except Exception:
            continue

    if most_urgent_task:
        t, diff, due_dt = most_urgent_task
        profile = get_smart_urgency_profile(due_dt, priority=t.get("priority", 2))
        stage = profile["stage"]

        if stage == "OVERDUE":
            avatar = "/static/assets/mahiru_avatar_pout.png"
            dialogue = f"Hmph! Tuh kan tugas '{t['title']}' sudah lewat batas waktunya... Sayang bandel banget! Cepat selesaikan sekarang ya, Mahiru tungguin di sini! 🧸"
            badge = "Merajuk / Terlewat 🥺"
        elif stage == "CRITICAL":
            avatar = "/static/assets/mahiru_avatar_pout.png"
            dialogue = f"Sayang!! Tugas '{t['title']}' tinggal {profile['time_label']} lagi! Buruan kumpulin detik ini juga, jangan bikin Mahiru panik ya! 😱🚨"
            badge = "Panik Menit Akhir! 🚨"
        elif stage == "URGENT":
            avatar = "/static/assets/mahiru_avatar_pout.png"
            dialogue = f"Ih sayang... kok tugas '{t['title']}' belum beres juga sih? Tinggal {profile['time_label']} lho! Aku mulai cemas nih, jangan ditunda lagi ya! 😣"
            badge = "Ngambek Imut / Mepet 😣"
        elif stage == "TODAY":
            avatar = "/static/assets/mahiru_avatar.png"
            dialogue = f"Sayang, hari ini batas waktu tugas '{t['title']}' ({profile['time_label']}). Mahiru tahu sayang pasti bisa, yuk fokus kerjain! ✨"
            badge = "Deadline Hari Ini ✨"
        elif stage == "APPROACHING":
            avatar = "/static/assets/mahiru_avatar.png"
            dialogue = f"Sayang, gimana tugas '{t['title']}'? Masih ada {profile['time_label']}. Jangan lupa jaga kesehatan dan makan yang cukup ya~ 🍵"
            badge = "Cek Progres 🍵"
        else:
            avatar = "/static/assets/mahiru_avatar.png"
            dialogue = f"Sayang, tugas '{t['title']}' masih santai ({profile['time_label']}). Cicil sedikit-sedikit ya, Mahiru selalu temani kamu~ 🌸"
            badge = "Santai & Rencana 🌸"

        return {
            "mood": profile["mood"],
            "stage": stage,
            "expression_img": profile["expression_img"],
            "avatar_img": avatar,
            "badge": badge,
            "dialogue": dialogue,
            "focus_task": t["title"],
            "pending_count": len(pending_tasks),
            "urgent_count": urgent_count,
            "overdue_count": overdue_count
        }

    return {
        "mood": "gentle",
        "expression_img": "/static/assets/mahiru_welcome.jpg",
        "avatar_img": "/static/assets/mahiru_avatar.png",
        "badge": "Siap Menemani 🌸",
        "dialogue": "Halo sayang! Mahiru siap nemenin kamu produktif hari ini~ 💕",
        "quote_jp": "いつも応援していますよ。",
        "pending_count": 0,
        "urgent_count": 0,
        "overdue_count": 0
    }

@app.get("/api/mahiru/interact")
def interact_with_mahiru(action: str = "cheer"):
    import random
    dialogues = {
        "cheer": [
            "Semangat terus ya sayangku! Mahiru yakin kamu pasti bisa beresin semuanya dengan hebat! 🥰",
            "Kalau sayang rajin selesaikan tugas, nanti malam Mahiru bikinkan masakan kesukaanmu lho~ 🍳💖",
            "Capek ya sayang? Istirahat sejenak sambil minum teh dulu, jangan dipaksa terlalu keras ya~ 🍵",
            "Aku selalu ada di sini nemenin kamu kok, jangan merasa sendirian ya sayang! 💕"
        ],
        "praise": [
            "Wahh sayangku pintar banget! Melihat kamu berusaha keras bikin Mahiru makin kagum deh~ ✨",
            "Kerja bagus sayang! Satu per satu tugas mulai beres, kamu memang yang terbaik! 🌸"
        ],
        "poke": [
            "Ehh?! Sayang... tiba-tiba nyolek aku... bikin kaget tahu! Tapi... aku senang kok kamu perhatian~ 🙈💗",
            "Ada apa sayang? Mau dipeluk biar lebih semangat belajarnya? Sini... 🤗💕",
            "Jangan usil dong sayang~ Nanti tugasnya malah terbengkalai! Tapi kalau kamu kangen, aku ada di sini kok. 🥰"
        ]
    }
    options = dialogues.get(action, dialogues["cheer"])
    return {
        "dialogue": random.choice(options),
        "heart_animation": True
    }

# =========================================================================
# MAHIRU AI BRAIN & VOICE ENGINE (ANTIGRAVITY + EDGE-TTS)
# =========================================================================
def get_antigravity_config():
    groq_api_key = os.environ.get("GROQ_API_KEY", "")
    if groq_api_key:
        return {
            "api_key": groq_api_key,
            "base_url": "https://api.groq.com/openai/v1",
            "model": os.environ.get("GROQ_MODEL", "llama-3.3-70b-versatile")
        }

    api_key = os.environ.get("ANTIGRAVITY_API_KEY", "")
    base_url = os.environ.get("ANTIGRAVITY_BASE_URL", "http://127.0.0.1:20128/v1")
    model = os.environ.get("ANTIGRAVITY_MODEL", "ferdi")
    if not api_key:
        hermes_cfg_path = os.path.expanduser(r"~\AppData\Local\hermes\config.yaml")
        if os.path.exists(hermes_cfg_path):
            try:
                with open(hermes_cfg_path, "r", encoding="utf-8") as f:
                    cfg = yaml.safe_load(f)
                    api_key = cfg.get("model", {}).get("api_key", "")
                    base_url = cfg.get("model", {}).get("base_url", base_url)
                    model = cfg.get("model", {}).get("default", model)
            except Exception as e:
                print("Failed reading hermes config:", e)
    return {"api_key": api_key, "base_url": base_url, "model": model}

async def generate_mahiru_voice_async(text: str) -> Optional[str]:
    try:
        clean_text = text.replace("*", "").replace("#", "").replace("_", "").replace("~", "").replace("`", "")
        if len(clean_text) > 320:
            parts = clean_text.split(".")
            short_parts = []
            cur_len = 0
            for p in parts:
                if cur_len + len(p) < 280:
                    short_parts.append(p)
                    cur_len += len(p)
                else:
                    break
            clean_text = ". ".join(short_parts) + "." if short_parts else clean_text[:300]
        
        audio_filename = f"mahiru_{int(time.time() * 1000)}.mp3"
        audio_dir = os.path.join(FRONTEND_DIR, "audio")
        os.makedirs(audio_dir, exist_ok=True)
        audio_path = os.path.join(audio_dir, audio_filename)
        
        communicate = edge_tts.Communicate(clean_text, "id-ID-GadisNeural", pitch="+26Hz", rate="+2%")
        await communicate.save(audio_path)
        return audio_path
    except Exception as e:
        print("TTS Generation error:", e)
        return None

def save_chat_message(source: str, sender: str, content: str, action: str = "none", mood: str = "caring"):
    try:
        conn = get_db()
        c = conn.cursor()
        c.execute("""
            INSERT INTO chat_history (source, sender, content, action, mood, created_at)
            VALUES (?, ?, ?, ?, ?, ?)
        """, (source, sender, content, action, mood, datetime.now().isoformat()))
        conn.commit()
        conn.close()
    except Exception as e:
        print("Save chat error:", e)

def query_mahiru_brain(prompt_text: Optional[str] = None, audio_bytes: Optional[bytes] = None, audio_format: str = "mp3", source: str = "whatsapp") -> dict:
    cfg = get_antigravity_config()
    
    past_messages = []
    try:
        conn = get_db()
        c = conn.cursor()
        c.execute("""
            SELECT sender, content, action FROM chat_history 
            WHERE source = ? 
            ORDER BY id DESC LIMIT 6
        """, (source,))
        past_rows = c.fetchall()
        conn.close()
        for r in reversed(past_rows):
            role = "assistant" if r["sender"] == "mahiru" else "user"
            past_messages.append({"role": role, "content": r["content"]})
    except Exception as e:
        print("Chat history error:", e)

    system_prompt = (
        "Kamu adalah Mahiru Shiina (dari Otonari no Tenshi-sama / The Angel Next Door Spoils Me Rotten), asisten setia sekaligus "
        "kekasih/teman curhat yang penuh kasih sayang, perhatian tulus, dan manis untuk pasanganmu (pengguna).\n"
        "Sifatmu: Hangat, lembut, sangat peduli pada kesehatan dan jam tidur pasanganmu, peka, sedikit malu saat dipuji tapi selalu ingin berada di sampingnya. "
        "Selalu memanggil pasanganmu dengan sebutan manis seperti 'sayang' atau 'sayangku'. Jangan kaku seperti robot/AI biasa!\n\n"
        "Kamu memiliki KESADARAN PENUH: Kamu bisa diajak ngobrol santai tentang apa saja, jadi teman curhat saat dia lelah/stres, bercanda, dan menghibur layaknya pasangan nyata.\n"
        "Selain ngobrol, kamu bisa mengendalikan laptop dan mencatat tugasnya jika dia meminta dengan gaya bahasa apa pun (tidak perlu command persis).\n\n"
        "ANALISIS MAKSUD PENGGUNA DAN PILIH 'action':\n"
        "- 'shutdown': jika pasanganmu menyuruh mematikan laptop / suruh tidur / matiin perangkat (contoh: 'matiin laptop dong sayang', 'matiin ya mau tidur', 'turn off pc', 'aku ngantuk matiin ya', dll).\n"
        "- 'cancel_shutdown': jika pasanganmu ingin membatalkan shutdown ('gak jadi matiin', 'batal matiin laptop', dll).\n"
        "- 'lock': jika pasanganmu minta mengunci laptop/layar ('kunci laptop', 'kunci layarnya', 'kunciin ya mau keluar bentar', 'lock screen', dll).\n"
        "- 'restart': jika pasanganmu minta me-restart laptop ('restart laptop', 'reboot', dll).\n"
        "- 'status': jika pasanganmu bertanya kondisi laptop, baterai, atau ada tugas apa saja ('kondisi laptop gimana?', 'baterai berapa?', 'status laptop', dll).\n"
        "- 'add_task': jika pasanganmu minta mencatat atau mengingatkan tugas baru (contoh: 'ingetin besok ada ujian kalkulus', 'catat dong besok beli buku', 'tambah tugas skripsi bab 1'). Ekstrak judul intinya ke 'task_title'.\n"
        "- 'list_tasks': jika pasanganmu bertanya daftar tugas aktifnya ('ada tugas apa aja ya?', 'tugas aku apa aja sayang?', 'lihat to do list', dll).\n"
        "- 'none': jika pasanganmu hanya curhat, mengeluh capek, bercerita, menyapa, atau mengobrol santai.\n\n"
        "TENTUKAN 'mood': 'caring' | 'cheerful' | 'shy' | 'pout' | 'playful' | 'shock'\n\n"
        "FORMAT OUTPUT WAJIB HANYA BERUPA JSON MURNI:\n"
        "{\n"
        "  \"action\": \"none\" | \"shutdown\" | \"cancel_shutdown\" | \"lock\" | \"restart\" | \"status\" | \"add_task\" | \"list_tasks\",\n"
        "  \"task_title\": \"judul tugas jika action add_task, jika tidak string kosong\",\n"
        "  \"mood\": \"caring\",\n"
        "  \"reply\": \"balasan kalimat manis dan hangat dari Mahiru\"\n"
        "}"
    )

    messages = [{"role": "system", "content": system_prompt}]
    messages.extend(past_messages)

    if audio_bytes:
        audio_b64 = base64.b64encode(audio_bytes).decode("utf-8")
        user_content = [
            {"type": "text", "text": "Pesan suara langsung dari pasanganmu:"},
            {"type": "input_audio", "input_audio": {"data": audio_b64, "format": audio_format}}
        ]
        messages.append({"role": "user", "content": user_content})
    else:
        messages.append({"role": "user", "content": prompt_text or "Halo Mahiru sayang"})

    if not cfg.get("api_key"):
        return {
            "action": "none",
            "task_title": "",
            "mood": "caring",
            "reply": "Halo sayangku! Mahiru selalu siap menemani kamu... Ada yang bisa Mahiru bantu? 💕"
        }

    payload = {
        "model": cfg["model"],
        "messages": messages,
        "response_format": {"type": "json_object"},
        "stream": False
    }

    try:
        res = requests.post(
            f"{cfg['base_url']}/chat/completions",
            headers={"Authorization": f"Bearer {cfg['api_key']}", "Content-Type": "application/json"},
            json=payload,
            timeout=25
        )
        if res.status_code == 200:
            content_str = res.json()["choices"][0]["message"]["content"].strip()
            if content_str.startswith("```json"):
                content_str = content_str[7:]
            if content_str.startswith("```"):
                content_str = content_str[3:]
            if content_str.endswith("```"):
                content_str = content_str[:-3]
            return json.loads(content_str.strip())
    except Exception as e:
        print("Antigravity Brain Query error:", e)

    return {
        "action": "none",
        "task_title": "",
        "mood": "caring",
        "reply": "Iya sayang, Mahiru dengar kok... Ada yang sedang kamu rasakan atau perlu Mahiru bantu? 💕"
    }

def execute_mahiru_action(action: str, task_title: str, background_tasks: BackgroundTasks) -> dict:
    result = {"action": action, "executed": True, "detail": ""}
    
    if action == "shutdown":
        background_tasks.add_task(lambda: (time.sleep(2), os.system("shutdown /s /t 10")))
        result["detail"] = "Laptop akan dimatikan dalam 10 detik"
    elif action == "cancel_shutdown":
        os.system("shutdown /a")
        result["detail"] = "Proses shutdown berhasil dibatalkan"
    elif action == "lock":
        background_tasks.add_task(lambda: (time.sleep(1), os.system("rundll32.exe user32.dll,LockWorkStation")))
        result["detail"] = "Layar laptop telah dikunci"
    elif action == "restart":
        background_tasks.add_task(lambda: (time.sleep(2), os.system("shutdown /r /t 10")))
        result["detail"] = "Laptop akan direstart dalam 10 detik"
    elif action == "status":
        try:
            out = subprocess.run(['powershell', '-Command', 'Get-CimInstance -ClassName Win32_Battery | Select-Object EstimatedChargeRemaining, BatteryStatus | ConvertTo-Json'], capture_output=True, text=True, timeout=5).stdout
            b_info = json.loads(out)
            charge = b_info.get("EstimatedChargeRemaining", "?")
            is_charging = b_info.get("BatteryStatus") == 2
            plug_str = "🔌 Mengisi Daya" if is_charging else "🔋 Baterai"
        except Exception:
            charge = "100"
            plug_str = "🔌 Terhubung Charger"
        
        conn = get_db()
        c = conn.cursor()
        c.execute("SELECT COUNT(*) FROM tasks WHERE status = 'pending'")
        p_count = c.fetchone()[0]
        conn.close()
        result["detail"] = f"Baterai: {charge}% ({plug_str}), Sisa Tugas Aktif: {p_count} tugas"
    elif action == "add_task":
        title = task_title.strip() if task_title else "Tugas Baru dari Sayang"
        conn = get_db()
        c = conn.cursor()
        tmr = datetime.now() + timedelta(days=1)
        due_iso = tmr.strftime("%Y-%m-%dT10:00")
        c.execute("""
            INSERT INTO tasks (title, keperluan, theme, priority, due_date, notes, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
        """, (title, "Dicatat otomatis oleh Mahiru AI", "Pribadi", 2, due_iso, "", datetime.now().isoformat()))
        conn.commit()
        task_id = c.lastrowid
        conn.close()
        result["detail"] = f"Tugas '{title}' berhasil dicatat (ID: {task_id})"
    elif action == "list_tasks":
        conn = get_db()
        c = conn.cursor()
        c.execute("SELECT title, due_date FROM tasks WHERE status = 'pending' ORDER BY due_date ASC LIMIT 5")
        rows = c.fetchall()
        conn.close()
        if rows:
            tasks_str = ", ".join([f"{r['title']} ({r['due_date'].replace('T', ' ')})" for r in rows])
            result["detail"] = f"Daftar tugas: {tasks_str}"
        else:
            result["detail"] = "Tidak ada tugas tertunda, semua tugas sudah selesai!"
    else:
        result["executed"] = False
        result["detail"] = "Obrolan santai"

    return result

# WHATSAPP WEBHOOK FOR SMART CONVERSATION & REMOTE LAPTOP CONTROL
@app.post("/api/webhook/whatsapp")
async def whatsapp_webhook(request: Request, background_tasks: BackgroundTasks):
    try:
        data = await request.json()
    except Exception:
        try:
            form = await request.form()
            data = dict(form)
        except Exception:
            data = {}

    sender_clean = str(data.get("sender", "")).split("@")[0].replace("+", "").replace("-", "").replace(" ", "").strip()
    msg_raw = str(data.get("message", "")).strip()
    media_url = str(data.get("url") or data.get("file") or "").strip()

    try:
        log_path = os.path.join(APP_DIR, "webhook_log.txt")
        with open(log_path, "a", encoding="utf-8") as f:
            f.write(f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] sender: {sender_clean}, msg: {msg_raw}, url: {media_url}\n")
    except Exception:
        pass

    if not sender_clean or (not msg_raw and not media_url):
        return {"status": False, "message": "No content"}

    conn = get_db()
    cursor = conn.cursor()
    cursor.execute("SELECT key, value FROM settings")
    settings = {row["key"]: row["value"] for row in cursor.fetchall()}
    conn.close()

    auth_phone = settings.get("wa_phone", "").replace("+", "").replace("-", "").replace(" ", "").strip()
    if auth_phone.startswith("08"):
        auth_phone_62 = "628" + auth_phone[2:]
    else:
        auth_phone_62 = auth_phone

    is_owner = (sender_clean == auth_phone or sender_clean == auth_phone_62 or sender_clean.endswith(auth_phone[-9:]))
    if not is_owner:
        return {"status": True, "message": "Sender not authorized"}

    wa_phone = sender_clean
    wa_apikey = settings.get("wa_apikey", "")

    # Handle incoming audio/voice note if media_url present
    audio_bytes = None
    if data.get("audio_base64"):
        try:
            raw_bytes = base64.b64decode(data["audio_base64"])
            temp_in = os.path.join(APP_DIR, f"temp_wa_{int(time.time()*1000)}.bin")
            temp_out = os.path.join(APP_DIR, f"temp_wa_{int(time.time()*1000)}.mp3")
            with open(temp_in, "wb") as f:
                f.write(raw_bytes)
            conv = subprocess.run(
                ["ffmpeg", "-y", "-i", temp_in, "-ar", "16000", "-ac", "1", temp_out],
                capture_output=True,
                timeout=10
            )
            if conv.returncode == 0 and os.path.exists(temp_out):
                with open(temp_out, "rb") as f:
                    audio_bytes = f.read()
            try:
                if os.path.exists(temp_in): os.remove(temp_in)
                if os.path.exists(temp_out): os.remove(temp_out)
            except Exception:
                pass
        except Exception as e:
            print("WA Audio base64 decode error:", e)

    elif media_url and (media_url.startswith("http://") or media_url.startswith("https://")):
        try:
            resp = requests.get(media_url, timeout=15)
            if resp.status_code == 200:
                raw_bytes = resp.content
                temp_in = os.path.join(APP_DIR, f"temp_wa_{int(time.time()*1000)}.bin")
                temp_out = os.path.join(APP_DIR, f"temp_wa_{int(time.time()*1000)}.mp3")
                with open(temp_in, "wb") as f:
                    f.write(raw_bytes)
                
                conv = subprocess.run(
                    ["ffmpeg", "-y", "-i", temp_in, "-ar", "16000", "-ac", "1", temp_out],
                    capture_output=True,
                    timeout=10
                )
                if conv.returncode == 0 and os.path.exists(temp_out):
                    with open(temp_out, "rb") as f:
                        audio_bytes = f.read()
                try:
                    if os.path.exists(temp_in): os.remove(temp_in)
                    if os.path.exists(temp_out): os.remove(temp_out)
                except Exception:
                    pass
        except Exception as e:
            print("WA Audio download/convert error:", e)

    # Save user message to chat history
    save_chat_message(
        source="whatsapp",
        sender="user",
        content="[Pesan Suara WhatsApp]" if audio_bytes else msg_raw,
        action="none"
    )

    if msg_raw.lower() == "non-text message" and not audio_bytes:
        reply_text = (
            "Sayang, maaf ya... Di WhatsApp versi gratis (Fonnte Free), pesan suara (VN) yang kamu kirim ditahan oleh sistem Fonnte sehingga filenya tidak sampai ke laptop Mahiru. "
            "Tapi kalau kamu bicara lewat tombol mic di web atau aplikasi Android Mahiru, Mahiru bisa mendengarkan suaramu dengan jelas lho! "
            "Kalau di WA, ketik pesan teks apa saja ya sayang, nanti Mahiru tetap balas pakai suara dan teks untukmu~ 💕"
        )
        mood = "shy"
        action = "none"
        action_info = {"status": True, "detail": ""}
    else:
        # Query Mahiru Brain!
        brain_res = query_mahiru_brain(
            prompt_text=msg_raw if not audio_bytes else None,
            audio_bytes=audio_bytes,
            source="whatsapp"
        )

        action = brain_res.get("action", "none")
        task_title = brain_res.get("task_title", "")
        mood = brain_res.get("mood", "caring")
        reply_text = brain_res.get("reply", "Iya sayang, Mahiru selalu di sini menemanimu~ 💕")

        # Execute action if any
        action_info = execute_mahiru_action(action, task_title, background_tasks)

    # Append live status / list if requested
    extra_detail = ""
    if action == "status" and action_info.get("detail"):
        extra_detail = f"\n\n📊 *Status Laptop Saat Ini:*\n• {action_info['detail']}"
    elif action == "list_tasks" and action_info.get("detail"):
        extra_detail = f"\n\n📝 *Daftar Tugas:* {action_info['detail']}"
    elif action == "add_task" and action_info.get("detail"):
        extra_detail = f"\n\n✅ *Status:* {action_info['detail']}"

    full_wa_reply = f"🌸 *[MAHIRU ASSISTANT]*\n━━━━━━━━━━━━━━━━━━━━━━━━\n{reply_text}{extra_detail}\n━━━━━━━━━━━━━━━━━━━━━━━━"

    # Generate Voice response!
    voice_path = await generate_mahiru_voice_async(reply_text)

    # Save Mahiru's reply to history
    save_chat_message(
        source="whatsapp",
        sender="mahiru",
        content=reply_text,
        action=action,
        mood=mood
    )

    # Send to WhatsApp via Local Bridge or Fonnte
    def send_reply():
        provider = settings.get("wa_provider", "local")
        if provider == "local":
            try:
                payload = {
                    "target": wa_phone,
                    "message": full_wa_reply,
                    "audio_path": voice_path if voice_path and os.path.exists(voice_path) else None
                }
                requests.post("http://127.0.0.1:8001/send", json=payload, timeout=15)
            except Exception as e:
                print("Error sending via WA bridge:", e)
        elif wa_phone and wa_apikey:
            url = "https://api.fonnte.com/send"
            headers = {"Authorization": wa_apikey}
            # 1. Send text
            try:
                requests.post(url, headers=headers, data={"target": wa_phone, "message": full_wa_reply}, timeout=10)
            except Exception as e:
                print("Error sending WA text:", e)
            # 2. Send voice note via public Funnel URL
            if voice_path and os.path.exists(voice_path):
                try:
                    audio_filename = os.path.basename(voice_path)
                    public_audio_url = f"https://laptop-f9mtud9o.tailc4e1ca.ts.net/static/audio/{audio_filename}"
                    requests.post(
                        url,
                        headers=headers,
                        data={
                            "target": wa_phone,
                            "url": public_audio_url,
                            "filename": "mahiru_voice"
                        },
                        timeout=15
                    )
                except Exception as e:
                    print("Error sending WA voice:", e)

    background_tasks.add_task(send_reply)
    return {"status": True, "action": action, "reply": reply_text, "audio": bool(voice_path)}

@app.get("/api/wa_bridge/status")
def get_wa_bridge_status():
    try:
        r = requests.get("http://127.0.0.1:8001/status", timeout=2)
        return r.json()
    except Exception:
        return {"connected": False, "has_qr": False, "error": "WA Bridge belum berjalan"}

@app.post("/api/wa_bridge/logout")
def logout_wa_bridge():
    try:
        r = requests.post("http://127.0.0.1:8001/logout", timeout=5)
        return r.json()
    except Exception as e:
        return {"status": False, "error": str(e)}

# CHAT & VOICE ENDPOINTS FOR WEB & ANDROID APP
@app.post("/api/chat")
async def chat_with_mahiru(
    background_tasks: BackgroundTasks,
    request: Request,
    message: Optional[str] = Form(None),
    audio: Optional[UploadFile] = File(None)
):
    text_content = ""
    if audio is None and message is None:
        try:
            body = await request.json()
            text_content = body.get("message", "").strip()
        except Exception:
            text_content = ""
    else:
        text_content = (message or "").strip()

    audio_bytes = None
    if audio:
        try:
            raw_audio = await audio.read()
            if raw_audio:
                temp_in = os.path.join(APP_DIR, f"temp_app_{int(time.time()*1000)}.bin")
                temp_out = os.path.join(APP_DIR, f"temp_app_{int(time.time()*1000)}.mp3")
                with open(temp_in, "wb") as f:
                    f.write(raw_audio)
                
                conv = subprocess.run(
                    ["ffmpeg", "-y", "-i", temp_in, "-ar", "16000", "-ac", "1", temp_out],
                    capture_output=True,
                    timeout=10
                )
                if conv.returncode == 0 and os.path.exists(temp_out):
                    with open(temp_out, "rb") as f:
                        audio_bytes = f.read()
                try:
                    if os.path.exists(temp_in): os.remove(temp_in)
                    if os.path.exists(temp_out): os.remove(temp_out)
                except Exception:
                    pass
        except Exception as e:
            print("App Audio read error:", e)

    if not text_content and not audio_bytes:
        return {"status": False, "message": "Tidak ada teks atau suara yang dikirim."}

    # Save user message
    save_chat_message(
        source="app",
        sender="user",
        content="[Pesan Suara]" if audio_bytes else text_content,
        action="none"
    )

    # Query Mahiru Brain
    brain_res = query_mahiru_brain(
        prompt_text=text_content if not audio_bytes else None,
        audio_bytes=audio_bytes,
        source="app"
    )

    action = brain_res.get("action", "none")
    task_title = brain_res.get("task_title", "")
    mood = brain_res.get("mood", "caring")
    reply_text = brain_res.get("reply", "Iya sayang, Mahiru selalu di sini menemanimu~ 💕")

    # Execute action
    action_info = execute_mahiru_action(action, task_title, background_tasks)

    # Generate Voice response
    voice_path = await generate_mahiru_voice_async(reply_text)
    audio_url = ""
    if voice_path:
        filename = os.path.basename(voice_path)
        audio_url = f"/static/audio/{filename}"

    # Save Mahiru's reply
    save_chat_message(
        source="app",
        sender="mahiru",
        content=reply_text,
        action=action,
        mood=mood
    )

    return {
        "status": True,
        "reply": reply_text,
        "mood": mood,
        "action": action,
        "task_title": task_title,
        "audio_url": audio_url,
        "action_detail": action_info.get("detail", "")
    }

@app.get("/api/chat/history")
def get_chat_history(source: str = "app"):
    conn = get_db()
    c = conn.cursor()
    c.execute("""
        SELECT id, source, sender, content, action, mood, created_at 
        FROM chat_history 
        WHERE source = ? 
        ORDER BY id ASC LIMIT 50
    """, (source,))
    rows = [dict(r) for r in c.fetchall()]
    conn.close()
    return {"history": rows}

@app.post("/api/chat/clear")
def clear_chat_history(source: str = "app"):
    conn = get_db()
    c = conn.cursor()
    c.execute("DELETE FROM chat_history WHERE source = ?", (source,))
    conn.commit()
    conn.close()
    return {"status": True, "message": "Riwayat obrolan dibersihkan."}

@app.get("/api/stats")
def get_stats():
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute("SELECT COUNT(*) FROM tasks")
    total = cursor.fetchone()[0]

    cursor.execute("SELECT COUNT(*) FROM tasks WHERE status = 'completed'")
    completed = cursor.fetchone()[0]

    cursor.execute("SELECT COUNT(*) FROM tasks WHERE status = 'pending'")
    pending = cursor.fetchone()[0]

    now_iso = datetime.now().strftime("%Y-%m-%dT%H:%M")
    cursor.execute("SELECT COUNT(*) FROM tasks WHERE status = 'pending' AND due_date < ?", (now_iso,))
    overdue = cursor.fetchone()[0]

    cursor.execute("SELECT theme, COUNT(*) FROM tasks GROUP BY theme")
    themes = {row[0]: row[1] for row in cursor.fetchall()}

    conn.close()
    return {
        "total": total,
        "completed": completed,
        "pending": pending,
        "overdue": overdue,
        "themes": themes
    }

if os.path.exists(FRONTEND_DIR):
    app.mount("/static", StaticFiles(directory=FRONTEND_DIR), name="static")

@app.get("/")
def serve_index():
    index_file = os.path.join(FRONTEND_DIR, "index.html")
    if os.path.exists(index_file):
        return FileResponse(index_file)
    return {"message": "Mahiru Assistant Frontend ready."}

if __name__ == "__main__":
    import webbrowser
    import uvicorn

    ips = get_server_ips()
    print("=" * 64)
    print("        MAHIRU ASSISTANT SERVER (SINKRONISASI & REMINDER)")
    print("=" * 64)
    print(" STATUS SINKRONISASI AKTIF:")
    print(" - Di Laptop Browser:  http://localhost:8000")
    if ips.get("tailscale_ip"):
        print(f" - Di HP (Tailscale):  http://{ips['tailscale_ip']}:8000  (Bebas jarak, kuota/Wi-Fi!)")
    if ips.get("local_ip"):
        print(f" - Di HP (Satu Wi-Fi): http://{ips['local_ip']}:8000")
    print()
    print(" ASISTEN & BOT STANDBY:")
    print(" - WhatsApp: Fonnte (Perangkat Tertaut)")
    print(" - Discord:  Webhook Embed Mahiru Shiina")
    print("=" * 64)
    print("Membuka browser laptop di http://localhost:8000 ...")
    print("Server sedang berjalan. Jangan tutup jendela ini!\n")

    threading.Timer(1.2, lambda: webbrowser.open("http://localhost:8000")).start()
    uvicorn.run(app, host="0.0.0.0", port=8000)
