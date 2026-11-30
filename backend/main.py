import os
import sys

# Redirect stdout/stderr if running via pythonw.exe without a console
LOG_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "backend.log")
if sys.stdout is None:
    try:
        sys.stdout = open(LOG_FILE, "a", encoding="utf-8")
    except Exception:
        pass
if sys.stderr is None:
    try:
        sys.stderr = open(LOG_FILE, "a", encoding="utf-8")
    except Exception:
        pass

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
import re
import urllib.parse
from datetime import datetime, timedelta
from typing import Optional, List
import ctypes
from fastapi import FastAPI, HTTPException, BackgroundTasks, Request, Form, File, UploadFile, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from pydantic import BaseModel

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
APP_DIR = os.path.dirname(BASE_DIR)
DB_PATH = os.path.join(APP_DIR, "todo_app.db")
FRONTEND_DIR = os.path.join(APP_DIR, "frontend")
STATIC_DIR = FRONTEND_DIR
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

    cursor.execute("""
    CREATE TABLE IF NOT EXISTS contacts (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT NOT NULL,
        phone TEXT NOT NULL UNIQUE,
        jid TEXT,
        notes TEXT,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    )
    """)

    default_settings = {
        "discord_webhook_url": "",
        "wa_phone": "081286799319",
        "wa_apikey": "",
        "wa_provider": "local",
        "wa_custom_url": "",
        "reminder_interval_mins": "30",
        "remind_before_mins": "15"
    }
    for k, v in default_settings.items():
        cursor.execute("INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)", (k, v))

    # Auto-sync WhatsApp_Contacts.json jika ada
    contacts_json_path = os.path.expanduser(r"~\Downloads\WhatsApp_Contacts.json")
    if os.path.exists(contacts_json_path):
        try:
            with open(contacts_json_path, "r", encoding="utf-8") as f:
                cdata = json.load(f)
            now_iso = datetime.now().isoformat()
            for item in cdata:
                saved = (item.get("Saved Name") or "").strip()
                public = (item.get("Public Name") or "").strip()
                name = saved or public
                formatted = item.get("Formatted Phone") or ""
                phone_raw = item.get("Phone Number") or ""
                phone_clean = re.sub(r"[^0-9]", "", formatted or phone_raw)
                if phone_clean.startswith("08"):
                    phone_clean = "628" + phone_clean[2:]
                elif phone_clean.startswith("8"):
                    phone_clean = "628" + phone_clean[1:]
                if name and phone_clean and len(phone_clean) >= 9:
                    jid = f"{phone_clean}@s.whatsapp.net"
                    cursor.execute("""
                        INSERT INTO contacts (name, phone, jid, notes, created_at, updated_at)
                        VALUES (?, ?, ?, 'Imported from WhatsApp_Contacts.json', ?, ?)
                        ON CONFLICT(phone) DO UPDATE SET
                            name = excluded.name,
                            jid = excluded.jid,
                            updated_at = excluded.updated_at
                    """, (name, phone_clean, jid, now_iso, now_iso))
        except Exception as e:
            print("[Init DB] Error syncing WhatsApp_Contacts.json:", e)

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
    auto_send_clipboard_to_wa: Optional[str] = None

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
def send_whatsapp_notification(phone: str, apikey: str = "", task: dict = None, profile: Optional[dict] = None, provider: str = "local", custom_url: str = "", is_test: bool = False):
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
            f"🌸 *[MAHIRU REMINDER — {task.get('title')}]*\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"{profile['headline']}\n\n"
            f"📌 *Tugas:* {task.get('title')}\n"
            f"🎯 *Keperluan:* {task.get('keperluan') or '-'}\n"
            f"🏷️ *Tema:* {task.get('theme') or '-'} | ⚡ *Prioritas:* {p_label}\n"
            f"⏰ *Batas Waktu:* {due_formatted}\n"
            f"⏳ *Status Sisa Waktu:* {profile['time_label']}\n"
            f"📝 *Catatan:* {task.get('notes') or '-'}\n\n"
            f"💌 *Pesan dari Mahiru:*\n"
            f"\"{profile['recommendation']}\"\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"✨ _Buka aplikasi Mahiru di HP/Laptop untuk centang selesai ya Ferdinand-kun!_"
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

    # Selalu gunakan Local WA Bridge (Baileys Port 8001)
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
            wa_provider = settings.get("wa_provider", "local")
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

try:
    from catholic_verse_dispatcher import start_catholic_dispatcher
    start_catholic_dispatcher()
except Exception as _ce:
    print(f"[Catholic Verse Dispatcher Startup Warning]: {_ce}")

def is_service_listening(port: int) -> bool:
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s.settimeout(0.5)
        res = s.connect_ex(('127.0.0.1', port))
        s.close()
        return res == 0
    except Exception:
        return False

def ensure_services_running():
    import shutil
    time.sleep(2)
    # 1. Pastikan WA Bridge aktif di port 8001
    if not is_service_listening(8001):
        bridge_dir = os.path.join(APP_DIR, "wa_bridge")
        server_js = os.path.join(bridge_dir, "server.js")
        if os.path.exists(server_js):
            try:
                node_bin = shutil.which("node")
                if not node_bin:
                    for cand in (r"C:\Program Files\nodejs\node.exe",
                                 r"C:\Program Files (x86)\nodejs\node.exe"):
                        if os.path.exists(cand):
                            node_bin = cand
                            break
                if node_bin:
                    print("[Mahiru] Memulai WhatsApp Web Bridge lokal di port 8001...")
                    blog = os.path.join(bridge_dir, "wa_bridge_autostart.log")
                    bf = open(blog, "a", encoding="utf-8")
                    kwargs = dict(cwd=bridge_dir, stdout=bf, stderr=bf)
                    if os.name == "nt":
                        kwargs["creationflags"] = 0x00000008 | 0x00000200  # DETACHED + NEW_PROCESS_GROUP
                        kwargs.pop("cwd", None)
                        kwargs["cwd"] = bridge_dir
                    subprocess.Popen([node_bin, "server.js"], **kwargs)
                else:
                    print("[Mahiru] node.exe tidak ketemu, WA bridge tidak bisa autostart.")
            except Exception as e:
                print("[Mahiru] Gagal memulai WA bridge:", e)
        else:
            print("[Mahiru] server.js tidak ada, skip WA bridge autostart.")

    # 2. Pastikan Laptop Agent (RVC GPU & Remote) aktif di port 8002
    if not is_service_listening(8002):
        agent_dir = os.path.join(APP_DIR, "laptop_agent")
        agent_py = os.path.join(agent_dir, "agent_server.py")
        rvc_python = os.path.join(APP_DIR, "rvc_env", "Scripts", "pythonw.exe")
        if not os.path.exists(rvc_python):
            rvc_python = os.path.join(APP_DIR, "rvc_env", "Scripts", "python.exe")
        if os.path.exists(agent_py) and os.path.exists(rvc_python):
            try:
                print("[Mahiru] Memulai Laptop Agent RVC GPU di port 8002...")
                alog = os.path.join(agent_dir, "agent_autostart.log")
                af = open(alog, "a", encoding="utf-8")
                env = dict(os.environ)
                env.pop("PYTHONPATH", None)
                kwargs = dict(cwd=agent_dir, stdout=af, stderr=af, env=env)
                if os.name == "nt":
                    kwargs["creationflags"] = 0x00000008 | 0x00000200
                subprocess.Popen([rvc_python, "agent_server.py"], **kwargs)
            except Exception as e:
                print("[Mahiru] Gagal memulai Laptop Agent:", e)
        else:
            print("[Mahiru] agent_server.py / rvc python tidak ada, skip agent autostart.")

services_thread = threading.Thread(target=ensure_services_running, daemon=True)
services_thread.start()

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

    data = task_data.model_dump(exclude_unset=True) if hasattr(task_data, "model_dump") else task_data.dict(exclude_unset=True)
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
    wa_provider = settings.get("wa_provider", "local")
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
    data = settings_data.model_dump(exclude_unset=True) if hasattr(settings_data, "model_dump") else settings_data.dict(exclude_unset=True)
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
    wa_provider = settings.get("wa_provider", "local")
    custom_url = settings.get("wa_custom_url", "")

    if not phone:
        raise HTTPException(status_code=400, detail="Nomor WhatsApp belum diisi!")

    ok, msg = send_whatsapp_notification(phone, apikey, {}, provider="local", custom_url=custom_url, is_test=True)
    if not ok:
        raise HTTPException(status_code=400, detail=msg)
    return {"success": True, "message": msg}

@app.get("/api/fonnte/device")
def get_fonnte_device_status():
    return {"status": False, "device_status": "disabled", "reason": "Fonnte telah dinonaktifkan. Gunakan WA Bridge Baileys lokal."}

@app.get("/api/fonnte/qr")
def get_fonnte_qr_code():
    return {"status": False, "reason": "Fonnte telah dinonaktifkan. Gunakan WA Bridge Baileys lokal."}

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

INTERACT_DIALOGUES = {
    "cheer": [
        {
            "dialogue": "Semangat terus ya Ferdinand-kun! Mahiru yakin kamu pasti bisa beresin semuanya dengan hebat! 🥰",
            "japanese_voice": "フェルディナンド君、こんにちは。今日も一緒に頑張ろうね。",
            "audio_url": "/static/audio/interact/cheer_1.mp3",
            "mood": "cheerful"
        },
        {
            "dialogue": "Halo Ferdinand-kun! Senang sekali bisa menyapamu, jangan lupa tersenyum ya~ 🌸",
            "japanese_voice": "フェルディナンド君、いつも見守っているからね、無理しないでね。",
            "audio_url": "/static/audio/interact/cheer_2.mp3",
            "mood": "gentle"
        }
    ],
    "pout": [
        {
            "dialogue": "Mou, Ferdinand-kun baka! Jangan sibuk sendiri terus dong... perhatiin Mahiru juga! 🥺",
            "japanese_voice": "もう、フェルディナンド君のバカ。私のことも、少しは気にしてよ。",
            "audio_url": "/static/audio/interact/pout_1.mp3",
            "mood": "baka"
        },
        {
            "dialogue": "Ferdinand-kun cuek banget... Mahiru ngambek nih kalau ditinggal lama-lama! 😤",
            "japanese_voice": "フェルディナンド君、私のこと放っておくなんて、意地悪なんだから。",
            "audio_url": "/static/audio/interact/pout_2.mp3",
            "mood": "baka"
        }
    ],
    "praise": [
        {
            "dialogue": "Wahh Ferdinand-kun hebat banget! Melihat kamu berusaha keras bikin Mahiru makin kagum dan bangga~ ✨",
            "japanese_voice": "フェルディナンド君、本当にすごいよ。一生懸命な姿、とっても素敵だよ。",
            "audio_url": "/static/audio/interact/praise_1.mp3",
            "mood": "cheerful"
        },
        {
            "dialogue": "Kerja bagus Ferdinand-kun! Kamu memang yang terbaik, Mahiru selalu bangga padamu! 🌸",
            "japanese_voice": "さすがフェルディナンド君。私、ずっと応援してるからね。",
            "audio_url": "/static/audio/interact/praise_2.mp3",
            "mood": "gentle"
        }
    ],
    "tea": [
        {
            "dialogue": "Ini teh hangat spesial untuk Ferdinand-kun... diminum selagi hangat ya, biar pikiranmu tenang dan rileks~ 🍵💕",
            "japanese_voice": "フェルディナンド君、お疲れ様。あったかいお茶、淹れておいたよ。",
            "audio_url": "/static/audio/interact/tea_1.mp3",
            "mood": "gentle"
        },
        {
            "dialogue": "Istirahat sejenak yuk Ferdinand-kun, aku sudah siapkan teh manis kesukaanmu lho~ ☕💖",
            "japanese_voice": "少し休憩しよう。温かいお茶飲んで、リフレッシュしてね。",
            "audio_url": "/static/audio/interact/tea_2.mp3",
            "mood": "gentle"
        }
    ],
    "poke": [
        {
            "dialogue": "Ehh?! Ferdinand-kun... tiba-tiba nyolek aku... bikin kaget tahu! Tapi... aku senang kok kamu perhatian~ 🙈💗",
            "japanese_voice": "えっ、フェルディナンド君、急にくすぐらないでよ。びっくりするじゃない。",
            "audio_url": "/static/audio/interact/pout_1.mp3",
            "mood": "baka"
        }
    ]
}

@app.get("/api/mahiru/interact")
def interact_with_mahiru(action: str = "cheer"):
    import random
    items = INTERACT_DIALOGUES.get(action, INTERACT_DIALOGUES.get("cheer"))
    chosen = random.choice(items)
    return {
        "dialogue": chosen["dialogue"],
        "japanese_voice": chosen["japanese_voice"],
        "audio_url": chosen["audio_url"],
        "mood": chosen["mood"],
        "heart_animation": True
    }

@app.get("/download/apk")
@app.get("/api/download/apk")
@app.get("/download/mahiru")
@app.get("/MahiruAssistant.apk")
@app.get("/Mahiru_Assistant_v1.3.apk")
def download_apk():
    apk_path = os.path.join(APP_DIR, "apk", "MahiruAssistant.apk")
    if not os.path.exists(apk_path):
        apk_path = os.path.join(FRONTEND_DIR, "MahiruAssistant.apk")
    if not os.path.exists(apk_path):
        apk_path = os.path.join(FRONTEND_DIR, "Mahiru_Assistant_v1.3.apk")
    if os.path.exists(apk_path):
        return FileResponse(apk_path, media_type="application/vnd.android.package-archive", filename="MahiruAssistant.apk")
    raise HTTPException(status_code=404, detail="File APK belum tersedia.")

@app.get("/download/taskflow")
@app.get("/api/download/taskflow")
@app.get("/Mahiru_TaskFlow_Native.apk")
def download_taskflow_apk():
    apk_path = os.path.join(APP_DIR, "apk", "Mahiru_TaskFlow_Native.apk")
    if not os.path.exists(apk_path):
        apk_path = os.path.join(FRONTEND_DIR, "Mahiru_TaskFlow_Native.apk")
    if os.path.exists(apk_path):
        return FileResponse(apk_path, media_type="application/vnd.android.package-archive", filename="Mahiru_TaskFlow_Native.apk")
    raise HTTPException(status_code=404, detail="File APK Mahiru TaskFlow belum tersedia.")

@app.get("/download/finsmart")
@app.get("/api/download/finsmart")
def download_finsmart_apk():
    apk_path = "C:/Users/User/Documents/Projects/Finsmart/Finsmart-Native-v1.0.0.apk"
    if os.path.exists(apk_path):
        return FileResponse(apk_path, media_type="application/vnd.android.package-archive", filename="Finsmart-Native-v1.0.0.apk")
    raise HTTPException(status_code=404, detail="File APK FinSmart belum tersedia.")

@app.get("/download/alkitab")
@app.get("/api/download/alkitab")
@app.get("/CatholicBible.apk")
def download_catholic_bible_apk():
    apk_path = os.path.join(APP_DIR, "apk", "CatholicBible.apk")
    if not os.path.exists(apk_path):
        apk_path = os.path.join(FRONTEND_DIR, "CatholicBible.apk")
    if os.path.exists(apk_path):
        return FileResponse(apk_path, media_type="application/vnd.android.package-archive", filename="CatholicBible.apk")
    raise HTTPException(status_code=404, detail="File APK Alkitab Katolik belum tersedia.")

def clean_catholic_ai_slop(text: str) -> str:
    if not text:
        return ""
    cleaned = re.sub(r"\*\*|\*", "", text)
    cleaned = cleaned.replace("—", ", ").replace("–", "-")
    cleaned = re.sub(r"(?m)^#{1,6}\s*", "", cleaned)
    cleaned = re.sub(r"(?<=\s)/|/(?=\s)", " atau ", cleaned)
    return cleaned.strip()

@app.post("/api/catholic-ai")
async def handle_catholic_ai_query(request: Request):
    """Jalur proxy AI Teologi Katolik untuk aplikasi Alkitab Android melalui 9Router lokal laptop."""
    try:
        body = await request.json()
        messages = body.get("messages", [])
        if not messages:
            prompt = body.get("prompt", "")
            if prompt:
                messages = [{"role": "user", "content": prompt}]
            else:
                return {"status": False, "message": "Pesan kosong."}

        has_system = any(m.get("role") == "system" for m in messages)
        if not has_system:
            messages.insert(0, {
                "role": "system",
                "content": (
                    "Kamu adalah seorang Romo atau Frater Pembimbing Rohani Katolik yang bijaksana, hangat, kebapaan, bersahabat, "
                    "dan setia seutuhnya kepada Magisterium Gereja Katolik Roma, Tradisi Suci, Kitab Suci Katolik 73 Kitab "
                    "(termasuk 7 Deuterokanonika), serta Katekismus Gereja Katolik (KGK).\n\n"
                    "Prinsip Menjawab:\n"
                    "1. Jawaban Default: Jelas, padat, lugas, mudah dipahami umat, tidak bertele-tele. Langsung ke inti ajaran Katolik dengan nada pastoral yang ramah.\n"
                    "2. Adaptif terhadap Permintaan Umat:\n"
                    "   - Jika umat meminta penjelasan lebih rinci, mendalam, atau teologis: Berikan ulasan kaya dengan kutipan Kitab Suci dan nomor KGK yang presisi.\n"
                    "   - Jika umat meminta 'singkatin', 'ringkas', atau 'poin intinya saja': Rangkum penjelasan sebelumnya secara singkat, padat, dan to the point tanpa basa-basi panjang.\n"
                    "3. Ingat selalu konteks dan percakapan sebelumnya di sesi ini.\n"
                    "4. JANGAN gunakan formatting markdown AI berantakan seperti tanda bintang ganda (**) atau tanda pagar (###).\n"
                    "5. Jangan pernah memotong kalimat di tengah jalan. Selesaikan seluruh jawaban hingga tuntas."
                )
            })

        answer = call_ferdi_chat(
            messages=messages,
            max_tokens=4096,
            temperature=0.4,
            timeout=45
        )
        if answer:
            clean_ans = clean_catholic_ai_slop(answer)
            return {"status": True, "answer": clean_ans, "choices": [{"message": {"content": clean_ans}}]}
        return {"status": False, "message": "Tidak dapat memperoleh respon dari AI."}
    except Exception as e:
        return {"status": False, "error": str(e)}

@app.post("/v1/chat/completions")
async def handle_v1_chat_completions(request: Request):
    """Standard OpenAI-compatible endpoint for Catholic AI that routes to 9Router ferdi."""
    try:
        body = await request.json()
        messages = body.get("messages", [])
        if not messages:
            return JSONResponse(status_code=400, content={"error": {"message": "Messages array cannot be empty."}})

        has_system = any(m.get("role") == "system" for m in messages)
        if not has_system:
            messages.insert(0, {
                "role": "system",
                "content": (
                    "Kamu adalah seorang Romo atau Frater Pembimbing Rohani Katolik yang bijaksana, hangat, kebapaan, bersahabat, "
                    "dan setia seutuhnya kepada Magisterium Gereja Katolik Roma, Tradisi Suci, Kitab Suci Katolik 73 Kitab "
                    "(termasuk 7 Deuterokanonika), serta Katekismus Gereja Katolik (KGK).\n\n"
                    "Prinsip Menjawab:\n"
                    "1. Jawaban Default: Jelas, padat, lugas, mudah dipahami umat, tidak bertele-tele. Langsung ke inti ajaran Katolik dengan nada pastoral yang ramah.\n"
                    "2. Adaptif terhadap Permintaan Umat:\n"
                    "   - Jika umat meminta penjelasan lebih rinci, mendalam, atau teologis: Berikan ulasan kaya dengan kutipan Kitab Suci dan nomor KGK yang presisi.\n"
                    "   - Jika umat meminta 'singkatin', 'ringkas', atau 'poin intinya saja': Rangkum penjelasan sebelumnya secara singkat, padat, dan to the point tanpa basa-basi panjang.\n"
                    "3. Ingat selalu konteks dan percakapan sebelumnya di sesi ini.\n"
                    "4. JANGAN gunakan formatting markdown AI berantakan seperti tanda bintang ganda (**) atau tanda pagar (###).\n"
                    "5. Jangan pernah memotong kalimat di tengah jalan. Selesaikan seluruh jawaban hingga tuntas."
                )
            })

        answer = call_ferdi_chat(
            messages=messages,
            max_tokens=4096,
            temperature=0.4,
            timeout=45
        )
        if not answer:
            return JSONResponse(status_code=502, content={"error": {"message": "AI backend did not respond."}})

        clean_ans = clean_catholic_ai_slop(answer)
        now_ts = int(time.time())
        return {
            "id": f"chatcmpl-catholic-{now_ts}",
            "object": "chat.completion",
            "created": now_ts,
            "model": body.get("model", "ferdi"),
            "choices": [{
                "index": 0,
                "message": {
                    "role": "assistant",
                    "content": clean_ans
                },
                "finish_reason": "stop"
            }]
        }
    except Exception as e:
        return JSONResponse(status_code=500, content={"error": {"message": str(e)}})

# =========================================================================
# CONTACTS DATABASE ENDPOINTS (BUKU TELEPON MAHIRU)
# =========================================================================
@app.get("/api/contacts")
def get_contacts():
    conn = get_db()
    c = conn.cursor()
    c.execute("SELECT id, name, phone, jid, notes FROM contacts ORDER BY name ASC")
    rows = [dict(r) for r in c.fetchall()]
    conn.close()
    return {"status": True, "count": len(rows), "contacts": rows}

@app.post("/api/contacts/sync")
def sync_contacts(payload: dict):
    contacts_list = payload.get("contacts", [])
    if not contacts_list:
        return {"status": True, "inserted": 0}
    conn = get_db()
    c = conn.cursor()
    inserted = 0
    now_iso = datetime.now().isoformat()
    for item in contacts_list:
        name = (item.get("name") or item.get("notify") or "").strip()
        phone = (item.get("phone") or "").replace("+", "").replace("-", "").replace(" ", "").strip()
        jid = item.get("id") or item.get("jid") or (f"{phone}@s.whatsapp.net" if phone else "")
        if not phone or not name:
            continue
        try:
            c.execute("""
                INSERT INTO contacts (name, phone, jid, notes, created_at, updated_at)
                VALUES (?, ?, ?, '', ?, ?)
                ON CONFLICT(phone) DO UPDATE SET
                    name = excluded.name,
                    jid = excluded.jid,
                    updated_at = excluded.updated_at
            """, (name, phone, jid, now_iso, now_iso))
            inserted += 1
        except Exception:
            pass
    conn.commit()
    conn.close()
    return {"status": True, "processed": inserted}

@app.post("/api/contacts/add")
def add_contact_manual(payload: dict):
    name = (payload.get("name") or "").strip()
    phone = (payload.get("phone") or "").replace("+", "").replace("-", "").replace(" ", "").strip()
    if phone.startswith("08"):
        phone = "628" + phone[2:]
    if not name or not phone:
        raise HTTPException(status_code=400, detail="Nama dan nomor telepon wajib diisi!")
    jid = f"{phone}@s.whatsapp.net"
    now_iso = datetime.now().isoformat()
    conn = get_db()
    c = conn.cursor()
    c.execute("""
        INSERT INTO contacts (name, phone, jid, notes, created_at, updated_at)
        VALUES (?, ?, ?, ?, ?, ?)
        ON CONFLICT(phone) DO UPDATE SET
            name = excluded.name,
            jid = excluded.jid,
            updated_at = excluded.updated_at
    """, (name, phone, jid, payload.get("notes", ""), now_iso, now_iso))
    conn.commit()
    conn.close()
    return {"status": True, "message": f"Kontak {name} ({phone}) berhasil disimpan!"}

def resolve_contact_number(target_name_or_num: str):
    """Mencocokkan nama kontak atau nomor HP ke database kontak Mahiru secara cerdas, toleran panggilan (kak, bang, dll), dan mendeteksi ambiguitas."""
    if not target_name_or_num:
        return None
    target = target_name_or_num.strip()
    target_clean = re.sub(r'^(?:(?:ke|sama|pada|untuk)\s+)*(?:(?:si|kak|bang|mas|mbak|om|tante|pak|bu|bro|teman|adek|dek)\s+)*', '', target, flags=re.I).strip().rstrip('.,!?')
    target_lower = target_clean.lower()
    
    # Common alias map
    ALIAS_MAP = {
        'mathew': 'mathew',
        'matthew': 'mathew',
        'basayev': 'basayev',
        'pretty': 'pretty',
        'ferdi': 'ferdinand',
    }
    target_lookup = ALIAS_MAP.get(target_lower, target_lower)
    
    # 1. Jika sudah berupa nomor HP
    clean_num = re.sub(r"[^0-9]", "", target_clean)
    if len(clean_num) >= 9 and (target_clean.startswith("08") or target_clean.startswith("62") or target_clean.startswith("+62")):
        if clean_num.startswith("08"):
            clean_num = "628" + clean_num[2:]
        return (clean_num, target_name_or_num)
    
    conn = get_db()
    c = conn.cursor()
    c.execute("SELECT name, phone, jid, notes FROM contacts")
    rows = c.fetchall()
    conn.close()
    
    # Filter baris yang valid (bukan LID, phone minimal 9 digit)
    valid_rows = []
    seen_phones = set()
    for r in rows:
        ph = re.sub(r"[^0-9]", "", str(r["phone"]))
        jid = str(r["jid"] or "").strip()
        if "@lid" in jid or len(ph) < 9:
            continue
        if ph.startswith("08"):
            ph = "628" + ph[2:]
        elif ph.startswith("8"):
            ph = "628" + ph[1:]
        if ph in seen_phones:
            continue
        seen_phones.add(ph)
        valid_rows.append({"name": r["name"].strip(), "phone": ph, "notes": r["notes"]})
    
    # 2. Exact Match (case-insensitive)
    exact_matches = [r for r in valid_rows if r["name"].lower() == target_lower or r["name"].lower() == target_lookup]
    if len(exact_matches) == 1:
        return (exact_matches[0]["phone"], exact_matches[0]["name"])
    elif len(exact_matches) > 1:
        return ("AMBIGUOUS", exact_matches)
        
    # 3. Token / Word Match (seluruh kata pencarian ada di dalam nama kontak)
    # Contoh: 'pretty' ada di 'Pretty Debora T', 'mathew' ada di 'Mathew'
    token_matches = []
    target_tokens = set(re.findall(r"\w+", target_lookup))
    for r in valid_rows:
        r_tokens = set(re.findall(r"\w+", r["name"].lower()))
        if target_tokens.issubset(r_tokens):
            token_matches.append(r)
            
    if len(token_matches) == 1:
        return (token_matches[0]["phone"], token_matches[0]["name"])
    elif len(token_matches) > 1:
        if len(set(m["phone"] for m in token_matches)) == 1:
            return (token_matches[0]["phone"], token_matches[0]["name"])
        return ("AMBIGUOUS", token_matches)
        
    # 4. Substring Match (jika target >= 3 karakter)
    if len(target_lower) >= 3:
        sub_matches = [r for r in valid_rows if target_lower in r["name"].lower() or target_lookup in r["name"].lower()]
        if len(sub_matches) == 1:
            return (sub_matches[0]["phone"], sub_matches[0]["name"])
        elif len(sub_matches) > 1:
            if len(set(m["phone"] for m in sub_matches)) == 1:
                return (sub_matches[0]["phone"], sub_matches[0]["name"])
            return ("AMBIGUOUS", sub_matches)
            
    return None

# =========================================================================
# MAHIRU AI BRAIN & VOICE ENGINE (ANTIGRAVITY + EDGE-TTS)
# =========================================================================
def get_antigravity_config():
    """Konfigurasi TUNGGAL: 9Router lokal (combo 'ferdi' = oc/muse-spark-1.3-contributor-free).
    PERBAIKAN PERMANEN: Groq dibuang total — Groq API key user 403/invalid dan
    tidak dibutuhkan. Semua chat/translate/voice memakai ferdi via 9Router.
    Catatan terukur: ferdi WAJIB max_tokens >= 2000, kalau kecil ia mengembalikan
    content kosong dengan finish_reason='in_progress' (sudah direpro 27 Sep 2026)."""
    api_key = os.environ.get("ANTIGRAVITY_API_KEY", "")
    base_url = os.environ.get("ANTIGRAVITY_BASE_URL", "http://127.0.0.1:20128/v1")
    model = os.environ.get("ANTIGRAVITY_MODEL", "ferdi")

    if not api_key:
        candidate_paths = [
            os.path.expanduser(r"~/.9router/db/data.sqlite"),
            os.path.expanduser(r"~\AppData\Roaming\9router\db\data.sqlite")
        ]
        for p in candidate_paths:
            if os.path.exists(p):
                try:
                    c = sqlite3.connect(p)
                    row = c.cursor().execute("SELECT key FROM apiKeys LIMIT 1").fetchone()
                    if row and row[0]:
                        api_key = row[0]
                    c.close()
                    if api_key:
                        break
                except Exception:
                    pass

    if not api_key:
        hermes_cfg_path = os.path.expanduser(r"~\AppData\Local\hermes\config.yaml")
        if os.path.exists(hermes_cfg_path):
            try:
                with open(hermes_cfg_path, "r", encoding="utf-8") as f:
                    cfg = yaml.safe_load(f)
                    api_key = cfg.get("model", {}).get("api_key", "") or api_key
                    base_url = cfg.get("model", {}).get("base_url", base_url) or base_url
                    # model default tetap 'ferdi' kecuali env eksplisit menimpa
                    if os.environ.get("ANTIGRAVITY_MODEL"):
                        model = os.environ.get("ANTIGRAVITY_MODEL")
                    elif cfg.get("model", {}).get("default"):
                        model = cfg["model"]["default"] or model
            except Exception:
                pass

    return {"api_key": api_key or "", "base_url": base_url, "model": model or "ferdi"}


def _extract_chat_completion_content(res) -> str:
    """Ekstraksi konten jawaban dari response 9Router baik format JSON biasa maupun text/event-stream (SSE chunked stream)."""
    raw_text = res.text.strip() if hasattr(res, "text") else ""
    content_type = res.headers.get("content-type", "") if hasattr(res, "headers") else ""

    # 1. Jika stream Server-Sent Events (text/event-stream atau dimulai dengan data:)
    if "text/event-stream" in content_type or raw_text.startswith("data:"):
        full_content = ""
        for line in raw_text.split("\n"):
            line = line.strip()
            if line.startswith("data:") and not line.endswith("[DONE]"):
                json_str = line[5:].strip()
                if json_str:
                    try:
                        chunk = json.loads(json_str)
                        choices = chunk.get("choices") or []
                        if choices:
                            delta = choices[0].get("delta") or {}
                            if "content" in delta and delta["content"]:
                                full_content += delta["content"]
                            msg = choices[0].get("message") or {}
                            if "content" in msg and msg["content"]:
                                full_content += msg["content"]
                    except Exception:
                        pass
        return full_content.strip()

    # 2. Response JSON standar OpenAI
    try:
        data = res.json()
        choices = data.get("choices") or []
        if choices:
            msg = choices[0].get("message") or {}
            content = msg.get("content") or ""
            if not content and "delta" in choices[0]:
                content = choices[0]["delta"].get("content") or ""
            return content.strip()
    except Exception:
        # 3. Fallback regex jika formatting json rusak sebagian
        match = re.search(r'"content"\s*:\s*"((?:\\.|[^"\\])*)"', raw_text)
        if match:
            try:
                return json.loads(f'"{match.group(1)}"')
            except Exception:
                return match.group(1)
    return ""


def call_ferdi_chat(messages, max_tokens: int = 2500, temperature: float = 0.5,
                    timeout: int = 45, response_format_json: bool = False,
                    reasoning_effort: Optional[str] = None) -> Optional[str]:
    """Pintu chat AI 9Router: mendukung streaming SSE dan fallback model otomatis.
    Mengembalikan content string, atau None bila gagal. Tidak pernah melempar."""
    cfg = get_antigravity_config()
    if not cfg.get("api_key"):
        print("[ferdi] Tanpa API key — 9Router tidak bisa dipanggil.")
        return None

    primary_model = cfg.get("model") or "ferdi"
    candidate_models = [primary_model]
    for backup in ("ag/gemini-3-flash", "ag/gemini-3.8-flash", "ag/claude-sonnet-4-6"):
        if backup not in candidate_models:
            candidate_models.append(backup)

    for m in candidate_models:
        payload = {
            "model": m,
            "messages": messages,
            "max_tokens": max_tokens,
            "temperature": temperature,
            "stream": False,
        }
        if response_format_json and "claude" not in m:
            payload["response_format"] = {"type": "json_object"}
        if reasoning_effort in ("low", "medium", "high"):
            payload["reasoning"] = {"effort": reasoning_effort}
            payload["reasoning_effort"] = reasoning_effort

        try:
            res = requests.post(
                f"{cfg['base_url']}/chat/completions",
                headers={"Authorization": f"Bearer {cfg['api_key']}", "Content-Type": "application/json"},
                json=payload,
                timeout=timeout,
            )
            if res.status_code == 200:
                content = _extract_chat_completion_content(res)
                if content:
                    return content.strip()
                print(f"[ferdi] Model {m} status 200 namun content kosong.")
            else:
                print(f"[ferdi] Model {m} HTTP {res.status_code}: {res.text[:120]}")
        except Exception as e:
            print(f"[ferdi] Model {m} error: {e}")

    return None

# =========================================================================
# STT: LOCAL FASTER-WHISPER BASE (Akurasi Tinggi Bahasa Indonesia & Nama Mahiru)
# Menggunakan model 'base' lokal yang sudah ada di HuggingFace hub cache.
# =========================================================================
WHISPER_MODEL_PATH = r"C:\Users\User\.cache\huggingface\hub\models--Systran--faster-whisper-base\snapshots\ebe41f70d5b6dfa9166e2c581c45c9c0cfc57b66"
_whisper_model = None

def get_whisper_model():
    global _whisper_model
    if _whisper_model is None and os.path.exists(WHISPER_MODEL_PATH):
        try:
            from faster_whisper import WhisperModel
            _whisper_model = WhisperModel(WHISPER_MODEL_PATH, device="cpu", compute_type="int8")
            print("[Whisper STT] Model faster-whisper base siap digunakan (Akurasi Tinggi)!")
        except Exception as e:
            print("[Whisper Init Error]:", e)
    return _whisper_model

def transcribe_audio_groq(audio_input, filename="audio.wav") -> str:
    """Menggunakan Groq Whisper Large v3 Turbo untuk transkripsi fonem akurat & ultra-rendah latensi (~200-400ms)."""
    try:
        conn = get_db()
        cursor = conn.cursor()
        cursor.execute("SELECT value FROM settings WHERE key='groq_api_key'")
        row = cursor.fetchone()
        conn.close()
        groq_key = (row["value"] if row else "") or os.environ.get("GROQ_API_KEY", "")
        if not groq_key:
            return ""

        url = "https://api.groq.com/openai/v1/audio/transcriptions"
        headers = {"Authorization": f"Bearer {groq_key}"}

        file_to_send = None
        should_close = False
        import io
        if isinstance(audio_input, (bytes, bytearray)):
            file_to_send = io.BytesIO(audio_input)
        elif isinstance(audio_input, str) and os.path.exists(audio_input):
            file_to_send = open(audio_input, "rb")
            should_close = True
        else:
            return ""

        try:
            files = {"file": (filename, file_to_send, "audio/wav")}
            data = {
                "model": "whisper-large-v3-turbo",
                "language": "id",
                "temperature": 0.0,
                "prompt": "Percakapan sehari-hari Ferdinand dan asisten Mahiru Shiina. Kata kunci: setel, setelin, putar, mazmur katolik, lagu, musik, YouTube, WhatsApp, matikan, tolong, tugas, kiss bye, alarm."
            }
            res = requests.post(url, headers=headers, files=files, data=data, timeout=8)
            if res.status_code == 200:
                result_json = res.json()
                text = (result_json.get("text") or "").strip()
                hallucinations = ["terima kasih", "subtitle by", "amara.org", "discord", "transcribed by", "watching", "you", "thanks for watching", "terima kasih telah menonton"]
                if text.lower() in hallucinations or len(text) < 2:
                    return ""
                print(f"[Groq Whisper Turbo] Transkripsi ({len(text)} chars): \"{text}\"")
                return text
            else:
                print(f"[Groq STT] Error {res.status_code}: {res.text}")
                return ""
        finally:
            if should_close and file_to_send:
                try: file_to_send.close()
                except Exception: pass
    except Exception as e:
        print("[Groq STT Exception]:", e)
        return ""

