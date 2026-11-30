"""
✝️ CATHOLIC DAILY VERSE & LITURGICAL DISPATCHER (LAPTOP BACKEND)
Otomatis mengirimkan Sabda Injil harian (pagi 06.00) dan Renungan Senja / Angelus (sore 18.00)
ke WhatsApp Ferdinand ketika laptop sedang menyala.
"""

import os
import re
import time
import threading
import urllib.request
from datetime import datetime
import requests

USER_WA = "081286799319"
CLEAN_WA = "6281286799319@s.whatsapp.net"
BRIDGE_URL = "http://127.0.0.1:8001/send"

_last_morning_sent_date = ""
_last_evening_sent_date = ""

def fetch_today_liturgy():
    try:
        now = datetime.now()
        day = now.day
        month = now.month
        year = now.year

        cal_url = f"https://www.imankatolik.or.id/kalender.php?b={month}&t={year}"
        req = urllib.request.Request(cal_url, headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) CatholicVerseBot/1.0"})
        with urllib.request.urlopen(req, timeout=6) as resp:
            html = resp.read().decode("utf-8", errors="ignore")

        # Cari perayaan dan bacaan
        pattern = re.compile(
            rf"""k_tgl"[^>]*>[^<]*{day}[^<]*</div>.*?<div\s+class="k_perayaan"[^>]*>(.*?)</div>.*?<td\s+class="k_alkitab"[^>]*>(.*?)</td>.*?<td\s+class="k_pakaian"[^>]*>(.*?)</td>""",
            re.DOTALL
        )
        matcher = pattern.search(html)
        if not matcher:
            return None

        perayaan_raw = matcher.group(1) or "Hari Biasa"
        alkitab_raw = matcher.group(2) or ""
        pakaian_raw = matcher.group(3) or "Hijau"

        perayaan = re.sub(r"<[^>]+>", " ", perayaan_raw).strip()
        warna = "Hijau"
        if "Putih" in pakaian_raw:
            warna = "Putih"
        elif "Merah" in pakaian_raw:
            warna = "Merah"
        elif "Ungu" in pakaian_raw:
            warna = "Ungu"

        # Cari link Injil (biasanya link terakhir)
        links = re.findall(r'href="[^"]*q=([^"]+)"', alkitab_raw)
        gospel_ref = ""
        gospel_query = ""
        for q in links:
            if any(q.startswith(g) for g in ["Mat", "Mrk", "Luk", "Yoh"]):
                gospel_query = q
                gospel_ref = q.replace(";", "").replace("Luk", "Lukas ").replace("Mat", "Matius ").replace("Mrk", "Markus ").replace("Yoh", "Yohanes ")
                break

        gospel_text = ""
        if gospel_query:
            g_url = f"https://www.imankatolik.or.id/alkitabq.php?q={gospel_query}"
            with urllib.request.urlopen(urllib.request.Request(g_url, headers={"User-Agent": "Mozilla/5.0"}), timeout=6) as g_resp:
                g_html = g_resp.read().decode("utf-8", errors="ignore")
                verses = re.findall(r"<b>([^<]+:\d+)</b>.*?<td[^>]*>(.*?)</td>", g_html, re.DOTALL)
                v_list = []
                for ref, txt in verses:
                    clean_v = re.sub(r"<[^>]+>", "", txt).strip()
                    clean_ref = ref.replace("&nbsp;", " ")
                    v_list.append(f"{clean_ref} {clean_v}")
                gospel_text = "\n".join(v_list)

        return {
            "perayaan": perayaan,
            "warna": warna,
            "gospel_ref": gospel_ref,
            "gospel_text": gospel_text
        }
    except Exception as e:
        print(f"[Catholic Verse Dispatcher] Fetch error: {e}")
        return None

def send_wa_message(msg: str):
    try:
        payload = {
            "target": CLEAN_WA,
            "message": msg
        }
        res = requests.post(BRIDGE_URL, json=payload, timeout=8)
        if res.status_code == 200:
            print(f"[Catholic Verse Dispatcher] Sukses kirim ayat WA ke {USER_WA}!")
            return True
        else:
            print(f"[Catholic Verse Dispatcher] WA response: {res.status_code}")
    except Exception as e:
        print(f"[Catholic Verse Dispatcher] WA send error: {e}")
    return False

