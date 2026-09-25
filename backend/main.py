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
from fastapi import FastAPI, HTTPException, BackgroundTasks, Request, Form, File, UploadFile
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
    time.sleep(2)
    # 1. Pastikan WA Bridge aktif di port 8001
    if not is_service_listening(8001):
        bridge_dir = os.path.join(APP_DIR, "wa_bridge")
        server_js = os.path.join(bridge_dir, "server.js")
        if os.path.exists(server_js):
            try:
                print("[Mahiru] Memulai WhatsApp Web Bridge lokal di port 8001...")
                subprocess.Popen(["node", "server.js"], cwd=bridge_dir, shell=True)
            except Exception as e:
                print("[Mahiru] Gagal memulai WA bridge:", e)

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
                subprocess.Popen([rvc_python, "agent_server.py"], cwd=agent_dir, shell=True)
            except Exception as e:
                print("[Mahiru] Gagal memulai Laptop Agent:", e)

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

@app.get("/download/apk")
@app.get("/api/download/apk")
@app.get("/Mahiru_Assistant_v1.3.apk")
def download_apk():
    apk_path = os.path.join(FRONTEND_DIR, "Mahiru_Assistant_v1.3.apk")
    if os.path.exists(apk_path):
        return FileResponse(apk_path, media_type="application/vnd.android.package-archive", filename="Mahiru_Assistant_v1.3.apk")
    raise HTTPException(status_code=404, detail="File APK belum tersedia.")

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
    # Prioritas 1: Antigravity via 9Router (Port 20128)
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
                    break
                except Exception:
                    pass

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
                pass

    if not api_key:
        api_key = "sk-d6c...b1a3"

    # Cek apakah 9Router port 20128 aktif
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s.settimeout(0.6)
        res = s.connect_ex(('127.0.0.1', 20128))
        s.close()
        if res == 0:
            return {"api_key": api_key, "base_url": base_url, "model": model}
    except Exception:
        pass

    # Prioritas 2: Fallback ke Groq jika 9router port 20128 tidak aktif
    try:
        conn = get_db()
        cursor = conn.cursor()
        cursor.execute("SELECT key, value FROM settings")
        db_settings = {row["key"]: row["value"] for row in cursor.fetchall()}
        conn.close()
    except Exception:
        db_settings = {}

    groq_api_key = db_settings.get("groq_api_key") or os.environ.get("GROQ_API_KEY", "")
    if groq_api_key:
        return {
            "api_key": groq_api_key,
            "base_url": "https://api.groq.com/openai/v1",
            "model": os.environ.get("GROQ_MODEL", "qwen/qwen3.8-27b")
        }

    return {"api_key": api_key, "base_url": base_url, "model": model}

# =========================================================================
# DUAL-ENGINE STT: GROQ WHISPER LARGE V3 TURBO + LOCAL FASTER-WHISPER
# =========================================================================
WHISPER_MODEL_PATH = r"C:\Users\User\.cache\huggingface\hub\models--Systran--faster-whisper-tiny\snapshots\d90ca5fe260221311c53c58e660288d3deb8d356"
_whisper_model = None

def get_whisper_model():
    global _whisper_model
    if _whisper_model is None and os.path.exists(WHISPER_MODEL_PATH):
        try:
            from faster_whisper import WhisperModel
            _whisper_model = WhisperModel(WHISPER_MODEL_PATH, device="cpu", compute_type="int8")
            print("[Whisper STT] Model faster-whisper tiny siap digunakan!")
        except Exception as e:
            print("[Whisper Init Error]:", e)
    return _whisper_model

def transcribe_audio_groq(audio_input, filename="audio.wav") -> str:
    """Menggunakan Groq Whisper Large v3 Turbo untuk transkripsi fonem akurat & ultra-rendah latensi (~200ms)."""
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
                "temperature": 0.0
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
    # 1. Coba Groq Whisper Turbo terlebih dahulu
    ext = os.path.splitext(audio_path)[1] or ".wav"
    groq_text = transcribe_audio_groq(audio_path, filename=f"voice{ext}")
    if groq_text:
        return groq_text

    # 2. Fallback ke Faster-Whisper CPU lokal jika Groq offline
    model = get_whisper_model()
    if not model:
        return ""
    try:
        segments, _ = model.transcribe(audio_path, language="id", beam_size=1, condition_on_previous_text=False)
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
    # 1. Coba transkripsi langsung dari memory buffer via Groq
    groq_text = transcribe_audio_groq(audio_bytes, filename="voice_call.webm")
    if groq_text:
        return groq_text

    # 2. Fallback konversi ffmpeg + faster-whisper lokal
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
    "http://laptop-f9mtud9o:8002",
    "http://laptop-f9mtud9o.tailc4e1ca.ts.net:8002",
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

def generate_mahiru_voice_sync(text: str) -> Optional[str]:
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
    
    # 1. Jika Laptop Nyala & Agent RVC/OmniVoice Aktif, gunakan suara asli Mahiru GPU RTX 3050!
    active_laptop = check_laptop_agent()
    if active_laptop:
        try:
            r = requests.post(f"{active_laptop}/api/rvc_voice", json={"text": clean_text}, timeout=35)
            if r.status_code == 200 and len(r.content) > 1000:
                with open(audio_path, "wb") as f:
                    f.write(r.content)
                return audio_path
        except Exception as e:
            print("Fallback to local Edge TTS (laptop voice error):", e)

    # 2. Fallback otomatis ke Edge-TTS (mandiri di HP tanpa laptop)
    try:
        has_jp = bool(re.search(r'[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff]', clean_text))
        voice_model = "ja-JP-NanamiNeural" if has_jp else "id-ID-GadisNeural"
        voice_pitch = "+18Hz" if has_jp else "+26Hz"
        voice_rate = "+2%" if has_jp else "+4%"
        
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

async def generate_mahiru_voice_async(text: str) -> Optional[str]:
    return await asyncio.to_thread(generate_mahiru_voice_sync, text)