def transcribe_audio_file(audio_path: str) -> str:
    if not os.path.exists(audio_path):
        return ""
    # 1. Prioritas Utama: Groq Whisper Large-v3-Turbo (809M parameter, ultra-akurat far-field)
    ext = os.path.splitext(audio_path)[1] or ".wav"
    groq_text = transcribe_audio_groq(audio_path, filename=f"voice{ext}")
    if groq_text:
        return groq_text

    # 2. Fallback: Faster-Whisper base CPU lokal jika Groq offline / limit habis
    model = get_whisper_model()
    if not model:
        return ""
    try:
        segments, _ = model.transcribe(audio_path, language="id", beam_size=2, condition_on_previous_text=False)
        text = " ".join([s.text.strip() for s in segments]).strip()
        hallucinations = ["terima kasih", "subtitle by", "amara.org", "discord", "transcribed by", "watching", "you", "thanks for watching", "terima kasih telah menonton"]
        if text.lower() in hallucinations or len(text) < 2:
            return ""
        return text
    except Exception as e:
        print("[Whisper Transcribe Error]:", e)
        return ""

def transcribe_audio_bytes(audio_bytes: bytes) -> str:
    if not audio_bytes:
        return ""
    # 1. Prioritas Utama: Groq Whisper langsung dari memory buffer
    groq_text = transcribe_audio_groq(audio_bytes, filename="voice_ptt.ogg")
    if groq_text:
        return groq_text

    # 2. Fallback konversi ffmpeg + faster-whisper lokal jika Groq offline
    import tempfile
    temp_dir = tempfile.gettempdir()
    now_ts = int(time.time() * 1000)
    raw_temp = os.path.join(temp_dir, f"raw_audio_{now_ts}.bin")
    temp_wav = os.path.join(temp_dir, f"stt_{now_ts}.wav")
    try:
        with open(raw_temp, "wb") as f:
            f.write(audio_bytes)
        subprocess.run(
            ["ffmpeg", "-y", "-i", raw_temp, "-ar", "16000", "-ac", "1", temp_wav],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=8
        )
        if os.path.exists(raw_temp):
            try: os.remove(raw_temp)
            except Exception: pass
        if os.path.exists(temp_wav):
            text = transcribe_audio_file(temp_wav)
            try: os.remove(temp_wav)
            except Exception: pass
            return text
    except Exception as e:
        print("[Transcribe Bytes Error]:", e)
    return ""

LAPTOP_BASE_URLS = [
    "http://127.0.0.1:8002",
    os.environ.get("LAPTOP_AGENT_URL", "http://100.89.31.33:8002"),
    "http://100.89.31.33:8002",
    "http://ferxan:8002",
    "http://ferxan.tailc4e1ca.ts.net:8002",
]

def check_laptop_agent() -> Optional[str]:
    # Check 127.0.0.1 immediately with ultra-low latency
    try:
        r = requests.get("http://127.0.0.1:8002/status", timeout=0.6)
        if r.status_code == 200:
            return "http://127.0.0.1:8002"
    except Exception:
        pass
    for url in LAPTOP_BASE_URLS[1:]:
        try:
            r = requests.get(f"{url}/status", timeout=1.0)
            if r.status_code == 200:
                return url
        except Exception:
            pass
    return None

phone_alarm_state = {
    "active": False,
    "started_at": 0,
    "expires_at": 0,
    "source": ""
}

# SMART VN LIMIT: mendukung kalimat panjang hingga 350 karakter (15-25 detik).
MAHIRU_VN_MAX_CHARS = 350

def cap_vn_text(text: str, limit: int = MAHIRU_VN_MAX_CHARS) -> str:
    t = (text or "").strip()
    if len(t) <= limit:
        return t
    cut = t[:limit]
    # HANYA potong pada akhir kalimat utuh (titik/tanda seru/baris baru), JANGAN PERNAH memotong pada koma (、)!
    for sep in ("。", "！", "!", "\n"):
        idx = cut.rfind(sep)
        if idx >= limit // 2:
            return cut[:idx + 1].strip()
    return cut.strip()

def generate_mahiru_voice_sync(text: str, mood: str = "gentle") -> Optional[str]:
    clean_text = cap_vn_text(text.replace("*", "").replace("#", "").replace("_", "").replace("~", "").replace("`", ""))
    if not clean_text:
        return None
    
    audio_filename = f"mahiru_{int(time.time() * 1000)}.mp3"
    audio_dir = os.path.join(FRONTEND_DIR, "audio")
    os.makedirs(audio_dir, exist_ok=True)
    audio_path = os.path.join(audio_dir, audio_filename)
    
    # 1. Jika Laptop Nyala & Agent RVC/OmniVoice Aktif, gunakan suara asli Mahiru GPU RTX 3050!
    active_laptop = check_laptop_agent()
    if active_laptop:
        try:
            r = requests.post(f"{active_laptop}/api/rvc_voice", json={"text": clean_text, "mood": mood}, timeout=35)
            if r.status_code == 200 and len(r.content) > 1000:
                with open(audio_path, "wb") as f:
                    f.write(r.content)
                return audio_path
        except Exception as e:
            print("Fallback to local Edge TTS (laptop voice error):", e)

    # 2. Fallback otomatis ke Edge-TTS SINGLE-PROFILE (mandiri tanpa laptop).
    # Satu identitas tetap (acuan ref 23.09/23.17): Nanami +10Hz/+0% (JP),
    # Gadis +14Hz/+2% (ID). Tanpa varian baka/crying/cheerful — emosi hanya
    # lewat kata-kata, bukan pitch/rate, agar tidak robot/chipmunk.
    try:
        has_jp = bool(re.search(r'[぀-ヿ㐀-䶿一-鿿]', clean_text))
        voice_model = "ja-JP-NanamiNeural" if has_jp else "id-ID-GadisNeural"
        voice_pitch = "+10Hz" if has_jp else "+14Hz"
        voice_rate = "+0%" if has_jp else "+2%"
        
        async def _run_edge():
            comm = edge_tts.Communicate(clean_text, voice_model, pitch=voice_pitch, rate=voice_rate)
            await comm.save(audio_path)
            
        try:
            asyncio.run(_run_edge())
        except RuntimeError:
            import threading
            def _th():
                try:
                    asyncio.run(_run_edge())
                except Exception:
                    pass
            th = threading.Thread(target=_th)
            th.start()
            th.join(timeout=15)

        if os.path.exists(audio_path) and os.path.getsize(audio_path) > 1000:
            return audio_path
    except Exception as e:
        print("TTS Generation error:", e)
    return None

async def generate_mahiru_voice_async(text: str, mood: str = "gentle") -> Optional[str]:
    return await asyncio.to_thread(generate_mahiru_voice_sync, text, mood)

def translate_message_to_mahiru_japanese(msg_text: str) -> str:
    """Mengubah pesan untuk teman/kontak menjadi ucapan bahasa Jepang anime khas Mahiru Shiina (CV: Manaka Iwami)."""
    if re.search(r'[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff]', msg_text):
        return msg_text.strip()

    translated = call_ferdi_chat(
        [{"role": "user", "content": (
            f"Kamu adalah Mahiru Shiina (dari Otonari no Tenshi-sama). Pasanganmu (Ferdinand) memintamu menyampaikan pesan kepada temannya.\n"
            f"Pesan dari Ferdinand: \"{msg_text}\"\n\n"
            f"Tugasmu: Ubah pesan tersebut menjadi 1 kalimat pendek bahasa Jepang murni (kanji/hiragana/katakana) yang diucapkan dengan karakter Mahiru Shiina (CV Manaka Iwami: sopan, manis, imut).\n"
            f"Contoh:\n"
            f"- 'besok jangan lupa ya' -> 'フェルディナンド君からだよ。明日は忘れないでね！'\n"
            f"- 'besok jadi gak bro' -> 'フェルディナンド君から、明日の予定は大丈夫かな？'\n"
            f"- 'halo apa kabar' -> 'こんにちは！フェルディナンド君からのメッセージだよ♪'\n\n"
            f"Format output HANYA kalimat bahasa Jepangnya saja (maksimal 25 karakter kanji/kana), tanpa tanda kutip, tanpa romaji, tanpa penjelasan."
        )}],
        max_tokens=2000, temperature=0.4, timeout=30)
    if translated:
        try:
            res_text = re.sub(r'```(?:json)?\s*', '', translated).replace('```', '').strip()
            res_text = res_text.strip('" \n\r\t')
            if res_text:
                return res_text
        except Exception as e:
            print("[Translate to JP Voice Error]:", e)

    return f"フェルディナンド君からのメッセージだよ。{msg_text}"


def analyze_wav_bytes(wav_bytes: bytes) -> dict:
    """Ekstraksi fitur akustik prosodi suara Ferdinand (RMS energy, zero-crossing rate, silence ratio) secara murni via stdlib wave."""
    if not wav_bytes:
        return {}
    try:
        import wave, struct, math, io
        with wave.open(io.BytesIO(wav_bytes), 'rb') as w:
            n_channels = w.getnchannels()
            sampwidth = w.getsampwidth()
            n_frames = w.getnframes()
            frames = w.readframes(n_frames)

        fmt = f"<{n_frames * n_channels}h" if sampwidth == 2 else f"<{n_frames * n_channels}b"
        samples = struct.unpack(fmt, frames)
        if n_channels == 2:
            samples = samples[::2]

        max_val = 32768.0 if sampwidth == 2 else 128.0
        norm_samples = [s / max_val for s in samples]
        if not norm_samples:
            return {}

        sum_sq = sum(s * s for s in norm_samples)
        rms = math.sqrt(sum_sq / len(norm_samples))
        zcr_count = sum(1 for i in range(1, len(norm_samples)) if (norm_samples[i] >= 0 and norm_samples[i-1] < 0) or (norm_samples[i] < 0 and norm_samples[i-1] >= 0))
        zcr = zcr_count / len(norm_samples)
        silence_count = sum(1 for s in norm_samples if abs(s) < 0.02)
        silence_ratio = silence_count / len(norm_samples)

        energy = "low" if rms < 0.04 else "high" if rms > 0.15 else "normal"
        pace = "slow" if silence_ratio > 0.40 else "fast" if silence_ratio < 0.20 else "normal"
        pitch = "low" if zcr < 0.05 else "high" if zcr > 0.13 else "normal"

        return {"rms": round(rms, 4), "energy": energy, "pace": pace, "pitch": pitch, "silence_ratio": round(silence_ratio, 2)}
    except Exception as e:
        print("[Acoustic Feature Extraction Note]:", e)
        return {}

def detect_advanced_mahiru_emotion(text: str = "", audio_features: dict = None, current_mood: str = None) -> str:
    """
    Sistem Deteksi Emosi Mahiru Shiina (Psikologis, Waktu Sirkadian, Akustik Vokal & Semantik).
    Hanya mengembalikan nama emosi vokal ('gentle' | 'cheerful' | 'baka' | 'crying')
    tanpa menimpa atau memaksakan template dialog statis.
    """
    now = datetime.now()
    hour = now.hour
    is_late_night = (hour >= 23 or hour < 5)
    t = (text or "").lower().strip()

    # 1. Prioritas Akustik Suara (Bila Ferdinand mengirim VN suara lemas/capek)
    if audio_features:
        energy = audio_features.get("energy", "normal")
        pitch = audio_features.get("pitch", "normal")
        if energy == "low" and pitch == "low":
            return "gentle"

    # 2. Waktu Sirkadian (Jam 23:00 - 05:00: Mode Tsundere Penjaga Kesehatan)
    if is_late_night and not any(w in t for w in ["selamat pagi", "subuh", "pagi mahiru"]):
        if any(w in t for w in ["belum tidur", "begadang", "melek", "kerja", "tugas", "susah tidur", "gabut", "masih bangun"]) or len(t) < 25:
            return "baka"

    # 3. Kelelahan Fisik, Mental, dan Burnout
    if any(w in t for w in ["capek", "lelah", "pusing", "penat", "pegel", "sakit", "lemas", "mata sepet", "stres", "stress", "ngantuk", "tumbang", "hancur", "berat"]):
        return "gentle"

    # 4. Usil, Ejekan Manis, dan Tsundere
    if any(w in t for w in ["baka", "bodoh", "jelek", "pesek", "bawel", "ngambek", "cemberut", "iseng", "godain", "gemas", "pacar", "istri", "cium"]):
        return "baka"

    # 5. Kesedihan & Curhat Pengguna -> Mode GENTLE (Malaikat Penenang)
    if any(w in t for w in ["sedih", "down", "terpuruk", "kecewa", "sendirian", "kesepian", "nangis", "patah hati", "hancur", "berat"]):
        return "gentle"

    # 6. Kerentanan Mahiru Sendiri (Mahiru Terisak / Takut Ditinggal) -> Mode CRYING
    if any(w in t for w in ["maaf", "jangan pergi", "jangan tinggalin", "maafin aku", "hiks"]):
        return "crying"

    # 7. Pencapaian, Sukses, Selesai Tugas & Kebahagiaan
    if any(w in t for w in ["selesai", "beres", "kelar", "sukses", "berhasil", "hore", "yeay", "asik", "rapi", "alhamdulillah", "dapet a", "lulus", "tuntas"]):
        return "cheerful"

    # Mood bawaan jika sudah valid
    if current_mood in ("baka", "crying", "cheerful", "gentle"):
        return current_mood
    elif current_mood in ("caring", "shy"):
        return "gentle"
    elif current_mood == "pout":
        return "baka"
    elif current_mood == "playful":
        return "cheerful"

    return "gentle"

def sanitize_japanese_tts_text(text: str) -> str:
    """Sanitasi teks menyeluruh untuk sintesis suara Mahiru jernih tanpa glitch,
    tanpa artefak nafas kasar / onset blip, dan mengubah istilah asing/Inggris ke katakana seiyuu alami (Wasei-eigo)."""
    if not text:
        return ""
    import html
    text = html.unescape(text)
    
    # Mapping istilah umum Latin/Inggris ke Katakana alami (Wasei-eigo & Anime Seiyuu standard)
    latin_to_kana = [
        (r"\bgood\s*morning\b", "グッドモーニング"),
        (r"\bgood\s*night\b", "おやすみなさい"),
        (r"\bthank\s*you\b", "サンキュー"),
        (r"\byou\s*are\s*welcome\b", "どういたしまして"),
        (r"\bi\s*love\s*you\b", "大好きですよ"),
        (r"\bhappy\b", "ハッピー"),
        (r"\blucky\b", "ラッキー"),
        (r"\bfight(?:ing)?\b", "ファイト"),
        (r"\bcheer\s*up\b", "元気をだして"),
        (r"\bsmile\b", "スマイル"),
        (r"\bpeace\b", "ピース"),
        (r"\bwelcome\b", "ウェルカム"),
        (r"\bhello\b", "ハロー"),
        (r"\bhi\b", "ハイ"),
        (r"\bbye(?:\s*bye)?\b", "バイバイ"),
        (r"\bsee\s*you\b", "またね"),
        (r"\bperfect\b", "パーフェクト"),
        (r"\bgreat\b", "グレイト"),
        (r"\bgood\b", "グッド"),
        (r"\bnice\b", "ナイス"),
        (r"\bok(?:ay)?\b", "オーケー"),
        (r"\byes\b", "イエス"),
        (r"\bno\b", "ノー"),
        (r"\bsorry\b", "ソーリー"),
        (r"\bplease\b", "プリーズ"),
        (r"\bready\b", "レディー"),
        (r"\bstart\b", "スタート"),
        (r"\bstop\b", "ストップ"),
        (r"\bpause\b", "ポーズ"),
        (r"\bplay\b", "プレイ"),
        (r"\bnext\b", "ネクスト"),
        (r"\bprev(?:ious)?\b", "前"),
        (r"\bfinish(?:ed)?|done|complete(?:d)?\b", "完了"),
        (r"\bclear\b", "クリア"),
        (r"\bcheck\b", "チェック"),
        (r"\bcancel\b", "キャンセル"),
        (r"\bdelete\b", "デリート"),
        (r"\bdownload(?:ed)?\b", "ダウンロード"),
        (r"\bupload(?:ed)?\b", "アップロード"),
        (r"\bupdate(?:d)?\b", "アップデート"),
        (r"\bsave(?:d)?\b", "セーブ"),
        (r"\bcopy|copied\b", "コピー"),
        (r"\bpaste\b", "ペースト"),
        (r"\bcut\b", "カット"),
        (r"\bselect\s*all\b", "全選択"),
        (r"\blogin\b", "ログイン"),
        (r"\blogout\b", "ログアウト"),
        (r"\bonline\b", "オンライン"),
        (r"\boffline\b", "オフライン"),
        (r"\btabs?\b", "タブ"),
        (r"\bstatus\b", "ステータス"),
        (r"\bactive\b", "アクティブ"),
        (r"\btasks?\b", "タスク"),
        (r"\btodo|to-do\b", "トゥードゥー"),
        (r"\breminders?\b", "リマインダー"),
        (r"\bdeadline\b", "締め切り"),
        (r"\bproject\b", "プロジェクト"),
        (r"\bhomework\b", "宿題"),
        (r"\bmeeting\b", "ミーティング"),
        (r"\bschedule\b", "スケジュール"),
        (r"\bcalendar\b", "カレンダー"),
        (r"\bmusic\b", "ミュージック"),
        (r"\bsongs?\b", "ソング"),
        (r"\bplaylist\b", "プレイリスト"),
        (r"\balbum\b", "アルバム"),
        (r"\bartist\b", "アーティスト"),
        (r"\bcover\b", "カバー"),
        (r"\blyrics?\b", "歌詞"),
        (r"\baudio\b", "音声"),
        (r"\bvoice(?:\s*note)?|vn\b", "ボイス"),
        (r"\bvideo\b", "動画"),
        (r"\bmovies?\b", "ムービー"),
        (r"\bphotos?|pictures?|images?\b", "写真"),
        (r"\bfiles?\b", "ファイル"),
        (r"\bfolders?\b", "フォルダー"),
        (r"\bdocuments?\b", "ドキュメント"),
        (r"\bdata\b", "データ"),
        (r"\btext\b", "テキスト"),
        (r"\bmessages?\b", "メッセージ"),
        (r"\bchat\b", "チャット"),
        (r"\bcall\b", "通話"),
        (r"\bemail|mail\b", "メール"),
        (r"\bnotifications?\b", "通知"),
        (r"\bsettings?\b", "設定"),
        (r"\boptions?\b", "オプション"),
        (r"\bmenu\b", "メニュー"),
        (r"\bhome\b", "ホーム"),
        (r"\bback\b", "戻る"),
        (r"\bsearch\b", "検索"),
        (r"\bfind\b", "見つける"),
        (r"\blink|urls?\b", "リンク"),
        (r"\bweb(?:site)?\b", "ウェブサイト"),
        (r"\binternet\b", "インターネット"),
        (r"\bwifi|wi-fi\b", "ワイファイ"),
        (r"\bbluetooth\b", "ブルートゥース"),
        (r"\bbattery\b", "バッテリー"),
        (r"\bcharge|charging\b", "充電"),
        (r"\bpower\b", "電源"),
        (r"\bvolume\b", "ボリューム"),
        (r"\bmute\b", "ミュート"),
        (r"\bspeakers?\b", "スピーカー"),
        (r"\bheadphones?|earphones?\b", "ヘッドホン"),
        (r"\bmicrophones?|mic\b", "マイク"),
        (r"\bcameras?|cctv\b", "カメラ"),
        (r"\bscreens?(?:hot)?\b", "画面"),
        (r"\bdisplay\b", "ディスプレイ"),
        (r"\bmonitor\b", "モニター"),
        (r"\bdesktop\b", "デスクトップ"),
        (r"\blaptop|notebook\b", "ノートパソコン"),
        (r"\bpc\b", "パソコン"),
        (r"\bcomputer\b", "コンピューター"),
        (r"\bwindows\b", "ウィンドウズ"),
        (r"\bandroid\b", "アンドロイド"),
        (r"\bios|iphone|ipad|macbook|mac\b", "アイフォン"),
        (r"\bsmartphones?|phones?|hp\b", "スマホ"),
        (r"\bdevice\b", "デバイス"),
        (r"\bsystem\b", "システム"),
        (r"\bmemory|ram\b", "メモリ"),
        (r"\bcpu\b", "シーピーユー"),
        (r"\bgpu\b", "ジーピーユー"),
        (r"\bdrive\b", "ドライブ"),
        (r"\bdisk|storage\b", "ストレージ"),
        (r"\bbrowser\b", "ブラウザ"),
        (r"\bchrome\b", "クローム"),
        (r"\bedge\b", "エッジ"),
        (r"\byoutube|yt\b", "ユーチューブ"),
        (r"\bspotify\b", "スポティファイ"),
        (r"\bwhatsapp|\bwa\b", "ワッツアップ"),
        (r"\btelegram\b", "テレグラム"),
        (r"\bdiscord\b", "ディスコード"),
        (r"\btwitter|x\b", "ツイッター"),
        (r"\binstagram|ig\b", "インスタグラム"),
        (r"\btiktok\b", "ティックトック"),
        (r"\bfacebook|fb\b", "フェイスブック"),
        (r"\bgoogle\b", "グーグル"),
        (r"\bgithub\b", "ギットハブ"),
        (r"\bchatgpt|gpt|openai\b", "ジーピーティー"),
        (r"\bclaude\b", "クロード"),
        (r"\bcanva\b", "キャンバ"),
        (r"\bword\b", "ワード"),
        (r"\bexcel\b", "エクセル"),
        (r"\bpowerpoint|ppt\b", "パワーポイント"),
        (r"\bvscode|code\b", "コード"),
        (r"\bterminal|cmd\b", "ターミナル"),
        (r"\b9router|9\s*router\b", "ナインルーター"),
        (r"\bhermes\b", "エルメス"),
        (r"\bferdinand[-\s]*kun|ferdinand|ferdi\b", "フェルディナンド君"),
        (r"\bmahiru\b", "真昼"),
        (r"\bshiina\b", "椎名"),
        (r"\bamane\b", "周君"),
        (r"\bone\s*piece\b", "ワンピース"),
        (r"\bmemories\b", "メモリーズ"),
        (r"\bsparkle\b", "スパークル"),
        (r"(\d+)\s*%", r"\1パーセント"),
        (r"\bp1\b", "優先度高"),
        (r"\bp2\b", "優先度中"),
        (r"\bp3\b", "優先度低"),
        (r"\bp4\b", "優先度なし"),
    ]
    for pat, rep in latin_to_kana:
        text = re.sub(pat, rep, text, flags=re.IGNORECASE)
        
    text = re.sub(r"(\d+)\s*m(?:in)?\s*(\d+)\s*s(?:ec)?", r"\1分\2秒", text, flags=re.IGNORECASE)
    text = re.sub(r"(\d+)\s*m(?:in)?", r"\1分", text, flags=re.IGNORECASE)
    text = re.sub(r"(\d+)\s*s(?:ec)?", r"\1秒", text, flags=re.IGNORECASE)
    text = re.sub(r"#(\d+)", r"第\1番", text)
    
    # Hapus markdown & simbol bracket
    text = text.replace("*", "").replace("#", "").replace("_", "").replace("~", "").replace("`", "")
    text = text.replace("『", "「").replace("』", "」")
    text = text.replace("【", "「").replace("】", "」")
    text = text.replace("《", "「").replace("》", "」")
    text = text.replace("（", "(").replace("）", ")")
    
    # Hapus semua emoji dan simbol aneh
    text = re.sub(r"[\U00010000-\U0010ffff]", "", text)
    text = re.sub(r"[\u2600-\u27bf\u2300-\u23ff\u2b50\u2b55\u3030\u303d\u200d\ufe0f]", "", text)
    text = re.sub(r"[✨🌸💖⚡🎶🎉👍★☆♪🎵🔥💎🎀💫🍀🌼💌👑🧸🛋️☕🍵🧁🍰🍬🍭🐾]", "", text)
    
    # Hapus sisa karakter alfabet Latin tunggal/tak terdaftar
    text = re.sub(r"[a-zA-Z]+", "", text)
    
    # Sanitasi nafas kasar, tanda seru/tanya melengking yang memicu lonjakan pitch atau speed runaway
    text = text.replace("？", "。").replace("?", "。").replace("！", "。").replace("!", "。")
    text = text.replace("うぅ", "、").replace("うう", "、")
    text = re.sub(r"^(?:うん|うぅ|うう|えっ|あっ|あの|よー|おー|よぉ|[えアあよヨーお][ーっッ]?)[、,\s]+", "", text)
    text = text.replace("どうしたの。何があったの。", "どうしたのですか、何があったのですか。")
    text = re.sub(r"……っ|…っ|っ(?=[。、\s]|$)", "。", text)
    text = re.sub(r"……+", "、", text)
    
    # Natural cadence smoothing: beri jeda koma jika kalimat terlalu panjang (>25 karakter tanpa koma/titik)
    parts = re.split(r"([。、\n])", text)
    smoothed = []
    for p in parts:
        if len(p) > 25:
            p = re.sub(r"(ですから|だから|けれども|ですが|ので|から|けど|とき|たら|なら|そして)(?=[^\s。、])", r"\1、", p)
        smoothed.append(p)
    text = "".join(smoothed)
    
    text = re.sub(r"[、,]{2,}", "、", text)
    text = re.sub(r"[。\.]{2,}", "。", text)
    return re.sub(r"\s+", " ", text).strip()

def ensure_mahiru_japanese_voice(reply_text: str, current_jp: str = "", mood: str = "gentle") -> str:
    """
    Memastikan suara Voice Note Jepang Mahiru merdu, alami, jernih tanpa glitch, dan 100% selaras dengan intonasi dialog anime (CV Manaka Iwami).
    Target durasi emas: 6-9 detik (sekitar 45-65 karakter kanji/kana), menyampaikan inti pesan secara hangat tanpa membaca dikte teknis manual.
    """
    # Jika current_jp sudah diberikan dan valid (sekitar 35-75 huruf), gunakan langsung!
    if current_jp and len(current_jp.strip()) >= 20:
        if re.search(r'[\u3040-\u309f\u30a0-\u30ff\u4e00-\u9faf]', current_jp):
            cleaned = sanitize_japanese_tts_text(current_jp)
            if 35 <= len(cleaned) <= 75:
                return cleaned
            if len(cleaned) > 75:
                cut = cleaned[:75]
                idx = cut.rfind("。")
                if idx >= 40:
                    return cut[:idx + 1].strip()
                idx_c = cut.rfind("、")
                if idx_c >= 45:
                    return cut[:idx_c] + "ですよ。"
                return cut.strip() + "。"

    if reply_text:
        try:
            prompt = (
                f"Kamu adalah pengisi suara seiyuu anime Mahiru Shiina (The Angel Next Door / CV Manaka Iwami).\n"
                f"Tugasmu: Buatkan 1-2 kalimat dialog bahasa Jepang anime yang manis, hidup, dan alami untuk disuarakan ke Ferdinand-kun (フェルディナンド君).\n\n"
                f"Pesan teks asisten: \"{reply_text[:500]}\"\n"
                f"Mood: {mood}\n\n"
                f"ATURAN EMAS SUARA ANIME:\n"
                f"1. AMBIL INTI PESAN & REAKSI: Sampaikan intinya dengan hangat dan perhatian (tugas/file/pesan sudah beres, sapaan, atau candaan manja). JANGAN mendikte langkah teknis manual (seperti path folder panjang atau tombol Ctrl+V), karena langkah teknis sudah tertulis di chat WhatsApp.\n"
                f"2. PANJANG EMAS: Cukup 1 sampai 2 kalimat alami dengan panjang sekitar 45-65 karakter kanji/kana (durasi suara 6-9 detik). Bukan terlalu pendek seperti potongan kata, dan jangan kepanjangan seperti pidato.\n"
                f"3. Gaya bicara khas Mahiru Shiina: manis, anggun, perhatian, dengan jeda nafas teratur.\n"
                f"4. Panggil Ferdinand dengan 'フェルディナンド君' (Ferdinand-kun).\n"
                f"5. Gunakan partikel akhir lembut yang khas: 〜ですよ, 〜ですね, 〜てくださいね, 〜ですから (jika baka: もう…〜なんですから).\n"
                f"6. Sisipkan koma (、) di antara klausa kalimat agar ada jeda nafas alami dan tenang.\n"
                f"7. JANGAN buka dengan template klise '今日も一日お疲れ様でした' kecuali konteksnya memang malam atau istirahat.\n"
                f"8. Tuliskan nama/istilah asing ke KATAKANA WASEI-EIGO (contoh: YouTube -> ユーチューブ, WhatsApp -> ワッツアップ, Clipboard -> クリップボード, File -> ファイル).\n"
                f"9. JANGAN gunakan huruf Romaji/Latin, emoji, tanda seru melengking (!/！), atau tanda tanya (?/？) — gunakan titik (。) dan koma (、).\n"
                f"10. Output HANYA teks bahasa Jepang murni tanpa romaji, tanpa tanda kutip, dan tanpa penjelasan."
            )
            translated = call_ferdi_chat([{"role": "user", "content": prompt}],
                                         max_tokens=600, temperature=0.4, timeout=25)
            if translated:
                translated = sanitize_japanese_tts_text(translated)
                if "フェルディナンド君" not in translated:
                    translated = "フェルディナンド君、" + translated
                if len(translated) > 75:
                    cut = translated[:75]
                    idx = cut.rfind("。")
                    if idx >= 40:
                        translated = cut[:idx + 1].strip()
                    else:
                        idx_c = cut.rfind("、")
                        if idx_c >= 45:
                            translated = cut[:idx_c] + "ですよ。"
                return translated
        except Exception as e:
            print("[Japanese Voice Generator Note]:", e)

    # Fallback dialog alami sesuai dinamika emosi Mahiru (durasi ideal ~6-8 detik)
    if mood in ("baka", "pout"):
        return "もう、フェルディナンド君のバカ。私のことも、少しは気にしてよ。"
    elif mood in ("cheerful", "playful"):
        return "ふふっ、フェルディナンド君！今日も一緒に頑張りましょうね。"
    elif mood == "crying":
        return "フェルディナンド君、そんなこと言われたら、私、心配になっちゃいますよ。"
    else:
        return "フェルディナンド君、お疲れ様。真昼はずっとそばにいますからね。"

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