def catholic_dispatcher_loop():
    global _last_morning_sent_date, _last_evening_sent_date
    print("[Catholic Verse Dispatcher] Daemon aktif (Memantau Pagi 06.00 & Sore 18.00)...")

    while True:
        try:
            now = datetime.now()
            today_str = now.strftime("%Y-%m-%d")
            hour = now.hour
            minute = now.minute

            # 1. Pagi Hari (Pukul 06.00 - 06.30 WIB)
            if 6 <= hour < 7 and _last_morning_sent_date != today_str:
                data = fetch_today_liturgy()
                day_names = ["Senin", "Selasa", "Rabu", "Kamis", "Jumat", "Sabtu", "Minggu"]
                day_name = day_names[now.weekday()]
                date_display = now.strftime(f"{day_name}, %d %B %Y")

                if data and data.get("gospel_text"):
                    perayaan = data["perayaan"]
                    warna = data["warna"]
                    ref = data["gospel_ref"]
                    text = data["gospel_text"]
                    if len(text) > 1200:
                        text = text[:1200] + "... [lanjutan baca di aplikasi Alkitab Katolik]"

                    msg = (
                        f"✝️ *BACAAN INJIL & SABDA PAGI KATOLIK* 🌸\n"
                        f"🗓️ *{date_display}*\n"
                        f"🕊️ *Perayaan:* {perayaan} (Warna: {warna})\n\n"
                        f"📖 *Injil Hari Ini ({ref}):*\n"
                        f"\"{text}\"\n\n"
                        f"Selamat memulai karya dan aktivitas hari ini dalam perlindungan dan berkat kasih Tuhan kita Yesus Kristus, Ferdinand-kun! Berkah Dalem. 🙏✨"
                    )
                else:
                    msg = (
                        f"✝️ *SABDA PAGI KATOLIK* 🌸\n"
                        f"🗓️ *{date_display}*\n\n"
                        f"\"Segala perkara dapat kutanggung di dalam Dia yang memberi kekuatan kepadaku.\" (Filipi 4:13)\n\n"
                        f"Semoga damai sejahtera Kristus menyertai setiap langkah Ferdinand-kun hari ini. Amin. 🙏✨"
                    )

                if send_wa_message(msg):
                    _last_morning_sent_date = today_str

            # 2. Sore Hari (Pukul 18.00 - 18.30 WIB)
            elif 18 <= hour < 19 and _last_evening_sent_date != today_str:
                day_names = ["Senin", "Selasa", "Rabu", "Kamis", "Jumat", "Sabtu", "Minggu"]
                day_name = day_names[now.weekday()]
                date_display = now.strftime(f"{day_name}, %d %B %Y")

                # Cek apakah Masa Paskah (April-Mei)
                m = now.month
                d = now.day
                is_easter = (m == 4 and d >= 5) or (m == 5 and d <= 24)

                if is_easter:
                    doa_title = "DOA RATU SURGA (REGINA CAELI)"
                    doa_snippet = "Ratu Surga bersukacitalah, alleluia! Sebab Ia yang sudi kaukandung telah bangkit seperti disabdakan-Nya, alleluia. Doakanlah kami pada Allah, alleluia!"
                else:
                    doa_title = "DOA MALAIKAT TUHAN (ANGELUS)"
                    doa_snippet = "Maria diberi kabar oleh Malaikat Tuhan, bahwa ia akan mengandung dari Roh Kudus. Aku ini hamba Tuhan, terjadilah padaku menurut perkataan-Mu."

                msg = (
                    f"✝️ *DOA SENJA KATOLIK & REFLEKSI* 🔔\n"
                    f"🗓️ *{date_display} - Pukul 18.00 WIB*\n"
                    f"🕊️ *{doa_title}*\n\n"
                    f"\"{doa_snippet}\"\n\n"
                    f"\"Damai sejahtera Kutinggalkan bagimu. Damai sejahtera-Ku Kuberikan kepadamu.\" (Yohanes 14:27)\n\n"
                    f"Terima kasih atas segala penyertaan Tuhan sepanjang hari ini. Istirahatlah dengan tenang dalam naungan kasih Hati Kudus Yesus dan Bunda Maria, Ferdinand-kun. Amin. 🙏✨"
                )

                if send_wa_message(msg):
                    _last_evening_sent_date = today_str

        except Exception as e:
            print(f"[Catholic Verse Dispatcher Loop Error]: {e}")

        time.sleep(60)

def start_catholic_dispatcher():
    t = threading.Thread(target=catholic_dispatcher_loop, daemon=True, name="CatholicVerseDispatcher")
    t.start()
    return t