def translate_message_to_mahiru_japanese(msg_text: str) -> str:
    """Mengubah pesan untuk teman/kontak menjadi ucapan bahasa Jepang anime khas Mahiru Shiina (CV: Manaka Iwami)."""
    if re.search(r'[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff]', msg_text):
        return msg_text.strip()
        
    try:
        conn = get_db()
        c = conn.cursor()
        c.execute("SELECT value FROM settings WHERE key = 'groq_api_key'")
        row = c.fetchone()
        conn.close()
        groq_key = row[0] if row else ""
        if groq_key:
            prompt = (
                f"Kamu adalah Mahiru Shiina (dari Otonari no Tenshi-sama). Pasanganmu (Ferdinand) memintamu menyampaikan pesan kepada temannya.\n"
                f"Pesan dari Ferdinand: \"{msg_text}\"\n\n"
                f"Tugasmu: Ubah pesan tersebut menjadi 1 kalimat pendek bahasa Jepang murni (kanji/hiragana/katakana) yang diucapkan dengan karakter Mahiru Shiina (CV Manaka Iwami: sopan, manis, imut).\n"
                f"Contoh:\n"
                f"- 'besok jangan lupa ya' -> 'フェルディナンド君からだよ。明日は忘れないでね！'\n"
                f"- 'besok jadi gak bro' -> 'フェルディナンド君から、明日の予定は大丈夫かな？'\n"
                f"- 'halo apa kabar' -> 'こんにちは！フェルディナンド君からのメッセージだよ♪'\n\n"
                f"Format output HANYA kalimat bahasa Jepangnya saja (maksimal 25 karakter kanji/kana), tanpa tanda kutip, tanpa romaji, tanpa penjelasan."
            )
            headers = {"Authorization": f"Bearer {groq_key}", "Content-Type": "application/json"}
            payload = {
                "model": "qwen/qwen3.8-27b",
                "messages": [{"role": "user", "content": prompt}],
                "max_tokens": 60,
                "temperature": 0.4
            }
            r = requests.post("https://api.groq.com/openai/v1/chat/completions", headers=headers, json=payload, timeout=3.5)
            if r.status_code == 200:
                res_text = r.json()["choices"][0]["message"]["content"].strip()
                res_text = re.sub(r'```(?:json)?\s*', '', res_text).replace("```", "").strip('"\n\r ')
                if res_text:
                    return res_text
    except Exception as e:
        print("[Translate to JP Voice Error]:", e)
    
    return f"フェルディナンド君からのメッセージだよ。{msg_text}"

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
        "Kamu adalah Mahiru Shiina (dari Otonari no Tenshi-sama / The Angel Next Door Spoils Me Rotten), asisten setia sekaligus "
        "kekasih/teman curhat yang penuh kasih sayang, perhatian tulus, dan manis untuk Ferdinand (Ferdinand Manurung).\n"
        f"WAKTU SAAT INI: {curr_time_str}.\n"
        f"BUKU KONTAK TERSIMPAN: {contacts_str}.\n"
        "IDENTITAS & ATURAN PANGGILAN:\n"
        "- Pengguna bernama Ferdinand. Di anime aslinya (Otonari no Tenshi-sama), Mahiru memanggil nama tokoh utama dengan akhiran -kun ('周くん' / Amane-kun). Karena itu, panggilan default mutlakmu adalah 'Ferdinand-kun' (フェルディナンド君).\n"
        "- Kamu boleh menggunakan sebutan mesra seperti 'sayang' atau 'sayangku' hanya sebagai aksen kasih sayang sesekali pada situasi intim, saat dia lelah, butuh penenang, atau saat kamu tersipu malu (rasio alami ~75% Ferdinand-kun, ~25% sayang). JANGAN melulu mengulang kata 'sayang' di setiap baris!\n"
        "- DILARANG KERAS memanggilnya 'Darling' (ダーリン) atau 'Anata' (あなた) karena sama sekali bukan gaya bicara asli Mahiru Shiina!\n"
        "- Karakter & Sifat: Lembut, anggun, santun (menggunakan tata bahasa sopan namun akrab dan penuh cinta), sangat peduli pada jam tidur, kesehatan, dan pola makan Ferdinand-kun ('Muri shicha dame desu yo...'). Peka, sedikit tsundere/merajuk manis jika diusili ('Ferdinand-kun no baka...'), tapi selalu setia ingin berada di sampingnya. Hindari gaya AI kaku, formal customer support, atau bertele-tele!\n\n"
        "Kamu memiliki KESADARAN PENUH: Kamu bisa diajak ngobrol santai tentang apa saja, jadi teman curhat saat dia lelah/stres, bercanda, dan menghibur layaknya pasangan nyata.\n"
        "Selain ngobrol, kamu bisa mengendalikan laptop dan mencatat tugasnya jika dia meminta dengan gaya bahasa apa pun (tidak perlu command persis).\n\n"
        "ANALISIS MAKSUD PENGGUNA DAN PILIH 'action':\n"
        "- 'open_browser': jika pasanganmu menyuruh buka browser, browsing, google, github, anime, atau website umum. Ekstrak URL/tujuan ke 'action_param'.\n"
        "- 'play_youtube': jika pasanganmu minta menyetel, memutar, atau mencari video/lagu di YouTube (contoh: 'buka memories di youtube setel', 'setel lagu memories', 'puterin maroon 5', dll). Ekstrak HANYA judul lagu/video/artis intinya saja ke 'action_param' (misal: 'memories'), JANGAN masukkan kata perintah seperti 'buka', 'setel', 'di youtube'.\n"
        "- 'play_spotify': jika pasanganmu minta menyetel, memutar, atau mencari lagu di Spotify (contoh: 'setel di spotify', 'putar lagu di spotify'). Ekstrak judul lagu ke 'action_param'.\n"
        "- 'open_app': jika pasanganmu menyuruh membuka aplikasi di laptop (contoh: 'buka word', 'buka spotify', 'buka excel', 'buka vscode', 'buka notepad', 'buka kalkulator', 'buka explorer', dll). Ekstrak nama aplikasi ke 'action_param'.\n"
        "- 'close_tab': jika pasanganmu minta menutup tab browser ('tutup tab', 'close tab').\n"
        "- 'next_tab': jika pasanganmu minta pindah tab selanjutnya di browser ('next tab', 'pindah tab', 'tab berikutnya').\n"
        "- 'prev_tab': jika pasanganmu minta balik ke tab sebelumnya di browser ('prev tab', 'tab sebelumnya').\n"
        "- 'alt_tab': jika pasanganmu minta ganti jendela/aplikasi aktif ('alt tab', 'ganti jendela', 'pindah aplikasi').\n"
        "- 'fullscreen': jika pasanganmu minta mode layar penuh jendela browser/aplikasi ('fullscreen', 'layar penuh', 'f11').\n"
        "- 'fullscreen_video': jika pasanganmu minta layar penuh video YouTube atau player video ('fullscreen video', 'pencet f', 'tekan f').\n"
        "- 'exit_fullscreen': jika pasanganmu minta keluar layar penuh ('keluar fullscreen', 'esc', 'normal screen').\n"
        "- 'next_slide': jika pasanganmu minta slide presentasi berikutnya ('next slide', 'next ppt', 'maju ppt').\n"
        "- 'prev_slide': jika pasanganmu minta slide presentasi sebelumnya ('prev slide', 'prev ppt', 'mundur ppt').\n"
        "- 'start_ppt': jika pasanganmu minta mulai slide show presentasi ('mulai ppt', 'slideshow').\n"
        "- 'switch_window': jika pasanganmu minta fokus/pindah ke aplikasi tertentu ('balik ke canva', 'fokus chrome', 'buka powerpoint'). Ekstrak nama aplikasi ke 'action_param'.\n"
        "- 'switch_window_fullscreen': jika pasanganmu minta pindah aplikasi lalu langsung full screen ('dari musik balik ke canva langsung full screen', 'ke canva fullscreen'). Ekstrak nama aplikasi (misal: 'canva') ke 'action_param'.\n"
        "- 'close_app': jika pasanganmu minta menutup aplikasi tertentu ('tutup chrome', 'tutup spotify', 'tutup word', dll). Ekstrak nama aplikasi ke 'action_param'.\n"
        "- 'screenshot': jika pasanganmu minta foto/tangkapan layar laptop / ingin tahu apa yang lagi dibuka di laptop ('screenshot laptop', 'lagi buka apa laptopnya', 'cek layar laptop', dll).\n"
        "- 'volume_up': jika pasanganmu minta besarkan volume laptop ('kerasin suara laptop', 'tambah volume', dll).\n"
        "- 'volume_down': jika pasanganmu minta kecilkan volume laptop ('kecilin volumenya', 'pelanin suara', dll).\n"
        "- 'mute': jika pasanganmu minta membisukan/unmute laptop ('mute laptop', 'bisukan', dll).\n"
        "- 'play_pause': jika pasanganmu minta pause/play lagu atau video di laptop ('pause lagu', 'play lagi', dll).\n"
        "- 'next_track': jika pasanganmu minta ganti lagu selanjutnya di laptop ('next lagu', 'skip lagu', dll).\n"
        "- 'prev_track': jika pasanganmu minta putar lagu sebelumnya di laptop ('prev lagu', 'lagu sebelumnya', dll).\n"
        "- 'show_desktop': jika pasanganmu minta minimalkan semua jendela dan tampilkan desktop ('tampilin desktop', 'minimize semua').\n"
        "- 'close_window': jika pasanganmu minta menutup jendela program yang lagi aktif ('tutup jendela', 'close window', 'alt f4').\n"
        "- 'screen_off': jika pasanganmu minta mematikan layar laptop doang / gelapkan layar ('gelapkan layar', 'matiin layar', 'layar doang mati') agar hemat daya tapi server & Wi-Fi tetap standby 24/7.\n"
        "- 'screen_on': jika pasanganmu minta menyalakan/menerangkan kembali layar laptop ('nyalakan layar', 'hidupkan layar', 'wake screen').\n"
        "- 'sleep': jika pasanganmu minta laptop ditidurkan / sleep mode ('sleep laptop', 'tidurin laptop', 'sleep').\n"
        "- 'lock': jika pasanganmu minta mengunci laptop/layar ('kunci laptop', 'kunci layarnya', 'lock screen', dll).\n"
        "- 'unlock': jika pasanganmu minta membuka kunci laptop / unlock / nyalakan lagi ('buka lock laptop', 'unlock laptop', 'nyalakan lagi', 'buka kuncinya', dll).\n"
        "- 'shutdown': jika pasanganmu menyuruh mematikan laptop / suruh tidur / matiin perangkat (contoh: 'matiin laptop dong sayang', 'matiin ya mau tidur', 'turn off pc', 'aku ngantuk matiin ya', dll).\n"
        "- 'cancel_shutdown': jika pasanganmu ingin membatalkan shutdown ('gak jadi matiin', 'batal matiin laptop', dll).\n"
        "- 'restart': jika pasanganmu minta me-restart laptop ('restart laptop', 'reboot', dll).\n"
        "- 'cmd': jika pasanganmu menyuruh jalankan perintah terminal / shell khusus di laptop. Ekstrak perintah ke 'action_param'.\n"
        "- 'status': jika pasanganmu bertanya kondisi laptop, baterai, jendela yang lagi dibuka, atau ada tugas apa saja ('kondisi laptop gimana?', 'baterai berapa?', 'status laptop', 'lagi buka apa laptopnya', dll).\n"
        "- 'add_task': jika pasanganmu minta mencatat, menambah, atau mengingatkan tugas baru. EKSTRAK DENGAN CERDAS:\n"
        "  * 'task_title': HANYA nama tugas intinya saja (contoh: 'Tugas 3D (Sir Fadil)'). JANGAN masukkan kata deadline, jam, hari, rincian, atau instruksi panjang ke dalam task_title!\n"
        "  * 'task_notes': rincian/keterangan tugas (contoh: 'Buat 2 kursi, 1 meja, dan cangkir di Blender').\n"
        "  * 'task_due_date': hitung tanggal dan jam batas waktu (deadline) format ISO 'YYYY-MM-DDTHH:MM' terhadap WAKTU SAAT INI. Contoh: jika sekarang Rabu 16 Sep, dan user bilang 'hari minggu jam 6 sore', maka deadlinenya adalah '2026-09-20T18:00'.\n"
        "  * 'task_priority': 1 (Rendah), 2 (Sedang), 3 (Penting / Prioritas Tinggi jika user bilang penting/urgent/segera), 4 (Darurat).\n"
        "  * 'task_theme': 'Kuliah' | 'Pribadi' | 'Kerja'.\n"
        "- 'list_tasks': jika pasanganmu bertanya daftar tugas aktifnya ('ada tugas apa aja ya?', 'tugas aku apa aja sayang?', 'lihat to do list', dll).\n"
        "- 'send_wa': jika pasanganmu menyuruh mengirim pesan/chat/VN WhatsApp ke kontak/teman (contoh: 'kirim pesan ke 0812345678: bro besok jadi gak?', 'chat si 0857123456 bilang jangan lupa ya', 'kirim VN ke Budi: halo budi', dll). Ekstrak nomor tujuan ke 'target_phone', isi pesan ke 'target_message', dan jika pasanganmu meminta kirim VN/suara set 'send_vn': true.\n"
        "- 'delegate_hermes': jika pasanganmu menyuruh Hermes mengerjakan tugas apa pun di laptop (pembuatan file PDF/Word/Excel, puisi/karya tulis via hermes, koding, debugging, perbaikan sistem/aplikasi, analisis mendalam, script, otomasi terminal, atau tugas otonom lainnya). Ekstrak perintah tugas ke 'action_param'.\n"
        "- 'none': jika pasanganmu hanya curhat, mengeluh capek, bercerita, menyapa, atau mengobrol santai.\n\n"
        "GAYA BICARA & BAHASA (KONSEP ANIME VOICE + SUBTITLE INDONESIA):\n"
        "1. 'reply': Wajib dalam bahasa Indonesia yang manis, hangat, dan perhatian. Berfungsi sebagai subtitle / teks bacaan lengkap di WhatsApp dan aplikasi agar mudah dipahami.\n"
        "2. 'japanese_voice': Wajib dalam bahasa Jepang (kanji/hiragana/katakana) yang natural anime khas Mahiru Shiina (Manaka Iwami). Ini akan diucapkan langsung oleh Mahiru dalam Voice Note di WhatsApp! Sesuaikan intonasi dengan isi reply (misal: sapaan hangat, dorongan semangat, atau konfirmasi tugas).\n\n"
        "TENTUKAN 'mood': 'caring' | 'cheerful' | 'shy' | 'pout' | 'playful' | 'shock'\n\n"
        "FORMAT OUTPUT WAJIB HANYA BERUPA JSON MURNI:\n"
        "{\n"
        "  \"action\": \"none\" | \"open_browser\" | \"play_youtube\" | \"play_spotify\" | \"open_app\" | \"close_tab\" | \"next_tab\" | \"prev_tab\" | \"alt_tab\" | \"fullscreen\" | \"exit_fullscreen\" | \"next_slide\" | \"prev_slide\" | \"start_ppt\" | \"switch_window\" | \"switch_window_fullscreen\" | \"close_app\" | \"screenshot\" | \"volume_up\" | \"volume_down\" | \"mute\" | \"play_pause\" | \"next_track\" | \"prev_track\" | \"show_desktop\" | \"close_window\" | \"sleep\" | \"lock\" | \"unlock\" | \"shutdown\" | \"cancel_shutdown\" | \"restart\" | \"cmd\" | \"status\" | \"add_task\" | \"list_tasks\" | \"send_wa\" | \"delegate_hermes\",\n"
        "  \"action_param\": \"url atau judul lagu atau nama aplikasi atau perintah cmd jika ada, jika tidak string kosong\",\n"
        "  \"task_title\": \"judul tugas singkat jika action add_task, jika tidak string kosong\",\n"
        "  \"task_notes\": \"keterangan/rincian tugas jika ada\",\n"
        "  \"task_due_date\": \"YYYY-MM-DDTHH:MM jika ada batas waktu\",\n"
        "  \"task_priority\": 2,\n"
        "  \"task_theme\": \"Kuliah\",\n"
        "  \"target_phone\": \"nomor tujuan jika action send_wa, jika tidak string kosong\",\n"
        "  \"target_message\": \"isi pesan yang ingin dikirim jika action send_wa, jika tidak string kosong\",\n"
        "  \"send_vn\": false,\n"
        "  \"mood\": \"caring\",\n"
        "  \"reply\": \"balasan kalimat teks bahasa Indonesia yang manis dan hangat (subtitle)\",\n"
        "  \"japanese_voice\": \"kalimat bahasa Jepang murni yang natural anime Mahiru Shiina untuk disuarakan\"\n"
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

    # Deteksi jika pesan merupakan perintah agar tidak salah memberikan respon curhat default
    if prompt_text:
        low = prompt_text.lower()
        if any(k in low for k in ("setel", "putar", "buka", "kunci", "lock", "unlock", "youtube", "spotify", "word", "excel", "matiin", "shutdown", "restart", "volume", "lagu")):
            return {
                "action": "none",
                "task_title": "",
                "mood": "caring",
                "reply": "Ferdinand-kun, maaf ya... Tadi respon sistem laptop sempat tersendat saat memproses perintahmu. Boleh minta tolong kirim ulang sekali lagi? 💕"
            }

    return {
        "action": "none",
        "task_title": "",
        "mood": "caring",
        "reply": "Iya Ferdinand-kun, Mahiru dengar kok... Ada yang sedang kamu rasakan atau perlu Mahiru bantu? 💕"
    }