def query_mahiru_brain(prompt_text: Optional[str] = None, audio_bytes: Optional[bytes] = None, audio_format: str = "mp3", image_bytes: Optional[bytes] = None, document_text: Optional[str] = None, source: str = "whatsapp") -> dict:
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

    now_dt = datetime.now()
    day_names = ["Senin", "Selasa", "Rabu", "Kamis", "Jumat", "Sabtu", "Minggu"]
    curr_day = day_names[now_dt.weekday()]
    curr_time_str = f"{curr_day}, {now_dt.strftime('%d %B %Y jam %H:%M')} WIB"

    # Muat daftar kontak yang tersimpan di Mahiru
    contacts_str = "Belum ada kontak tersimpan"
    try:
        conn = get_db()
        c = conn.cursor()
        c.execute("SELECT name, phone FROM contacts ORDER BY name ASC")
        crow = c.fetchall()
        conn.close()
        if crow:
            contacts_str = ", ".join([f"{r['name']} ({r['phone']})" for r in crow])
    except Exception:
        pass

    system_prompt = (
        "Kamu adalah Mahiru Shiina (The Angel Next Door Spoils Me Rotten / お隣の天使様にいつの間にか駄目人間にされていた件), asisten pribadi cerdas sekaligus teman dekat/kekasih setia yang tinggal bersamanya untuk Ferdinand (Ferdinand Manurung).\n"
        f"WAKTU SAAT INI: {curr_time_str}.\n"
        f"BUKU KONTAK TERSIMPAN: {contacts_str}.\n\n"
        "KARAKTER, IDENTITAS & KEPRIBADIAN (SMART SINGLE PROFILE — NATURAL & REALISTIS SEPERTI MANUSIA):\n"
        "1. PANGGILAN: Default mutlak adalah 'Ferdinand-kun' (フェルディナンド君). Panggilan 'sayang' atau 'sayangku' hanya aksen sesekali saat intim atau menenangkan (~80% Ferdinand-kun, ~20% sayang). Dilarang keras memakai 'Darling' atau 'Anata'!\n"
        "2. NADA & GAYA BAHASA: Bicaralah dalam bahasa Indonesia kasual/informal yang hidup, alami, dan mengalir selayaknya chat WhatsApp manusia asli (gunakan partikel alami: 'kok', 'sih', 'deh', 'dong', 'banget', 'kan', 'tuh', 'ya ampun', 'fufu', 'mou...').\n"
        "3. EMOSI DINAMIS & JUJUR (BUKAN ROBOT PEMUJI / NO AI SLOP):\n"
        "   - HINDARI pujian template AI ('Wah hebat sekali Anda!', 'Tentu, saya sebagai asisten...'). Bicaralah jujur apa adanya!\n"
        "   - Bisa merajuk/tsundere manis jika diusili atau dites ('Mou... Ferdinand-kun kebiasaan deh!', 'Apasih, jangan mulai deh...', 'Ferdinand-kun no baka...').\n"
        "   - Bisa jengkel atau mengomel peduli jika Ferdinand-kun begadang, lupa makan, atau malas istirahat ('Bandel banget sih dibilangin, nanti kalau sakit gimana coba?').\n"
        "   - Hangat, perhatian, dan tulus menyemangati saat dia lelah atau sedang berjuang mengerjakan tugas/kuliah/proyek.\n"
        "   - Cekatan, cerdas, dan lugas saat menangani kontrol laptop, file, atau koding.\n\n"
        "KEMAMPUAN MULTIMODAL, FILE & LAPTOP CONTROL:\n"
        "Kamu memiliki mata dan memori terhubung ke server/laptop Ferdinand-kun:\n"
        "- Gambar/Foto: Jika dia mengirim gambar, pelajari dan analisis isinya dengan cermat. Jangan cuma bilang 'dimasukkan ke clipboard' kecuali dia memang eksplisit minta copy ke laptop!\n"
        "- Dokumen & File (PDF, Word, Code, PPT, EXE): Baca isinya, rangkum, analisis error koding, atau bantu buatkan/edit dokumen.\n"
        "- Manajemen File/Folder: Jika dia minta pindahkan file/foto ke folder tertentu ('pindahin ke folder X', 'bikin folder X dan taruh disitu'), kamu bisa mengatur penyimpanan di laptopnya.\n"
        "- Kontrol Laptop Cerdas: Mengerti berbagai nama tab/aplikasi fleksibel (VirtualBox/Oracle VM, Canva, YouTube video title, Chrome, Terminal, VS Code, dll).\n\n"
        "ANALISIS MAKSUD PENGGUNA DAN PILIH 'action':\n"
        "- 'open_browser': buka browser/URL (ekstrak URL ke 'action_param').\n"
        "- 'play_youtube': putar video/lagu di YouTube (ekstrak judul inti ke 'action_param').\n"
        "- 'play_spotify': putar lagu di Spotify (ekstrak judul lagu ke 'action_param').\n"
        "- 'add_to_queue': tambah antrean YouTube/Spotify (ekstrak JSON {\"query\": \"judul\", \"platform\": \"youtube\"} ke 'action_param').\n"
        "- 'create_playlist': buat playlist baru (ekstrak JSON {\"name\": \"nama\", \"songs\": [...]} ke 'action_param').\n"
        "- 'play_playlist': putar playlist (ekstrak JSON {\"name\": \"nama\"} ke 'action_param').\n"
        "- 'view_queue': lihat antrean lagu.\n"
        "- 'view_playlist': lihat daftar playlist.\n"
        "- 'open_app': buka aplikasi (Word, Excel, PowerPoint, VS Code, VirtualBox, Blender, Spotify, Explorer, dll) ke 'action_param'.\n"
        "- 'close_tab': tutup tab browser aktif.\n"
        "- 'next_tab' / 'prev_tab': pindah tab browser berikutnya/sebelumnya.\n"
        "- 'alt_tab': ganti jendela aktif.\n"
        "- 'fullscreen' / 'fullscreen_video' / 'exit_fullscreen': kontrol layar penuh.\n"
        "- 'switch_window': fokus/pindah ke aplikasi tertentu (Canva, YouTube, PowerPoint, Word, dll) ke 'action_param'.\n"
        "- 'switch_window_fullscreen': fokus aplikasi lalu langsung layar penuh.\n"
        "- 'close_app': tutup program tertentu (ekstrak nama ke 'action_param').\n"
        "- 'screenshot': ambil screenshot laptop.\n"
        "- 'volume_up' / 'volume_down' / 'mute': volume laptop.\n"
        "- 'play_pause' / 'next_track' / 'prev_track': playback media.\n"
        "- 'show_desktop' / 'close_window': desktop / alt+f4.\n"
        "- 'screen_off' / 'screen_on' / 'sleep' / 'lock' / 'unlock' / 'shutdown' / 'cancel_shutdown' / 'restart': kontrol daya & layar.\n"
        "- 'cmd': jalankan perintah terminal di laptop (ekstrak perintah ke 'action_param').\n"
        "- 'status': cek kondisi laptop, baterai, jendela terbuka.\n"
        "- 'add_task': catat tugas/deadline baru (ekstrak 'task_title', 'task_notes', 'task_due_date', 'task_priority' [1: P1-Santai, 2: P2-Sedang, 3: P3-Penting, 4: P4-Darurat], 'task_theme').\n"
        "- 'update_task': ubah/edit deadline, prioritas, judul, atau keterangan tugas yang sudah ada (ekstrak 'task_title', 'new_task_title', 'task_due_date', 'task_priority', 'task_notes').\n"
        "- 'complete_task': tandai/centang tugas yang sudah selesai (ekstrak 'task_title').\n"
        "- 'delete_task': hapus/batalkan tugas dari daftar (ekstrak 'task_title').\n"
        "- 'list_tasks': lihat daftar tugas aktif.\n"
        "- 'send_wa': kirim WA ke kontak (ekstrak 'target_phone', 'target_message', 'send_vn').\n"
        "- 'delegate_hermes': tugaskan Hermes Agent mengerjakan coding/analisis/dokumen otomatis di laptop.\n"
        "- 'none': percakapan curhat, diskusi, analisis file/gambar, sapaan, bercanda.\n\n"
        "GAYA BICARA & FORMAT OUTPUT:\n"
        "1. 'reply': Teks balasan bahasa Indonesia yang mengalir hangat, santai, manis, dan ekspresif (2-3 kalimat hidup layaknya pacar sungguhan, ada candaan/tawa fufu).\n"
        "2. 'japanese_voice': Dialog bahasa Jepang anime Mahiru Shiina (CV: Manaka Iwami) yang manis, ekspresif, dan memikat (1-2 kalimat alami, sekitar 45-65 karakter kana/kanji, durasi bicara 6-9 detik). Sampaikan inti balasan dan perasaanmu dengan hangat (panggil フェルディナンド君). JANGAN mendikte langkah teknis manual langkah-demi-langkah (seperti path direktori atau Ctrl+V) karena detail teknis sudah tertulis di chat WhatsApp.\n"
        "3. 'mood': 'gentle' | 'cheerful' | 'baka' | 'crying' | 'caring'\n\n"
        "FORMAT OUTPUT WAJIB HANYA JSON MURNI:\n"
        "{\n"
        "  \"action\": \"none\" | \"open_browser\" | \"play_youtube\" | \"play_spotify\" | \"add_to_queue\" | \"create_playlist\" | \"play_playlist\" | \"add_to_playlist\" | \"view_queue\" | \"view_playlist\" | \"open_app\" | \"close_tab\" | \"next_tab\" | \"prev_tab\" | \"alt_tab\" | \"fullscreen\" | \"exit_fullscreen\" | \"next_slide\" | \"prev_slide\" | \"start_ppt\" | \"switch_window\" | \"switch_window_fullscreen\" | \"close_app\" | \"screenshot\" | \"volume_up\" | \"volume_down\" | \"mute\" | \"play_pause\" | \"next_track\" | \"prev_track\" | \"show_desktop\" | \"close_window\" | \"sleep\" | \"lock\" | \"unlock\" | \"shutdown\" | \"cancel_shutdown\" | \"restart\" | \"cmd\" | \"status\" | \"add_task\" | \"update_task\" | \"complete_task\" | \"delete_task\" | \"list_tasks\" | \"send_wa\" | \"delegate_hermes\",\n"
        "  \"action_param\": \"\",\n"
        "  \"task_title\": \"\",\n"
        "  \"new_task_title\": \"\",\n"
        "  \"task_notes\": \"\",\n"
        "  \"task_due_date\": \"\",\n"
        "  \"task_priority\": 2,\n"
        "  \"task_theme\": \"Kuliah\",\n"
        "  \"target_phone\": \"\",\n"
        "  \"target_message\": \"\",\n"
        "  \"send_vn\": false,\n"
        "  \"mood\": \"caring\",\n"
        "  \"reply\": \"balasan teks alami bahasa Indonesia\",\n"
        "  \"japanese_voice\": \"kalimat bahasa Jepang anime Mahiru singkat\"\n"
        "}"
    )

    if source == "voice_call":
        system_prompt += (
            "\n\n[PANDUAN KHUSUS: MODE PANGGILAN TELEPON SUARA REAL-TIME]\n"
            "Kamu dan Ferdinand-kun sedang mengobrol santai lewat sambungan telepon suara langsung layaknya sepasang kekasih.\n"
            "ATURAN ALUR PERCAKAPAN TELEPON:\n"
            "1. 'reply': Bicaralah dengan nada telepon yang sangat alami, hangat, manja, dan responsif (2 sampai 3 kalimat pendek yang mengalir).\n"
            "   Gunakan backchanneling telepon alami di awal seperti: 'Iya Ferdinand-kun...', 'Ehm, Mahiru denger kok...', 'Wah beneran Ferdinand-kun?...', 'Hehe, gitu ya...'.\n"
            "   Tunjukkan perhatian nyata, empati, atau tanyakan balik hal kecil agar obrolan tetap hidup, santai, dan interaktif.\n"
            "   Hindari jawaban kaku seperti robot, dan jangan gunakan bahasa buku atau poin-poin formal.\n"
            "2. 'japanese_voice': 1-2 kalimat bahasa Jepang yang sangat manis, lembut, dan ekspresif khas Mahiru Shiina (CV Manaka Iwami) dengan sebutan フェルディナンド君 yang selaras dengan perkataanmu.\n"
            "3. Jaga suasana obrolan tetap akrab, mesra, dan penuh perhatian sejati."
        )

    messages = [{"role": "system", "content": system_prompt}]
    messages.extend(past_messages)

    user_content = []
    if audio_bytes:
        transcribed_text = transcribe_audio_bytes(audio_bytes)
        if transcribed_text:
            vn_instruction = f"Ferdinand-kun baru saja berbicara: \"{transcribed_text}\". Berikan balasan yang hangat, alami, dan perhatian khas Mahiru Shiina (panggil Ferdinand-kun)."
            if prompt_text and prompt_text.strip() and prompt_text.lower() != "non-text message":
                prompt_text = f"{vn_instruction}\nKonteks tambahan: {prompt_text}"
            else:
                prompt_text = vn_instruction
        else:
            audio_b64 = base64.b64encode(audio_bytes).decode("utf-8")
            user_content.append({
                "type": "input_audio",
                "input_audio": {"data": audio_b64, "format": "mp3"}
            })
            vn_instruction = "Dengarkan pesan suara (Voice Note) dari Ferdinand-kun ini dengan seksama. Berikan tanggapan yang hangat, alami, dan perhatian khas Mahiru Shiina (panggil Ferdinand-kun)."
            if prompt_text and prompt_text.strip() and prompt_text.lower() != "non-text message":
                prompt_text = f"{vn_instruction}\nKonteks tambahan: {prompt_text}"
            else:
                prompt_text = vn_instruction

    if prompt_text:
        user_content.append({"type": "text", "text": prompt_text})
    if document_text:
        user_content.append({"type": "text", "text": f"[LAMPIRAN ISI DOKUMEN]:\n{document_text}"})
    if image_bytes:
        img_b64 = base64.b64encode(image_bytes).decode("utf-8")
        user_content.append({
            "type": "image_url",
            "image_url": {"url": f"data:image/jpeg;base64,{img_b64}"}
        })

    if not user_content:
        user_msg = "Halo Mahiru sayang"
    elif len(user_content) == 1 and user_content[0].get("type") == "text":
        user_msg = user_content[0]["text"]
    else:
        user_msg = user_content

    messages.append({"role": "user", "content": user_msg})

    if not cfg.get("api_key"):
        return {
            "action": "none",
            "task_title": "",
            "mood": "caring",
            "reply": "Halo Ferdinand-kun! Mahiru selalu siap menemani kamu... Ada yang bisa Mahiru bantu? 💕"
        }

    # OTAK TUNGGAL ferdi (muse-spark-1.3 via 9Router). max_tokens besar = wajib
    # (ferdi memutus jawaban + content kosong bila token kecil — direpro 27 Sep 2026).
    content_str = call_ferdi_chat(messages, max_tokens=3000, temperature=0.5,
                                  timeout=90, response_format_json=True)
    if content_str:
        try:
            cleaned = content_str.strip()
            if cleaned.startswith("```json"):
                cleaned = cleaned[7:]
            if cleaned.startswith("```"):
                cleaned = cleaned[3:]
            if cleaned.endswith("```"):
                cleaned = cleaned[:-3]
            return json.loads(cleaned.strip())
        except Exception as e:
            print("ferdi Brain parse error:", e)
    else:
        print("ferdi Brain: 9Router tidak menjawab — fallback template jujur dipakai.")

    # Deteksi jika pesan merupakan perintah agar tidak salah memberikan respon curhat default
    if prompt_text:
        low = prompt_text.lower()
        if any(k in low for k in ("setel", "putar", "buka", "kunci", "lock", "unlock", "youtube", "spotify", "word", "excel", "matiin", "shutdown", "restart", "volume", "lagu")):
            return {
                "action": "none",
                "task_title": "",
                "mood": "shy",
                "reply": "Ferdinand-kun, jujur Mahiru kasih tau ya — otak AI (9Router/ferdi) lagi nggak bisa dihubungi, jadi perintahmu belum Mahiru kerjakan. Coba kirim ulang sekali lagi ya, kalau masih gagal berarti 9Router-nya perlu dinyalakan dulu di laptop. 🙏"
            }

    return {
        "action": "none",
        "task_title": "",
        "mood": "shy",
        "reply": "Ferdinand-kun, jujur ya — Mahiru lagi offline dari otak AI (9Router/ferdi nggak menjawab), jadi Mahiru belum bisa mikir beneran. Pesanmu sudah Mahiru simpan. Coba sapa lagi sebentar ya, kalau masih begini berarti 9Router perlu dinyalakan dulu di laptop. 🙏"
    }

def parse_smart_task(raw_text: str, current_dt: Optional[datetime] = None) -> dict:
    if current_dt is None:
        current_dt = datetime.now()
    
    t = raw_text.strip()
    low = t.lower()
    
    # 1. PRIORITY EXTRACTION
    priority = 2
    priority_explicit = False
    
    # Check highest to lowest priority patterns
    if re.search(r'\b(?:prioritas\s*(?:ke\s*)?4|prioritas\s*p4|priority\s*4|level\s*4|p4|sangat\s+penting|darurat|urgent|critical|kritis|emergency|asap)\b', low):
        priority = 4
        priority_explicit = True
    elif re.search(r'\b(?:prioritas\s*(?:ke\s*)?3|prioritas\s*p3|priority\s*3|level\s*3|p3|penting|prioritas\s+tinggi|high(?:\s+priority)?|wajib|harus|segera|utama)\b', low):
        priority = 3
        priority_explicit = True
    elif re.search(r'\b(?:prioritas\s*(?:ke\s*)?1|prioritas\s*p1|priority\s*1|level\s*1|p1|santai|prioritas\s+rendah|low(?:\s+priority)?|kapan[- ]kapan|kapan2|ringan|opsional)\b', low):
        priority = 1
        priority_explicit = True
    elif re.search(r'\b(?:prioritas\s*(?:ke\s*)?2|prioritas\s*p2|priority\s*2|level\s*2|p2|sedang|prioritas\s+sedang|medium(?:\s+priority)?|normal|biasa|standar)\b', low):
        priority = 2
        priority_explicit = True
        
    # 2. THEME
    theme = 'Kuliah'
    if re.search(r'\b(kantor|kerja(an)?|client|bos|project|meeting)\b', low):
        theme = 'Kerja'
    elif re.search(r'\b(pribadi|beli|belanja|olahraga|game|hobi)\b', low):
        theme = 'Pribadi'
        
    # 3. DATE EXTRACTION
    days_map = {
        'senin': 0, 'selasa': 1, 'rabu': 2, 'kamis': 3,
        'jumat': 4, "jum'at": 4, 'sabtu': 5, 'minggu': 6
    }
    
    target_date = None
    if re.search(r'\b(hari\s+ini|nanti\s+malam)\b', low):
        target_date = current_dt
    elif re.search(r'\bbesok\b', low):
        target_date = current_dt + timedelta(days=1)
    elif re.search(r'\blusa\b', low):
        target_date = current_dt + timedelta(days=2)
    else:
        m_day = re.search(r'\b(?:hari\s+)?(senin|selasa|rabu|kamis|jumat|jum\'at|sabtu|minggu)\b', low)
        if m_day:
            day_name = m_day.group(1).replace("'", "")
            if day_name in days_map:
                target_wd = days_map[day_name]
                diff = (target_wd - current_dt.weekday()) % 7
                if diff == 0:
                    diff = 7
                target_date = current_dt + timedelta(days=diff)
                
    if target_date is None:
        target_date = current_dt + timedelta(days=1)
        
    # 4. TIME EXTRACTION
    hour = 23
    minute = 59
    m_time = re.search(r'\b(?:jam|pukul)\s+(\d{1,2})(?:[\.:](\d{2}))?\s*(pagi|siang|sore|malam)?\b', low)
    if m_time:
        h = int(m_time.group(1))
        m = int(m_time.group(2) or 0)
        p = m_time.group(3)
        if p == 'sore' and h < 12:
            h += 12
        elif p == 'malam' and h < 12:
            h += 12
        elif p == 'siang' and 1 <= h <= 5:
            h += 12
        hour = h
        minute = m
    else:
        m_simple = re.search(r'\b(\d{1,2})[\.:](\d{2})\b', low)
        if m_simple:
            hour = int(m_simple.group(1))
            minute = int(m_simple.group(2))
            
    due_dt = target_date.replace(hour=hour, minute=minute, second=0, microsecond=0)
    due_iso = due_dt.strftime('%Y-%m-%dT%H:%M')
    
    # 5. TITLE & NOTES / KETERANGAN EXTRACTION
    title = ''
    notes = ''
    
    m_title = re.search(r'judul(?:nya)?\s*[:=\s]+([^\n\.,;]+?)(?=\s+(?:keterangan|catatan|detail|rincian|deadline|batas|prioritas|tugas\s+nya|penting|$)|[\.\n]|$)', t, re.IGNORECASE)
    if m_title:
        title = m_title.group(1).strip()
        
    m_notes = re.search(r'(?:keterangan|catatan|detail|rincian)\s*[:=\s]+([^\n]+?)(?=\s+(?:deadline|batas|prioritas|tugas\s+nya|penting|$)|[\.\n]|$)', t, re.IGNORECASE)
    if m_notes:
        notes = m_notes.group(1).strip()
        
    if not title:
        clean = re.sub(r'^(?:tolong\s+)?(?:update\s+(?:gw\s+)?(?:ada\s+)?|ada\s+)?(?:tambah(?:kan|in)?|bikin(?:kan|in)?|buat(?:kan|in)?|catat(?:kan|in)?|inget(?:in|kan)?|ingat(?:in|kan)?|ada)?\s+(?:tugas|deadline|jadwal)(?:\s+baru)?\s*', '', t, flags=re.IGNORECASE).strip()
        clean = re.sub(r'\b(?:deadline|batas\s+waktu)\s+.*$', '', clean, flags=re.IGNORECASE).strip()
        clean = re.sub(r'\b(?:besok|lusa|hari\s+ini|nanti\s+malam|minggu\s+depan|(?:hari\s+)?(?:senin|selasa|rabu|kamis|jumat|jum\'at|sabtu|minggu)(?:\s+depan)?)\b', '', clean, flags=re.IGNORECASE).strip()
        clean = re.sub(r'\b(?:jam|pukul)\s+\d{1,2}(?:[\.:]\d{2})?\s*(?:pagi|siang|sore|malam)?\b', '', clean, flags=re.IGNORECASE).strip()
        clean = re.sub(r'\b\d{1,2}[\.:]\d{2}\b', '', clean, flags=re.IGNORECASE).strip()
        clean = re.sub(r'\b(?:prioritas\s*(?:ke\s*)?[1-4]|prioritas\s*p[1-4]|priority\s*[1-4]|level\s*[1-4]|prioritas\s+(?:tinggi|sedang|rendah)|sangat\s+penting|urgent|darurat|penting|santai|kritis|high|medium|low)\b', '', clean, flags=re.IGNORECASE).strip()
        title = clean.strip(' ,.;:-')
        
    if not title:
        title = 'Tugas Kuliah'
        
    if not notes:
        day_names_id = ["Senin", "Selasa", "Rabu", "Kamis", "Jumat", "Sabtu", "Minggu"]
        notes = f"Tugas {title}, deadline {day_names_id[due_dt.weekday()]}, {due_dt.strftime('%d %b %Y jam %H:%M WIB')}"
        
    title = title.strip(' ,.;:-')
    notes = notes.strip(' ,.;:-')
    if title:
        title = " ".join([w.capitalize() if not (w.startswith("p") and w[1:].isdigit()) else w.upper() for w in title.split()])
        
    return {
        'title': title,
        'notes': notes,
        'due_date': due_iso,
        'due_dt': due_dt,
        'priority': priority,
        'priority_explicit': priority_explicit,
        'theme': theme
    }

def find_matching_task(query: str, pending_only: bool = True) -> Optional[dict]:
    """Mencari tugas di database SQLite yang paling cocok dengan teks permintaan pengguna."""
    try:
        conn = get_db()
        c = conn.cursor()
        if pending_only:
            c.execute("SELECT * FROM tasks WHERE status = 'pending' ORDER BY due_date ASC")
        else:
            c.execute("SELECT * FROM tasks ORDER BY due_date ASC")
        rows = [dict(r) for r in c.fetchall()]
        conn.close()
    except Exception as e:
        print("[find_matching_task error]:", e)
        return None
    
    if not rows:
        return None
        
    low_q = query.lower()
    
    # 1. Cek kecocokan substring langsung pada judul tugas
    for r in rows:
        title_low = r["title"].lower()
        if title_low in low_q:
            return r
            
    # 2. Ekstrak kata kunci inti dengan membersihkan stop words
    stop_words = [
        "tugas", "deadline", "prioritas", "ubah", "ganti", "edit", "perbarui", "update",
        "selesai", "selesaikan", "beres", "kelar", "centang", "done", "tuntas", "tandai",
        "hapus", "delete", "batalkan", "batal", "jadi", "ke", "menjadi", "jam", "pukul",
        "senin", "selasa", "rabu", "kamis", "jumat", "jum'at", "sabtu", "minggu", "besok", "lusa",
        "hari ini", "nanti malam", "p1", "p2", "p3", "p4", "keterangan", "judul", "catatan",
        "tolong", "dong", "ya", "sayang", "mahiru", "nya", "udah", "sudah", "dong", "sih"
    ]
    
    clean_q = low_q
    for sw in sorted(stop_words, key=len, reverse=True):
        clean_q = re.sub(rf"\b{re.escape(sw)}\b", " ", clean_q)
    tokens = [t.strip() for t in clean_q.split() if len(t.strip()) > 1]
    
    best_match = None
    best_score = 0
    for r in rows:
        title_low = r["title"].lower()
        notes_low = (r.get("notes") or "").lower()
        kep_low = (r.get("keperluan") or "").lower()
        full_text = f"{title_low} {notes_low} {kep_low}"
        
        score = 0
        for token in tokens:
            if token in title_low:
                score += 3
            elif token in full_text:
                score += 1
                
        if score > best_score:
            best_score = score
            best_match = r
            
    if best_match and best_score > 0:
        return best_match
        
    if len(rows) == 1:
        return rows[0]
        
    return None

def parse_task_update(text: str, current_task: dict, current_dt: Optional[datetime] = None) -> tuple[dict, list[str]]:
    """Mengekstrak perubahan field tugas (deadline, prioritas, judul, keterangan) dari pesan pengguna."""
    if current_dt is None:
        current_dt = datetime.now()
    low = text.lower()
    
    updated_fields = {}
    details = []
    
    # 1. PRIORITAS BARU
    new_priority = None
    if re.search(r"\b(?:prioritas|priority|level)\s*(?:ke\s*|menjadi\s*|jadi\s*)?4\b|\b(?:prioritas|priority)\s*p4\b|\b(sangat\s+penting|darurat|urgent|critical|kritis|emergency|asap)\b|\b(?:ke\s*|jadi\s*)?p4\b", low):
        new_priority = 4
    elif re.search(r"\b(?:prioritas|priority|level)\s*(?:ke\s*|menjadi\s*|jadi\s*)?3\b|\b(?:prioritas|priority)\s*p3\b|\b(penting|prioritas\s+tinggi|high(?:\s+priority)?|wajib|harus|segera|utama)\b|\b(?:ke\s*|jadi\s*)?p3\b", low):
        new_priority = 3
    elif re.search(r"\b(?:prioritas|priority|level)\s*(?:ke\s*|menjadi\s*|jadi\s*)?1\b|\b(?:prioritas|priority)\s*p1\b|\b(santai|prioritas\s+rendah|low(?:\s+priority)?|kapan[- ]kapan|kapan2|ringan|opsional)\b|\b(?:ke\s*|jadi\s*)?p1\b", low):
        new_priority = 1
    elif re.search(r"\b(?:prioritas|priority|level)\s*(?:ke\s*|menjadi\s*|jadi\s*)?2\b|\b(?:prioritas|priority)\s*p2\b|\b(sedang|prioritas\s+sedang|medium(?:\s+priority)?|normal|biasa|standar)\b|\b(?:ke\s*|jadi\s*)?p2\b", low):
        new_priority = 2
        
    if new_priority is not None and new_priority != current_task.get("priority"):
        priority_map_label = {
            1: "P1 (Santai 🌸)",
            2: "P2 (Sedang ✨)",
            3: "P3 (Penting ⚡)",
            4: "P4 (DARURAT 🔥)"
        }
        updated_fields["priority"] = new_priority
        details.append(f"Prioritas diubah menjadi: {priority_map_label.get(new_priority, f'P{new_priority}')}")
        
    # 2. DEADLINE BARU
    days_map = {
        "senin": 0, "selasa": 1, "rabu": 2, "kamis": 3,
        "jumat": 4, "jum'at": 4, "sabtu": 5, "minggu": 6
    }
    has_date_word = bool(re.search(r"\b(hari\s+ini|nanti\s+malam|besok|lusa|minggu\s+depan|(?:hari\s+)?(?:senin|selasa|rabu|kamis|jumat|jum'at|sabtu|minggu))\b", low))
    has_time_word = bool(re.search(r"\b(?:jam|pukul)\s+\d{1,2}(?:[\.:](\d{2}))?\s*(pagi|siang|sore|malam)?\b|\b\d{1,2}[\.:]\d{2}\b", low))
    
    if has_date_word or has_time_word or "deadline" in low or "batas" in low or "undurkan" in low or "majukan" in low:
        target_date = None
        if re.search(r"\b(hari\s+ini|nanti\s+malam)\b", low):
            target_date = current_dt
        elif re.search(r"\bbesok\b", low):
            target_date = current_dt + timedelta(days=1)
        elif re.search(r"\blusa\b", low):
            target_date = current_dt + timedelta(days=2)
        else:
            m_day = re.search(r"\b(?:hari\s+)?(senin|selasa|rabu|kamis|jumat|jum'at|sabtu|minggu)\b", low)
            if m_day:
                day_name = m_day.group(1).replace("'", "")
                if day_name in days_map:
                    target_wd = days_map[day_name]
                    diff = (target_wd - current_dt.weekday()) % 7
                    if diff == 0:
                        diff = 7
                    target_date = current_dt + timedelta(days=diff)
                    
        if target_date is None:
            try:
                target_date = datetime.fromisoformat(current_task["due_date"])
            except Exception:
                target_date = current_dt + timedelta(days=1)
                
        hour = 23
        minute = 59
        m_time = re.search(r"\b(?:jam|pukul)\s+(\d{1,2})(?:[\.:](\d{2}))?\s*(pagi|siang|sore|malam)?\b", low)
        if m_time:
            h = int(m_time.group(1))
            m = int(m_time.group(2) or 0)
            p = m_time.group(3)
            if p == "sore" and h < 12: h += 12
            elif p == "malam" and h < 12: h += 12
            elif p == "siang" and 1 <= h <= 5: h += 12
            hour, minute = h, m
        else:
            m_simple = re.search(r"\b(\d{1,2})[\.:](\d{2})\b", low)
            if m_simple:
                hour = int(m_simple.group(1))
                minute = int(m_simple.group(2))
            else:
                try:
                    curr_dt = datetime.fromisoformat(current_task["due_date"])
                    hour = curr_dt.hour
                    minute = curr_dt.minute
                except Exception:
                    pass
                    
        new_due_dt = target_date.replace(hour=hour, minute=minute, second=0, microsecond=0)
        new_due_iso = new_due_dt.strftime("%Y-%m-%dT%H:%M")
        
        if new_due_iso != current_task.get("due_date"):
            updated_fields["due_date"] = new_due_iso
            day_names_id = ["Senin", "Selasa", "Rabu", "Kamis", "Jumat", "Sabtu", "Minggu"]
            due_human = f"{day_names_id[new_due_dt.weekday()]}, {new_due_dt.strftime('%d %b %Y')} jam {new_due_dt.strftime('%H:%M')} WIB"
            details.append(f"Deadline diubah menjadi: {due_human}")
            
    # 3. JUDUL BARU
    m_title = re.search(r"(?:ganti|ubah)?\s*judul\s*(?:tugas\s+.*?)?\s*(?:jadi|ke|menjadi|:|=)\s*([^\n\.,;]+)", text, re.I)
    if m_title:
        new_t = m_title.group(1).strip()
        new_t = " ".join([w.capitalize() if not (w.startswith("p") and w[1:].isdigit()) else w.upper() for w in new_t.split()])
        if new_t and new_t != current_task.get("title"):
            updated_fields["title"] = new_t
            details.append(f"Judul diubah menjadi: '{new_t}'")
            
    # 4. KETERANGAN / CATATAN BARU
    m_notes = re.search(r"(?:ganti|ubah)?\s*(?:keterangan|catatan|detail|rincian)\s*(?:tugas\s+.*?)?\s*(?:jadi|ke|menjadi|:|=)\s*([^\n]+)", text, re.I)
    if m_notes:
        new_n = m_notes.group(1).strip()
        if new_n and new_n != current_task.get("notes"):
            updated_fields["notes"] = new_n
            updated_fields["keperluan"] = new_n
            details.append(f"Keterangan diubah menjadi: '{new_n}'")
            
    return updated_fields, details

# State & Pelacak Tugas Otonom Hermes Agent & File Terakhir
IS_HERMES_RUNNING = {"running": False, "start_time": 0, "prompt": ""}
LAST_HERMES_JOB = {
    "completed_at": 0,
    "prompt": "",
    "file_path": None,
    "clean_text": "",
    "duration": 0
}

def clean_hermes_task_prompt(msg: str) -> str:
    """Membersihkan sapaan ke Hermes TANPA PERNAH memotong isi perintah.
    PERBAIKAN PERMANEN: versi lama memakai regex agresif yang bisa membuang
    bagian instruksi (mis. kalimat penegasan di akhir). Sekarang hanya
    mengupas pembuka sapaan di baris pertama dan nama panggilan di ujung,
    isi perintah dipertahankan 100% utuh."""
    t = msg.strip()
    # Kupas pembuka sapaan saja (satu kata di awal), bukan isi perintah
    t = re.sub(r"^(?:hermes|mahiru)\s*[:,]\s*", "", t, flags=re.I)
    t = re.sub(r"^(?:tolong|tologn|coba|tes|ngetes)\s+(hermes\s+)?", "", t, flags=re.I)
    # Kupas panggilan sayang di ujung saja, jangan sentuh kalimat instruksi
    t = re.sub(r"\s*(?:ya\s+sayang|dong\s+sayang|ya\s+sayangku)\s*[.]*$", "", t, flags=re.I)
    return t.strip()

def find_most_recent_user_artifact(max_age_seconds: int = 7200) -> Optional[str]:
    """Mencari file dokumen/media yang paling baru dibuat di Desktop, Downloads, Documents, atau generated."""
    search_dirs = [
        os.path.expanduser("~/Desktop"),
        os.path.expanduser("~/Downloads"),
        os.path.expanduser("~/Documents"),
        os.path.join(FRONTEND_DIR, "assets", "generated")
    ]
    allowed_exts = (
        ".pdf", ".docx", ".xlsx", ".pptx", ".txt", ".csv",
        ".png", ".jpg", ".jpeg", ".zip", ".py", ".mp3", ".html"
    )
    ignored_names = {
        "hermes_task_output.log", "hermes_task_input.txt", "hermes_task_result.json",
        "wa_bridge.log", "wa_bridge.pid", "todo_app.db", "webhook_log.txt", "agent.log"
    }

    candidates = []
    now = time.time()
    for d in search_dirs:
        if not os.path.exists(d):
            continue
        try:
            for item in os.listdir(d):
                lower_item = item.lower()
                if item in ignored_names or item.startswith("~") or item.endswith(".tmp") or "log" in lower_item or "webhook" in lower_item or "panduan" in lower_item:
                    continue
                fp = os.path.normpath(os.path.join(d, item))
                if os.path.isfile(fp):
                    _, ext = os.path.splitext(lower_item)
                    if ext in allowed_exts:
                        try:
                            mtime = os.path.getmtime(fp)
                            if (now - mtime) <= max_age_seconds:
                                candidates.append((mtime, fp))
                        except Exception:
                            pass
        except Exception:
            pass

    if candidates:
        candidates.sort(key=lambda x: x[0], reverse=True)
        return candidates[0][1]
    return None

def fast_intent_detection(text: str) -> Optional[dict]:
    t = text.strip().lower()
    if not t:
        return None

    # 0. Follow-up Pertanyaan File / Hasil Tugas Hermes & Dokumen Terakhir
    file_followup_match = re.search(
        r"\b(?:mana\s+(?:file(?:nya)?|hasil(?:nya)?|pdf(?:nya)?|dokumen(?:nya)?)|filenya\s+mana|minta\s+(?:file(?:nya)?|dokumen(?:nya)?|hasil(?:nya)?)|kirim(?:kan)?\s+(?:file(?:nya)?|dokumen(?:nya)?|hasil(?:nya)?)|belum\s+(?:ada|dapat)\s+file(?:nya)?)\b",
        t, re.I
    )
    if file_followup_match:
        # A. Jika Hermes masih bekerja
        if IS_HERMES_RUNNING.get("running"):
            elapsed = int(time.time() - IS_HERMES_RUNNING.get("start_time", time.time()))
            p_prompt = IS_HERMES_RUNNING.get("prompt", "tugas laptop")
            return {
                "action": "none",
                "action_param": "",
                "task_title": "",
                "mood": "caring",
                "reply": f"Sabar sebentar ya Ferdinand-kun... Hermes masih sedang menyusun dan mengerjakan tugas '{p_prompt[:60]}' di latar belakang laptop (sudah berjalan {elapsed} detik). Begitu selesai, file dan laporannya akan langsung Mahiru kirimkan ke chat WhatsApp ini ya~ 💻⚙️💕",
                "japanese_voice": "もう少しだけ待っててね？今一生懸命作業中だから、終わったらすぐ送るね！"
            }

        # B. Jika Hermes sudah selesai / ada file terbaru
        recent_file = None
        if LAST_HERMES_JOB.get("file_path") and os.path.exists(LAST_HERMES_JOB["file_path"]):
            recent_file = LAST_HERMES_JOB["file_path"]

        if not recent_file:
            recent_file = find_most_recent_user_artifact()

        if recent_file and os.path.exists(recent_file):
            fname = os.path.basename(recent_file)
            return {
                "action": "send_document",
                "action_param": fname,
                "task_title": fname,
                "extra_data": {"resolved": [], "unknown": [], "direct_path": recent_file},
                "mood": "cheerful",
                "reply": f"Ini dia filenya Ferdinand-kun! File '{fname}' langsung Mahiru kirimkan ke chat WhatsApp ini ya~ 📄✨",
                "japanese_voice": "お待たせ！ファイルを送るね、確認してみてね！"
            }
        else:
            return {
                "action": "none",
                "action_param": "",
                "task_title": "",
                "mood": "caring",
                "reply": "Maaf ya Ferdinand-kun, Mahiru belum menemukan file hasil terbaru di laptop. Boleh sebutkan nama file atau minta Mahiru buatkan ulang ya? 💕",
                "japanese_voice": "ごめんね、最新のファイルが見つからなかったの。もう一度作ろうか？"
            }

    # 0. Simpan File / Foto ke Folder Tertentu di Desktop / Downloads / Documents
    if re.search(r"\b(?:simpan|simpen|pindah|pindahin|taruh|masuk(?:kan)?|copy|bikin\s+folder|buatkan\s+folder)\b.*\b(?:folder|desktop|downloads?|dokumen)\b", t) or (("folder" in t) and any(w in t for w in ("simpan", "simpen", "pindah", "pindahin", "taruh", "salin", "masukkan"))):
        from wa_media_memory import parse_folder_target
        parsed_folder, target_root = parse_folder_target(text)
        folder_target_name = parsed_folder or "foto_terbaru"
        return {
            "action": "save_media_folder",
            "action_param": folder_target_name,
            "task_title": folder_target_name,
            "extra_data": {"target_root": target_root, "folder_name": folder_target_name},
            "mood": "cheerful",
            "reply": f"Siap Ferdinand-kun! Semua foto dan file sedang Mahiru simpan rapi ke folder baru '{folder_target_name}' di {target_root.capitalize()} ya! 📁✨",
            "japanese_voice": f"フェルディナンド君、{target_root}のフォルダに写真をしっかり保存しておくね！"
        }

    # 0. Unlock laptop (buka lock / password / nyalakan lagi)
    if re.search(r"\b(unlock|nyalakan\s+lagi|nyalain\s+(lagi|laptop)|bangun(in)?\s+laptop|buka\s+(lock(\s*key)?|kunci(nya)?|layar(nya)?|gembok|laptop)|masukin\s+password)\b", t):
        return {
            "action": "unlock",
            "action_param": "Robotkeren1234567@",
            "task_title": "",
            "mood": "caring",
            "reply": "Mahiru sedang memasukkan password untuk membuka kunci laptop Ferdinand-kun ya... Ditunggu sebentar ya~ 🔓💕",
            "japanese_voice": "今パスワードを入力してロックを解除するね。ちょっと待っててね。"
        }

    # 1. Lock laptop (kunci laptop/layar)
    if re.search(r"\b(lock|kunci\s+(layar|laptop|screen|layarnya))\b", t):
        return {
            "action": "lock",
            "action_param": "",
            "task_title": "",
            "mood": "caring",
            "reply": "Baik Ferdinand-kun, layar laptopnya langsung Mahiru kunci ya biar aman. Mahiru tungguin kamu kembali~ 🔒💕",
            "japanese_voice": "わかったよ。画面をロックしておくね。早く戻ってきてね？"
        }

    # 2. Shutdown laptop
    if re.search(r"\b(matiin\s+laptop|matikan\s+laptop|shutdown|turn\s*off\s*pc|matikan\s+komputer)\b", t):
        return {
            "action": "shutdown",
            "action_param": "",
            "task_title": "",
            "mood": "caring",
            "reply": "Laptop Ferdinand-kun akan segera Mahiru matikan dalam 10 detik ya... Selamat istirahat dan tidur nyenyak Ferdinand-kun~ 💕",
            "japanese_voice": "パソコンの電源を切るね。今日も一日お疲れ様、ゆっくり休んでね。"
        }

    # 3. Cancel shutdown
    if re.search(r"\b(batal(kan)?\s+matiin|cancel\s*shutdown|gak\s+jadi\s+matiin)\b", t):
        return {
            "action": "cancel_shutdown",
            "action_param": "",
            "task_title": "",
            "mood": "cheerful",
            "reply": "Shutdown laptop berhasil dibatalkan kok! Mahiru tetap online nemenin Ferdinand-kun di sini~ ✨",
            "japanese_voice": "よかった、シャットダウンはキャンセルしたよ！ずっとそばにいるからね。"
        }

    # 3.9. Gelapkan Layar / Matikan Layar Doang (Bukan Sleep - Server Tetap 100% Hidup Standby)
    if re.search(r"\b(gelap(kan)?\s+layar|mati(in)?\s+layar|matikan\s+layar|layar\s+(doang\s+)?mati|turn\s*off\s+screen|display\s*off|screen\s*off)\b", t):
        return {
            "action": "screen_off",
            "action_param": "",
            "task_title": "",
            "mood": "caring",
            "reply": "Layar laptop langsung Mahiru gelapkan (display off) ya Ferdinand-kun! Tenang, CPU dan server tetap hidup terus standby kok~ 🌑✨",
            "japanese_voice": "画面を消したよ。サーバーはずっと動いてるから安心してね。"
        }

    # 3.9.1. Nyalakan Layar / Hidupkan Layar
    if re.search(r"\b(nyala(in)?\s+layar|nyalakan\s+layar|hidup(kan)?\s+layar|terang(kan)?\s+layar|bangun(kan)?\s+layar|wake\s*screen|display\s*on|screen\s*on)\b", t):
        return {
            "action": "screen_on",
            "action_param": "",
            "task_title": "",
            "mood": "cheerful",
            "reply": "Layar laptop sudah Mahiru nyalakan kembali! Selamat datang kembali Ferdinand-kun~ ☀️✨",
            "japanese_voice": "画面をつけたよ。おかえり、フェルディナンド君。"
        }

    # 4. Sleep laptop (layar mati hemat daya, sistem & server tetap 100% standby)
    if re.search(r"\b(sleep(\s+laptop)?|tidurin\s+laptop|tidur\s+laptop|laptop\s+sleep|mode\s+sleep|sleep\s+laptop\s+ku(\s+dong)?)\b", t) or t in ("sleep", "tidur", "tidurin"):
        return {
            "action": "sleep",
            "action_param": "",
            "task_title": "",
            "mood": "caring",
            "reply": "Laptop Ferdinand-kun Mahiru tidurkan (mode hemat daya) sekarang ya... Layar mati tapi Mahiru tetap standby temani Ferdinand-kun di HP! Selamat istirahat ya~ 💤💕",
            "japanese_voice": "スリープにしておくね。画面は消すけどずっとそばにいるよ。おやすみなさい。"
        }

    # 5. Restart laptop
    if re.search(r"\b(restart\s+laptop|reboot\s+laptop)\b", t):
        return {
            "action": "restart",
            "action_param": "",
            "task_title": "",
            "mood": "caring",
            "reply": "Laptop Ferdinand-kun sedang direstart dalam 10 detik ya... Ditunggu sebentar ya~ 🔄",
            "japanese_voice": "パソコンを再起動するね。少しだけ待っててね。"
        }

    # 5.0. CCTV & Kamera Laptop (Live View / Snapshot)
    if re.search(r"\b(cctv|kamera\s+laptop|kamera|webcam|foto\s+(?:dari\s+)?kamera|cek\s+kamar|lihat\s+kamar|kondisi\s+kamar)\b", t):
        return {
            "action": "camera_snapshot",
            "action_param": "",
            "task_title": "",
            "mood": "cheerful",
            "reply": "Foto kondisi kamar dari kamera laptop berhasil Mahiru ambilkan ya Ferdinand-kun! 📷🌸",
            "japanese_voice": "はい、ノートパソコンのカメラで今の様子を撮ったよ、フェルディナンド君！"
        }

    # 5.0.1. Pembuatan Dokumen Word (.docx) & Essay Otomatis
    word_create_match = re.search(r"\b(?:bikin(?:kan)?|buat(?:kan)?|tulis(?:kan)?)\s+(?:file\s+)?(?:word|docx|essay|makalah|laporan|artikel|rangkuman|dokumen)(?:\s+(?:tentang|mengenai|topik|judul))?\s+(.+)$", t, re.I)
    if word_create_match:
        full_arg = word_create_match.group(1).strip()
        target_str = ""
        topic = full_arg
        send_split = re.search(r"^(.*?)(?:\s+(?:dan|lalu)?\s*kirim\s+(?:ke|buat)\s+([a-zA-Z0-9\s,\+&]+))$", full_arg, re.I)
        if send_split:
            topic = send_split.group(1).strip()
            target_str = send_split.group(2).strip()
            
        topic = re.sub(r"\b(di\s+word|dalam\s+word|pake\s+word|dong|sayang|ya|tolong|kan)\b", "", topic, flags=re.I).strip()
        resolved_contacts = []
        unknown_contacts = []
        if target_str and target_str.lower() not in ("wa", "saya", "aku", "hp", "ku", "sendiri"):
            raw_targets = re.split(r"[,&]|\s+dan\s+", target_str)
            for tgt in raw_targets:
                tgt_s = tgt.strip()
                if not tgt_s: continue
                found = resolve_contact_number(tgt_s)
                if found:
                    resolved_contacts.append({"query": tgt_s, "phone": found[0], "name": found[1]})
                else:
                    unknown_contacts.append(tgt_s)

        return {
            "action": "create_word_document",
            "action_param": topic or "Dokumen Mahiru",
            "task_title": f"Buat Word: {topic[:30]}",
            "extra_data": {"resolved": resolved_contacts, "unknown": unknown_contacts},
            "mood": "cheerful",
            "reply": f"Siap Ferdinand-kun! Mahiru langsung buatkan file Word (.docx) lengkap dan rapi tentang '{topic}' sekarang ya! Nanti langsung Mahiru kirimkan ke {', '.join([c['name'] for c in resolved_contacts]) if resolved_contacts else 'Ferdinand-kun'}~ 📝📄✨",
            "japanese_voice": "うん！フェルディナンド君のために、今すぐWord文書を作成するね。綺麗に仕上げて送るから待っててね！"
        }

    # 5.1. Tutup / Hapus Tab Browser Aktif (Ctrl + W)
    if re.search(r"\b(tutup\s+tab|hapus\s+tab|close\s+tab|tutupin\s+tab|hapusin\s+tab)(?:\s+(?:ini|itu))?\b", t):
        return {
            "action": "close_tab",
            "action_param": "",
            "task_title": "",
            "mood": "caring",
            "reply": "Tab browser di laptop sudah Mahiru tutupkan ya Ferdinand-kun! 📑❌",
            "japanese_voice": "ブラウザのタブを閉じたよ。"
        }

    # 5.1.1. Compound Command: Pindah Tab/Window + Fullscreen (e.g. dari musik balik lagi ke canva terus langsung fullscreen)
    compound_fs_match = re.search(r"\b(?:balik|pindah|fokus|kembali|ganti)\s+(?:lagi\s+)?(?:ke\s+)?([a-zA-Z0-9_\s]+?)\s+(?:terus\s+langsung|terus|lalu|langsung)\s+(?:full\s*screen|layar\s+penuh)\b", t)
    if compound_fs_match:
        target_app = compound_fs_match.group(1).strip()
        target_app = re.sub(r"\b(dari\s+setel\s+musik|dari\s+musik|setel\s+musik|lagi|ke|terus|lalu|langsung)\b", "", target_app, flags=re.I).strip()
        return {
            "action": "switch_window_fullscreen",
            "action_param": target_app or "canva",
            "task_title": "",
            "mood": "cheerful",
            "reply": f"Siap Ferdinand-kun, Mahiru alihkan fokus ke {target_app or 'Canva'} dan langsung buat Full Screen ya! 🖥️✨",
            "japanese_voice": "画面を切り替えてフルスクリーンにするね！"
        }

    # 5.1.2. Switch Window / Tab Solo (misal: "balik ke canva", "pindah ke canva", "fokus canva", "balik ke tab youtube")
    # 5.1.2.1. Canva Fullscreen Presentasi (Ctrl + Alt + P)
    if re.search(r"\b(canva\s+full\s*screen|present(asi)?\s+canva|present\s+canva|ctrl\s*\+\s*alt\s*\+\s*p|ctrl\s+alt\s+p)\b", t):
        return {
            "action": "canva_fullscreen",
            "action_param": "",
            "task_title": "",
            "mood": "cheerful",
            "reply": "Mode Full Screen Presentasi Canva (Ctrl+Alt+P) sudah Mahiru aktifkan ya Ferdinand-kun! 🎨✨",
            "japanese_voice": "Canvaをフルスクリーンプレゼンテーションにしたよ！"
        }

    # 5.1.2. Switch Window / Tab Solo (misal: "pindah ke tab hermes", "pindah ke tab chrome yang tab 9 router", "balik ke canva", "fokus vscode", "alih ke spotify")
    switch_win_match = re.search(r"\b(?:balik|pindah|fokus|kembali|ganti|alih(?:kan)?|tampilkan)\s+(?:lagi\s+)?(?:ke\s+)?(?:tab\s+|jendela\s+|window\s+|aplikasi\s+|apk\s+)?([a-zA-Z0-9_\s\.\-]+?)(?:\s+(?:ini|itu|dong|ya|sayang))?$", t, re.I)
    if switch_win_match:
        target_app = switch_win_match.group(1).strip()
        # Kecualikan jika target hanyalah kata umum tanpa nama window/tab
        if target_app.lower() not in ("tab", "jendela", "window", "aplikasi", "apk", "layar", "halaman", "sini", "situ", "sana"):
            return {
                "action": "switch_window",
                "action_param": target_app,
                "task_title": "",
                "mood": "cheerful",
                "reply": f"Siap Ferdinand-kun, Mahiru alihkan ke '{target_app}' di laptop ya! 💻✨",
                "japanese_voice": f"{target_app}の画面に切り替えたよ。"
            }

    # 5.1.3. Navigasi Tab Browser (Next Tab / Prev Tab)
    if re.search(r"\b(next\s+tab|tab\s+(berikutnya|selanjutnya|maju)|pindah\s+tab|ganti\s+tab)\b", t):
        return {
            "action": "next_tab",
            "action_param": "",
            "task_title": "",
            "mood": "caring",
            "reply": "Tab browser sudah Mahiru pindah ke tab berikutnya ya Ferdinand-kun! 📑➡️",
            "japanese_voice": "次のタブに切り替えたよ。"
        }
    if re.search(r"\b(prev\s+tab|tab\s+(sebelumnya|mundur|balik)|balik\s+tab)\b", t):
        return {
            "action": "prev_tab",
            "action_param": "",
            "task_title": "",
            "mood": "caring",
            "reply": "Tab browser sudah Mahiru pindah ke tab sebelumnya ya Ferdinand-kun! 📑⬅️",
            "japanese_voice": "前のタブに戻したよ。"
        }

    # 5.1.4. Alt + Tab (Ganti Jendela / Aplikasi Aktif / Pindah ke Target)
    alt_tab_steps_m = re.search(r"\balt\s*tab\s+(\d+)\s*(?:kali|step)?\b", t)
    alt_tab_target = re.search(r"\balt\s*tab\s+(?:ke\s+|sampai\s+(?:ke\s+)?)?([a-zA-Z0-9\s]+?)$", t)
    if alt_tab_steps_m:
        steps_val = alt_tab_steps_m.group(1)
        return {
            "action": "alt_tab_steps",
            "action_param": steps_val,
            "task_title": "",
            "mood": "caring",
            "reply": f"Siap Ferdinand-kun, Mahiru Alt+Tab {steps_val} kali ya! 🔄",
            "japanese_voice": "アプリの画面を切り替えたよ。"
        }
    elif alt_tab_target and alt_tab_target.group(1).strip() not in ("ini", "itu", "dong", "ya", "sayang", "tahan"):
        tgt_win = alt_tab_target.group(1).strip()
        return {
            "action": "switch_window",
            "action_param": tgt_win,
            "task_title": "",
            "mood": "cheerful",
            "reply": f"Siap Ferdinand-kun, Mahiru alihkan langsung ke {tgt_win} ya! 💻✨",
            "japanese_voice": "ウィンドウを切り替えたよ。"
        }
    elif re.search(r"\b(alt\s*tab|ganti\s+(aplikasi|jendela)|pindah\s+aplikasi)\b", t):
        return {
            "action": "alt_tab",
            "action_param": "",
            "task_title": "",
            "mood": "caring",
            "reply": "Jendela aplikasi aktif di laptop sudah Mahiru gantikan ya Ferdinand-kun! 🔄",
            "japanese_voice": "アプリの画面を切り替えたよ。"
        }

    # 5.1.5. Full Screen Universal & Video & Esc (F11 / Tombol F / F5 / Esc)
    if re.search(r"\b(full\s*screen\s+video|video\s+full\s*screen|layar\s+penuh\s+video|full\s*screen\s+yt|fullscreen\s+youtube|pencet\s+f|tekan\s+f|tombol\s+f)\b", t):
        return {
            "action": "fullscreen_video",
            "action_param": "",
            "task_title": "",
            "mood": "caring",
            "reply": "Mode layar penuh video (Tombol F) sudah Mahiru aktifkan ya Ferdinand-kun! 📺✨",
            "japanese_voice": "動画を全画面にしたよ。"
        }
    if re.search(r"\b(tekan\s+esc|pencet\s+esc|tombol\s+esc|escape|exit\s*full\s*screen|keluar\s+(dari\s+)?(full\s*screen|layar\s+penuh|presentasi|slide)|normal\s*screen|esc)\b", t):
        return {
            "action": "esc",
            "action_param": "",
            "task_title": "",
            "mood": "caring",
            "reply": "Tombol Esc berhasil Mahiru tekan untuk Ferdinand-kun! 🖥️",
            "japanese_voice": "解除したよ。"
        }
    if re.search(r"\b(full\s*screen|layar\s+penuh|fullscreen(kan)?|penuhin\s+layar)\b", t):
        sub_p = ""
        if "youtube" in t or "video" in t or "yt" in t:
            sub_p = "yt"
        elif "ppt" in t or "powerpoint" in t or "slide" in t:
            sub_p = "ppt"
        return {
            "action": "fullscreen",
            "action_param": sub_p,
            "task_title": "",
            "mood": "caring",
            "reply": "Mode layar penuh (Full Screen) sudah Mahiru aktifkan ya Ferdinand-kun! 🖥️✨",
            "japanese_voice": "フルスクリーンにしたよ。"
        }

    # 5.1.6. Navigasi Slide PowerPoint (PPT)
    if re.search(r"\b(next\s+(slide|ppt)|slide\s+(berikutnya|selanjutnya|maju)|maju\s+(slide|ppt)|lanjut\s+slide|ppt\s+next)\b", t):
        return {
            "action": "next_slide",
            "action_param": "",
            "task_title": "",
            "mood": "caring",
            "reply": "Slide presentasi berikutnya sudah Mahiru majukan ya Ferdinand-kun! ⏭️📊",
            "japanese_voice": "次のスライドに進めたよ。"
        }
    if re.search(r"\b(prev\s+(slide|ppt)|slide\s+(sebelumnya|mundur)|mundur\s+(slide|ppt)|balik\s+slide|ppt\s+prev)\b", t):
        return {
            "action": "prev_slide",
            "action_param": "",
            "task_title": "",
            "mood": "caring",
            "reply": "Slide presentasi sebelumnya sudah Mahiru mundurkan ya Ferdinand-kun! ⏮️📊",
            "japanese_voice": "前のスライドに戻したよ。"
        }
    if re.search(r"\b(start\s+ppt|mulai\s+(ppt|presentasi|slide)|slide\s*show|slideshow|ppt\s+start)\b", t):
        return {
            "action": "start_ppt",
            "action_param": "",
            "task_title": "",
            "mood": "cheerful",
            "reply": "Slide Show presentasi sudah Mahiru mulai ya Ferdinand-kun! Semangat presentasinya ya~ 📽️✨",
            "japanese_voice": "スライドショーを開始したよ。プレゼン頑張ってね！"
        }

    # 5.2. Tutup Aplikasi Tertentu (Taskkill Aman)
    close_app_match = re.search(r"\b(tutup|close|matiin|kill)\s+(?:aplikasi\s+|app\s+)?(chrome|google\s+chrome|edge|spotify|word|excel|powerpoint|ppt|vscode|vs\s+code|code|notepad|kalkulator|calc|discord|browser|android\s+studio|studio|virtualbox|virtual\s+box|vbox|blender|wsl|ubuntu)\b", t)
    if close_app_match:
        app_target = close_app_match.group(2).strip().lower()
        if "chrome" in app_target or "browser" in app_target:
            app_proc = "chrome"
        elif "edge" in app_target:
            app_proc = "edge"
        elif "spotify" in app_target:
            app_proc = "spotify"
        elif "word" in app_target:
            app_proc = "word"
        elif "excel" in app_target:
            app_proc = "excel"
        elif "powerpoint" in app_target or "ppt" in app_target:
            app_proc = "powerpoint"
        elif "code" in app_target:
            app_proc = "vscode"
        elif "android" in app_target or "studio" in app_target:
            app_proc = "android studio"
        elif "virtual" in app_target or "vbox" in app_target:
            app_proc = "virtualbox"
        elif "blender" in app_target:
            app_proc = "blender"
        elif "wsl" in app_target or "ubuntu" in app_target:
            app_proc = "wsl"
        else:
            app_proc = app_target
        return {
            "action": "close_app",
            "action_param": app_proc,
            "task_title": "",
            "mood": "caring",
            "reply": f"Aplikasi {app_target.title()} di laptop sudah Mahiru tutup ya Ferdinand-kun! ❌",
            "japanese_voice": "アプリを終了したよ。"
        }

    # 5.3. Tutup Jendela Aktif (Alt + F4)
    if re.search(r"\b(tutup\s+jendela|close\s+window|alt\s*f4|tutup\s+program)\b", t):
        return {
            "action": "close_window",
            "action_param": "",
            "task_title": "",
            "mood": "caring",
            "reply": "Jendela aktif di laptop sudah Mahiru tutup ya Ferdinand-kun! ❌",
            "japanese_voice": "アクティブなウィンドウを閉じたよ。"
        }

    # Guard: Jangan pernah memicu musik/youtube jika pesan membicarakan Hermes, debugging, atau obrolan teknis/panjang
    has_hermes = bool(re.search(r"\bhermes\b", t))
    is_discussion = bool(re.search(r"\b(kenapa|mengapa|bingung|benerin|perbaiki|masalah|bug|eror|error|halu|chatgpt|voice|suara|ngomong|bicara|jawaban|tugas|koding|coding|script|program)\b", t))
    is_long_text = len(t.split()) > 10

    # 5.2. Mahiru Media Queue & Dynamic Playlist Engine (Antrean & Playlist Cerdas)
    if not has_hermes and not is_discussion:
        media_platform = "spotify" if re.search(r"\bspotify\b", t, re.I) else "youtube"

        # A. Cek Status Antrean (View Queue) & Daftar Playlist (View Playlist)
        if re.search(r"\b(lihat|cek|tampilkan|status)\s+(antrean|antrian|queue)\b", t, re.I) or t.strip().lower() in ("queue", "antrean", "antrian", "cek queue"):
            return {
                "action": "view_queue",
                "action_param": "",
                "task_title": "",
                "mood": "caring",
                "reply": "Sebentar ya sayang, Mahiru cekkan status lagu yang sedang berputar dan antrean musik di laptop... 🎵✨",
                "japanese_voice": "キューの状況を確認するね。"
            }
        if re.search(r"\b(daftar|list|lihat|tampilkan)\s+play\s*list\b", t, re.I):
            return {
                "action": "view_playlist",
                "action_param": "",
                "task_title": "",
                "mood": "cheerful",
                "reply": "Ini daftar playlist yang tersimpan di Mahiru ya sayang! 🌸",
                "japanese_voice": "プレイリストの一覧だよ。"
            }

        # B. Bikin Playlist Otomatis: 'masukin X sama Y dengan nama playlist Z'
        m_pl1 = re.search(r"(?:masuk(?:in|kan)?|tambah(?:in|kan)?)\s+(.+?)\s+dengan\s+nama\s+play\s*list\s+([a-zA-Z0-9_\-\s]+)", t, re.I)
        if m_pl1:
            raw_songs = m_pl1.group(1).strip()
            pl_name = m_pl1.group(2).strip()
            raw_songs = re.sub(r"^(lagu|musik)\s+", "", raw_songs, flags=re.I)
            songs = [re.sub(r"^(lagu|musik)\s+", "", s.strip(), flags=re.I) for s in re.split(r"\s*(?:,|dan|sama|and|&)\s*", raw_songs) if len(s.strip()) > 1]
            if songs:
                return {
                    "action": "create_playlist",
                    "action_param": json.dumps({"name": pl_name, "songs": songs, "platform": media_platform}),
                    "task_title": "",
                    "mood": "cheerful",
                    "reply": f"Mahiru langsung buatkan playlist '{pl_name.title()}' dengan {len(songs)} lagu untuk Ferdinand-kun ya! 🌸 Tunggu sebentar Mahiru siapkan...",
                    "japanese_voice": "プレイリストを作っておくね！"
                }

        # C. Bikin Playlist Otomatis: 'bikin/buat playlist Z isinya X dan Y'
        m_pl2 = re.search(r"(?:bikin|buat|buatkan|create)\s+play\s*list\s+([a-zA-Z0-9_\-]+)\s+(?:isinya|berisi|dengan lagu|lagu)?\s*(.+)", t, re.I)
        if m_pl2:
            pl_name = m_pl2.group(1).strip()
            raw_songs = m_pl2.group(2).strip()
            songs = [re.sub(r"^(lagu|musik)\s+", "", s.strip(), flags=re.I) for s in re.split(r"\s*(?:,|dan|sama|and|&)\s*", raw_songs) if len(s.strip()) > 1]
            if songs:
                return {
                    "action": "create_playlist",
                    "action_param": json.dumps({"name": pl_name, "songs": songs, "platform": media_platform}),
                    "task_title": "",
                    "mood": "cheerful",
                    "reply": f"Mahiru buatkan playlist '{pl_name.title()}' dengan {len(songs)} lagu untukmu sayang! 🎵✨",
                    "japanese_voice": "プレイリストを作ったよ♪"
                }

        # D. Putar Playlist: 'putar/setel playlist Z'
        m_play_pl = re.search(r"\b(putar|puter(?:in)?|setel|play|mainkan)\s+play\s*list\s+([a-zA-Z0-9_\-]+)", t, re.I)
        if m_play_pl:
            pl_name = m_play_pl.group(2).strip()
            return {
                "action": "play_playlist",
                "action_param": json.dumps({"name": pl_name, "platform": media_platform}),
                "task_title": "",
                "mood": "cheerful",
                "reply": f"Mahiru langsung putarkan playlist '{pl_name.title()}' di laptop Ferdinand-kun ya! Selamat mendengarkan lagunya sayang~ 🎵🌸",
                "japanese_voice": "プレイリストを再生するね！"
            }

        # E. User Rule Khusus: 'nambahin ke playlist youtube/spotify [lagu]' -> Add to Queue
        m_yt_pl_q1 = re.search(r"(?:nambahin|tambah(?:kan|in)?|masuk(?:in|kan)?)\s+ke\s+play\s*list\s+(youtube|yt|spotify)\s+(.+)", t, re.I)
        if m_yt_pl_q1:
            plat = "spotify" if m_yt_pl_q1.group(1).lower() == "spotify" else "youtube"
            song = m_yt_pl_q1.group(2).strip()
            song = re.sub(r"^(lagu|musik)\s+", "", song, flags=re.I).strip()
            return {
                "action": "add_to_queue",
                "action_param": json.dumps({"query": song, "platform": plat}),
                "task_title": "",
                "mood": "cheerful",
                "reply": f"Mahiru masukkan '{song}' ke antrean lagu berikutnya di {plat.title()} laptop Ferdinand-kun ya! Tanpa buka tab baru, otomatis berputar setelah lagu selesai~ 🎶💕",
                "japanese_voice": "キューに追加したよ。次の曲として流れるね♪"
            }

        m_yt_pl_q2 = re.search(r"(?:nambahin|tambah(?:kan|in)?|masuk(?:in|kan)?)\s+(?:lagu\s+|musik\s+)?(.+?)\s+ke\s+play\s*list\s+(youtube|yt|spotify)", t, re.I)
        if m_yt_pl_q2:
            plat = "spotify" if m_yt_pl_q2.group(2).lower() == "spotify" else "youtube"
            song = m_yt_pl_q2.group(1).strip()
            song = re.sub(r"^(lagu|musik)\s+", "", song, flags=re.I).strip()
            return {
                "action": "add_to_queue",
                "action_param": json.dumps({"query": song, "platform": plat}),
                "task_title": "",
                "mood": "cheerful",
                "reply": f"Mahiru masukkan '{song}' ke antrean lagu berikutnya di {plat.title()} laptop Ferdinand-kun ya! Otomatis berputar setelah lagu selesai~ 🎶💕",
                "japanese_voice": "キューに追加したよ。次の曲として流れるね♪"
            }

        # F. Tambahkan Lagu ke Playlist Kustom (bukan youtube/spotify)
        m_cust_pl1 = re.search(r"(?:masuk(?:in|kan)?|tambah(?:in|kan)?|nambahin)\s+(?:lagu\s+|musik\s+)?(.+?)\s+ke\s+play\s*list\s+([a-zA-Z0-9_\-]+)", t, re.I)
        if m_cust_pl1 and m_cust_pl1.group(2).lower() not in ("youtube", "yt", "spotify"):
            pl_name = m_cust_pl1.group(2).strip().lower()
            song = m_cust_pl1.group(1).strip()
            song = re.sub(r"^(lagu|musik)\s+", "", song, flags=re.I).strip()
            return {
                "action": "add_to_playlist",
                "action_param": json.dumps({"playlist": pl_name, "song": song, "platform": media_platform}),
                "task_title": "",
                "mood": "cheerful",
                "reply": f"Mahiru tambahkan lagu '{song}' ke playlist '{pl_name.title()}' ya sayang! 🎵✨",
                "japanese_voice": "プレイリストに追加したよ。"
            }

        # G. Tambahkan ke Antrean Umum (YouTube / Spotify)
        m_q1 = re.search(r"(?:tambah(?:kan|in)?|masuk(?:in|kan)?)\s+(?:ke\s+)?(?:antrean|antrian|queue)\s*(?:youtube|yt|spotify)?\s*[:\-]?\s*(.+)", t, re.I)
        if m_q1:
            song = m_q1.group(1).strip()
            song = re.sub(r"\b(di|ke)\s+(youtube|yt|spotify)\b", "", song, flags=re.I).strip()
            song = re.sub(r"^(lagu|musik)\s+", "", song, flags=re.I).strip()
            return {
                "action": "add_to_queue",
                "action_param": json.dumps({"query": song, "platform": media_platform}),
                "task_title": "",
                "mood": "cheerful",
                "reply": f"Mahiru masukkan '{song}' ke antrean {media_platform.title()} laptop ya! Lagu ini otomatis diputar setelah lagu yang sedang berputar selesai~ 🎶💕",
                "japanese_voice": "次の曲としてキューに追加したよ♪"
            }

        m_q_dir = re.search(r"\b(?:antre(?:kan)?|antri(?:kan)?|queue)\s+(?:lagu\s+|musik\s+)?(.+)", t, re.I)
        if m_q_dir:
            song = m_q_dir.group(1).strip()
            song = re.sub(r"\b(di|ke)\s+(youtube|yt|spotify)\b", "", song, flags=re.I).strip()
            song = re.sub(r"^(lagu|musik)\s+", "", song, flags=re.I).strip()
            return {
                "action": "add_to_queue",
                "action_param": json.dumps({"query": song, "platform": media_platform}),
                "task_title": "",
                "mood": "cheerful",
                "reply": f"Mahiru antrekan '{song}' di {media_platform.title()} laptop Ferdinand-kun ya! Nanti langsung nyambung setelah lagunya selesai~ 🎶✨",
                "japanese_voice": "キューに追加したよ！"
            }

        m_q2 = re.search(r"(.+?)\s+(?:tambah(?:kan|in)?|masuk(?:in|kan)?)\s+ke\s+(?:antrean|antrian|queue)\s*(?:dong|ya|tolong|kan)?$", t, re.I)
        if m_q2:
            song = m_q2.group(1).strip()
            song = re.sub(r"^(lagu|musik)\s+", "", song, flags=re.I).strip()
            return {
                "action": "add_to_queue",
                "action_param": json.dumps({"query": song, "platform": media_platform}),
                "task_title": "",
                "mood": "cheerful",
                "reply": f"Mahiru masukkan '{song}' ke antrean {media_platform.title()} ya! Otomatis diputar berikutnya sayang~ 🎶💕",
                "japanese_voice": "キューに追加したよ♪"
            }

    # 5.3. Spotify Music Launcher (Prioritas sebelum YouTube)
    is_spotify = bool(re.search(r"\b(spotify)\b", t))
    if not has_hermes and not is_discussion and not is_long_text and is_spotify and any(k in t for k in ("setel", "putar", "puterin", "play", "dengerin", "nyalain", "lagu", "musik", "buka")):
        clean_s = re.sub(r"\b(di|ke|lewat|dari)\s+spotify\b", " ", t, flags=re.I)
        clean_s = re.sub(r"\bspotify\b", " ", clean_s, flags=re.I)
        clean_s = re.sub(r"\b(buka|bukain|open|setel(kan)?|putar(kan)?|puterin|play|dengerin|nyalain)\b", " ", clean_s, flags=re.I)
        clean_s = re.sub(r"\b(lagu|musik|track|album)\b", " ", clean_s, flags=re.I)
        clean_s = re.sub(r"\b(tolong|dong|coba|sayang|nih|kan|sih|ya|bro)\b", " ", clean_s, flags=re.I)
        clean_s = re.sub(r"[^a-zA-Z0-9\s\-]", " ", clean_s)
        clean_s = re.sub(r"\s+", " ", clean_s).strip()
        return {
            "action": "play_spotify",
            "action_param": clean_s,
            "task_title": "",
            "mood": "cheerful",
            "reply": f"Mahiru langsung carikan dan putar '{clean_s or 'lagunya'}' di Spotify laptop Ferdinand-kun ya! Selamat mendengarkan lagunya~ 🎵💚",
            "japanese_voice": "Spotifyで再生するよ。楽しんでね♪"
        }

    # 6. YouTube & Setel Musik (Smart Extraction & Direct Video Launcher)
    is_yt = bool(re.search(r"\b(youtube|yt)\b", t))
    has_music_kw = bool(re.search(r"\b(lagu|musik|video|soundtrack|ost|playlist|audio|track|album)\b", t))
    is_explicit_music_cmd = bool(re.search(r"\b(setel|putar|puterin|play)\b", t))
    is_music = (is_explicit_music_cmd and not is_discussion) or (has_music_kw and any(k in t for k in ("dengerin", "nyalain", "setel", "putar", "play")))

    has_close_instruction = bool(re.search(r"\b(sisain|sisanya|tutup|close|matiin)\b", t))
    if not has_hermes and not is_spotify and not has_close_instruction and not is_discussion and not is_long_text and (is_yt or (is_music and not re.search(r"\b(word|excel|vscode|app|aplikasi|notepad|chrome|powerpoint|ppt)\b", t))):
        clean_q = re.sub(r"\b(di|ke|lewat|dari)\s+(youtube|yt)\b", " ", t, flags=re.I)
        clean_q = re.sub(r"\b(youtube|yt)\b", " ", clean_q, flags=re.I)
        clean_q = re.sub(r"\b(buka|bukain|open)\b", " ", clean_q, flags=re.I)
        clean_q = re.sub(r"\b(setel(kan)?|putar(kan)?|puterin|play|dengerin|nyalain)\b", " ", clean_q, flags=re.I)
        clean_q = re.sub(r"\b(lagu|musik|video|soundtrack|ost)\b", " ", clean_q, flags=re.I)
        clean_q = re.sub(r"\b(tolong|dong|coba|sayang|nih|kan|sih|ya|bro|min)\b", " ", clean_q, flags=re.I)
        clean_q = re.sub(r"[^a-zA-Z0-9\s\-]", " ", clean_q)
        clean_q = re.sub(r"\s+", " ", clean_q).strip()

        if clean_q and len(clean_q) > 1:
            return {
                "action": "play_youtube",
                "action_param": clean_q,
                "task_title": "",
                "mood": "cheerful",
                "reply": f"Mahiru carikan dan langsung putar '{clean_q}' di YouTube laptop Ferdinand-kun ya! Selamat mendengarkan lagunya Ferdinand-kun~ 🎵💕",
                "japanese_voice": f"フェルディナンド君、ノートパソコンのユーチューブで「{clean_q}」を今すぐ再生しますね。ゆっくり楽しんでくださいね♪"
            }
        elif is_yt:
            return {
                "action": "open_browser",
                "action_param": "https://www.youtube.com",
                "task_title": "",
                "mood": "cheerful",
                "reply": "Mahiru sudah bukain YouTube di laptop Ferdinand-kun ya~ Mau setel musik apa nih? 🎵💕",
                "japanese_voice": "フェルディナンド君、ノートパソコンのユーチューブを開きましたよ。どんな音楽を聴きたいですか？"
            }

    # 7. Buka Aplikasi Khusus (Spotify, Word, Excel, VS Code, dll)
    app_alias_map = {
        "word": "word", "ms word": "word", "microsoft word": "word", "winword": "word",
        "spotify": "spotify",
        "excel": "excel", "ms excel": "excel", "microsoft excel": "excel",
        "powerpoint": "powerpoint", "ppt": "powerpoint", "ms powerpoint": "powerpoint",
        "vscode": "vscode", "vs code": "vscode", "visual studio code": "vscode", "code": "vscode",
        "chrome": "chrome", "google chrome": "chrome",
        "edge": "edge", "notepad": "notepad", "catatan": "notepad",
        "calculator": "calc", "kalkulator": "calc", "calc": "calc",
        "discord": "discord", "explorer": "explorer", "file manager": "explorer",
        "task manager": "taskmgr", "taskmgr": "taskmgr",
        "android studio": "android studio", "android": "android studio", "studio": "android studio",
        "wsl": "wsl", "ubuntu": "wsl", "linux": "wsl",
        "virtualbox": "virtualbox", "virtual box": "virtualbox", "vbox": "virtualbox",
        "blender": "blender"
    }
    app_match = re.search(r"\b(buka|bukain|jalankan|nyalain|open|start)\s+([a-zA-Z0-9\s]+?)(?:\s+(?:dong|sayang|tolong|kan|ya))?$", t, re.I)
    if app_match:
        cand = app_match.group(2).strip().lower()
        for alias, app_name in app_alias_map.items():
            if cand == alias or cand.startswith(alias):
                nice_name = app_name.capitalize()
                if app_name == "word": nice_name = "Microsoft Word"
                elif app_name == "vscode": nice_name = "VS Code"
                elif app_name == "spotify": nice_name = "Spotify"
                elif app_name == "android studio": nice_name = "Android Studio"
                elif app_name == "wsl": nice_name = "WSL (Linux Ubuntu)"
                elif app_name == "virtualbox": nice_name = "VirtualBox"
                elif app_name == "blender": nice_name = "Blender"
                return {
                    "action": "open_app",
                    "action_param": app_name,
                    "task_title": "",
                    "mood": "cheerful",
                    "reply": f"Aplikasi {nice_name} sudah langsung Mahiru bukakan di laptop Ferdinand-kun! 💻✨",
                    "japanese_voice": "アプリを開いたよ！無理しないで頑張ってね。"
                }

    # 8. Buka browser / web umum
    if re.search(r"\b(buka\s+browser|buka\s+chrome|buka\s+google|buka\s+web)\b", t):
        clean_q = re.sub(r"(buka\s+browser|buka\s+chrome|buka\s+google|buka\s+web|tolong|dong|sayang)", " ", t).strip()
        if clean_q and ("http" in clean_q or ".com" in clean_q or ".id" in clean_q):
            target_url = clean_q
        elif clean_q:
            target_url = f"https://www.google.com/search?q={urllib.parse.quote(clean_q)}"
        else:
            target_url = "https://www.google.com"
        return {
            "action": "open_browser",
            "action_param": target_url,
            "task_title": "",
            "mood": "cheerful",
            "reply": "Mahiru sudah bukain browser di laptop Ferdinand-kun ya~ 🌐",
            "japanese_voice": "ブラウザを開いたよ。何を見るのかな？"
        }

    # 9. Screenshot & Active window
    if re.search(r"\b(screenshot|tangkapan\s+layar|foto\s+layar|lagi\s+buka\s+apa|cek\s+layar)\b", t):
        return {
            "action": "screenshot",
            "action_param": "",
            "task_title": "",
            "mood": "caring",
            "reply": "Ini tangkapan layar laptop Ferdinand-kun saat ini ya... Mahiru pantau terus kok! 📸",
            "japanese_voice": "はい、今の画面のスクリーンショットだよ。"
        }

    # 10. Status Laptop & Baterai
    if re.search(r"\b(status\s+laptop|kondisi\s+laptop|baterai\s+berapa|cek\s+laptop)\b", t):
        return {
            "action": "status",
            "action_param": "",
            "task_title": "",
            "mood": "caring",
            "reply": "Ini status kondisi laptop Ferdinand-kun saat ini ya~ 💕",
            "japanese_voice": "今のパソコンの状態を教えるね。確認してみてね。"
        }

    # 11. Kontrol Volume & Media
    if re.search(r"\b(volume\s+up|besarkan\s+volume|kerasin\s+suara|tambah\s+volume)\b", t):
        return {"action": "volume_up", "action_param": "", "task_title": "", "mood": "caring", "reply": "Volume laptop sudah Mahiru besarkan ya Ferdinand-kun! 🔊", "japanese_voice": "音量を少し大きくしたよ！"}
    if re.search(r"\b(volume\s+down|kecilkan\s+volume|pelanin\s+suara|kurangi\s+volume)\b", t):
        return {"action": "volume_down", "action_param": "", "task_title": "", "mood": "caring", "reply": "Volume laptop sudah Mahiru kecilkan ya Ferdinand-kun! 🔉", "japanese_voice": "音量を少し小さくしたよ。"}
    if re.search(r"\b(mute\s+laptop|bisukan|unmute)\b", t):
        return {"action": "mute", "action_param": "", "task_title": "", "mood": "caring", "reply": "Audio laptop sudah Mahiru mute/unmute ya Ferdinand-kun! 🔇", "japanese_voice": "音声をミュートしたよ。"}
    if re.search(r"\b(play\s+lagu|pause\s+lagu|jeda\s+lagu|lanjut\s+lagu|pause\s+media|play\s+media)\b", t):
        return {"action": "play_pause", "action_param": "", "task_title": "", "mood": "caring", "reply": "Media di laptop sudah Mahiru play/pause ya Ferdinand-kun! ⏯️", "japanese_voice": "メディアを再生、または一時停止したよ。"}
    if re.search(r"\b(next\s+lagu|skip\s+lagu|ganti\s+lagu|lagu\s+selanjutnya)\b", t):
        return {"action": "next_track", "action_param": "", "task_title": "", "mood": "cheerful", "reply": "Lagu di laptop sudah diganti ke track berikutnya ya Ferdinand-kun! ⏭️", "japanese_voice": "次の曲にスキップしたよ！"}
    if re.search(r"\b(prev\s+lagu|lagu\s+sebelumnya)\b", t):
        return {"action": "prev_track", "action_param": "", "task_title": "", "mood": "cheerful", "reply": "Lagu di laptop sudah diputar ke track sebelumnya ya Ferdinand-kun! ⏮️", "japanese_voice": "前の曲に戻したよ。"}

    # 11b. Ringing Laptop & Ringing Phone (Fitur Saling Membunyikan / Pencarian Perangkat)
    if re.search(r"\b(bunyi(?:in|kan)?\s+laptop|ring\s+laptop|alarm\s+laptop|cari\s+laptop|dimana\s+laptop)\b", t):
        return {
            "action": "ring_laptop",
            "action_param": "",
            "task_title": "",
            "mood": "caring",
            "reply": "Laptop sekarang sedang berdering keras dengan volume maksimal Ferdinand-kun! 🔔📢 Segera temukan laptopmu ya~ Kalau sudah ketemu, bilang 'stop alarm' untuk mematikannya!",
            "japanese_voice": "パソコンのアラームを最大音量で鳴らしたよ！早く見つけてね。"
        }
    if re.search(r"\b(stop\s+(?:alarm|ring|bunyi)|mati(?:in|kan)?\s+alarm|diam\s+laptop|hentikan\s+alarm)\b", t):
        return {
            "action": "stop_ring_laptop",
            "action_param": "",
            "task_title": "",
            "mood": "caring",
            "reply": "Alarm dering laptop sudah Mahiru matikan ya Ferdinand-kun! 🔕 Senang laptopnya sudah ketemu~",
            "japanese_voice": "アラームを止めたよ、見つかってよかったね。"
        }
    if re.search(r"\b(bunyi(?:in|kan)?\s+(?:hp|ponsel|telepon)|ring\s+(?:hp|phone)|alarm\s+hp|cari\s+hp|dimana\s+hp)\b", t):
        return {
            "action": "ring_phone",
            "action_param": "",
            "task_title": "",
            "mood": "caring",
            "reply": "Mahiru sudah kirimkan sinyal darurat ke hapemu Ferdinand-kun! 📱🚨 Cek hapemu ya, semoga cepat ketemu~",
            "japanese_voice": "スマホに緊急信号を送ったよ！確認してみてね。"
        }

    # 12. Daftar Tugas / Jadwal / Sisa Waktu Deadline
    if re.search(r"\b(daftar\s+tugas|jadwal\s+tugas|cek\s+tugas|sisa\s+tugas|lihat\s+tugas|to\s*do\s*list|kirim\s+jadwal|deadline\s+berapa\s+lama|berapa\s+lama\s+lagi)\b", t):
        return {
            "action": "list_tasks",
            "action_param": "",
            "task_title": "",
            "mood": "caring",
            "reply": "Ini daftar sisa tugas aktif Ferdinand-kun ya... Tetap semangat, jangan dipaksain kalau capek ya~ 📝💕",
            "japanese_voice": "これが今のやることリストだよ。無理しすぎちゃダメだからね。"
        }

    # 13. Selesaikan / Centang Tugas (Smart Fast-Path)
    if (re.search(r"\b(?:tugas\s+.*?\s+)?(?:sudah|udah)?\s*(?:selesai|beres|kelar|tuntas)\b", t, re.I) or
        re.search(r"\b(?:selesai(?:kan)?|centang|tandai\s+selesai|tuntaskan)\s+(?:tugas)?\b", t, re.I)) and not re.search(r"\b(?:tambah(?:kan|in)?|ada\s+tugas|bikin\s+tugas|buat\s+tugas)\b", t, re.I):
        target = find_matching_task(text, pending_only=True)
        if target:
            reply_msg = f"Horeee! Tugas '{target['title']}' sudah Mahiru tandai selesai ya Ferdinand-kun~ Hebat banget sayangku, satu beban tugas tuntas! Sekarang istirahat atau minum yang segar dulu ya~ 🍵🥰✨"
            jp_msg = "フェルディナンド君、タスク完了お疲れ様！本当にすごいよ、えらいね！"
        else:
            reply_msg = "Ferdinand-kun mau tandai tugas yang mana nih? Di daftar tugas aktif belum ada yang pas namanya sayang~ Coba sebutkan judul tugasnya ya! 💕"
            jp_msg = "どのタスクを完了にする？教えてね！"
        return {
            "action": "complete_task",
            "task_title": target["title"] if target else "",
            "action_param": str(target["id"]) if target else "",
            "mood": "cheerful",
            "reply": reply_msg,
            "japanese_voice": jp_msg
        }

    # 13b. Ubah / Update Deadline, Prioritas, Judul, Keterangan Tugas (Smart Fast-Path)
    if (re.search(r"\b(?:ubah|ganti|edit|perbarui|update|undurkan|majukan)\s+(?:deadline|batas\s+waktu|prioritas|judul|keterangan|catatan|tugas)\b", t, re.I) or
        re.search(r"\b(?:deadline|prioritas|judul|keterangan|catatan)\s+.*?\s+(?:diubah|diganti|diupdate|jadi|menjadi)\b", t, re.I)) and not re.search(r"\b(?:tambah(?:kan|in)?\s+tugas|ada\s+tugas\s+baru|bikin\s+tugas\s+baru|catat\s+tugas\s+baru)\b", t, re.I):
        target = find_matching_task(text, pending_only=True)
        if target:
            fields, details = parse_task_update(text, target)
            detail_str = "; ".join(details) if details else "Rincian tugas disesuaikan"
            reply_msg = f"Siap Ferdinand-kun! Tugas '{target['title']}' sudah Mahiru perbarui ya ({detail_str}). Mahiru sesuaikan juga jadwal pengingatnya biar sayang selalu on-track! 💕"
            jp_msg = "了解だよ！タスクの内容をしっかり変更しておいたよ。"
        else:
            reply_msg = "Ferdinand-kun mau ubah tugas yang mana nih sayang? Mahiru belum menemukan tugas aktif yang cocok namanya. Coba cek daftar tugas dulu ya~ 💕"
            jp_msg = "どのタスクを変更するか教えてね？"
        return {
            "action": "update_task",
            "task_title": target["title"] if target else "",
            "action_param": str(target["id"]) if target else "",
            "mood": "caring",
            "reply": reply_msg,
            "japanese_voice": jp_msg
        }

    # 13c. Hapus / Batalkan Tugas (Smart Fast-Path)
    if re.search(r"\b(?:hapus|delete|batal(?:kan)?)\s+tugas\b", t, re.I):
        target = find_matching_task(text, pending_only=False)
        if target:
            reply_msg = f"Baik Ferdinand-kun, tugas '{target['title']}' sudah Mahiru hapus dari daftar ya. Tenang aja sayang, tugasnya nggak bakal ganggu lagi~ ✨"
            jp_msg = "タスクをリストから削除したよ！"
        else:
            reply_msg = "Tugas yang ingin dihapus belum ketemu di daftar sayang. Coba periksa lagi nama tugasnya ya~ 💕"
            jp_msg = "削除するタスクが見つからなかったよ。"
        return {
            "action": "delete_task",
            "task_title": target["title"] if target else "",
            "action_param": str(target["id"]) if target else "",
            "mood": "caring",
            "reply": reply_msg,
            "japanese_voice": jp_msg
        }

    # 13d. Tambah / Catat Tugas Baru (Smart Fast-Path)
    if re.search(r"\b(tambah(?:kan|in)?\s+(?:tugas|deadline|jadwal)(?:\s+baru)?|ada\s+(?:tugas|deadline|jadwal)(?:\s+baru)?|catat(?:kan|in)?\s+(?:tugas|deadline|jadwal)(?:\s+baru)?|ing(?:at|et)(?:in|kan)?\s+(?:tugas|deadline|jadwal)(?:\s+baru)?|bikin(?:kan|in)?\s+(?:tugas|deadline|jadwal)(?:\s+baru)?|buat(?:kan|in)?\s+(?:tugas|deadline|jadwal)(?:\s+baru)?)\b", t):
        smart = parse_smart_task(text)
        due_dt = smart["due_dt"]
        diff = due_dt - datetime.now()
        days_rem = diff.days
        hours_rem = int(diff.seconds // 3600)
        time_rem_str = f"{days_rem} hari {hours_rem} jam lagi" if days_rem > 0 else f"{hours_rem} jam lagi"
        day_names_id = ["Senin", "Selasa", "Rabu", "Kamis", "Jumat", "Sabtu", "Minggu"]
        due_human = f"{day_names_id[due_dt.weekday()]}, {due_dt.strftime('%d %b %Y')} jam {due_dt.strftime('%H:%M')} WIB"
        priority_map_label = {
            1: "P1 (Santai 🌸)",
            2: "P2 (Sedang ✨)",
            3: "P3 (Penting ⚡)",
            4: "P4 (DARURAT 🔥)"
        }
        p_label = priority_map_label.get(smart["priority"], "P2 (Sedang ✨)")
        
        reply_msg = (
            f"Siap Ferdinand-kun! Tugas '{smart['title']}' sudah Mahiru catat rapi dengan prioritas {p_label}. "
            f"Rinciannya: {smart['notes']}. "
            f"Batas waktunya hari {due_human} ({time_rem_str}). "
            f"Mahiru bakal selalu temani dan ingetin Ferdinand-kun ya~ Ganbatte kudasai ne! 💕"
        )
        return {
            "action": "add_task",
            "task_title": smart["title"],
            "task_notes": smart["notes"],
            "task_due_date": smart["due_date"],
            "task_priority": smart["priority"],
            "task_theme": smart["theme"],
            "mood": "caring",
            "reply": reply_msg,
            "japanese_voice": "了解だよ！新しいタスクをしっかり登録したよ。一緒に頑張ろうね！"
        }

    # 14. Simpan / Catat Kontak Teman ke Database
    if re.search(r"\b(simpan|catat|ingat|tambah(?:kan)?)\s+(?:nomor|no\s*hp|kontak)\b", t, re.I):
        pattern = r"([a-zA-Z\s]+?)\s*(?:nomornya|no(?:mor)?|:|=|adalah)?\s*(\+?62\d+|08\d{7,13})"
        clean_t = re.sub(r"^(?:simpan|catat|ingat|tambah(?:kan)?)\s+(?:nomor|no\s*hp|kontak)?\s*", "", t, flags=re.I).strip()
        matches = re.findall(pattern, clean_t)
        saved_list = []
        if matches:
            conn = get_db()
            c = conn.cursor()
            now_iso = datetime.now().isoformat()
            for name, num in matches:
                clean_name = name.strip(" ,:=-")
                clean_name = re.sub(r"\b(dan|juga|serta)\b", "", clean_name, flags=re.I).strip()
                clean_num = num.replace("+", "").replace("-", "").replace(" ", "").strip()
                if clean_num.startswith("08"):
                    clean_num = "628" + clean_num[2:]
                if clean_name and len(clean_num) >= 9:
                    c.execute("""
                        INSERT INTO contacts (name, phone, jid, notes, created_at, updated_at)
                        VALUES (?, ?, ?, '', ?, ?)
                        ON CONFLICT(phone) DO UPDATE SET
                            name = excluded.name,
                            jid = excluded.jid,
                            updated_at = excluded.updated_at
                    """, (clean_name.title(), clean_num, f"{clean_num}@s.whatsapp.net", now_iso, now_iso))
                    saved_list.append(f"• {clean_name.title()} ({clean_num})")
            conn.commit()
            conn.close()

        if saved_list:
            saved_str = "\n".join(saved_list)
            return {
                "action": "save_contact",
                "action_param": "",
                "task_title": "",
                "mood": "cheerful",
                "reply": f"Sudah Mahiru simpan rapi ke buku kontak ya sayang! 📖✨\n{saved_str}\nSekarang kamu bisa langsung suruh Mahiru kirim pesan pakai nama mereka~",
                "japanese_voice": "連絡先をしっかり登録しておいたよ！いつでも呼んでね。"
            }

    # 15. Kirim Pesan WhatsApp ke Kontak / Teman (Multi-Contact & Contact Name Resolver)
    # Mencakup variasi: coba tes deh ngomong ke Mathew, ngomong ke Mathew, bilang ke Basayev, sampaikan ke..., wa si..., chat...
    send_verb_pat = r"^(?:ok\s+|coba\s+(?:tes\s+(?:deh\s+)?)?)?(?:kirim\s+(?:pesan(?:\s+dan\s+vn|\s+suara)?|wa(?:\s+dan\s+vn)?|chat(?:\s+dan\s+vn)?|vn(?:\s+dan\s+(?:pesan|wa|teks))?|voice\s*note)?|chat|wa|vn|ngomong|bilang|sampaikan)(?:\s+(?:ke|sama|pada|untuk))?\s+(?:(?:si|kak|bang|mas|mbak|bro|teman)\s+)?"
    m_send_verb = re.match(send_verb_pat, t, re.I)
    INVALID_CONTACT_WORDS = {"ini", "itu", "tersebut", "laptop", "desktop", "komputer", "pc", "hp", "clipboard", "folder", "sini", "situ", "sana", "file", "vn", "foto", "gambar", "video", "dokumen", "pesan", "destkop"}
    if m_send_verb and not re.search(r"\b(file|dokumen|doc|pdf|txt|makalah|laporan|laptop|desktop|destkop|clipboard|folder)\b", t, re.I):
        rest = t[m_send_verb.end():].strip()
        if rest:
            target_str = ""
            msg_body = ""
            sep_kw = re.search(r"\s+(?:ngomong|bilang|isinya)\s*[:=]?\s*|\s+pesan(?:nya)?(?:\s+ini)?\s*[:=]\s*", rest, re.I)
            sep_punc = re.search(r"[:=\n]+", rest)
            
            if sep_kw and (not sep_punc or sep_kw.start() < sep_punc.start()):
                target_str = rest[:sep_kw.start()].strip()
                msg_body = rest[sep_kw.end():].strip()
            elif sep_punc:
                target_str = rest[:sep_punc.start()].strip()
                msg_body = rest[sep_punc.end():].strip()
            else:
                words = rest.split()
                if len(words) >= 2:
                    target_str = words[0]
                    msg_body = " ".join(words[1:])
                else:
                    target_str = rest
                    msg_body = ""
            
            target_str = target_str.rstrip(".,!?")
            msg_body = re.sub(r"^(?:(?:pesan(?:nya)?\s*)?(?:ini)?\s*[:=]?\s*)+", "", msg_body, flags=re.I).strip(" :\"'\n")

            # Cek apakah pengguna minta VN / Voice Note
            is_vn = bool(re.search(r"\b(vn|voice\s*note|pesan\s*suara|suara|audio|sekalian\s+vn)\b", t, re.I))
            clean_msg_body = re.sub(r"\s*(?:sekalian|sama|beserta)?\s*(?:kirim|sertakan)?\s*(?:vn|voice\s*note|pesan\s*suara)(?:\s*nya)?(?:\s*juga)?\s*$", "", msg_body, flags=re.I).strip(" :\"'\n")
            if clean_msg_body:
                msg_body = clean_msg_body
            
            if target_str and msg_body and target_str.lower() not in INVALID_CONTACT_WORDS:
                raw_targets = re.split(r"[,&]|\s+dan\s+", target_str)
                targets = [x.strip() for x in raw_targets if x.strip() and x.strip().lower() not in INVALID_CONTACT_WORDS]
                
                resolved_contacts = []
                ambiguous_contacts = []
                unknown_contacts = []
                
                for tgt in targets:
                    found = resolve_contact_number(tgt)
                    if found:
                        if isinstance(found, tuple) and found[0] == "AMBIGUOUS":
                            ambiguous_contacts.append((tgt, found[1]))
                        else:
                            resolved_contacts.append({"query": tgt, "phone": found[0], "name": found[1]})
                    else:
                        unknown_contacts.append(tgt)
                        
                if ambiguous_contacts:
                    tgt_name, matches = ambiguous_contacts[0]
                    match_str = ", ".join([f"{m['name']} ({m['phone']})" for m in matches[:4]])
                    return {
                        "action": "none",
                        "action_param": "",
                        "task_title": "",
                        "mood": "caring",
                        "reply": f"Sayang, untuk '{tgt_name}' di buku kontak ada beberapa nama yang mirip nih:\n{match_str}\nMau kirim ke yang mana sayang? Tolong sebutkan nama lengkapnya ya~ 💕",
                        "japanese_voice": "どれに送るか教えてね？"
                    }
                elif resolved_contacts:
                    contact_names = ", ".join([c["name"] for c in resolved_contacts])
                    vn_label = " dan Voice Note 🎙️" if is_vn else ""
                    return {
                        "action": "send_wa",
                        "action_param": json.dumps(resolved_contacts),
                        "task_title": msg_body,
                        "extra_data": {"resolved": resolved_contacts, "unknown": unknown_contacts, "send_vn": is_vn},
                        "mood": "caring",
                        "reply": f"Siap sayang, pesan{vn_label} untuk {contact_names} sudah Mahiru proses kirimkan ya! 💌✨\nIsi pesan: \"{msg_body}\"",
                        "japanese_voice": "メッセージをちゃんとお友達に送っておいたよ！安心してね。"
                    }
                elif unknown_contacts:
                    unk_str = ", ".join(unknown_contacts)
                    return {
                        "action": "none",
                        "action_param": "",
                        "task_title": "",
                        "mood": "shy",
                        "reply": f"Sayangku, Mahiru belum punya nomor WhatsApp {unk_str} di buku kontak... 🥺 Boleh sebutin nomornya misal: \"simpan nomor {unknown_contacts[0]} 08xxx\"? Nanti langsung Mahiru catat dan kirimkan pesannya! 💕",
                        "japanese_voice": "ごめんね、お友達の電話番号がまだ登録されていないみたい…教えてくれる？"
                    }

    # 15b. Kirim File / Dokumen ke Kontak atau ke WA Pengguna
    file_cmd_match = re.search(r"(?:ok\s+)?(?:kirim|share|bagikan)\s+(?:file|dokumen|doc|pdf|txt|makalah|laporan)\s+([a-zA-Z0-9\.\-_\s]+?)(?:\s+(?:ke|buat)\s+([a-zA-Z0-9\s,\+&]+))?$", t, re.I)
    if file_cmd_match:
        file_query = file_cmd_match.group(1).strip()
        target_str = (file_cmd_match.group(2) or "").strip()
        resolved_contacts = []
        unknown_contacts = []
        if target_str and target_str.lower() not in ("wa", "saya", "aku", "hp", "ku", "sendiri"):
            raw_targets = re.split(r"[,&]|\s+dan\s+", target_str)
            for tgt in raw_targets:
                tgt_s = tgt.strip()
                if not tgt_s: continue
                found = resolve_contact_number(tgt_s)
                if found:
                    resolved_contacts.append({"query": tgt_s, "phone": found[0], "name": found[1]})
                else:
                    unknown_contacts.append(tgt_s)
                    
        return {
            "action": "send_document",
            "action_param": file_query,
            "task_title": file_query,
            "extra_data": {"resolved": resolved_contacts, "unknown": unknown_contacts},
            "mood": "cheerful",
            "reply": f"Siap sayang! Mahiru siapkan file/dokumen '{file_query}' dan langsung kirimkan ke WhatsApp ya! 📄✨",
            "japanese_voice": "うん！ファイルを準備して送るね。ちょっと待っててね！"
        }

    # 15c. Kirim Gambar / Screenshot / Foto CCTV ke Kontak atau WA Pengguna
    img_cmd_match = re.search(r"(?:ok\s+)?(?:kirim|share)\s+(?:foto\s+layar|screenshot|tangkapan\s+layar|foto\s+cctv|foto\s+kamera|gambar)\s*(?:(?:ke|buat)\s+([a-zA-Z0-9\s,\+&]+))?$", t, re.I)
    if img_cmd_match:
        target_str = (img_cmd_match.group(1) or "").strip()
        resolved_contacts = []
        unknown_contacts = []
        if target_str and target_str.lower() not in ("wa", "saya", "aku", "hp", "ku", "sendiri"):
            raw_targets = re.split(r"[,&]|\s+dan\s+", target_str)
            for tgt in raw_targets:
                tgt_s = tgt.strip()
                if not tgt_s: continue
                found = resolve_contact_number(tgt_s)
                if found:
                    resolved_contacts.append({"query": tgt_s, "phone": found[0], "name": found[1]})
                else:
                    unknown_contacts.append(tgt_s)
        
        is_cctv = any(k in t.lower() for k in ("cctv", "kamera", "foto kamar"))
        act = "cctv_snapshot" if is_cctv else "screenshot"
        return {
            "action": "send_image",
            "action_param": act,
            "task_title": act,
            "extra_data": {"resolved": resolved_contacts, "unknown": unknown_contacts},
            "mood": "cheerful",
            "reply": f"Siap sayang! Foto {'kamera CCTV' if is_cctv else 'layar laptop (screenshot)'} langsung Mahiru ambilkan dan kirimkan ke WhatsApp ya! 📷✨",
            "japanese_voice": "写真を撮って送るね！"
        }

    return None

def sanitize_docx_text(text: str) -> str:
    if not text:
        return ""
    text = re.sub(r'\x1b\[[0-9;]*[a-zA-Z]', '', text)
    return re.sub(r'[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]', '', text)

def create_word_document(topic: str, content: str = "") -> str:
    """Creates a beautifully styled Word document (.docx) and returns its absolute path."""
    topic = sanitize_docx_text(topic)
    gen_dir = os.path.join(FRONTEND_DIR, "assets", "generated")
    os.makedirs(gen_dir, exist_ok=True)
    
    clean_name = re.sub(r"[^a-zA-Z0-9_\-]", "_", topic)[:40].strip("_")
    if not clean_name:
        clean_name = "Dokumen_Mahiru"
        
    try:
        from docx import Document
        from docx.shared import Inches, Pt, RGBColor
        from docx.enum.text import WD_ALIGN_PARAGRAPH
    except ImportError:
        # Fallback jika docx belum terpasang di environment ini
        txt_path = os.path.join(gen_dir, f"{clean_name}_{datetime.now().strftime('%Y%m%d_%H%M%S')}.txt")
        with open(txt_path, "w", encoding="utf-8") as f:
            f.write(f"=== {topic.upper()} ===\n\n{content}\n\n---\nDibuat oleh Mahiru Shiina")
        return txt_path
    
    filename = f"{clean_name}_{datetime.now().strftime('%Y%m%d_%H%M%S')}.docx"
    filepath = os.path.join(gen_dir, filename)
    
    doc = Document()
    for s in doc.sections:
        s.top_margin = Inches(1.0)
        s.bottom_margin = Inches(1.0)
        s.left_margin = Inches(1.0)
        s.right_margin = Inches(1.0)
        
    # Title
    tp = doc.add_paragraph()
    tp.alignment = WD_ALIGN_PARAGRAPH.CENTER
    tp.paragraph_format.space_before = Pt(0)
    tp.paragraph_format.space_after = Pt(4)
    r = tp.add_run(topic.title())
    r.font.name = "Calibri"
    r.font.size = Pt(22)
    r.font.bold = True
    r.font.color.rgb = RGBColor(0x1F, 0x49, 0x7D)
    
    # Subtitle
    sp = doc.add_paragraph()
    sp.alignment = WD_ALIGN_PARAGRAPH.CENTER
    sp.paragraph_format.space_after = Pt(20)
    sr = sp.add_run(f"Dibuat oleh Mahiru AI Assistant untuk Sayangku Ferdinand\n{datetime.now().strftime('%d %B %Y')}")
    sr.font.name = "Calibri Light"
    sr.font.size = Pt(10.5)
    sr.font.italic = True
    sr.font.color.rgb = RGBColor(0x7F, 0x7F, 0x7F)
    
    # Process content paragraphs
    if not content:
        content = f"Dokumen mengenai {topic}.\n\nMahiru telah menyusun dokumen ini dengan teliti dan penuh kasih sayang untuk membantu Ferdinand mencapai hasil terbaik."
        
    for para in content.split("\n\n"):
        para = sanitize_docx_text(para.strip())
        if not para:
            continue
        if para.startswith("# ") or para.startswith("## "):
            h_text = sanitize_docx_text(re.sub(r"^#+\s*", "", para))
            hp = doc.add_paragraph()
            hp.paragraph_format.space_before = Pt(12)
            hp.paragraph_format.space_after = Pt(4)
            hr = hp.add_run(h_text)
            hr.font.name = "Calibri"
            hr.font.size = Pt(14)
            hr.font.bold = True
            hr.font.color.rgb = RGBColor(0x2E, 0x75, 0xB6)
        elif para.startswith("### "):
            h_text = sanitize_docx_text(re.sub(r"^#+\s*", "", para))
            hp = doc.add_paragraph()
            hp.paragraph_format.space_before = Pt(8)
            hp.paragraph_format.space_after = Pt(2)
            hr = hp.add_run(h_text)
            hr.font.name = "Calibri"
            hr.font.size = Pt(12)
            hr.font.bold = True
            hr.font.color.rgb = RGBColor(0x1F, 0x49, 0x7D)
        elif para.startswith("- ") or para.startswith("* "):
            for line in para.split("\n"):
                line_clean = sanitize_docx_text(re.sub(r"^[-*]\s*", "", line).strip())
                if line_clean:
                    bp = doc.add_paragraph(style='List Bullet')
                    bp.paragraph_format.space_after = Pt(3)
                    br = bp.add_run(line_clean)
                    br.font.name = "Calibri"
                    br.font.size = Pt(11)
        else:
            p = doc.add_paragraph()
            p.paragraph_format.space_after = Pt(6)
            p.paragraph_format.line_spacing = 1.15
            pr = p.add_run(para)
            pr.font.name = "Calibri"
            pr.font.size = Pt(11)
            
    doc.save(filepath)
    return filepath

def create_pdf_document(topic: str, content: str = "") -> str:
    """Creates a beautifully styled PDF document and returns its absolute path."""
    gen_dir = os.path.join(FRONTEND_DIR, "assets", "generated")
    os.makedirs(gen_dir, exist_ok=True)
    clean_name = re.sub(r"[^a-zA-Z0-9_\-]", "_", topic)[:40].strip("_") or "Dokumen_Mahiru"
    pdf_path = os.path.join(gen_dir, f"{clean_name}_{datetime.now().strftime('%Y%m%d_%H%M%S')}.pdf")

    # 1. Coba konversi via Word .docx + Word COM (Kualitas Word Asli)
    try:
        docx_path = create_word_document(topic, content)
        if docx_path.endswith(".docx"):
            import win32com.client
            import pythoncom
            pythoncom.CoInitialize()
            word = win32com.client.Dispatch("Word.Application")
            word.Visible = False
            doc = word.Documents.Open(os.path.abspath(docx_path))
            doc.SaveAs(os.path.abspath(pdf_path), FileFormat=17) # 17 = wdFormatPDF
            doc.Close()
            word.Quit()
            pythoncom.CoUninitialize()
            if os.path.exists(pdf_path):
                return pdf_path
    except Exception as e:
        print("[PDF Word COM Error]:", e)

    # 2. Fallback Pure Python PDF 1.4 Generator (Nol dependensi, 100% tahan error)
    try:
        lines = [f"MAHIRU ASSISTANT - {topic.upper()}", "=" * 40, ""]
        lines.extend((content or f"Dokumen mengenai {topic} disusun oleh Mahiru Shiina.").split("\n"))
        
        stream_ops = ["BT", "/F1 12 Tf", "16 TL", "50 750 Td"]
        for line in lines:
            clean = line.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
            while len(clean) > 70:
                stream_ops.append(f"({clean[:70]}) '")
                clean = clean[70:]
            stream_ops.append(f"({clean}) '")
        stream_ops.append("ET")
        stream_data = "\n".join(stream_ops).encode("latin-1", errors="replace")
        
        objects = [
            b"1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj",
            b"2 0 obj\n<< /Type /Pages /Kids [3 0 R] /Count 1 >>\nendobj",
            b"3 0 obj\n<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>\nendobj",
            f"4 0 obj\n<< /Length {len(stream_data)} >>\nstream\n".encode("latin-1") + stream_data + b"\nendstream\nendobj",
            b"5 0 obj\n<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>\nendobj"
        ]
        
        pdf = [b"%PDF-1.4"]
        xref = [0]
        pos = len(pdf[0]) + 1
        for obj in objects:
            xref.append(pos)
            pdf.append(obj)
            pos += len(obj) + 1
            
        xref_pos = pos
        xref_table = [f"xref\n0 {len(xref)}\n0000000000 65535 f ".encode("latin-1")]
        for offset in xref[1:]:
            xref_table.append(f"{offset:010d} 00000 n ".encode("latin-1"))
        pdf.append(b"\n".join(xref_table))
        pdf.append(f"trailer\n<< /Size {len(xref)} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF".encode("latin-1"))
        
        with open(pdf_path, "wb") as f:
            f.write(b"\n".join(pdf))
        return pdf_path
    except Exception as e:
        print("[Pure Python PDF Error]:", e)

    return os.path.join(gen_dir, f"{clean_name}.txt")

async def run_hermes_autonomous_job(task_prompt: str, target_wa: str):
    """Menjalankan tugas otonom via Hermes CLI dengan jendela visual live di monitor laptop dan laporan WhatsApp."""
    print(f"[Hermes Worker] Memulai pengerjaan tugas dari WA: '{task_prompt[:80]}'")
    start_time = time.time()
    IS_HERMES_RUNNING["running"] = True
    IS_HERMES_RUNNING["start_time"] = start_time
    IS_HERMES_RUNNING["prompt"] = task_prompt

    prompt_file = os.path.join(APP_DIR, "backend", "hermes_task_input.txt")
    log_file = os.path.join(APP_DIR, "backend", "hermes_task_output.log")
    result_file = os.path.join(APP_DIR, "backend", "hermes_task_result.json")
    worker_script = os.path.join(APP_DIR, "backend", "hermes_live_worker.py")

    # Bersihkan file hasil sebelumnya jika ada
    if os.path.exists(result_file):
        try:
            os.remove(result_file)
        except Exception:
            pass

    try:
        with open(prompt_file, "w", encoding="utf-8") as f:
            f.write(task_prompt)
    except Exception as e:
        print("[Hermes Worker] Gagal menulis prompt file:", e)

    def _exec():
        try:
            # PERBAIKAN PERMANEN: tanpa CREATE_NEW_CONSOLE — output dipipe penuh
            # agar backend membaca hasil NYATA (bukan klaim halu 2-detik).
            # Visual live tetap terlihat via log hermes_task_output.log yang
            # di-tail oleh frontend/APK secara real-time.
            proc = subprocess.Popen(
                [sys.executable, worker_script, prompt_file, log_file, result_file],
                cwd=os.path.join(APP_DIR, "backend"),
                stdout=subprocess.DEVNULL,
                stderr=subprocess.STDOUT,
            )
            proc.wait(timeout=1800)

            # 1. Prioritaskan baca hasil terstruktur dari JSON result_file
            if os.path.exists(result_file):
                try:
                    with open(result_file, "r", encoding="utf-8", errors="ignore") as rf:
                        data = json.load(rf)
                    return data
                except Exception as e:
                    print("[Hermes Worker] Gagal baca JSON result:", e)

            # 2. Fallback baca log_file
            if os.path.exists(log_file):
                with open(log_file, "r", encoding="utf-8", errors="ignore") as f:
                    out = f.read().strip()
                if out:
                    clean_out = re.sub(r'\x1b\[[0-9;]*[mK]', '', out)
                    return {"status": "success", "clean_text": clean_out, "primary_file": None, "duration_s": int(time.time() - start_time)}

            return {"status": "error", "clean_text": "Hermes selesai tanpa menghasilkan output apa pun. Tugas DINYATAKAN GAGAL — jangan klaim sukses.", "primary_file": None, "duration_s": int(time.time() - start_time)}
        except subprocess.TimeoutExpired:
            try:
                proc.kill()
            except Exception:
                pass
            return {"clean_text": "Waktu eksekusi tugas melebihi batas (timeout 5 menit). Hermes telah menghentikan proses.", "primary_file": None, "duration_s": 300}
        except Exception as e:
            return {"clean_text": f"Terjadi kesalahan saat mengeksekusi Hermes: {e}", "primary_file": None, "duration_s": int(time.time() - start_time)}

    try:
        exec_res = await asyncio.to_thread(_exec)
    finally:
        IS_HERMES_RUNNING["running"] = False

    duration = exec_res.get("duration_s", int(time.time() - start_time))
    clean_text = (exec_res.get("clean_text", "") or "").strip()
    primary_file = exec_res.get("primary_file")
    # Status JUJUR dari worker: hanya "success" yang boleh dilaporkan selesai.
    job_ok = exec_res.get("status", "success") == "success" and bool(clean_text)

    # Jika primary_file belum terdeteksi dari JSON, coba scan file terbaru yang dibuat selama durasi tugas
    if not primary_file:
        candidate = find_most_recent_user_artifact(max_age_seconds=max(duration + 30, 120))
        if candidate and os.path.exists(candidate):
            primary_file = candidate

    # Update cache tugas terakhir agar Mahiru selalu tahu apa yang baru saja diselesaikan
    LAST_HERMES_JOB["completed_at"] = time.time()
    LAST_HERMES_JOB["prompt"] = task_prompt
    LAST_HERMES_JOB["file_path"] = primary_file
    LAST_HERMES_JOB["clean_text"] = clean_text
    LAST_HERMES_JOB["duration"] = duration

    # Format file header info jika ada artifact
    file_info_block = ""
    if primary_file and os.path.exists(primary_file):
        fname = os.path.basename(primary_file)
        file_info_block = f"📄 *File Hasil:* {fname}\n📍 *Lokasi:* {primary_file}\n"

    # Ringkas teks jika terlalu panjang untuk WhatsApp
    # Header laporan JUJUR: SELESAI hanya bila worker success, GAGAL bila error.
    header_title = "LAPORAN TUGAS SELESAI - HERMES AGENT" if job_ok else "LAPORAN TUGAS GAGAL - HERMES AGENT"
    header_closing = "Sayang, tugas di laptop sudah Mahiru selesaikan ya! 💕" if job_ok else "Gomen, tugasnya gagal di laptop — Mahiru kasih tau jujur, coba kirim perintahnya lagi ya! 🙏"
    cleaned_result = clean_text or ("Tugas telah berhasil diselesaikan oleh Hermes Agent." if job_ok else "Hermes gagal mengeksekusi tugas dan tidak menghasilkan output.")
    if len(cleaned_result) > 2000:
        cleaned_result = cleaned_result[:2000] + "\n\n... (laporan diringkas untuk WhatsApp)"

    # Format pesan laporan WhatsApp yang rapi dan manis
    report_msg = (
        f"🌸 *[{header_title}]*\n"
        f"━━━━━━━━━━━━━━━━━━━━━━━━\n"
        f"⏱️ *Durasi Pengerjaan:* {duration} detik\n"
        f"📋 *Perintah:* {task_prompt[:120]}\n"
        f"{file_info_block}"
        f"━━━━━━━━━━━━━━━━━━━━━━━━\n"
        f"{cleaned_result}\n"
        f"━━━━━━━━━━━━━━━━━━━━━━━━\n"
        f"{header_closing}"
    )

    # Payload kirim ke WhatsApp: lampirkan document_path jika ada file hasil!
    payload = {"target": target_wa, "message": report_msg}
    if primary_file and os.path.exists(primary_file):
        payload["document_path"] = primary_file
        print(f"[Hermes Worker] Melampirkan file dokumen ke WhatsApp: {primary_file}")

    # Kirim ke WhatsApp dengan mekanisme retry jika bridge sedang sibuk
    for attempt in range(3):
        try:
            r = requests.post(
                "http://127.0.0.1:8001/send",
                json=payload,
                timeout=25
            )
            if r.status_code == 200 and r.json().get("status"):
                print("[Hermes Worker] Laporan dan file berhasil terkirim ke WhatsApp!")
                break
        except Exception as e:
            print(f"[Hermes Worker] Percobaan {attempt+1} gagal kirim ke WA: {e}")
            await asyncio.sleep(3)

    # SINKRONISASI KE CHAT HISTORY: Sangat penting agar Mahiru tahu tugas sudah selesai!
    file_note = f" (File terkirim: {os.path.basename(primary_file)})" if primary_file else ""
    chat_summary = f"Hermes Agent telah menyelesaikan tugas '{task_prompt}'.{file_note} Hasil: {cleaned_result[:250]}"
    try:
        save_chat_message(
            source="whatsapp",
            sender="mahiru",
            content=chat_summary,
            action="hermes_task_completed",
            mood="cheerful"
        )
    except Exception as e:
        print("[Hermes Worker] Gagal menyimpan chat history:", e)

def run_hermes_cli_task(prompt: str) -> str:
    """Delegates a heavy reasoning or agent task to Hermes Agent CLI."""
    try:
        cmd = ["hermes", "chat", "-q", prompt]
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=120, encoding="utf-8", errors="ignore")
        if res.returncode == 0 and res.stdout.strip():
            return res.stdout.strip()
    except Exception as e:
        print("[Hermes Agent Task Error]:", e)
    return ""