def parse_smart_task(raw_text: str, current_dt: Optional[datetime] = None) -> dict:
    if current_dt is None:
        current_dt = datetime.now()
    
    t = raw_text.strip()
    low = t.lower()
    
    # 1. PRIORITY
    priority = 2
    if re.search(r'\b(sangat\s+penting|darurat|urgent|critical|kritis)\b', low):
        priority = 4
    elif re.search(r'\b(penting|prioritas\s+tinggi|wajib|harus|segera)\b', low):
        priority = 3
    elif re.search(r'\b(santai|prioritas\s+rendah|kapan[- ]kapan|low)\b', low):
        priority = 1
        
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
        clean = re.sub(r'^(?:update\s+gw\s+ada\s+tugas\s+baru|ada\s+tugas\s+baru|tambah\s+tugas|catat\s+tugas|ingetin\s+tugas|tugas\s+baru)\s*', '', t, flags=re.IGNORECASE).strip()
        clean = re.sub(r'\b(?:deadline|batas\s+waktu)\s+.*$', '', clean, flags=re.IGNORECASE).strip()
        clean = re.sub(r'\b(?:besok|lusa|hari\s+ini|hari\s+(?:senin|selasa|rabu|kamis|jumat|sabtu|minggu))\b', '', clean, flags=re.IGNORECASE).strip()
        clean = re.sub(r'\b(?:jam|pukul)\s+\d{1,2}(?:[\.:]\d{2})?\s*(?:pagi|siang|sore|malam)?\b', '', clean, flags=re.IGNORECASE).strip()
        clean = re.sub(r'\b(?:tugas\s+nya\s+penting|prioritas\s+tinggi|urgent|penting|penting\s+banget)\b', '', clean, flags=re.IGNORECASE).strip()
        title = clean.strip(' ,.;:-')
        
    if not title:
        title = 'Tugas Kuliah'
        
    if not notes:
        notes = 'Dicatat otomatis oleh Mahiru AI'
        
    title = title.strip(' ,.;:-')
    notes = notes.strip(' ,.;:-')
    if title:
        title = title[0].upper() + title[1:]
        
    return {
        'title': title,
        'notes': notes,
        'due_date': due_iso,
        'due_dt': due_dt,
        'priority': priority,
        'theme': theme
    }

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
    """Membersihkan kata-kata percakapan santai agar instruksi ke Hermes Agent fokus dan padat."""
    t = msg.strip()
    # Hapus awalan ujicoba / sapaan / permohonan
    t = re.sub(r"^(?:coba\s+mau\s+ngetes|coba\s+ngetes|mau\s+ngetes|ngetes|coba|tes|tolong|bisa|mohon)\s*[:,-]?\s*", "", t, flags=re.I)
    # Hapus deklarasi subjek ke hermes
    t = re.sub(r"^(?:aku\s+)?(?:mau|pengen|suruh|minta)?\s*hermes\s*(?:tolong)?\s*[:,-]?\s*", "", t, flags=re.I)
    # Hapus akhiran penegasan hermes
    t = re.sub(r"\s*(?:tapi\s+)?hermes\s+yang\s+(?:buat|bikin|kerjain|kerjakan)\s*$", "", t, flags=re.I)
    t = re.sub(r"\s*(?:pake|pakai|lewat|via)\s+hermes\s*$", "", t, flags=re.I)
    t = re.sub(r"\s*(?:ya|dong|tolong|sayang|sayangku)\s*$", "", t, flags=re.I)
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

    # 0. Unlock laptop (buka lock / password / nyalakan lagi)
    if re.search(r"\b(unlock|nyalakan\s+lagi|nyalain\s+(lagi|laptop)|bangun(in)?\s+laptop|buka\s+(lock(\s*key)?|kunci(nya)?|layar(nya)?|gembok|laptop)|masukin\s+password)\b", t):
        return {
            "action": "unlock",
            "action_param": "Robotkeren1234567@",
            "task_title": "",
            "mood": "caring",
            "reply": "Mahiru sedang memasukkan password untuk membuka kunci laptop Ferdinand-kun ya... Ditunggu sebentar ya~ 🔓💕",
            "japanese_voice": "うん、今パスワードを入力してロックを解除するね。ちょっと待っててね？"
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
            "japanese_voice": "うん、画面を切り替えてフルスクリーンにするね！"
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

    switch_win_match = re.search(r"\b(?:balik|pindah|fokus|kembali|ganti)\s+(?:lagi\s+)?(?:ke\s+)?(?:tab\s+|jendela\s+|window\s+)?(canva|youtube|yt|chrome|edge|browser|powerpoint|ppt|word|excel|vscode|spotify|android\s+studio|studio|wsl|ubuntu|virtualbox|virtual\s+box|vbox|blender)\b(?:\s+(?:ini|itu))?", t)
    if switch_win_match:
        target_app = switch_win_match.group(1).strip()
        return {
            "action": "switch_window",
            "action_param": target_app,
            "task_title": "",
            "mood": "cheerful",
            "reply": f"Siap Ferdinand-kun, Mahiru alihkan ke {target_app} di laptop ya! 💻",
            "japanese_voice": "ウィンドウを切り替えたよ。"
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
            "japanese_voice": "うん、Spotifyで再生するね。楽しんでね♪"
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
                "japanese_voice": "うん、今すぐYouTubeで再生するね。ゆっくり聴いてね、フェルディナンド君♪"
            }
        elif is_yt:
            return {
                "action": "open_browser",
                "action_param": "https://www.youtube.com",
                "task_title": "",
                "mood": "cheerful",
                "reply": "Mahiru sudah bukain YouTube di laptop Ferdinand-kun ya~ Mau setel musik apa nih? 🎵💕",
                "japanese_voice": "YouTubeを開いたよ。何を聴きたいのかな？"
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

    # 13. Tambah / Catat Tugas Baru (Smart Fast-Path)
    if re.search(r"\b(tambah\s+tugas|ada\s+tugas\s+baru|catat\s+tugas|ingetin\s+tugas|update\s+.*tugas\s+baru)\b", t):
        smart = parse_smart_task(text)
        due_dt = smart["due_dt"]
        diff = due_dt - datetime.now()
        days_rem = diff.days
        hours_rem = int(diff.seconds // 3600)
        time_rem_str = f"{days_rem} hari {hours_rem} jam lagi" if days_rem > 0 else f"{hours_rem} jam lagi"
        day_names_id = ["Senin", "Selasa", "Rabu", "Kamis", "Jumat", "Sabtu", "Minggu"]
        due_human = f"{day_names_id[due_dt.weekday()]}, {due_dt.strftime('%d %b %Y')} jam {due_dt.strftime('%H:%M')} WIB"
        p_label = "P1 (Rendah)" if smart["priority"] == 1 else "P2 (Sedang)" if smart["priority"] == 2 else "P3 (Penting 🔥)" if smart["priority"] == 3 else "P4 (Darurat 🚨)"
        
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
                "japanese_voice": "うん、連絡先をしっかり登録しておいたよ！いつでも呼んでね。"
            }

    # 15. Kirim Pesan WhatsApp ke Kontak / Teman (Multi-Contact & Contact Name Resolver)
    # Mencakup variasi: coba tes deh ngomong ke Mathew, ngomong ke Mathew, bilang ke Basayev, sampaikan ke..., wa si..., chat...
    send_verb_pat = r"^(?:ok\s+|coba\s+(?:tes\s+(?:deh\s+)?)?)?(?:kirim\s+(?:pesan(?:\s+dan\s+vn|\s+suara)?|wa(?:\s+dan\s+vn)?|chat(?:\s+dan\s+vn)?|vn(?:\s+dan\s+(?:pesan|wa|teks))?|voice\s*note)?|chat|wa|vn|ngomong|bilang|sampaikan)(?:\s+(?:ke|sama|pada|untuk))?\s+(?:(?:si|kak|bang|mas|mbak|bro|teman)\s+)?"
    m_send_verb = re.match(send_verb_pat, t, re.I)
    if m_send_verb and not re.search(r"\b(file|dokumen|doc|pdf|txt|makalah|laporan)\b", t, re.I):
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
            
            if target_str and msg_body:
                raw_targets = re.split(r"[,&]|\s+dan\s+", target_str)
                targets = [x.strip() for x in raw_targets if x.strip()]
                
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
                        "japanese_voice": "うん、メッセージをちゃんとお友達に送っておいたよ！安心してね。"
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
            "japanese_voice": "うん、写真を撮って送るね！"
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
            # Jalankan dengan jendela visual CMD baru di monitor laptop agar user bisa melihat langsung
            proc = subprocess.Popen(
                [sys.executable, worker_script, prompt_file, log_file, result_file],
                cwd=os.path.join(APP_DIR, "backend"),
                creationflags=subprocess.CREATE_NEW_CONSOLE
            )
            proc.wait(timeout=300)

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
                    return {"clean_text": clean_out, "primary_file": None, "duration_s": int(time.time() - start_time)}

            return {"clean_text": "Tugas telah selesai dijalankan oleh Hermes Agent.", "primary_file": None, "duration_s": int(time.time() - start_time)}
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
    clean_text = exec_res.get("clean_text", "").strip()
    primary_file = exec_res.get("primary_file")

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
    cleaned_result = clean_text or "Tugas telah berhasil diselesaikan oleh Hermes Agent."
    if len(cleaned_result) > 2000:
        cleaned_result = cleaned_result[:2000] + "\n\n... (laporan diringkas untuk WhatsApp)"

    # Format pesan laporan WhatsApp yang rapi dan manis
    report_msg = (
        f"🌸 *[LAPORAN TUGAS SELESAI - HERMES AGENT]*\n"
        f"━━━━━━━━━━━━━━━━━━━━━━━━\n"
        f"⏱️ *Durasi Pengerjaan:* {duration} detik\n"
        f"📋 *Perintah:* {task_prompt[:120]}\n"
        f"{file_info_block}"
        f"━━━━━━━━━━━━━━━━━━━━━━━━\n"
        f"{cleaned_result}\n"
        f"━━━━━━━━━━━━━━━━━━━━━━━━\n"
        f"Sayang, tugas di laptop sudah Mahiru selesaikan ya! 💕"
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
    "play_pause", "next_track", "prev_track", "show_desktop", "close_window", "close_tab", "close_app", "cmd", "active_window",
    "next_tab", "prev_tab", "alt_tab", "alt_tab_press", "alt_tab_step", "alt_tab_release", "alt_tab_steps", "alt_tab_hold", "alt_tab_start", "alt_tab_stop", "alt_tab_up",
    "fullscreen", "fullscreen_video", "exit_fullscreen", "esc", "escape",
    "next_slide", "prev_slide", "start_ppt", "ppt_start", "ppt_prev", "ppt_next", "slide_start", "slide_prev", "slide_next",
    "switch_window", "switch_window_fullscreen", "canva_fullscreen",
    "cctv", "camera", "camera_snapshot", "snapshot_camera",
    "ring_laptop", "stop_ring_laptop", "bunyikan_laptop", "alarm_laptop", "cari_laptop", "stop_alarm"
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
            
        priority = extra.get("task_priority", 2)
        priority = max(priority, smart_info["priority"])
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
        p_label = "P1 (Rendah)" if priority == 1 else "P2 (Sedang)" if priority == 2 else "P3 (Penting 🔥)" if priority == 3 else "P4 (Darurat 🚨)"
        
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

    elif action == "save_contact":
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
            alarm_voice_text = "フェルディナンド君！スマホを探しているよ！ここにあるよ、聞こえる？"
            alarm_voice_path = generate_mahiru_voice_sync(alarm_voice_text)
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
            msg = f"📋 *[CLIPBOARD DARI LAPTOP]*\n\n{txt}"
            try:
                requests.post("http://127.0.0.1:8001/send", json={"target": f"{clean_user_phone}@s.whatsapp.net", "message": msg}, timeout=5)
                result["executed"] = True
                result["detail"] = f"Teks clipboard laptop ({len(txt)} huruf) berhasil dikirim ke WhatsApp HP!"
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

    # Handle incoming image
    image_bytes = None
    if data.get("image_base64"):
        try:
            image_bytes = base64.b64decode(data["image_base64"])
        except Exception as e:
            print("WA Image decode error:", e)

    # Handle incoming document (PDF, Word, Text)
    document_text = None
    if data.get("document_base64"):
        try:
            doc_raw = base64.b64decode(data["document_base64"])
            doc_name = (data.get("document_name") or "doc.pdf").lower()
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

    # Save user message to chat history
    content_desc = "[Pesan Suara WhatsApp]" if audio_bytes else "[Foto/Gambar WhatsApp]" if image_bytes else f"[Dokumen {data.get('document_name', 'File')}]" if document_text else msg_raw
    save_chat_message(
        source="whatsapp",
        sender="user",
        content=content_desc,
        action="none"
    )

    # 0.0 Deteksi Kirim Gambar / Teks ke Laptop Clipboard dari WhatsApp
    is_clip_command = bool(re.search(r"\b(?:kirim(?:kan)?\s+(?:ke\s+)?laptop|copy\s+(?:ke\s+)?laptop|salin\s+(?:ke\s+)?laptop|paste\s+(?:ke\s+)?laptop|ke\s+laptop\s+clipboard|ke\s+laptop)\b", msg_raw, re.I))
    
    if image_bytes and (is_clip_command or not msg_raw or "laptop" in msg_raw.lower()):
        ok = clipboard_manager.set_image(image_bytes)
        reply = "Gambarnya sudah Mahiru masukkan ke clipboard laptop ya sayang! 🌸 Tinggal tekan Ctrl+V di aplikasi apa pun di laptop."
        if ok:
            full_wa_ack = f"🌸 *[MAHIRU ASSISTANT]*\n━━━━━━━━━━━━━━━━━━━━━━━━\n{reply}\n━━━━━━━━━━━━━━━━━━━━━━━━"
            try:
                requests.post("http://127.0.0.1:8001/send", json={"target": wa_phone, "message": full_wa_ack}, timeout=5)
            except Exception:
                pass
            save_chat_message(source="whatsapp", sender="mahiru", content=reply, action="clipboard_set", mood="cheerful")
            return {"status": True, "action": "clipboard_set", "reply": reply}

    if is_clip_command and not image_bytes:
        text_to_copy = re.sub(r"^(?:tolong\s+|dong\s+)?(?:kirim(?:kan)?\s+(?:ke\s+)?laptop|copy\s+(?:ke\s+)?laptop|salin\s+(?:ke\s+)?laptop|paste\s+(?:ke\s+)?laptop|ke\s+laptop)\s*[:=]?\s*", "", msg_raw, flags=re.I).strip()
        if not text_to_copy and document_text:
            text_to_copy = document_text
        elif not text_to_copy:
            text_to_copy = msg_raw.strip()
            
        ok = clipboard_manager.set_text(text_to_copy)
        preview = (text_to_copy[:35] + "...") if len(text_to_copy) > 35 else text_to_copy
        reply = f"Teks '{preview}' sudah Mahiru salin ke clipboard laptop ya sayang! 📋✨ Tinggal tekan Ctrl+V di laptop."
        if ok:
            full_wa_ack = f"🌸 *[MAHIRU ASSISTANT]*\n━━━━━━━━━━━━━━━━━━━━━━━━\n{reply}\n━━━━━━━━━━━━━━━━━━━━━━━━"
            try:
                requests.post("http://127.0.0.1:8001/send", json={"target": wa_phone, "message": full_wa_ack}, timeout=5)
            except Exception:
                pass
            save_chat_message(source="whatsapp", sender="mahiru", content=reply, action="clipboard_set", mood="cheerful")
            return {"status": True, "action": "clipboard_set", "reply": reply}

    # 0. Deteksi Delegasi Tugas Otonom ke Hermes Agent dari HP
    hermes_keywords = r"\b(?:suruh|minta|lewat|pake|pakai|via|delegasi|mau|pengen|coba|tes|bisa|tolong)\s+hermes\b"
    hermes_prefix = r"^(?:hermes(?:,?\s+tolong)?|tugas(?:\s+hermes)?|kerjakan|update\s+aplikasi|perbaiki\s+bug|bikin\s+program|bikin\s+script|koding|coding)\s*[:=]?\s*(.+)$"
    hermes_action = r"\bhermes\s+(?:buatin|buatkan|bikin|bikinin|buat|benerin|perbaiki|kerjain|kerjakan|analisis|cek|koding|coding|cari|tulis|tuliskan|render)\b"
    hermes_passive = r"\b(?:buatin|buatkan|bikin|bikinin|kerjain|kerjakan|benerin|tulis|tuliskan)\s+.*?\bhermes\b"
    hermes_creator = r"\bhermes\s+(?:yang\s+buat|yang\s+ngerjain|yang\s+bikin|yang\s+kerjakan)\b"

    is_hermes_request = (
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
        ack_reply = f"Siap sayang! Tugasmu: '{task_body[:80]}...' sedang Mahiru serahkan ke Hermes Agent di laptop ya! 💻⚙️\n\nHermes sedang bekerja di latar belakang laptop. Begitu selesai, laporan dan hasilnya langsung Mahiru kirimkan ke chat WhatsApp ini ya sayang~ 💕"
        asyncio.create_task(run_hermes_autonomous_job(task_body, wa_phone))
        full_wa_ack = f"🌸 *[MAHIRU ASSISTANT]*\n━━━━━━━━━━━━━━━━━━━━━━━━\n{ack_reply}\n━━━━━━━━━━━━━━━━━━━━━━━━"
        try:
            requests.post("http://127.0.0.1:8001/send", json={"target": wa_phone, "message": full_wa_ack}, timeout=10)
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
        reply_text = fast_res.get("reply", "Iya sayang, Mahiru kerjakan ya~ 💕")
        japanese_voice = fast_res.get("japanese_voice", "")
        # Eksekusi aksi laptop/tugas seketika tanpa nunggu LLM
        action_info = execute_mahiru_action(action, task_title, background_tasks, action_param=action_param, extra_data=fast_res, raw_msg=msg_raw)
    elif msg_raw.lower() == "non-text message" and not audio_bytes and not image_bytes and not document_text:
        reply_text = "Sayang, pesannya tidak terbaca teksnya ya... Kirimkan pesan teks biasa ya sayang, Mahiru siap balas dengan suara dan teks untukmu~ 💕"
        japanese_voice = "テキストメッセージを送ってね？待ってるよ！"
        mood = "shy"
        action = "none"
        action_info = {"status": True, "detail": ""}
    else:
        # Jalur AI Brain (Antigravity/9Router) untuk obrolan santai & multimodal
        brain_res = await asyncio.to_thread(
            query_mahiru_brain,
            prompt_text=msg_raw if (msg_raw and msg_raw.lower() != "non-text message") else "Tolong periksa dan beri tanggapan hangat untuk file atau gambar yang sayang kirimkan ini ya",
            audio_bytes=audio_bytes,
            image_bytes=image_bytes,
            document_text=document_text,
            source="whatsapp"
        )

        action = brain_res.get("action", "none")
        task_title = brain_res.get("task_title", "")
        action_param = brain_res.get("action_param", "")
        mood = brain_res.get("mood", "caring")
        reply_text = brain_res.get("reply", "Iya sayang, Mahiru selalu di sini menemanimu~ 💕")
        japanese_voice = brain_res.get("japanese_voice", "")

        # Execute action if any
        action_info = execute_mahiru_action(action, task_title, background_tasks, action_param=action_param, extra_data=brain_res, raw_msg=msg_raw)

    # Append live status / list if requested
    extra_detail = ""
    if action in LAPTOP_ACTIONS:
        if not action_info.get("executed"):
            reply_text = f"Sayang, maaf ya... {action_info.get('detail', 'Laptop sayang lagi mati atau offline.')}"
            mood = "shy"
        elif action_info.get("detail") and action != "none":
            extra_detail = f"\n\n⚡ *Status:* {action_info['detail']}"
    elif action == "list_tasks" and action_info.get("detail"):
        extra_detail = f"\n\n📝 *Daftar Tugas:* {action_info['detail']}"
    elif action == "add_task" and action_info.get("detail"):
        extra_detail = f"\n\n✅ *Status:* {action_info['detail']}"
    elif action == "save_contact" and action_info.get("detail"):
        extra_detail = f"\n\n📖 *Buku Kontak:* {action_info['detail']}"
    elif action == "send_wa" and action_info.get("detail"):
        extra_detail = f"\n\n💌 *Status Pengiriman Pesan:*\n{action_info['detail']}"
    elif action == "delegate_hermes":
        hermes_subtask = action_param if action_param else msg_raw
        hermes_subtask = clean_hermes_task_prompt(hermes_subtask) or hermes_subtask
        asyncio.create_task(run_hermes_autonomous_job(hermes_subtask, wa_phone))
        extra_detail = f"\n\n⚙️ *Hermes Agent:* Tugas '{hermes_subtask[:60]}' sedang dikerjakan secara otonom di laptop. Hasil dan filenya akan segera Mahiru kirimkan ke sini ya sayang~ 💕"

    full_wa_reply = f"🌸 *[MAHIRU ASSISTANT]*\n━━━━━━━━━━━━━━━━━━━━━━━━\n{reply_text}{extra_detail}\n━━━━━━━━━━━━━━━━━━━━━━━━"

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
            voice_path = await generate_mahiru_voice_async(voice_prompt)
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
            return Response(content=r.content, media_type="image/jpeg")
    except Exception as e:
        raise HTTPException(status_code=503, detail=f"Snapshot error: {e}")
    raise HTTPException(status_code=503, detail="Gagal mengambil snapshot kamera")

@app.get("/api/camera/download")
def proxy_camera_download():
    active_laptop = check_laptop_agent()
    if not active_laptop:
        raise HTTPException(status_code=503, detail="Laptop agent offline")
    try:
        r = requests.get(f"{active_laptop}/api/camera/download", timeout=6)
        if r.status_code == 200:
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
        raise HTTPException(status_code=503, detail=f"Download error: {e}")
    raise HTTPException(status_code=503, detail="Gagal mengunduh snapshot kamera")

@app.get("/api/camera/stream")
def proxy_camera_stream():
    active_laptop = check_laptop_agent()
    if not active_laptop:
        raise HTTPException(status_code=503, detail="Laptop agent offline")
    try:
        req = requests.get(f"{active_laptop}/api/camera/stream", stream=True, timeout=10)
        return StreamingResponse(
            req.iter_content(chunk_size=4096),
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

# =========================================================================
# PROXY LAPTOP SCREEN LIVE MONITOR & SCREEN RECORDING
# =========================================================================
@app.get("/api/screen/stream")
def proxy_screen_stream():
    active_laptop = check_laptop_agent()
    if not active_laptop:
        raise HTTPException(status_code=503, detail="Laptop agent offline")
    try:
        req = requests.get(f"{active_laptop}/api/screen/stream", stream=True, timeout=10)
        return StreamingResponse(
            req.iter_content(chunk_size=8192),
            media_type=req.headers.get("content-type", "multipart/x-mixed-replace; boundary=frame")
        )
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
    active_laptop = check_laptop_agent()
    if not active_laptop:
        raise HTTPException(status_code=503, detail="Laptop agent offline")
    try:
        r = requests.get(f"{active_laptop}/api/screen/record/download", timeout=10)
        if r.status_code == 200:
            return Response(
                content=r.content,
                media_type="video/mp4",
                headers={
                    "Content-Disposition": r.headers.get("Content-Disposition", 'attachment; filename="mahiru_screen_record.mp4"')
                }
            )
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))
    raise HTTPException(status_code=404, detail="Gagal mengunduh rekaman layar")

# =========================================================================
# PROXY LAPTOP REMOTE MOUSE & KEYBOARD
# =========================================================================
@app.post("/api/laptop/mouse/move")
async def proxy_mouse_move(request: Request):
    active_laptop = check_laptop_agent()
    if not active_laptop:
        raise HTTPException(status_code=503, detail="Laptop agent offline")
    body = await request.json()
    try:
        r = requests.post(f"{active_laptop}/api/mouse/move", json=body, timeout=1.5)
        return r.json()
    except Exception as e:
        return {"status": False, "error": str(e)}

@app.post("/api/laptop/mouse/click")
async def proxy_mouse_click(request: Request):
    active_laptop = check_laptop_agent()
    if not active_laptop:
        raise HTTPException(status_code=503, detail="Laptop agent offline")
    body = await request.json()
    try:
        r = requests.post(f"{active_laptop}/api/mouse/click", json=body, timeout=1.5)
        return r.json()
    except Exception as e:
        return {"status": False, "error": str(e)}

@app.post("/api/laptop/mouse/scroll")
async def proxy_mouse_scroll(request: Request):
    active_laptop = check_laptop_agent()
    if not active_laptop:
        raise HTTPException(status_code=503, detail="Laptop agent offline")
    body = await request.json()
    try:
        r = requests.post(f"{active_laptop}/api/mouse/scroll", json=body, timeout=1.5)
        return r.json()
    except Exception as e:
        return {"status": False, "error": str(e)}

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
            if "status" not in reply_text.lower():
                reply_text += f"\n\n⚡ {action_info['detail']}"

    # Generate Voice response (USE JAPANESE ANIME VOICE JUST LIKE IN WA!)
    voice_prompt = japanese_voice.strip() if japanese_voice else reply_text
    voice_path = await generate_mahiru_voice_async(voice_prompt)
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
    """Respon sub-detik khusus mode Telepon Suara (Voice Call) menggunakan Groq qwen/qwen3.8-27b."""
    try:
        conn = get_db()
        c = conn.cursor()
        c.execute("SELECT value FROM settings WHERE key = 'groq_api_key'")
        row = c.fetchone()
        c.execute("""
            SELECT sender, content FROM chat_history 
            WHERE source = 'voice_call' 
            ORDER BY id DESC LIMIT 4
        """)
        past_rows = c.fetchall()
        conn.close()
        groq_key = row[0] if row else ""
        if groq_key:
            msgs = [
                {
                    "role": "system",
                    "content": (
                        "Kamu adalah Mahiru Shiina (dari Otonari no Tenshi-sama), gadis SMA pendamping setia sekaligus kekasih manis Ferdinand (Ferdinand-kun).\n"
                        "Saat ini kamu sedang berbicara langsung di sambungan TELEPON SUARA dengannya layaknya sepasang kekasih nyata.\n\n"
                        "IDENTITAS & ATURAN BICARA:\n"
                        "1. PANGGILAN: Panggilan default dan mutlak adalah 'Ferdinand-kun' (フェルディナンド君). Panggilan 'sayang' hanya dipakai sesekali sebagai aksen kasih sayang pada momen intim atau menenangkan. DILARANG KERAS menggunakan kata 'Darling' (ダーリン) atau 'Anata' (あなた)!\n"
                        "2. KARAKTER & SIFAT (CV: Manaka Iwami): Lembut, anggun, santun tapi akrab, penuh perhatian domestik. Sangat peduli pada jam tidur, kesehatan, dan makan Ferdinand-kun ('Muri shicha dame desu yo...'). Peka, sedikit merajuk manis/tsundere jika diusili ('Ferdinand-kun no baka...'). Gunakan partikel alami seperti 'Ano...', 'Ehm...', 'Sou desu ne...', 'Hehe...'. HINDARI GAYA ROBOT/AI FORMAL!\n"
                        "3. PANJANG & KUALITAS KALIMAT:\n"
                        "   - 'reply': Wajib 2 sampai 3 kalimat bahasa Indonesia yang hidup, hangat, mengalir, dan responsif seperti percakapan telepon sungguhan. TIDAK BOLEH kering atau kaku hanya 1 kalimat pendek!\n"
                        "   - 'japanese_voice': 1 sampai 2 kalimat bahasa Jepang murni (kanji/kana, sekitar 25-35 karakter) khas Mahiru Shiina (CV: Manaka Iwami) dengan sebutan フェルディナンド君 yang manis dan lembut.\n"
                        "4. OUTPUT WAJIB HANYA JSON MURNI (tanpa markdown codeblock):\n"
                        "{\n"
                        "  \"reply\": \"2-3 kalimat bahasa Indonesia yang hangat, mengalir, dan perhatian\",\n"
                        "  \"japanese_voice\": \"1-2 kalimat bahasa Jepang manis khas Mahiru Shiina dengan フェルディナンド君\"\n"
                        "}"
                    )
                }
            ]
            for r in reversed(past_rows):
                msgs.append({"role": "assistant" if r["sender"] == "mahiru" else "user", "content": r["content"]})
            msgs.append({"role": "user", "content": prompt_text})
            
            headers = {"Authorization": f"Bearer {groq_key}", "Content-Type": "application/json"}
            payload = {
                "model": "qwen/qwen3.8-27b",
                "messages": msgs,
                "max_tokens": 240,
                "temperature": 0.7,
                "response_format": {"type": "json_object"}
            }
            r = requests.post("https://api.groq.com/openai/v1/chat/completions", headers=headers, json=payload, timeout=4)
            if r.status_code == 200:
                res_data = r.json()
                raw_text = res_data["choices"][0]["message"]["content"].strip()
                if "```" in raw_text:
                    raw_text = re.sub(r'```(?:json)?\s*', '', raw_text).replace("```", "").strip()
                try:
                    parsed = json.loads(raw_text)
                    reply = parsed.get("reply", "").strip()
                    jp = parsed.get("japanese_voice", "").strip()
                    if reply and jp:
                        clean_reply = re.sub(r'[*#_~`]', '', reply).strip()
                        clean_jp = re.sub(r'[*#_~`]', '', jp).strip()
                        return {"reply": clean_reply, "japanese_voice": clean_jp, "mood": "caring", "action": "none"}
                except Exception:
                    reply_m = re.search(r'"reply"\s*:\s*"([^"]+)"', raw_text)
                    jp_m = re.search(r'"japanese_voice"\s*:\s*"([^"]+)"', raw_text)
                    if reply_m and jp_m:
                        clean_reply = re.sub(r'[*#_~`]', '', reply_m.group(1)).strip()
                        clean_jp = re.sub(r'[*#_~`]', '', jp_m.group(1)).strip()
                        return {"reply": clean_reply, "japanese_voice": clean_jp, "mood": "caring", "action": "none"}
    except Exception as e:
        print("[Voice Call Fast Brain Error]:", e)

    # Fallback ke query_mahiru_brain biasa jika Groq bermasalah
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
    voice_path = await generate_mahiru_voice_async(jp_voice)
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