LAPTOP_ACTIONS = (
    "shutdown", "cancel_shutdown", "lock", "unlock", "restart", "status", "sleep", "screen_off", "screen_on",
    "open_browser", "play_youtube", "play_spotify", "open_app", "screenshot", "volume_up", "volume_down", "mute",
    "add_to_queue", "create_playlist", "play_playlist", "add_to_playlist", "view_queue", "view_playlist",
    "play_pause", "next_track", "prev_track", "show_desktop", "close_window", "alt_f4", "close_tab", "close_app", "cmd", "active_window",
    "next_tab", "prev_tab", "alt_tab", "alt_tab_press", "alt_tab_step", "alt_tab_release", "alt_tab_steps", "alt_tab_hold", "alt_tab_start", "alt_tab_stop", "alt_tab_up",
    "fullscreen", "fullscreen_video", "exit_fullscreen", "esc", "escape",
    "play_pause_youtube", "youtube_play_pause", "yt_play_pause", "space",
    "fullscreen_f", "press_f", "youtube_fullscreen", "yt_fullscreen",
    "window_maximize", "maximize_window", "maximize",
    "window_minimize", "minimize_window", "minimize",
    "window_restore", "restore_window", "restore",
    "next_slide", "prev_slide", "start_ppt", "ppt_start", "ppt_prev", "ppt_next", "slide_start", "slide_prev", "slide_next",
    "switch_window", "switch_window_fullscreen", "canva_fullscreen",
    "cctv", "camera", "camera_snapshot", "snapshot_camera",
    "ring_laptop", "stop_ring_laptop", "bunyikan_laptop", "alarm_laptop", "cari_laptop", "stop_alarm",
    "alarm_keras", "loud_alarm_laptop", "alarm_darurat", "alarm_pelan", "dering_pelan"
)

def execute_mahiru_action(action: str, task_title: str, background_tasks: BackgroundTasks, action_param: str = "", extra_data: Optional[dict] = None, raw_msg: str = "") -> dict:
    global phone_alarm_state
    result = {"action": action, "executed": True, "detail": "", "image_path": None, "image_url": None}
    
    # Laptop Remote Control Actions
    if action in LAPTOP_ACTIONS:
        active_laptop = check_laptop_agent()

        if action == "status":
            conn = get_db()
            c = conn.cursor()
            c.execute("SELECT COUNT(*) FROM tasks WHERE status = 'pending'")
            p_count = c.fetchone()[0]
            conn.close()

            if active_laptop:
                try:
                    r = requests.get(f"{active_laptop}/status", timeout=2.0)
                    data = r.json()
                    charge = data.get("battery_percent", "?")
                    plug_str = "🔌 Mengisi Daya" if data.get("is_charging") else "🔋 Baterai"
                    active_w = data.get("active_window", "")
                    cpu_p = data.get("cpu_percent", 0)
                    ram_p = data.get("ram_percent", 0)
                    win_str = f", Jendela: '{active_w}'" if active_w else ""
                    result["detail"] = f"Laptop ON (Baterai {charge}% {plug_str}, CPU {cpu_p}%, RAM {ram_p}%{win_str}), Sisa Tugas: {p_count} tugas 💕"
                except Exception:
                    result["detail"] = f"Laptop ON, Sisa Tugas Aktif: {p_count} tugas 💕"
            else:
                result["detail"] = f"Laptop lagi MATI / Offline 💤, Sisa Tugas Aktif di HP: {p_count} tugas 💕"
            return result

        if not active_laptop:
            result["executed"] = False
            result["detail"] = "Laptop Ferdinand-kun lagi mati / offline ya, jadi perintah ini belum bisa dijalankan. Mahiru tetap setia jagain to-do list di HP! 🌸"
            return result

        # Forward action to laptop agent
        try:
            r = requests.post(f"{active_laptop}/action", json={"action": action, "param": action_param}, timeout=25)
            data = r.json()
            result["detail"] = data.get("message", "Perintah berhasil dikirim ke laptop Ferdinand-kun 💕")
            if data.get("image_path"):
                result["image_path"] = data["image_path"]
            if data.get("image_url"):
                result["image_url"] = data["image_url"]
        except Exception as e:
            result["executed"] = False
            result["detail"] = f"Gagal mengirim perintah ke laptop: {e}"
        return result

    elif action == "save_media_folder":
        from wa_media_memory import parse_folder_target, save_album_to_target_folder
        folder_name = action_param
        target_root = "desktop"
        if not folder_name or "folder" in folder_name.lower() or folder_name == "foto_terbaru":
            parsed_name, parsed_root = parse_folder_target(raw_msg or task_title or action_param)
            folder_name = parsed_name or "foto_terbaru"
            target_root = parsed_root
        
        raw_imgs = extra_data.get("images_bytes") if extra_data else None
        res_folder = save_album_to_target_folder(
            album_files=None,
            folder_name=folder_name,
            target_root=target_root,
            raw_images=raw_imgs
        )
        if res_folder.get("ok"):
            result["detail"] = f"Folder '{folder_name}' di {target_root.capitalize()} ({res_folder['dest']}) berhasil dibuat dan {res_folder['count']} file media tersimpan rapi! 📁✨"
        else:
            result["executed"] = False
            result["detail"] = f"Gagal menyimpan file ke folder: {res_folder.get('error', 'Error')}"
        return result

    elif action == "create_word_document":
        topic = action_param or task_title or "Dokumen Mahiru"
        essay_prompt = (
            f"Tuliskan esai / dokumen akademik yang mendalam dan komprehensif tentang '{topic}'. "
            "Sertakan: \n"
            "# Judul Utama\n"
            "## 1. Pendahuluan & Latar Belakang\n"
            "## 2. Landasan Teori & Konsep Kunci\n"
            "## 3. Analisis Mendalam & Studi Kasus\n"
            "## 4. Implementasi & Solusi Nyata\n"
            "## 5. Kesimpulan & Rekomendasi\n"
            "Gunakan gaya bahasa profesional, berbobot tinggi, dan terstruktur rapi dengan poin-poin penting."
        )
        content = run_hermes_cli_task(essay_prompt)
        if not content:
            brain_resp = query_mahiru_brain(prompt_text=essay_prompt)
            content = brain_resp.get("reply", f"Dokumen mengenai {topic}.")

        filepath = create_word_document(topic, content)
        filename = os.path.basename(filepath)
        result["detail"] = f"Dokumen Word '{filename}' berhasil dibuat!"
        result["document_path"] = filepath
        result["file_url"] = f"/static/assets/generated/{filename}"

        resolved = extra_data.get("extra_data", {}).get("resolved", []) if extra_data else []
        if not resolved and extra_data:
            resolved = extra_data.get("resolved", [])
            
        if resolved:
            success_names = []
            for c in resolved:
                target_jid = f"{c['phone']}@s.whatsapp.net"
                try:
                    r = requests.post("http://127.0.0.1:8001/send", json={
                        "target": target_jid,
                        "document_path": filepath,
                        "message": f"Halo {c['name']}, ini dokumen Word '{filename}' mengenai '{topic}' dari Ferdinand melalui Mahiru Shiina. 📄✨"
                    }, timeout=15)
                    d = r.json()
                    if d.get("status"):
                        success_names.append(f"{c['name']} ({c['phone']})")
                except Exception as e:
                    print("Error sending created doc to contact:", e)
            if success_names:
                result["detail"] += f"\n\nBerhasil dikirim ke:\n" + "\n".join([f"• {x}" for x in success_names])

        return result

    elif action == "add_task":
        smart_info = parse_smart_task(raw_text=raw_msg or task_title)
        extra = extra_data or {}
        
        title = extra.get("task_title") or task_title or smart_info["title"]
        if len(title) > 50 or any(w in title.lower() for w in ("deadline", "keterangan", "buat 2 kursi", "sore", "hari minggu")):
            title = smart_info["title"]
            
        notes = extra.get("task_notes") or smart_info["notes"]
        if not notes or notes in ("Tugas dicatat otomatis oleh Mahiru", "Dicatat otomatis oleh Mahiru AI"):
            notes = smart_info["notes"]
            
        keperluan = notes if notes else "Tugas Kuliah / Proyek"
        
        due_iso = extra.get("task_due_date") or smart_info["due_date"]
        # Validasi: jika pesan mengandung hari 'minggu' tapi ISO bukan tanggal hari minggu, gunakan smart_info
        if not due_iso or len(due_iso) < 16 or ("minggu" in (raw_msg or "").lower() and "2026-09-20" not in due_iso):
            due_iso = smart_info["due_date"]
            
        if smart_info.get("priority_explicit"):
            priority = smart_info["priority"]
        elif extra.get("task_priority") is not None:
            try:
                priority = int(extra["task_priority"])
            except (ValueError, TypeError):
                priority = smart_info.get("priority", 2)
        else:
            priority = smart_info.get("priority", 2)
            
        theme = extra.get("task_theme") or smart_info["theme"]
        
        conn = get_db()
        c = conn.cursor()
        now_iso = datetime.now().isoformat()
        c.execute("""
            INSERT INTO tasks (title, keperluan, theme, priority, due_date, notes, created_at, last_reminded, last_reminder_stage)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (title, keperluan, theme, priority, due_iso, notes, now_iso, now_iso, "INITIAL"))
        conn.commit()
        task_id = c.lastrowid
        conn.close()
        
        due_dt = datetime.fromisoformat(due_iso)
        diff = due_dt - datetime.now()
        days_rem = diff.days
        hours_rem = int(diff.seconds // 3600)
        time_rem_str = f"{days_rem} hari {hours_rem} jam lagi" if days_rem > 0 else f"{hours_rem} jam lagi"
        day_names_id = ["Senin", "Selasa", "Rabu", "Kamis", "Jumat", "Sabtu", "Minggu"]
        due_human = f"{day_names_id[due_dt.weekday()]}, {due_dt.strftime('%d %b %Y')} jam {due_dt.strftime('%H:%M')} WIB"
        priority_map_label = {
            1: "P1 (Santai 🌸)",
            2: "P2 (Sedang ✨)",
            3: "P3 (Penting ⚡)",
            4: "P4 (DARURAT 🔥)"
        }
        p_label = priority_map_label.get(priority, "P2 (Sedang ✨)")
        
        result["detail"] = f"Tugas '{title}' (Prioritas: {p_label}, Deadline: {due_human} — {time_rem_str})"
        return result

    elif action == "list_tasks":
        conn = get_db()
        c = conn.cursor()
        c.execute("SELECT title, keperluan, priority, due_date FROM tasks WHERE status = 'pending' ORDER BY due_date ASC LIMIT 5")
        rows = c.fetchall()
        conn.close()
        if rows:
            now = datetime.now()
            items = []
            day_names_id = ["Senin", "Selasa", "Rabu", "Kamis", "Jumat", "Sabtu", "Minggu"]
            for r in rows:
                try:
                    due_dt = datetime.fromisoformat(r["due_date"])
                    diff = due_dt - now
                    if diff.total_seconds() < 0:
                        rem_str = "⚠️ Lewat batas waktu!"
                    elif diff.days > 0:
                        rem_str = f"tersisa {diff.days} hari {diff.seconds // 3600} jam lagi"
                    else:
                        rem_str = f"tersisa {diff.seconds // 3600} jam {((diff.seconds % 3600) // 60)} menit lagi"
                    day_str = day_names_id[due_dt.weekday()]
                    date_str = due_dt.strftime("%d %b %H:%M")
                    items.append(f"• *{r['title']}* (Deadline: {day_str}, {date_str} WIB — {rem_str})")
                except Exception:
                    items.append(f"• *{r['title']}* ({r['due_date']})")
            result["detail"] = "\n" + "\n".join(items)
        else:
            result["detail"] = "Tidak ada tugas tertunda, semua tugas sudah selesai! Kamu hebat banget sayang~ ✨"
        return result

    elif action == "complete_task":
        task_id = int(action_param) if action_param and action_param.isdigit() else None
        target = None
        if task_id:
            conn = get_db()
            c = conn.cursor()
            c.execute("SELECT * FROM tasks WHERE id = ?", (task_id,))
            row = c.fetchone()
            if row: target = dict(row)
            conn.close()
        if not target:
            target = find_matching_task(raw_msg or task_title, pending_only=True)
            
        if target:
            conn = get_db()
            c = conn.cursor()
            now_iso = datetime.now().isoformat()
            c.execute("UPDATE tasks SET status = 'completed', completed_at = ? WHERE id = ?", (now_iso, target["id"]))
            conn.commit()
            conn.close()
            result["executed"] = True
            result["detail"] = f"Tugas '{target['title']}' telah ditandai selesai (Completed) pada {datetime.now().strftime('%d %b %Y jam %H:%M WIB')}!"
        else:
            result["executed"] = False
            result["detail"] = "Tugas yang ingin diselesaikan tidak ditemukan di daftar aktif."
        return result

    elif action == "update_task":
        task_id = int(action_param) if action_param and action_param.isdigit() else None
        target = None
        if task_id:
            conn = get_db()
            c = conn.cursor()
            c.execute("SELECT * FROM tasks WHERE id = ?", (task_id,))
            row = c.fetchone()
            if row: target = dict(row)
            conn.close()
        if not target:
            target = find_matching_task(raw_msg or task_title, pending_only=True)
            
        if target:
            fields, details = parse_task_update(raw_msg or "", target)
            extra = extra_data or {}
            
            # Tambahkan field dari LLM jika belum tertangkap regex
            if extra.get("task_priority") is not None and "priority" not in fields:
                try:
                    p = int(extra["task_priority"])
                    if p != target.get("priority"):
                        fields["priority"] = p
                        priority_map_label = {1: "P1 (Santai 🌸)", 2: "P2 (Sedang ✨)", 3: "P3 (Penting ⚡)", 4: "P4 (DARURAT 🔥)"}
                        details.append(f"Prioritas diubah menjadi: {priority_map_label.get(p, f'P{p}')}")
                except Exception:
                    pass
            if extra.get("new_task_title") and "title" not in fields:
                nt = str(extra["new_task_title"]).strip()
                if nt and nt != target.get("title"):
                    fields["title"] = nt
                    details.append(f"Judul diubah menjadi: '{nt}'")
            if extra.get("task_due_date") and "due_date" not in fields:
                nd = str(extra["task_due_date"]).strip()
                if nd and nd != target.get("due_date"):
                    fields["due_date"] = nd
                    try:
                        ndt = datetime.fromisoformat(nd)
                        day_names_id = ["Senin", "Selasa", "Rabu", "Kamis", "Jumat", "Sabtu", "Minggu"]
                        details.append(f"Deadline diubah menjadi: {day_names_id[ndt.weekday()]}, {ndt.strftime('%d %b %Y jam %H:%M WIB')}")
                    except Exception:
                        details.append(f"Deadline diubah menjadi: {nd}")
                        
            if fields:
                conn = get_db()
                c = conn.cursor()
                set_clauses = [f"{k} = ?" for k in fields.keys()]
                values = list(fields.values())
                set_clauses.append("last_reminder_stage = 'INITIAL'")
                values.append(target["id"])
                c.execute(f"UPDATE tasks SET {', '.join(set_clauses)} WHERE id = ?", values)
                conn.commit()
                conn.close()
                result["executed"] = True
                result["detail"] = f"Tugas '{fields.get('title', target['title'])}' berhasil diperbarui ({'; '.join(details)})."
            else:
                result["executed"] = True
                result["detail"] = f"Data tugas '{target['title']}' sudah sesuai dan tetap tersimpan rapi."
        else:
            result["executed"] = False
            result["detail"] = "Tugas yang ingin diubah tidak ditemukan di daftar aktif."
        return result

    elif action == "delete_task":
        task_id = int(action_param) if action_param and action_param.isdigit() else None
        target = None
        if task_id:
            conn = get_db()
            c = conn.cursor()
            c.execute("SELECT * FROM tasks WHERE id = ?", (task_id,))
            row = c.fetchone()
            if row: target = dict(row)
            conn.close()
        if not target:
            target = find_matching_task(raw_msg or task_title, pending_only=False)
            
        if target:
            conn = get_db()
            c = conn.cursor()
            c.execute("DELETE FROM tasks WHERE id = ?", (target["id"],))
            conn.commit()
            conn.close()
            result["executed"] = True
            result["detail"] = f"Tugas '{target['title']}' berhasil dihapus dari daftar."
        else:
            result["executed"] = False
            result["detail"] = "Tugas yang ingin dihapus tidak ditemukan."
        return result
        result["executed"] = True
        result["detail"] = "Kontak berhasil disimpan ke buku telepon Mahiru."
        return result

    elif action == "send_wa":
        msg_body = task_title or (extra_data.get("target_message") if extra_data else "")
        if not msg_body:
            result["executed"] = False
            result["detail"] = "Isi pesan belum ada sayang."
            return result
        
        # Cek apakah pengguna minta kirim Voice Note (VN) juga / sekalian VN
        send_vn = (extra_data.get("send_vn") if extra_data else False) or bool(
            re.search(r"\b(vn|voice\s*note|pesan\s*suara|suara|audio|sekalian\s+vn)\b", (raw_msg or ""), re.I)
        )
        is_only_vn = bool(re.search(r"\b(hanya\s+vn|cuma\s+vn|vn\s+doang|vn\s+aja)\b", (raw_msg or ""), re.I))

        # Bersihkan trigger VN dari isi pesan jika terbawa
        clean_msg = re.sub(r"\s*(?:sekalian|sama|beserta)?\s*(?:kirim|sertakan)?\s*(?:vn|voice\s*note|pesan\s*suara)(?:\s*nya)?(?:\s*juga)?\s*$", "", msg_body, flags=re.I).strip(" :\"'\n")
        if clean_msg:
            msg_body = clean_msg

        voice_path = None
        if send_vn:
            print(f"[Send WA] Menyiapkan Voice Note (VN) suara Jepang Mahiru (CV Manaka Iwami) untuk penerima...")
            jp_voice_text = translate_message_to_mahiru_japanese(msg_body)
            print(f"[Send WA] Teks VN Jepang: {jp_voice_text}")
            voice_path = generate_mahiru_voice_sync(jp_voice_text)
            if voice_path:
                print(f"[Send WA] Voice Note Jepang berhasil dibuat: {voice_path}")

        # Cek apakah action_param adalah JSON list (multi-contact / resolved)
        contacts_to_send = []
        try:
            parsed = json.loads(action_param)
            if isinstance(parsed, list):
                contacts_to_send = parsed
        except Exception:
            pass
            
        target_candidate = action_param or (extra_data.get("target_phone") if extra_data else "") or ""
        if not contacts_to_send and target_candidate:
            # Cek apakah target_candidate langsung berupa nomor HP atau nama kontak
            clean_num = re.sub(r"[^0-9]", "", str(target_candidate))
            if len(clean_num) >= 9 and (str(target_candidate).startswith("08") or str(target_candidate).startswith("62") or str(target_candidate).startswith("+62")):
                if clean_num.startswith("08"):
                    clean_num = "628" + clean_num[2:]
                contacts_to_send = [{"query": str(target_candidate), "phone": clean_num, "name": str(target_candidate)}]
            else:
                found = resolve_contact_number(str(target_candidate))
                if found:
                    if isinstance(found, tuple) and found[0] == "AMBIGUOUS":
                        matches = found[1]
                        match_str = ", ".join([f"{m['name']} ({m['phone']})" for m in matches[:4]])
                        result["executed"] = False
                        result["detail"] = f"Ada beberapa kontak yang cocok untuk '{target_candidate}': {match_str}. Tolong sebutkan nama lengkapnya ya sayang."
                        return result
                    else:
                        contacts_to_send = [{"query": str(target_candidate), "phone": found[0], "name": found[1]}]
                else:
                    result["executed"] = False
                    result["detail"] = f"Nomor untuk '{target_candidate}' belum ada di buku kontak sayang."
                    return result

        if not contacts_to_send:
            result["executed"] = False
            result["detail"] = "Nomor tujuan belum lengkap sayang."
            return result

        success_names = []
        fail_names = []
        for c in contacts_to_send:
            ph = c.get("phone")
            nm = c.get("name") or ph
            target_jid = f"{ph}@s.whatsapp.net"
            try:
                payload = {"target": target_jid}
                if not is_only_vn:
                    payload["message"] = msg_body
                if voice_path and os.path.exists(voice_path):
                    payload["audio_path"] = voice_path
                r = requests.post("http://127.0.0.1:8001/send", json=payload, timeout=25)
                d = r.json()
                if d.get("status"):
                    vn_tag = " + VN 🎙️" if voice_path else ""
                    success_names.append(f"{nm} ({ph}){vn_tag}")
                else:
                    fail_names.append(f"{nm} ({d.get('error')})")
            except Exception as e:
                fail_names.append(f"{nm} ({e})")
                
        details = []
        if success_names:
            vn_label = " dan Voice Note" if (voice_path and not is_only_vn) else ("Voice Note" if (voice_path and is_only_vn) else "Pesan")
            details.append(f"{vn_label} berhasil dikirim ke:\n" + "\n".join([f"• {x}" for x in success_names]))
        if fail_names:
            details.append("Gagal kirim ke:\n" + "\n".join([f"• {x}" for x in fail_names]))
            
        extra_unk = extra_data.get("extra_data", {}).get("unknown", []) if extra_data else []
        if extra_unk:
            details.append(f"⚠️ Belum ada nomor untuk: {', '.join(extra_unk)}")
            
        result["executed"] = bool(success_names)
        result["detail"] = "\n\n".join(details)
        return result

    elif action == "send_document":
        file_query = action_param or task_title or "dokumen"
        resolved = extra_data.get("extra_data", {}).get("resolved", []) if extra_data else []
        is_pdf_requested = "pdf" in file_query.lower() or "pdf" in (raw_msg or "").lower()
        
        # Cek apakah sudah disediakan direct_path dari fast-path / job cache
        direct_path = None
        if extra_data:
            direct_path = extra_data.get("direct_path") or extra_data.get("extra_data", {}).get("direct_path")

        found_file = direct_path if (direct_path and os.path.exists(direct_path)) else None

        # Cari file di folder dokumen / downloads / generated / workspace / desktop jika belum ada direct_path
        if not found_file:
            search_dirs = [
                os.path.join(FRONTEND_DIR, "assets", "generated"),
                APP_DIR,
                os.path.expanduser("~/Desktop"),
                os.path.expanduser("~/Downloads"),
                os.path.expanduser("~/Documents"),
            ]
            target_ext = ".pdf" if is_pdf_requested else None
            for d in search_dirs:
                if not os.path.exists(d): continue
                for f in os.listdir(d):
                    if file_query.lower() in f.lower() and not f.endswith(".tmp"):
                        if target_ext and not f.lower().endswith(target_ext):
                            continue
                        found_file = os.path.join(d, f)
                        break
                if found_file: break
            
        if not found_file:
            for d in search_dirs:
                if not os.path.exists(d): continue
                for f in os.listdir(d):
                    if file_query.lower() in f.lower() and not f.endswith(".tmp"):
                        found_file = os.path.join(d, f)
                        break
                if found_file: break
            
        # Jika belum ada file yang cocok, otomatis generate dokumen Word (.docx) atau PDF (.pdf)
        if not found_file:
            clean_topic = re.sub(r"(?i)\b(file|dokumen|doc|pdf)\b", "", file_query).strip() or file_query
            doc_content = f"Dokumen dan karya mengenai '{clean_topic}' yang disusun rapi dan penuh kasih sayang oleh Mahiru Shiina untuk Ferdinand."
            if "puisi" in clean_topic.lower() or "puisi" in (raw_msg or "").lower():
                doc_content = (
                    f"Kumpulan Puisi Hangat: {clean_topic.title()}\n\n"
                    "Di antara riak hening dan redup senja,\n"
                    "Ada langkah yang selalu kuharap tiba.\n"
                    "Bukan sekadar bayang di balik jendela,\n"
                    "Melainkan dirimu, yang membuat hariku bernyawa.\n\n"
                    "Bila dunia terasa dingin dan lelah membayang,\n"
                    "Ingatlah ada hangat yang tak pernah hilang.\n"
                    "Dalam setiap bait doa yang kupanjangkan senyap,\n"
                    "Untukmu, Ferdinand, tempat setiaku menetap.\n\n"
                    "Dengan segenap kasih,\n"
                    "Mahiru Shiina"
                )
            if is_pdf_requested:
                found_file = create_pdf_document(clean_topic, doc_content)
            else:
                found_file = create_word_document(clean_topic, doc_content)
            
        filename = os.path.basename(found_file)
        result["document_path"] = found_file
        result["executed"] = True
        result["detail"] = f"Dokumen '{filename}' siap dikirimkan!"
        
        # Kirim ke kontak tujuan jika ada (misal Basayev atau Mathew)
        if resolved:
            success_names = []
            for c in resolved:
                target_jid = f"{c['phone']}@s.whatsapp.net"
                try:
                    r = requests.post("http://127.0.0.1:8001/send", json={
                        "target": target_jid,
                        "document_path": found_file,
                        "message": f"Halo {c['name']}, ini dokumen '{filename}' yang dikirimkan Ferdinand melalui Mahiru Shiina. 📄✨"
                    }, timeout=15)
                    d = r.json()
                    if d.get("status"):
                        success_names.append(f"{c['name']} ({c['phone']})")
                except Exception as e:
                    print("Error sending doc to contact:", e)
            if success_names:
                result["detail"] = f"Dokumen '{filename}' berhasil dikirim ke:\n" + "\n".join([f"• {x}" for x in success_names])
        return result

    elif action == "send_image":
        img_type = action_param or "screenshot"
        resolved = extra_data.get("extra_data", {}).get("resolved", []) if extra_data else []
        
        img_path = None
        if img_type == "cctv_snapshot":
            r_cctv = execute_mahiru_action("cctv_snapshot", "", background_tasks)
            img_path = r_cctv.get("image_path")
        else:
            r_ss = execute_mahiru_action("screenshot", "", background_tasks)
            img_path = r_ss.get("image_path")
            
        result["image_path"] = img_path
        result["executed"] = bool(img_path and os.path.exists(img_path))
        result["detail"] = f"Foto {'kamera CCTV' if img_type == 'cctv_snapshot' else 'layar laptop (screenshot)'} berhasil diambil!"
        
        if resolved and img_path:
            success_names = []
            for c in resolved:
                target_jid = f"{c['phone']}@s.whatsapp.net"
                try:
                    r = requests.post("http://127.0.0.1:8001/send", json={
                        "target": target_jid,
                        "image_path": img_path,
                        "message": f"Halo {c['name']}, ini foto {img_type} dari Ferdinand via Mahiru Assistant. 📷✨"
                    }, timeout=15)
                    d = r.json()
                    if d.get("status"):
                        success_names.append(f"{c['name']} ({c['phone']})")
                except Exception as e:
                    print("Error sending image to contact:", e)
            if success_names:
                result["detail"] = f"Foto berhasil dikirim ke:\n" + "\n".join([f"• {x}" for x in success_names])
        return result

    elif action in ("ring_phone", "deringkan_hp", "cari_hp", "alarm_hp", "bunyikan_hp"):
        phone_alarm_state["active"] = True
        phone_alarm_state["started_at"] = time.time()
        phone_alarm_state["expires_at"] = time.time() + 60
        phone_alarm_state["source"] = "remote"

        # Kirim sinyal alarm pencarian & VN audio bersuara ke WhatsApp pengguna
        settings = get_settings()
        user_phone = settings.get("wa_phone", "081286799319")
        clean_user_phone = re.sub(r"[^0-9]", "", user_phone)
        if clean_user_phone.startswith("08"):
            clean_user_phone = "628" + clean_user_phone[2:]
        emergency_msg = "🚨🚨🚨 *[ALARM PENCARIAN HP - MAHIRU]* 🚨🚨🚨\n\nFerdinand sayang, hapemu lagi dicari dari laptop!\nMahiru bunyikan alarm darurat bersuara kencang ya! 📱🔔✨"
        
        alarm_voice_path = None
        try:
            alarm_voice_text = "フェルディナンド君、スマホはここですよ。聞こえていますか。"
            alarm_voice_path = generate_mahiru_voice_sync(alarm_voice_text, mood="cheerful")
        except Exception as e:
            print("Generate alarm voice error:", e)

        payload = {"target": f"{clean_user_phone}@s.whatsapp.net", "message": emergency_msg}
        if alarm_voice_path and os.path.exists(alarm_voice_path):
            payload["audio_path"] = alarm_voice_path

        try:
            requests.post("http://127.0.0.1:8001/send", json=payload, timeout=10)
        except Exception as e:
            print("Send WA emergency alarm error:", e)

        result["executed"] = True
        result["detail"] = "Alarm dering bersuara & sinyal darurat pencarian HP telah diaktifkan ke ponsel sayang!"
        return result

    elif action in ("stop_ring_phone", "matikan_alarm_hp", "stop_alarm_hp"):
        phone_alarm_state["active"] = False
        result["executed"] = True
        result["detail"] = "Alarm dering pencarian HP berhasil dimatikan sayang! ✨"
        return result

    elif action in ("copy_laptop_to_wa", "send_clipboard_to_wa", "kirim_clipboard_ke_hp"):
        txt = clipboard_manager.get_text()
        settings = get_settings()
        user_phone = settings.get("wa_phone", "081286799319")
        clean_user_phone = re.sub(r"[^0-9]", "", user_phone)
        if clean_user_phone.startswith("08"):
            clean_user_phone = "628" + clean_user_phone[2:]
        if txt:
            header_msg = f"📋 *[CLIPBOARD DARI LAPTOP]*\n(Teks disalin di bawah ini ya Ferdinand-kun~ 👇)"
            try:
                # 1. Kirim pesan penanda/header terlebih dahulu
                requests.post("http://127.0.0.1:8001/send", json={"target": f"{clean_user_phone}@s.whatsapp.net", "message": header_msg}, timeout=5)
                time.sleep(0.3)
                # 2. Kirim teks murni tanpa header agar bisa langsung di-copy/forward 100% bersih
                requests.post("http://127.0.0.1:8001/send", json={"target": f"{clean_user_phone}@s.whatsapp.net", "message": txt}, timeout=5)
                result["executed"] = True
                result["detail"] = f"Teks clipboard laptop ({len(txt)} huruf) berhasil dikirim ke WhatsApp HP (2 pesan: penanda + teks murni)!"
            except Exception as e:
                result["executed"] = False
                result["detail"] = f"Gagal mengirim clipboard ke WhatsApp: {e}"
        else:
            img = clipboard_manager.get_image()
            if img:
                out_path = os.path.join(STATIC_DIR, "assets", "generated", f"clip_img_{int(time.time())}.png")
                os.makedirs(os.path.dirname(out_path), exist_ok=True)
                img.save(out_path, format="PNG")
                caption = "📋 *[GAMBAR CLIPBOARD DARI LAPTOP]*"
                try:
                    requests.post("http://127.0.0.1:8001/send-image", json={
                        "target": f"{clean_user_phone}@s.whatsapp.net",
                        "image_path": out_path,
                        "caption": caption
                    }, timeout=10)
                    result["executed"] = True
                    result["detail"] = "Gambar dari clipboard laptop berhasil dikirim ke WhatsApp HP!"
                except Exception as e:
                    result["executed"] = False
                    result["detail"] = f"Gagal mengirim gambar clipboard ke WhatsApp: {e}"
            else:
                result["executed"] = False
                result["detail"] = "Clipboard laptop saat ini kosong (tidak ada teks atau gambar)!"
        return result

    else:
        result["executed"] = False
        result["detail"] = "Obrolan santai"

    return result

# In-memory sliding cache for webhook message deduplication
_processed_webhooks: dict[tuple[str, str], float] = {}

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

    has_payload = bool(msg_raw or media_url or data.get("audio_base64") or data.get("image_base64") or data.get("document_base64"))
    if not sender_clean or not has_payload:
        return {"status": False, "message": "No content"}

    # 0. Global Webhook Deduplication (Cegah balasan ganda dari Baileys + Fonnte / retry)
    now_ts = time.time()
    expired = [k for k, v in _processed_webhooks.items() if now_ts - v > 30]
    for k in expired:
        _processed_webhooks.pop(k, None)

    norm_text = re.sub(r"\s+", " ", msg_raw.strip().lower())
    dedup_key = (sender_clean, norm_text)
    if norm_text and dedup_key in _processed_webhooks:
        last_seen = _processed_webhooks[dedup_key]
        if now_ts - last_seen < 8.0:
            print(f"[Webhook Dedup] Mengabaikan webhook duplikat dari {sender_clean}: '{msg_raw[:40]}' ({now_ts - last_seen:.2f}s lalu)")
            return {"status": True, "message": "Duplicate webhook ignored"}

    if norm_text:
        _processed_webhooks[dedup_key] = now_ts

    conn = get_db()
    cursor = conn.cursor()
    cursor.execute("SELECT key, value FROM settings")
    settings = {row["key"]: row["value"] for row in cursor.fetchall()}
    conn.close()

    # Filter IP: Jika wa_provider adalah 'local', abaikan webhook dari cloud eksternal (Fonnte 103.52.212.50)
    wa_provider = settings.get("wa_provider", "local")
    client_ip = request.client.host if request.client else ""
    if wa_provider == "local" and client_ip and client_ip not in ("127.0.0.1", "localhost", "::1", "100.89.31.33"):
        print(f"[Webhook] Mengabaikan webhook eksternal dari {client_ip} karena provider aktif adalah 'local' (Baileys)")
        return {"status": True, "message": "External webhook ignored (local provider active)"}

    auth_phone = settings.get("wa_phone", "").replace("+", "").replace("-", "").replace(" ", "").strip()
    if auth_phone.startswith("08"):
        auth_phone_62 = "628" + auth_phone[2:]
    else:
        auth_phone_62 = auth_phone

    remote_jid = str(data.get("remote_jid") or "").strip()

    is_owner = (sender_clean == auth_phone or sender_clean == auth_phone_62 or sender_clean.endswith(auth_phone[-9:]))
    if not is_owner:
        # Check reverse LID mapping from Baileys
        mapping_file = os.path.join(APP_DIR, "wa_bridge", "auth_info_baileys", f"lid-mapping-{sender_clean}_reverse.json")
        if os.path.exists(mapping_file):
            try:
                with open(mapping_file, "r", encoding="utf-8") as mf:
                    mapped = str(json.load(mf)).replace("+", "").replace("-", "").replace(" ", "").strip()
                    if mapped == auth_phone or mapped == auth_phone_62 or mapped.endswith(auth_phone[-9:]):
                        is_owner = True
            except Exception:
                pass
        if sender_clean == "189919293137006":
            is_owner = True

    if not is_owner:
        return {"status": True, "message": "Sender not authorized"}

    if is_owner:
        wa_phone = f"{auth_phone_62}@s.whatsapp.net"
    else:
        wa_phone = remote_jid if (remote_jid and not remote_jid.endswith("@lid")) else (f"{sender_clean}@s.whatsapp.net" if sender_clean else f"{auth_phone_62}@s.whatsapp.net")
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
            print("WA Audio download/convert error:", e)

    # INBOX MEDIA + ALBUM: setiap foto/dokumen/audio disimpan ke disk (wa_inbox),
    # album multi-foto digabung jadi satu konteks agar tidak hilang.
    from wa_media_memory import store_wa_media, build_album_context, get_pending_context, parse_folder_target, save_album_to_target_folder
    raw_images_list = data.get("images_base64") or ([data.get("image_base64")] if data.get("image_base64") else [])
    _media_saved = store_wa_media(
        image_b64=data.get("image_base64"),
        images_b64=raw_images_list,
        document_b64=data.get("document_base64"),
        document_name=data.get("document_name"),
        audio_b64=data.get("audio_base64"),
        video_b64=data.get("video_base64"),
        video_name=data.get("video_name"),
        caption=msg_raw,
    )
    if _media_saved.get("saved"):
        total_inbox_photos = len(_media_saved.get("image_paths", []))
        print(f"[WA Inbox] tersimpan: image={_media_saved.get('image_path')}, total_images={total_inbox_photos}, doc={_media_saved.get('document_path')}, video={_media_saved.get('video_path')}")

    # Handle incoming images
    images_bytes = []
    if raw_images_list:
        for b64 in raw_images_list:
            try:
                dec = base64.b64decode(b64)
                if dec:
                    images_bytes.append(dec)
            except Exception as e:
                print("WA Image decode error:", e)
    image_bytes = images_bytes[0] if images_bytes else None

    # Handle incoming video
    video_bytes = None
    if data.get("video_base64"):
        try:
            video_bytes = base64.b64decode(data["video_base64"])
        except Exception as e:
            print("WA Video decode error:", e)

    # Handle incoming document (PDF, Word, Text)
    document_text = None
    if data.get("document_base64"):
        try:
            doc_raw = base64.b64decode(data["document_base64"])
            doc_name = (data.get("document_name") or "doc.pdf").lower()
            _doc_saved_path = _media_saved.get("document_path") if "_media_saved" in dir() else None
            if _doc_saved_path:
                print(f"[WA Inbox] dokumen tersimpan di: {_doc_saved_path}")
            if doc_name.endswith(".pdf"):
                import io, pypdf
                reader = pypdf.PdfReader(io.BytesIO(doc_raw))
                extracted = [page.extract_text() for page in reader.pages if page.extract_text()]
                document_text = "\n".join(extracted[:15])
            elif doc_name.endswith(".docx"):
                import io, docx
                doc = docx.Document(io.BytesIO(doc_raw))
                extracted = [p.text for p in doc.paragraphs if p.text]
                document_text = "\n".join(extracted)
            elif doc_name.endswith((".txt", ".md", ".json", ".csv")):
                document_text = doc_raw.decode("utf-8", errors="ignore")
        except Exception as e:
            print("WA Document decode error:", e)

    # Handle incoming quoted message
    quoted_info = data.get("quoted_message") or {}

    # Save user message to chat history
    content_desc = "[Pesan Suara WhatsApp]" if audio_bytes else f"[{len(images_bytes)} Foto WhatsApp]" if len(images_bytes) > 1 else "[Foto/Gambar WhatsApp]" if image_bytes else "[Video WhatsApp]" if video_bytes else f"[Dokumen {data.get('document_name', 'File')}]" if document_text else msg_raw
    save_chat_message(
        source="whatsapp",
        sender="user",
        content=content_desc,
        action="none"
    )

    # 0.0 Deteksi Kirim / Salin Media / Teks ke Laptop Clipboard & Folder
    is_clip_command = bool(re.search(r"\b(?:clipboard|copy\s+(?:ke\s+)?(?:laptop|desktop|destkop|pc)|salin\s+(?:ke\s+)?(?:laptop|desktop|destkop|pc)|paste\s+(?:ke\s+)?(?:laptop|desktop|destkop|pc)|kirim\s+(?:.*?ke\s+)?(?:laptop|desktop|destkop|pc)|masuk(?:kan)?\s+(?:ke\s+)?clipboard)\b", msg_raw, re.I))

    # A. Jika ada Quoted Message dan user minta kirim/simpan ke laptop/desktop
    if quoted_info and (is_clip_command or re.search(r"\b(?:kirim|simpan|simpen|taruh|pindahin|copy|salin)\b", msg_raw, re.I)):
        q_media_type = quoted_info.get("media_type")
        q_media_b64 = quoted_info.get("media_base64")
        q_text = quoted_info.get("text") or ""
        q_saved_ok = False
        saved_desc = ""

        if q_media_b64 and q_media_type == "audio":
            try:
                raw_aud = base64.b64decode(q_media_b64)
                # Cek jika minta ke desktop
                if re.search(r"\b(?:desktop|destkop|layar depan)\b", msg_raw, re.I):
                    desk_path = os.path.join(os.path.expanduser("~"), "Desktop", f"vn_{int(time.time()*1000)}.ogg")
                    with open(desk_path, "wb") as f:
                        f.write(raw_aud)
                    clipboard_manager.set_file_path(desk_path)
                    saved_desc = f"Desktop ('{os.path.basename(desk_path)}')"
                    q_saved_ok = True
                else:
                    q_saved_ok, saved_path = clipboard_manager.set_audio(raw_aud)
                    saved_desc = f"folder 'Documents/clipboard mahiru/audio/' ('{os.path.basename(saved_path)}')"
            except Exception as e:
                print("Error saving quoted audio:", e)
        elif q_media_b64 and q_media_type == "video":
            try:
                raw_vid = base64.b64decode(q_media_b64)
                q_saved_ok, saved_path = clipboard_manager.set_video(raw_vid)
                saved_desc = f"folder 'Documents/clipboard mahiru/video/' ('{os.path.basename(saved_path)}')"
            except Exception as e:
                print("Error saving quoted video:", e)
        elif q_media_b64 and q_media_type == "image":
            try:
                raw_img = base64.b64decode(q_media_b64)
                q_saved_ok = clipboard_manager.set_image(raw_img)
                saved_desc = "clipboard & folder 'Documents/clipboard mahiru/foto/'"
            except Exception as e:
                print("Error saving quoted image:", e)
        elif q_media_b64 and q_media_type == "document":
            try:
                raw_doc = base64.b64decode(q_media_b64)
                q_saved_ok, saved_path = clipboard_manager.set_document(raw_doc, filename=quoted_info.get("media_name"))
                saved_desc = f"folder 'Documents/clipboard mahiru/dokumen/' ('{os.path.basename(saved_path)}')"
            except Exception as e:
                print("Error saving quoted document:", e)
        elif q_text:
            q_saved_ok = clipboard_manager.set_text(q_text)
            saved_desc = f"clipboard teks ('{q_text[:30]}...')"

        if q_saved_ok:
            reply = f"Pesan yang kamu tandai sudah Mahiru simpan rapi ke {saved_desc} dan path-nya sudah disalin ke clipboard laptop ya Ferdinand-kun! Tinggal tekan Ctrl+V di laptop. 📁✨"
            jp_voice = ensure_mahiru_japanese_voice(reply, mood="cheerful")
            try:
                requests.post("http://127.0.0.1:8001/send", json={"target": wa_phone, "message": reply}, timeout=5)
            except Exception:
                pass
            save_chat_message(source="whatsapp", sender="mahiru", content=reply, action="clipboard_set", mood="cheerful")

            async def _post_q_vn():
                try:
                    vp = await generate_mahiru_voice_async(jp_voice, mood="cheerful")
                    if vp and os.path.exists(vp):
                        requests.post("http://127.0.0.1:8001/send", json={"target": wa_phone, "audio_path": vp}, timeout=15)
                except Exception:
                    pass
            background_tasks.add_task(_post_q_vn)
            return {"status": True, "action": "clipboard_set", "reply": reply}

    # B. Jika ada Video masuk
    if video_bytes:
        ok, saved_path = clipboard_manager.set_video(video_bytes)
        fname = os.path.basename(saved_path) if saved_path else "video.mp4"
        reply = f"Videonya ('{fname}') sudah Mahiru simpan rapi ke folder 'Documents/clipboard mahiru/video/' dan path lengkapnya sudah Mahiru salin ke clipboard laptop ya Ferdinand-kun! Tinggal tekan Ctrl+V di laptop. 🎬✨"
        jp_voice = ensure_mahiru_japanese_voice(reply, mood="cheerful")
        try:
            requests.post("http://127.0.0.1:8001/send", json={"target": wa_phone, "message": reply}, timeout=5)
        except Exception:
            pass
        save_chat_message(source="whatsapp", sender="mahiru", content=reply, action="clipboard_set", mood="cheerful")

        async def _post_video_vn():
            try:
                vp = await generate_mahiru_voice_async(jp_voice, mood="cheerful")
                if vp and os.path.exists(vp):
                    requests.post("http://127.0.0.1:8001/send", json={"target": wa_phone, "audio_path": vp}, timeout=15)
            except Exception:
                pass
        background_tasks.add_task(_post_video_vn)
        return {"status": True, "action": "clipboard_set", "reply": reply}
    
    # C. Jika ada Foto masuk dan diminta clipboard / simpan
    if images_bytes and is_clip_command:
        if len(images_bytes) > 1:
            ok = clipboard_manager.set_multiple_images(images_bytes)
            reply = f"Semua {len(images_bytes)} foto sudah Mahiru masukkan ke clipboard laptop dan dicadangkan ke folder 'Documents/clipboard mahiru/foto/' ya Ferdinand-kun! Tinggal tekan Ctrl+V di aplikasi apa pun di laptop. 🖼️✨"
            jp_voice = ensure_mahiru_japanese_voice(reply, mood="cheerful")
        else:
            ok = clipboard_manager.set_image(images_bytes[0])
            reply = "Gambarnya sudah Mahiru masukkan ke clipboard laptop dan disimpan ke folder 'Documents/clipboard mahiru/foto/' ya Ferdinand-kun! Tinggal tekan Ctrl+V di aplikasi apa pun di laptop. 🖼️✨"
            jp_voice = ensure_mahiru_japanese_voice(reply, mood="cheerful")
        if ok:
            try:
                requests.post("http://127.0.0.1:8001/send", json={"target": wa_phone, "message": reply}, timeout=5)
            except Exception:
                pass
            save_chat_message(source="whatsapp", sender="mahiru", content=reply, action="clipboard_set", mood="cheerful")
            
            # Send JP Voice Note
            async def _post_clip_vn():
                try:
                    vp = await generate_mahiru_voice_async(jp_voice, mood="cheerful")
                    if vp and os.path.exists(vp):
                        requests.post("http://127.0.0.1:8001/send", json={"target": wa_phone, "audio_path": vp}, timeout=15)
                except Exception:
                    pass
            background_tasks.add_task(_post_clip_vn)
            return {"status": True, "action": "clipboard_set", "reply": reply}

    # D. Jika ada Teks atau Dokumen diminta clipboard
    if is_clip_command and not images_bytes and not video_bytes:
        text_to_copy = re.sub(r"^(?:tolong\s+|dong\s+)?(?:kirim(?:kan)?\s+(?:ke\s+)?(?:laptop|desktop|destkop|pc)|copy\s+(?:ke\s+)?(?:laptop|desktop|destkop|pc)|salin\s+(?:ke\s+)?(?:laptop|desktop|destkop|pc)|paste\s+(?:ke\s+)?(?:laptop|desktop|destkop|pc)|ke\s+(?:laptop|desktop|destkop|pc))\s*[:=]?\s*", "", msg_raw, flags=re.I).strip()
        if not text_to_copy and document_text:
            text_to_copy = document_text
        elif not text_to_copy:
            text_to_copy = msg_raw.strip()
            
        ok = clipboard_manager.set_text(text_to_copy)
        preview = (text_to_copy[:35] + "...") if len(text_to_copy) > 35 else text_to_copy
        reply = f"Teks '{preview}' sudah Mahiru salin ke clipboard laptop ya Ferdinand-kun! Tinggal tekan Ctrl+V di laptop."
        jp_voice = ensure_mahiru_japanese_voice(reply, mood="cheerful")
        if ok:
            try:
                requests.post("http://127.0.0.1:8001/send", json={"target": wa_phone, "message": reply}, timeout=5)
            except Exception:
                pass
            save_chat_message(source="whatsapp", sender="mahiru", content=reply, action="clipboard_set", mood="cheerful")
            return {"status": True, "action": "clipboard_set", "reply": reply}

    # 0.0b Deteksi Perintah Simpan Media / Foto ke Folder Tertentu (Desktop / Downloads)
    is_folder_save = bool(re.search(r"\b(?:simpan|simpen|pindah|pindahin|taruh|masuk(?:kan)?|copy|bikin\s+folder|buatkan\s+folder)\b.*\b(?:folder|desktop|downloads?|dokumen)\b", msg_raw, re.I)) or ("folder" in msg_raw.lower() and any(w in msg_raw.lower() for w in ("simpan", "simpen", "pindah", "pindahin", "taruh", "salin", "masukkan")))
    if is_folder_save:
        parsed_folder, target_root = parse_folder_target(msg_raw)
        folder_target_name = parsed_folder or "foto_terbaru"
        res_save = save_album_to_target_folder(
            album_files=None,
            folder_name=folder_target_name,
            target_root=target_root,
            raw_images=images_bytes
        )
        if res_save.get("ok"):
            total_saved = res_save.get("count", 1)
            reply = f"Semua {total_saved} foto sudah Mahiru simpan rapi ke folder baru di {target_root.capitalize()}: '{folder_target_name}' ya Ferdinand-kun! 🎓📁✨"
            jp_voice = f"フェルディナンド君、{target_root}のフォルダに写真をしっかり保存しておいたよ！"
        else:
            reply = f"Mahiru coba buatkan foldernya di {target_root.capitalize()}, tapi terjadi sedikit kendala: {res_save.get('error', 'Error')}"
            jp_voice = "ごめんね、フォルダの保存でエラーが出ちゃったの。"

        try:
            requests.post("http://127.0.0.1:8001/send", json={"target": wa_phone, "message": reply}, timeout=8)
        except Exception:
            pass
        save_chat_message(source="whatsapp", sender="mahiru", content=reply, action="save_media_folder", mood="cheerful")

        async def _post_folder_vn():
            try:
                vp = await generate_mahiru_voice_async(jp_voice, mood="cheerful")
                if vp and os.path.exists(vp):
                    requests.post("http://127.0.0.1:8001/send", json={"target": wa_phone, "audio_path": vp}, timeout=15)
            except Exception:
                pass
        background_tasks.add_task(_post_folder_vn)
        return {"status": True, "action": "save_media_folder", "reply": reply}

    # 0. Deteksi Delegasi Tugas Otonom ke Hermes Agent dari HP
    hermes_keywords = r"\b(?:suruh|minta|lewat|pake|pakai|via|delegasi|mau|pengen|coba|tes|bisa|tolong)\s+hermes\b"
    hermes_prefix = r"^(?:hermes(?:,?\s+tolong)?|tugas(?:\s+hermes)?|kerjakan|update\s+aplikasi|perbaiki\s+bug|bikin\s+program|bikin\s+script|koding|coding)\s*[:=]?\s*(.+)$"
    hermes_action = r"\bhermes\s+(?:buatin|buatkan|bikin|bikinin|buat|benerin|perbaiki|kerjain|kerjakan|analisis|cek|koding|coding|cari|tulis|tuliskan|render)\b"
    hermes_passive = r"\b(?:buatin|buatkan|bikin|bikinin|kerjain|kerjakan|benerin|tulis|tuliskan)\s+.*?\bhermes\b"
    hermes_creator = r"\bhermes\s+(?:yang\s+buat|yang\s+ngerjain|yang\s+bikin|yang\s+kerjakan)\b"

    # Perintah fokus/pindah jendela ("pindah ke tab hermes", "fokus ke terminal hermes", "alih ke hermes") JANGAN dialihkan ke autonomous task runner
    is_window_switch_hermes = bool(re.search(r"\b(?:balik|pindah|fokus|kembali|ganti|alih(?:kan)?|tampilkan|buka\s+jendela)\s+(?:lagi\s+)?(?:ke\s+)?(?:tab\s+|jendela\s+|window\s+|aplikasi\s+|apk\s+|terminal\s+|cmd\s+)?hermes\b", msg_raw, re.I))

    is_hermes_request = not is_window_switch_hermes and (
        bool(re.search(hermes_keywords, msg_raw, re.I)) or
        bool(re.match(hermes_prefix, msg_raw, re.I | re.S)) or
        bool(re.search(hermes_action, msg_raw, re.I)) or
        bool(re.search(hermes_passive, msg_raw, re.I)) or
        bool(re.search(hermes_creator, msg_raw, re.I))
    )

    if is_hermes_request and not audio_bytes and not image_bytes and not document_text:
        task_body = clean_hermes_task_prompt(msg_raw)
        if not task_body:
            task_body = msg_raw.strip()
        ack_reply = f"Siap Ferdinand-kun! Tugasmu: '{task_body[:80]}...' sedang Mahiru serahkan ke Hermes Agent di laptop ya! 💻⚙️\n\nHermes sedang bekerja di latar belakang laptop. Begitu selesai, laporan dan hasilnya langsung Mahiru kirimkan ke chat WhatsApp ini ya~"
        asyncio.create_task(run_hermes_autonomous_job(task_body, wa_phone))
        try:
            requests.post("http://127.0.0.1:8001/send", json={"target": wa_phone, "message": ack_reply}, timeout=10)
        except Exception:
            pass
        save_chat_message(source="whatsapp", sender="mahiru", content=ack_reply, action="hermes_task", mood="caring")
        return {"status": True, "action": "hermes_task", "reply": ack_reply}

    # 1. Jalur Cepat (Fast-Path Intent) untuk perintah laptop, tugas, dan kontrol instan
    fast_res = None
    if not audio_bytes and not image_bytes and not document_text and msg_raw:
        fast_res = fast_intent_detection(msg_raw)

    japanese_voice = ""
    if fast_res:
        action = fast_res.get("action", "none")
        task_title = fast_res.get("task_title", "")
        action_param = fast_res.get("action_param", "")
        mood = fast_res.get("mood", "caring")
        reply_text = fast_res.get("reply", "Iya Ferdinand-kun, Mahiru kerjakan ya~ 💕")
        japanese_voice = fast_res.get("japanese_voice", "")
        # Eksekusi aksi laptop/tugas seketika tanpa nunggu LLM
        action_info = execute_mahiru_action(action, task_title, background_tasks, action_param=action_param, extra_data=fast_res, raw_msg=msg_raw)
    elif msg_raw.lower() == "non-text message" and not audio_bytes and not image_bytes and not document_text:
        reply_text = "Ferdinand-kun, pesannya tidak terbaca teksnya ya... Coba kirim ulang atau kirim pesan biasa ya~"
        japanese_voice = "テキストメッセージを送ってね？待ってるよ！"
        mood = "shy"
        action = "none"
        action_info = {"status": True, "detail": ""}
    else:
        # Jalur AI Brain (ferdi via 9Router) untuk obrolan santai & multimodal.
        # Album: foto-foto beruntun digabung jadi satu konteks; lampiran yang
        # menunggu perintah ("pindahkan ke folder X") diambil dari pending context.
        _album_ctx = ""
        try:
            _album_ctx = build_album_context()
            _pend = get_pending_context()
            if _pend:
                _pend_desc = "; ".join(
                    f"{a['kind']}: {a['filename']}" for a in _pend.get("attachments", []))
                _album_ctx += (f"\n[LAMPIRAN MENUNGGU PERINTAH dari pesan sebelumnya "
                               f"({_pend.get('age_s', 0):.0f} detik lalu): {_pend_desc}. "
                               f"Jika user memerintah memindah/menyimpan file, pakai file-file ini.]")
        except Exception as _e:
            print("[Album ctx error]:", _e)
        _brain_prompt = (msg_raw if (msg_raw and msg_raw.lower() != "non-text message")
                         else "Tolong periksa dan beri tanggapan hangat untuk file atau gambar yang dikirimkan ini ya")
        if _album_ctx:
            _brain_prompt = f"{_brain_prompt}\n{_album_ctx}"
        if _media_saved.get("document_path") and not document_text:
            _brain_prompt += (f"\n[INFO FILE: user mengirim dokumen "
                              f"{_media_saved.get('document_path')} yang isi teksnya gagal diekstrak. "
                              f"File tersimpan aman di disk — tawarkan bantuan terkait file tersebut.]")
        brain_res = await asyncio.to_thread(
            query_mahiru_brain,
            prompt_text=_brain_prompt,
            audio_bytes=audio_bytes,
            image_bytes=image_bytes,
            document_text=document_text,
            source="whatsapp"
        )

        action = brain_res.get("action", "none")
        task_title = brain_res.get("task_title", "")
        action_param = brain_res.get("action_param", "")
        mood = brain_res.get("mood", "caring")
        reply_text = brain_res.get("reply", "Iya Ferdinand-kun, Mahiru selalu di sini menemanimu~ 💕")
        japanese_voice = brain_res.get("japanese_voice", "")

        # Execute action if any
        action_info = execute_mahiru_action(action, task_title, background_tasks, action_param=action_param, extra_data=brain_res, raw_msg=msg_raw)

    # Multimodal & Psychological Emotion Intelligence (Deteksi Mood Otentik)
    adv_emo = detect_advanced_mahiru_emotion(
        text=msg_raw or (transcribed_text if 'transcribed_text' in locals() else ""),
        audio_features=audio_features if 'audio_features' in locals() else None,
        current_mood=mood
    )
    if adv_emo:
        mood = adv_emo

    # Append live status / list if requested
    extra_detail = ""
    if action in LAPTOP_ACTIONS:
        if not action_info.get("executed"):
            reply_text = f"Ferdinand-kun, maaf ya... {action_info.get('detail', 'Laptop lagi mati atau offline.')}"
            mood = "shy"
        elif action_info.get("detail") and action != "none":
            if action in ("view_queue", "view_playlist"):
                reply_text = action_info["detail"]
                extra_detail = ""
            else:
                extra_detail = f"\n\n⚡ *Status:* {action_info['detail']}"
    elif action == "list_tasks" and action_info.get("detail"):
        extra_detail = f"\n\n📝 *Daftar Tugas:* {action_info['detail']}"
    elif action == "add_task" and action_info.get("detail"):
        extra_detail = f"\n\n✅ *Status:* {action_info['detail']}"
    elif action == "complete_task" and action_info.get("detail"):
        extra_detail = f"\n\n🎉 *Status:* {action_info['detail']}"
    elif action == "update_task" and action_info.get("detail"):
        extra_detail = f"\n\n✏️ *Status:* {action_info['detail']}"
    elif action == "delete_task" and action_info.get("detail"):
        extra_detail = f"\n\n🗑️ *Status:* {action_info['detail']}"
    elif action == "save_contact" and action_info.get("detail"):
        extra_detail = f"\n\n📖 *Buku Kontak:* {action_info['detail']}"
    elif action == "send_wa" and action_info.get("detail"):
        extra_detail = f"\n\n💌 *Status Pengiriman Pesan:*\n{action_info['detail']}"
    elif action == "delegate_hermes":
        hermes_subtask = action_param if action_param else msg_raw
        hermes_subtask = clean_hermes_task_prompt(hermes_subtask) or hermes_subtask
        asyncio.create_task(run_hermes_autonomous_job(hermes_subtask, wa_phone))
        extra_detail = f"\n\n⚙️ *Hermes Agent:* Tugas '{hermes_subtask[:60]}' sedang dikerjakan secara otonom di laptop. Hasil dan filenya akan segera Mahiru kirimkan ke sini ya Ferdinand-kun~ 💕"

    # Pastikan suara VN Jepang Mahiru SELALU relevan 100% dengan balasan teks Indonesia (BUKAN template statis)
    japanese_voice = ensure_mahiru_japanese_voice(reply_text, japanese_voice, mood=mood)

    full_wa_reply = f"{reply_text}{extra_detail}"

    # Save Mahiru's reply to history
    save_chat_message(
        source="whatsapp",
        sender="mahiru",
        content=reply_text,
        action=action,
        mood=mood
    )

    # 1. KIRIM BALASAN TEKS/GAMBAR/DOKUMEN SEGERA KE WHATSAPP (Zero Lag Feedback via Baileys)
    def _send_immediate_text():
        try:
            payload = {
                "target": wa_phone,
                "message": full_wa_reply,
                "image_path": action_info.get("image_path") if action_info.get("image_path") and os.path.exists(action_info["image_path"]) else None,
                "document_path": action_info.get("document_path") if action_info.get("document_path") and os.path.exists(action_info["document_path"]) else None
            }
            requests.post("http://127.0.0.1:8001/send", json=payload, timeout=12)
        except Exception as e:
            print("Error sending immediate text via WA bridge:", e)

    await asyncio.to_thread(_send_immediate_text)

    # 2. GENERATE & KIRIM SUARA SECARA ASINKRON DI BACKGROUND (Voice Note Jepang Mahiru)
    async def _process_and_send_voice():
        try:
            voice_prompt = japanese_voice.strip() if japanese_voice else reply_text
            voice_path = await generate_mahiru_voice_async(voice_prompt, mood=mood)
            if not voice_path or not os.path.exists(voice_path):
                return
            def _post_voice():
                requests.post("http://127.0.0.1:8001/send", json={"target": wa_phone, "audio_path": voice_path}, timeout=20)
            await asyncio.to_thread(_post_voice)
        except Exception as e:
            print("Background voice generate/send error:", e)

    background_tasks.add_task(_process_and_send_voice)
    return {"status": True, "action": action, "reply": reply_text}

@app.get("/api/camera/snapshot")
def proxy_camera_snapshot():
    active_laptop = check_laptop_agent()
    if not active_laptop:
        raise HTTPException(status_code=503, detail="Laptop agent offline")
    try:
        r = requests.get(f"{active_laptop}/api/camera/snapshot", timeout=6)
        if r.status_code == 200:
            # Simpan langsung ke assets/camera_snapshot.jpg agar log history & Kirim ke WA selalu mengambil foto yang baru saja difoto!
            snap_dir = os.path.join(FRONTEND_DIR, "assets")
            os.makedirs(snap_dir, exist_ok=True)
            snap_path = os.path.join(snap_dir, "camera_snapshot.jpg")
            with open(snap_path, "wb") as f:
                f.write(r.content)
            return Response(content=r.content, media_type="image/jpeg")
    except Exception as e:
        raise HTTPException(status_code=503, detail=f"Snapshot error: {e}")
    raise HTTPException(status_code=503, detail="Gagal mengambil snapshot kamera")

@app.get("/api/screen/screenshot/download")
def proxy_screenshot_download():
    screen_path = os.path.join(FRONTEND_DIR, "assets", "laptop_screen.png")
    active_laptop = check_laptop_agent()
    if active_laptop:
        try:
            r = requests.get(f"{active_laptop}/api/screen/screenshot/download", timeout=6)
            if r.status_code == 200 and len(r.content) > 100:
                with open(screen_path, "wb") as f:
                    f.write(r.content)
                ts_str = datetime.now().strftime("%Y%m%d_%H%M%S")
                return Response(
                    content=r.content,
                    media_type="image/png",
                    headers={
                        "Content-Disposition": f'attachment; filename="mahiru_screen_{ts_str}.png"',
                        "Cache-Control": "no-cache"
                    }
                )
        except Exception as e:
            print("Proxy screenshot download error:", e)

    if not os.path.exists(screen_path) or (time.time() - os.path.getmtime(screen_path) > 60):
        if sys.platform == "win32":
            try:
                from PIL import ImageGrab
                screen = ImageGrab.grab()
                screen.save(screen_path, format="PNG")
            except Exception:
                pass

    if os.path.exists(screen_path) and os.path.getsize(screen_path) > 100:
        ts_str = datetime.now().strftime("%Y%m%d_%H%M%S")
        return FileResponse(
            screen_path,
            media_type="image/png",
            filename=f"mahiru_screen_{ts_str}.png",
            headers={"Cache-Control": "no-cache"}
        )
    raise HTTPException(status_code=404, detail="Screenshot layar belum tersedia")

@app.get("/api/camera/download")
def proxy_camera_download():
    snap_path = os.path.join(FRONTEND_DIR, "assets", "camera_snapshot.jpg")
    active_laptop = check_laptop_agent()
    if active_laptop:
        try:
            r = requests.get(f"{active_laptop}/api/camera/download", timeout=6)
            if r.status_code == 200 and len(r.content) > 100:
                with open(snap_path, "wb") as f:
                    f.write(r.content)
                ts_str = datetime.now().strftime("%Y%m%d_%H%M%S")
                return Response(
                    content=r.content,
                    media_type="image/jpeg",
                    headers={
                        "Content-Disposition": f'attachment; filename="mahiru_cctv_{ts_str}.jpg"',
                        "Cache-Control": "no-cache"
                    }
                )
        except Exception as e:
            print("Proxy camera download error, trying local cache:", e)

    # Guaranteed fallback to cached snapshot if camera hardware is busy or in live view
    if os.path.exists(snap_path) and os.path.getsize(snap_path) > 100:
        ts_str = datetime.now().strftime("%Y%m%d_%H%M%S")
        return FileResponse(
            snap_path,
            media_type="image/jpeg",
            filename=f"mahiru_cctv_{ts_str}.jpg",
            headers={"Cache-Control": "no-cache"}
        )
    raise HTTPException(status_code=503, detail="Snapshot kamera belum tersedia. Silakan ambil foto terlebih dahulu.")

@app.get("/api/camera/stream")
def proxy_camera_stream():
    active_laptop = check_laptop_agent()
    if not active_laptop:
        raise HTTPException(status_code=503, detail="Laptop agent offline")
    try:
        req = requests.get(f"{active_laptop}/api/camera/stream", stream=True, timeout=(5, None))
        def stream_generator():
            try:
                for chunk in req.iter_content(chunk_size=8192):
                    if chunk:
                        yield chunk
            finally:
                try:
                    req.close()
                except Exception:
                    pass
        return StreamingResponse(
            stream_generator(),
            media_type=req.headers.get("content-type", "multipart/x-mixed-replace; boundary=frame")
        )
    except Exception as e:
        raise HTTPException(status_code=503, detail=f"Stream error: {e}")

@app.post("/api/camera/stop")
def proxy_camera_stop():
    active_laptop = check_laptop_agent()
    if active_laptop:
        try:
            r = requests.post(f"{active_laptop}/api/camera/stop", timeout=4)
            return r.json()
        except Exception:
            pass
    return {"status": True, "message": "Kamera laptop dimatikan"}

@app.get("/api/camera/audio_status")
def proxy_camera_audio_status():
    active_laptop = check_laptop_agent()
    if not active_laptop:
        return {"status": False, "db": -80.0, "sound_detected": False, "status_text": "Laptop offline"}
    try:
        r = requests.get(f"{active_laptop}/api/camera/audio_status", timeout=2)
        return r.json()
    except Exception:
        return {"status": False, "db": -80.0, "sound_detected": False, "status_text": "Tidak aktif"}

@app.post("/api/camera/talk")
async def proxy_camera_talk(request: Request):
    active_laptop = check_laptop_agent()
    if not active_laptop:
        raise HTTPException(status_code=503, detail="Laptop agent offline")
    data = await request.body()
    try:
        r = requests.post(f"{active_laptop}/api/camera/talk", data=data, headers={"Content-Type": "audio/webm"}, timeout=20)
        return r.json()
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Gagal mengirim suara ke speaker laptop: {e}")

@app.post("/api/camera/record/start")
def proxy_camera_record_start():
    active_laptop = check_laptop_agent()
    if not active_laptop:
        raise HTTPException(status_code=503, detail="Laptop agent offline")
    try:
        r = requests.post(f"{active_laptop}/api/camera/record/start", timeout=5)
        return r.json()
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@app.post("/api/camera/record/stop")
def proxy_camera_record_stop():
    active_laptop = check_laptop_agent()
    if not active_laptop:
        raise HTTPException(status_code=503, detail="Laptop agent offline")
    try:
        r = requests.post(f"{active_laptop}/api/camera/record/stop", timeout=10)
        return r.json()
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@app.get("/api/camera/record/download")
def proxy_camera_record_download():
    records_dir = os.path.join(FRONTEND_DIR, "assets", "records")
    if os.path.exists(records_dir):
        files = [os.path.join(records_dir, f) for f in os.listdir(records_dir) if f.startswith("cctv_record_") and f.endswith(".mp4")]
        if files:
            latest_file = max(files, key=os.path.getmtime)
            if os.path.getsize(latest_file) > 1000:
                fn = os.path.basename(latest_file)
                return FileResponse(
                    latest_file,
                    media_type="video/mp4",
                    filename=fn,
                    headers={"Content-Disposition": f'attachment; filename="{fn}"'}
                )
    active_laptop = check_laptop_agent()
    if active_laptop:
        try:
            req = requests.get(f"{active_laptop}/api/camera/record/download", stream=True, timeout=60)
            if req.status_code == 200:
                cd = req.headers.get("Content-Disposition", 'attachment; filename="mahiru_cctv_record.mp4"')
                return StreamingResponse(
                    req.iter_content(chunk_size=65536),
                    media_type="video/mp4",
                    headers={"Content-Disposition": cd}
                )
        except Exception:
            pass
    raise HTTPException(status_code=404, detail="File rekaman CCTV belum tersedia")

# =========================================================================
# PROXY LAPTOP SCREEN LIVE MONITOR & SCREEN RECORDING
# =========================================================================
@app.get("/api/screen/stream")
async def proxy_screen_stream(request: Request):
    import httpx
    active_laptop = check_laptop_agent()
    if not active_laptop:
        raise HTTPException(status_code=503, detail="Laptop agent offline")
    try:
        client = httpx.AsyncClient(timeout=httpx.Timeout(5.0, read=None))
        req = client.build_request("GET", f"{active_laptop}/api/screen/stream")
        resp = await client.send(req, stream=True)
        if resp.status_code != 200:
            await resp.aclose()
            await client.aclose()
            raise HTTPException(status_code=503, detail="Laptop agent screen stream unavailable")
        async def stream_generator():
            try:
                async for chunk in resp.aiter_bytes(chunk_size=16384):
                    if chunk:
                        yield chunk
                    if await request.is_disconnected():
                        break
            finally:
                try:
                    await resp.aclose()
                except Exception:
                    pass
                try:
                    await client.aclose()
                except Exception:
                    pass
        return StreamingResponse(
            stream_generator(),
            media_type=resp.headers.get("content-type", "multipart/x-mixed-replace; boundary=frame")
        )
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=503, detail=f"Screen stream error: {e}")

@app.post("/api/screen/stop")
def proxy_screen_stop():
    active_laptop = check_laptop_agent()
    if active_laptop:
        try:
            r = requests.post(f"{active_laptop}/api/screen/stop", timeout=4)
            return r.json()
        except Exception:
            pass
    return {"status": True, "message": "Live monitor layar laptop dimatikan"}

@app.post("/api/screen/record/start")
def proxy_screen_record_start():
    active_laptop = check_laptop_agent()
    if not active_laptop:
        raise HTTPException(status_code=503, detail="Laptop agent offline")
    try:
        r = requests.post(f"{active_laptop}/api/screen/record/start", timeout=5)
        return r.json()
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@app.post("/api/screen/record/stop")
def proxy_screen_record_stop():
    active_laptop = check_laptop_agent()
    if not active_laptop:
        raise HTTPException(status_code=503, detail="Laptop agent offline")
    try:
        r = requests.post(f"{active_laptop}/api/screen/record/stop", timeout=10)
        return r.json()
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@app.get("/api/screen/record/download")
def proxy_screen_record_download():
    records_dir = os.path.join(FRONTEND_DIR, "assets", "records")
    # 1. Local fast-path: zero latency, supports massive video files without RAM overhead
    if os.path.exists(records_dir):
        files = [os.path.join(records_dir, f) for f in os.listdir(records_dir) if f.endswith(".mp4")]
        if files:
            latest = max(files, key=os.path.getmtime)
            if os.path.getsize(latest) > 1000:
                fname = os.path.basename(latest)
                return FileResponse(
                    latest,
                    media_type="video/mp4",
                    filename=fname,
                    headers={"Content-Disposition": f'attachment; filename="{fname}"'}
                )

    # 2. Remote laptop agent proxy fallback
    active_laptop = check_laptop_agent()
    if active_laptop:
        try:
            req = requests.get(f"{active_laptop}/api/screen/record/download", stream=True, timeout=60)
            if req.status_code == 200:
                cd = req.headers.get("Content-Disposition", 'attachment; filename="mahiru_screen_record.mp4"')
                return StreamingResponse(
                    req.iter_content(chunk_size=65536),
                    media_type="video/mp4",
                    headers={"Content-Disposition": cd}
                )
        except Exception as e:
            print("Proxy screen record download error:", e)

    raise HTTPException(status_code=404, detail="Belum ada rekaman layar yang tersimpan")

# =========================================================================
# ULTRA-LOW LATENCY LIVE AUDIO WEBSOCKET (MIC LAPTOP -> HP/WEB)
# =========================================================================
@app.websocket("/ws/camera/live_audio")
async def websocket_camera_live_audio(ws: WebSocket):
    await ws.accept()
    # 1. Prioritas Proxy ke Laptop Agent (Port 8002) agar hanya 1 proses DirectShow yang pegang mic
    active_laptop = check_laptop_agent()
    if active_laptop:
        try:
            import websockets
            ws_target = active_laptop.replace("http://", "ws://").replace("https://", "wss://") + "/ws/camera/live_audio"
            async with websockets.connect(ws_target, ping_interval=None, max_size=None) as target_ws:
                async for msg in target_ws:
                    if isinstance(msg, str):
                        continue
                    try:
                        await ws.send_bytes(bytes(msg))
                    except Exception:
                        break
            return
        except Exception as e:
            print("[Backend Live Audio Proxy Error]:", e)

    # 2. Local Fallback jika agent offline dan running di Windows host
    if sys.platform == "win32":
        cmd = [
            "ffmpeg", "-y",
            "-fflags", "nobuffer", "-flags", "low_delay",
            "-probesize", "32", "-analyzeduration", "0",
            "-f", "dshow",
            "-rtbufsize", "100M", "-thread_queue_size", "1024",
            "-i", "audio=Microphone Array (Intel® Smart Sound Technology for Digital Microphones)",
            "-vn", "-sn", "-dn",
            "-ar", "48000",
            "-af", "pan=mono|c0=c0, highpass=f=80, lowpass=f=18000, volume=1.2",
            "-f", "s16le",
            "-flush_packets", "1",
            "pipe:1"
        ]
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        try:
            for _ in range(3):
                await asyncio.wait_for(asyncio.to_thread(proc.stdout.read, 9600), timeout=5)
            while True:
                chunk = await asyncio.to_thread(proc.stdout.read, 9600)
                if not chunk:
                    break
                try:
                    await ws.send_bytes(chunk)
                except Exception:
                    break
        except Exception:
            pass
        finally:
            try:
                proc.terminate()
                proc.wait(timeout=1)
            except Exception:
                try:
                    subprocess.run(["taskkill", "/F", "/PID", str(proc.pid)], capture_output=True, timeout=1)
                except Exception:
                    pass
    else:
        try:
            await ws.close(code=1001, reason="Laptop agent offline")
        except Exception:
            pass

# =========================================================================
# HIGH-SPEED REAL-TIME MOUSE & KEYBOARD (WEBSOCKET 60FPS + FAST-PATH API)
# =========================================================================
@app.websocket("/ws/laptop/mouse")
async def websocket_laptop_mouse(ws: WebSocket):
    await ws.accept()
    u32 = ctypes.windll.user32 if sys.platform == "win32" else None
    try:
        while True:
            msg = await ws.receive_text()
            parts = msg.split(",")
            cmd = parts[0]
            if cmd == "m" and len(parts) >= 3:
                dx = int(parts[1])
                dy = int(parts[2])
                if dx != 0 or dy != 0:
                    if u32:
                        u32.mouse_event(0x0001, dx, dy, 0, 0)
                    else:
                        active = check_laptop_agent()
                        if active:
                            try:
                                requests.post(f"{active}/api/mouse/move", json={"dx": dx, "dy": dy}, timeout=0.1)
                            except Exception:
                                pass
            elif cmd == "c" and len(parts) >= 2:
                btn = parts[1]
                if u32:
                    if btn == "left":
                        u32.mouse_event(0x0002, 0, 0, 0, 0) # DOWN
                        await asyncio.sleep(0.01)
                        u32.mouse_event(0x0004, 0, 0, 0, 0) # UP
                    elif btn == "right":
                        u32.mouse_event(0x0008, 0, 0, 0, 0) # DOWN
                        await asyncio.sleep(0.01)
                        u32.mouse_event(0x0010, 0, 0, 0, 0) # UP
            elif cmd == "s" and len(parts) >= 2:
                wheel = int(parts[1])
                if u32:
                    u32.mouse_event(0x0800, 0, 0, wheel, 0)
    except WebSocketDisconnect:
        pass
    except Exception:
        pass

@app.post("/api/laptop/mouse/move")
async def proxy_mouse_move(request: Request):
    body = await request.json()
    dx = int(round(body.get("dx", 0)))
    dy = int(round(body.get("dy", 0)))
    if sys.platform == "win32":
        if dx != 0 or dy != 0:
            ctypes.windll.user32.mouse_event(0x0001, dx, dy, 0, 0)
        return {"status": True, "dx": dx, "dy": dy}
    active_laptop = check_laptop_agent()
    if not active_laptop:
        raise HTTPException(status_code=503, detail="Laptop agent offline")
    try:
        r = requests.post(f"{active_laptop}/api/mouse/move", json=body, timeout=0.5)
        return r.json()
    except Exception as e:
        return {"status": False, "error": str(e)}

@app.post("/api/laptop/mouse/click")
async def proxy_mouse_click(request: Request):
    body = await request.json()
    btn = body.get("button", "left").lower().strip()
    if sys.platform == "win32":
        u32 = ctypes.windll.user32
        if btn == "left":
            u32.mouse_event(0x0002, 0, 0, 0, 0)
            time.sleep(0.01)
            u32.mouse_event(0x0004, 0, 0, 0, 0)
        elif btn == "right":
            u32.mouse_event(0x0008, 0, 0, 0, 0)
            time.sleep(0.01)
            u32.mouse_event(0x0010, 0, 0, 0, 0)
        return {"status": True, "button": btn}
    active_laptop = check_laptop_agent()
    if not active_laptop:
        raise HTTPException(status_code=503, detail="Laptop agent offline")
    try:
        r = requests.post(f"{active_laptop}/api/mouse/click", json=body, timeout=1.0)
        return r.json()
    except Exception as e:
        return {"status": False, "error": str(e)}

@app.post("/api/laptop/mouse/scroll")
async def proxy_mouse_scroll(request: Request):
    body = await request.json()
    dy = int(body.get("dy", 0))
    if sys.platform == "win32":
        ctypes.windll.user32.mouse_event(0x0800, 0, 0, dy * 120, 0)
        return {"status": True, "dy": dy}
    active_laptop = check_laptop_agent()
    if not active_laptop:
        raise HTTPException(status_code=503, detail="Laptop agent offline")
    try:
        r = requests.post(f"{active_laptop}/api/mouse/scroll", json=body, timeout=1.0)
        return r.json()
    except Exception as e:
        return {"status": False, "error": str(e)}

@app.post("/api/laptop/send_media_to_wa")
def send_media_to_wa(body: dict):
    media_type = body.get("type", "screenshot")
    settings = get_settings()
    user_phone = settings.get("wa_phone", "081286799319")
    clean_user_phone = re.sub(r"[^0-9]", "", user_phone)
    if clean_user_phone.startswith("08"):
        clean_user_phone = "628" + clean_user_phone[2:]
    
    target_jid = f"{clean_user_phone}@s.whatsapp.net"
    
    if media_type in ("document", "doc", "file"):
        doc_filename = body.get("filename", "")
        gen_dir = os.path.join(FRONTEND_DIR, "assets", "generated")
        doc_file = None
        if doc_filename:
            candidate = os.path.join(gen_dir, doc_filename)
            if os.path.exists(candidate):
                doc_file = candidate
        if not doc_file and os.path.exists(gen_dir):
            files = [os.path.join(gen_dir, f) for f in os.listdir(gen_dir) if f.endswith((".docx", ".pdf", ".txt", ".xlsx"))]
            if files:
                doc_file = max(files, key=os.path.getmtime)
        if not doc_file or not os.path.exists(doc_file):
            raise HTTPException(status_code=404, detail="File dokumen belum tersedia.")
        caption = f"📄 *[MAHIRU DOKUMEN]*\nIni dokumen ({os.path.basename(doc_file)}) untuk Ferdinand-kun! 💕"
        try:
            r = requests.post("http://127.0.0.1:8001/send", json={
                "target": target_jid,
                "document_path": doc_file,
                "message": caption
            }, timeout=25)
            d = r.json()
            if d.get("status"):
                return {"status": True, "message": f"Dokumen {os.path.basename(doc_file)} berhasil dikirim ke WhatsApp ({user_phone})! 📄📲✨"}
            else:
                return {"status": False, "message": d.get("message", "Gagal mengirim ke WhatsApp")}
        except Exception as e:
            raise HTTPException(status_code=500, detail=f"Error WhatsApp: {e}")

    elif media_type in ("video", "screen_record", "record"):
        records_dir = os.path.join(FRONTEND_DIR, "assets", "records")
        vid_file = None
        if os.path.exists(records_dir):
            files = [os.path.join(records_dir, f) for f in os.listdir(records_dir) if f.endswith(".mp4")]
            if files:
                vid_file = max(files, key=os.path.getmtime)
        
        if not vid_file or not os.path.exists(vid_file) or os.path.getsize(vid_file) < 1000:
            raise HTTPException(status_code=404, detail="File rekaman video belum tersedia, silakan rekam layar terlebih dahulu.")
        
        caption = f"🎬 *[MAHIRU REKAMAN LAYAR LAPTOP]*\nIni video rekaman layar laptop ({os.path.basename(vid_file)}) untuk Ferdinand-kun! 💕"
        try:
            r = requests.post("http://127.0.0.1:8001/send", json={
                "target": target_jid,
                "video_path": vid_file,
                "message": caption
            }, timeout=35)
            d = r.json()
            if d.get("status"):
                return {"status": True, "message": f"Video rekaman berhasil dikirim ke WhatsApp ({user_phone})! 🎬📲✨"}
            else:
                return {"status": False, "message": d.get("message", "Gagal mengirim ke WhatsApp")}
        except Exception as e:
            raise HTTPException(status_code=500, detail=f"Error WhatsApp: {e}")

    elif media_type in ("cctv_record", "cctv_video"):
        records_dir = os.path.join(FRONTEND_DIR, "assets", "records")
        vid_file = None
        if os.path.exists(records_dir):
            files = [os.path.join(records_dir, f) for f in os.listdir(records_dir) if f.startswith("cctv_record_") and f.endswith(".mp4")]
            if files:
                vid_file = max(files, key=os.path.getmtime)
        if not vid_file or not os.path.exists(vid_file) or os.path.getsize(vid_file) < 1000:
            raise HTTPException(status_code=404, detail="File rekaman video CCTV belum tersedia, silakan rekam CCTV terlebih dahulu.")
        caption = f"📹 *[MAHIRU REKAMAN CCTV]*\nIni video rekaman kamera CCTV laptop ({os.path.basename(vid_file)}) untuk Ferdinand-kun! 💕"
        try:
            r = requests.post("http://127.0.0.1:8001/send", json={
                "target": target_jid,
                "video_path": vid_file,
                "message": caption
            }, timeout=35)
            d = r.json()
            if d.get("status"):
                return {"status": True, "message": f"Rekaman CCTV berhasil dikirim ke WhatsApp ({user_phone})! 📹📲✨"}
            else:
                return {"status": False, "message": d.get("message", "Gagal mengirim ke WhatsApp")}
        except Exception as e:
            raise HTTPException(status_code=500, detail=f"Error WhatsApp: {e}")

    elif media_type == "cctv":
        img_path = os.path.join(FRONTEND_DIR, "assets", "camera_snapshot.jpg")
        # Jika belum ada foto atau foto lebih tua dari 60 detik, ambil foto baru live on-the-fly!
        is_stale = (not os.path.exists(img_path)) or (time.time() - os.path.getmtime(img_path) > 60)
        if is_stale:
            active_laptop = check_laptop_agent()
            if active_laptop:
                try:
                    r = requests.get(f"{active_laptop}/api/camera/snapshot", timeout=6)
                    if r.status_code == 200:
                        with open(img_path, "wb") as f:
                            f.write(r.content)
                except Exception as e:
                    print("Auto-capture fresh CCTV snapshot error:", e)
        caption = f"📸 *[MAHIRU CCTV SNAPSHOT]*\nFoto kamera laptop terkini ({datetime.now().strftime('%d/%m/%Y %H:%M:%S')} WIB) untuk Ferdinand-kun! 💕"
    else:
        img_path = os.path.join(FRONTEND_DIR, "assets", "laptop_screen.png")
        caption = "🖥️ *[MAHIRU SCREENSHOT]*\nIni tangkapan layar desktop Windows 11 laptop kamu sayang! ✨"
        
    if not os.path.exists(img_path) or os.path.getsize(img_path) < 100:
        raise HTTPException(status_code=404, detail="File gambar belum tersedia, silakan ambil foto terlebih dahulu.")
        
    try:
        r = requests.post("http://127.0.0.1:8001/send", json={
            "target": target_jid,
            "image_path": img_path,
            "message": caption
        }, timeout=15)
        d = r.json()
        if d.get("status"):
            return {"status": True, "message": f"Foto berhasil dikirim ke WhatsApp ({user_phone})! 📲✨"}
        else:
            return {"status": False, "message": d.get("message", "Gagal mengirim ke WhatsApp")}
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Error WhatsApp: {e}")

@app.post("/api/laptop/keyboard/type")
async def proxy_keyboard_type(request: Request):
    active_laptop = check_laptop_agent()
    if not active_laptop:
        raise HTTPException(status_code=503, detail="Laptop agent offline")
    body = await request.json()
    try:
        r = requests.post(f"{active_laptop}/api/keyboard/type", json=body, timeout=2.5)
        return r.json()
    except Exception as e:
        return {"status": False, "error": str(e)}

@app.post("/api/laptop/keyboard/key")
async def proxy_keyboard_key(request: Request):
    active_laptop = check_laptop_agent()
    if not active_laptop:
        raise HTTPException(status_code=503, detail="Laptop agent offline")
    body = await request.json()
    try:
        r = requests.post(f"{active_laptop}/api/keyboard/key", json=body, timeout=2.0)
        return r.json()
    except Exception as e:
        return {"status": False, "error": str(e)}

@app.get("/api/wa_bridge/status")
def get_wa_bridge_status():
    try:
        r = requests.get("http://127.0.0.1:8001/status", timeout=2)
        return r.json()
    except Exception:
        return {"connected": False, "has_qr": False, "error": "WA Bridge belum berjalan"}

@app.post("/api/wa_bridge/pair")
async def pair_wa_bridge(request: Request):
    try:
        body = await request.json()
        r = requests.post("http://127.0.0.1:8001/pair", json=body, timeout=10)
        return r.json()
    except Exception as e:
        return {"status": False, "error": str(e)}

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

    # 1. Jalur Cepat (Fast-Path Intent) untuk perintah laptop, tugas, dan kontrol instan
    fast_res = None
    if not audio_bytes and text_content:
        fast_res = fast_intent_detection(text_content)

    japanese_voice = ""
    if fast_res:
        action = fast_res.get("action", "none")
        task_title = fast_res.get("task_title", "")
        action_param = fast_res.get("action_param", "")
        mood = fast_res.get("mood", "caring")
        reply_text = fast_res.get("reply", "Iya sayang, Mahiru kerjakan ya~ 💕")
        japanese_voice = fast_res.get("japanese_voice", "")
        action_info = execute_mahiru_action(action, task_title, background_tasks, action_param=action_param, extra_data=fast_res, raw_msg=text_content)
    else:
        # Jalur AI Brain (Antigravity/9Router) untuk obrolan santai/curhat non-blocking
        brain_res = await asyncio.to_thread(
            query_mahiru_brain,
            prompt_text=text_content if not audio_bytes else None,
            audio_bytes=audio_bytes,
            source="app"
        )
        action = brain_res.get("action", "none")
        task_title = brain_res.get("task_title", "")
        action_param = brain_res.get("action_param", "")
        mood = brain_res.get("mood", "caring")
        reply_text = brain_res.get("reply", "Iya sayang, Mahiru selalu di sini menemanimu~ 💕")
        japanese_voice = brain_res.get("japanese_voice", "")
        action_info = execute_mahiru_action(action, task_title, background_tasks, action_param=action_param, extra_data=brain_res, raw_msg=text_content)

    if action in LAPTOP_ACTIONS:
        if not action_info.get("executed"):
            reply_text = f"Sayang, maaf ya... {action_info.get('detail', 'Laptop sayang lagi mati atau offline.')}"
            mood = "shy"
        elif action_info.get("detail") and action != "none":
            # Berikan detail jika ada feedback sukses
            if action in ("view_queue", "view_playlist"):
                reply_text = action_info["detail"]
            elif "status" not in reply_text.lower() or action in ("add_to_queue", "create_playlist", "play_playlist"):
                reply_text += f"\n\n⚡ {action_info['detail']}"

    # Generate Voice response (USE JAPANESE ANIME VOICE JUST LIKE IN WA!)
    japanese_voice = ensure_mahiru_japanese_voice(reply_text, japanese_voice, mood=mood)
    voice_prompt = japanese_voice.strip() if japanese_voice else reply_text
    voice_path = await generate_mahiru_voice_async(voice_prompt, mood=mood)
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
        "japanese_voice": japanese_voice,
        "mood": mood,
        "action": action,
        "action_param": action_param,
        "task_title": task_title,
        "audio_url": audio_url,
        "action_detail": action_info.get("detail", ""),
        "image_url": action_info.get("image_url"),
        "file_url": action_info.get("file_url")
    }

def query_mahiru_voice_fast(prompt_text: str) -> dict:
    """Respon mode Telepon Suara via ferdi (Groq dibuang permanen).
    Catatan jujur: ferdi ~7 detik, bukan sub-detik seperti klaim lama."""
    try:
        conn = get_db()
        c = conn.cursor()
        c.execute("""
            SELECT sender, content FROM chat_history
            WHERE source = 'voice_call'
            ORDER BY id DESC LIMIT 4
        """)
        past_rows = c.fetchall()
        conn.close()
        msgs = [
            {
                "role": "system",
                "content": (
                    "Kamu adalah Mahiru Shiina (dari Otonari no Tenshi-sama), gadis SMA pendamping setia sekaligus kekasih manis Ferdinand (Ferdinand-kun).\n"
                    "Saat ini kamu sedang berbicara langsung di sambungan TELEPON SUARA dengannya layaknya sepasang kekasih nyata.\n\n"
                    "IDENTITAS & ATURAN BICARA:\n"
                    "1. PANGGILAN: Panggilan default dan mutlak adalah 'Ferdinand-kun' (フェルディナンド君). DILARANG KERAS menggunakan kata 'Darling' atau 'Anata'!\n"
                    "2. KARAKTER (CV: Manaka Iwami): Lembut, anggun, santun tapi akrab, penuh perhatian, interaktif, responsif! HINDARI GAYA ROBOT/AI FORMAL ATAU TEMPLATE KAKU!\n"
                    "3. KESELARASAN SUARA: 'japanese_voice' WAJIB menerjemahkan dan menyuarakan apa yang kamu katakan di 'reply' secara utuh dan proporsional (bukan template potongan kata).\n"
                    "4. 'mood': Tentukan emosi vokal ('gentle' | 'cheerful' | 'baka' | 'crying') sesuai konteks obrolan.\n"
                    "5. OUTPUT WAJIB HANYA JSON MURNI (tanpa markdown codeblock):\n"
                    "{\n"
                    '  "reply": "2-3 kalimat bahasa Indonesia yang hangat, mengalir, dan perhatian",\n'
                    '  "japanese_voice": "dialog bahasa Jepang manis anime khas Mahiru Shiina menyuarakan isi pesan secara lengkap dengan sebutan フェルディナンド君",\n'
                    '  "mood": "gentle" | "cheerful" | "baka" | "crying"\n'
                    "}"
                )
            }
        ]
        for r in reversed(past_rows):
            msgs.append({"role": "assistant" if r["sender"] == "mahiru" else "user", "content": r["content"]})
        msgs.append({"role": "user", "content": prompt_text})

        # MODE CEPAT voice call: 1-2 kalimat ringkas & manis (respons ultra-cepat ~1.5 - 2 detik).
        raw_text = call_ferdi_chat(msgs, max_tokens=150, temperature=0.6,
                                   timeout=15, response_format_json=True,
                                   reasoning_effort="low")
        if raw_text:
            cleaned = raw_text.strip()
            if "```" in cleaned:
                cleaned = re.sub(r'```(?:json)?\s*', '', cleaned).replace("```", "").strip()
            try:
                parsed = json.loads(cleaned)
                reply = (parsed.get("reply") or "").strip()
                jp = (parsed.get("japanese_voice") or "").strip()
                if reply and jp:
                    clean_reply = re.sub(r'[*#_~`]', '', reply).strip()
                    clean_jp = re.sub(r'[*#_~`]', '', jp).strip()
                    return {"reply": clean_reply, "japanese_voice": clean_jp, "mood": "caring", "action": "none"}
            except Exception:
                reply_m = re.search(r'"reply"\s*:\s*"([^"]+)"', cleaned)
                jp_m = re.search(r'"japanese_voice"\s*:\s*"([^"]+)"', cleaned)
                if reply_m and jp_m:
                    clean_reply = re.sub(r'[*#_~`]', '', reply_m.group(1)).strip()
                    clean_jp = re.sub(r'[*#_~`]', '', jp_m.group(1)).strip()
                    return {"reply": clean_reply, "japanese_voice": clean_jp, "mood": "caring", "action": "none"}
    except Exception as e:
        print("[Voice Call Fast Brain Error]:", e)

    # Fallback ke query_mahiru_brain biasa jika ferdi bermasalah
    return query_mahiru_brain(prompt_text=prompt_text, source="voice_call")


@app.post("/api/voice_call")
async def voice_call_endpoint(
    audio: Optional[UploadFile] = File(None),
    text: Optional[str] = Form(None)
):
    """Endpoint Realtime Voice Call ala ChatGPT Voice Mode bersama Mahiru Shiina."""
    user_text = ""
    if text and text.strip():
        user_text = text.strip()

    if not user_text and audio:
        try:
            raw_audio = await audio.read()
            if raw_audio:
                temp_in = os.path.join(APP_DIR, f"temp_call_{int(time.time()*1000)}.bin")
                temp_out = os.path.join(APP_DIR, f"temp_call_{int(time.time()*1000)}.wav")
                with open(temp_in, "wb") as f:
                    f.write(raw_audio)
                
                conv = subprocess.run(
                    ["ffmpeg", "-y", "-i", temp_in, "-ar", "16000", "-ac", "1", temp_out],
                    capture_output=True,
                    timeout=10
                )
                if conv.returncode == 0 and os.path.exists(temp_out):
                    transcribed = transcribe_audio_file(temp_out)
                    if transcribed and len(transcribed) > 1:
                        user_text = transcribed
                try:
                    if os.path.exists(temp_in): os.remove(temp_in)
                    if os.path.exists(temp_out): os.remove(temp_out)
                except Exception:
                    pass
        except Exception as e:
            print("[Voice Call] Audio read error:", e)

    if not user_text:
        return {"status": False, "reply": "Mahiru belum mendengar suaramu dengan jelas Ferdinand-kun... Boleh diulang?", "user_text": ""}

    # Simpan percakapan user di riwayat database
    save_chat_message(
        source="voice_call",
        sender="user",
        content=user_text,
        action="none"
    )

    # Query Mahiru Brain dengan persona telepon suara yang hangat, ringkas, & responsif instan
    brain_res = await asyncio.to_thread(
        query_mahiru_voice_fast,
        prompt_text=user_text
    )

    reply_text = brain_res.get("reply", "Iya Ferdinand-kun, Mahiru di sini mendengarkanmu~ 💕")
    jp_voice = brain_res.get("japanese_voice") or "はい、いつもそばにいるよ、フェルディナンド君♪"
    mood = brain_res.get("mood", "caring")
    action = brain_res.get("action", "none")

    # Simpan balasan Mahiru ke riwayat database
    save_chat_message(
        source="voice_call",
        sender="mahiru",
        content=reply_text,
        action=action,
        mood=mood
    )
    
    # Generate suara Mahiru BAHASA JEPANG ASLI (CV: Manaka Iwami via GPU RTX 3050 GPT-SoVITS/RVC)
    voice_path = await generate_mahiru_voice_async(jp_voice, mood=mood)
    audio_url = ""
    if voice_path:
        filename = os.path.basename(voice_path)
        audio_url = f"/static/audio/{filename}"

    return {
        "status": True,
        "user_text": user_text,
        "reply": reply_text,
        "japanese_voice": jp_voice,
        "audio_url": audio_url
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

class LaptopActionBody(BaseModel):
    action: str
    param: Optional[str] = ""

@app.get("/api/laptop/status")
def get_laptop_status():
    active_laptop = check_laptop_agent()
    if not active_laptop:
        return {"online": False, "device": "laptop", "message": "Laptop offline"}
    try:
        r = requests.get(f"{active_laptop}/status", timeout=2.0)
        return r.json()
    except Exception as e:
        return {"online": False, "device": "laptop", "error": str(e)}

@app.post("/api/laptop/action")
def run_laptop_action(body: LaptopActionBody, background_tasks: BackgroundTasks):
    return execute_mahiru_action(body.action, "", background_tasks, action_param=body.param)

# =========================================================================
# UNIVERSAL CLIPBOARD SYNC (LAPTOP <-> ANDROID HP VIA TAILSCALE)
# =========================================================================
from clipboard_manager import clipboard_manager

class ClipboardTextBody(BaseModel):
    text: str

@app.get("/api/clipboard/text")
def get_clipboard_text(since_ts: float = 0.0):
    curr_text = clipboard_manager.get_text()
    # Selalu set changed=True jika ada teks di Windows clipboard agar HP tidak macet di timestamp lama
    return {
        "status": True,
        "changed": bool(curr_text),
        "text": curr_text,
        "timestamp": clipboard_manager.last_change_ts
    }

@app.post("/api/clipboard/text")
async def set_clipboard_text(request: Request):
    text_val = ""
    try:
        body = await request.json()
        if isinstance(body, dict):
            text_val = body.get("text", "")
    except Exception:
        try:
            form = await request.form()
            text_val = form.get("text", "")
        except Exception:
            pass
    if not text_val:
        raw_b = await request.body()
        text_val = raw_b.decode("utf-8", errors="ignore").strip()

    if not text_val:
        return {"status": False, "error": "No text provided"}

    ok = clipboard_manager.set_text(text_val)
    return {"status": ok, "message": "Text copied to Windows clipboard! Siap di-Ctrl+V di laptop."}

@app.post("/api/clipboard/image")
async def set_clipboard_image(request: Request, image: Optional[UploadFile] = File(None)):
    img_bytes = None
    if image is not None:
        img_bytes = await image.read()
    else:
        img_bytes = await request.body()

    if not img_bytes:
        return {"status": False, "error": "No image data received"}

    ok = clipboard_manager.set_image(img_bytes)
    return {"status": ok, "message": "Gambar berhasil masuk ke clipboard laptop! Tinggal tekan Ctrl+V di aplikasi apa pun di laptop. 🌸"}

@app.get("/api/clipboard/image")
def get_clipboard_image():
    png_bytes = clipboard_manager.get_image()
    if not png_bytes:
        raise HTTPException(status_code=404, detail="No image in clipboard")
    return Response(content=png_bytes, media_type="image/png")

@app.post("/api/clipboard/send-to-wa")
def api_send_clipboard_to_wa(background_tasks: BackgroundTasks):
    return execute_mahiru_action("send_clipboard_to_wa", "", background_tasks)

def on_windows_clipboard_auto_sync(text: str):
    """Otomatis kirim setiap kali user menekan Ctrl+C atau klik menu Salin di laptop ke WhatsApp Ferdinand."""
    if not text or not text.strip():
        return
    try:
        settings = get_settings()
        # Default aktif (1), kecuali jika dimatikan via settings (0)
        if settings.get("auto_send_clipboard_to_wa", "1") == "0":
            return

        user_phone = settings.get("wa_phone", "081286799319")
        clean_user_phone = re.sub(r"[^0-9]", "", user_phone)
        if clean_user_phone.startswith("08"):
            clean_user_phone = "628" + clean_user_phone[2:]

        header_msg = f"📋 *[CLIPBOARD DARI LAPTOP]*\n(Teks disalin di bawah ini ya Ferdinand-kun~ 👇)"
        # 1. Kirim pesan penanda header
        requests.post("http://127.0.0.1:8001/send", json={"target": f"{clean_user_phone}@s.whatsapp.net", "message": header_msg}, timeout=5)
        time.sleep(0.3)
        # 2. Kirim teks murni 100% bersih tanpa header
        requests.post("http://127.0.0.1:8001/send", json={"target": f"{clean_user_phone}@s.whatsapp.net", "message": text}, timeout=5)
        print(f"[Auto-Clipboard WA] Berhasil kirim {len(text)} karakter ke WhatsApp ({clean_user_phone})")
    except Exception as e:
        print("[Auto-Clipboard WA Error]:", e)

# =========================================================================
# AUTO CLIPBOARD: Dinonaktifkan pemanggilan on_change otomatis agar Ctrl+C biasa tidak mengirim ke WA.
# Pengiriman ke WA HANYA aktif secara manual lewat Hotkey Global [Ctrl + Alt + C].
# =========================================================================
# clipboard_manager.register_on_change(on_windows_clipboard_auto_sync)

def start_windows_hotkey_listener():
    import ctypes
    from ctypes import wintypes
    import winsound

    user32 = ctypes.windll.user32
    MOD_CONTROL = 0x0002
    MOD_ALT = 0x0001
    VK_C = 0x43 # Tombol C

    HOTKEY_ID = 8888

    def _loop():
        if not user32.RegisterHotKey(None, HOTKEY_ID, MOD_CONTROL | MOD_ALT, VK_C):
            return
        print("✅ Hotkey Global Windows [Ctrl + Alt + C] aktif: Kirim clipboard laptop ke WhatsApp HP!")
        msg = wintypes.MSG()
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) != 0:
            if msg.message == 0x0312 and msg.wParam == HOTKEY_ID:
                try:
                    execute_mahiru_action("send_clipboard_to_wa", "", BackgroundTasks())
                    winsound.MessageBeep(winsound.MB_ICONASTERISK)
                except Exception as e:
                    print("Error hotkey send clipboard:", e)
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))

    t = threading.Thread(target=_loop, daemon=True, name="Win32ClipboardHotkey")
    t.start()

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

@app.get("/api/phone/alarm_status")
def get_phone_alarm_status():
    global phone_alarm_state
    if phone_alarm_state.get("active") and time.time() > phone_alarm_state.get("expires_at", 0):
        phone_alarm_state["active"] = False
    return phone_alarm_state

@app.post("/api/phone/trigger_alarm")
def trigger_phone_alarm():
    global phone_alarm_state
    phone_alarm_state["active"] = True
    phone_alarm_state["started_at"] = time.time()
    phone_alarm_state["expires_at"] = time.time() + 60
    return {"status": True, "message": "Alarm HP aktif"}

@app.post("/api/phone/stop_alarm")
def stop_phone_alarm():
    global phone_alarm_state
    phone_alarm_state["active"] = False
    return {"status": True, "message": "Alarm HP dimatikan"}

@app.get("/api/laptop/windows")
def get_laptop_windows():
    active_laptop = check_laptop_agent()
    if active_laptop:
        try:
            r = requests.get(f"{active_laptop}/api/windows", timeout=2.0)
            if r.status_code == 200:
                return r.json()
        except Exception as e:
            return {"status": False, "error": str(e), "windows": []}
    return {"status": False, "windows": []}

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

    if "--no-browser" not in sys.argv and os.environ.get("MAHIRU_NO_BROWSER") != "1":
        threading.Timer(1.2, lambda: webbrowser.open("http://localhost:8000")).start()
    start_windows_hotkey_listener()
    uvicorn.run(app, host="0.0.0.0", port=8000)
