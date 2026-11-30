# 🌸 Mahiru AI Assistant

Asisten pribadi berbasis AI dengan suara anime (voice cloning RVC + OmniVoice), terintegrasi ke **WhatsApp**, **dashboard web**, dan **aplikasi Android**. Selain chat dan voice note, Mahiru mengelola tugas dengan pengingat adaptif dan bisa mengendalikan laptop dari jarak jauh lewat jaringan privat (Tailscale).

> Project ini dibuat untuk pemakaian pribadi. Semua data (tugas, chat, sesi WhatsApp) tersimpan di laptop sendiri, bukan di cloud.

---

## Fitur

- **Chat & voice call** dengan Mahiru (LLM via gateway OpenAI-compatible, STT Groq Whisper).
- **Voice note WhatsApp** dengan suara hasil cloning (OmniVoice → RVC), fallback Edge-TTS kalau GPU mati.
- **Task & reminder**: prioritas, due date, pengingat adaptif (makin dekat deadline makin sering), kirim ke WhatsApp/Discord.
- **WhatsApp bridge** (Baileys): pairing QR, kirim teks/gambar/audio, hanya melayani nomor owner.
- **Remote laptop**: kamera (snapshot/stream/rekam/talk), layar (stream/rekam), mouse, keyboard, clipboard sync.
- **Android**:
  - `MahiruAssistant.apk` — WebView ke dashboard, izin mic aktif.
  - `Mahiru_TaskFlow_Native.apk` — app native offline-first, sinkron tugas dua arah + alarm exact.
- **Akses aman** lewat Tailscale (tanpa port forwarding).

---

## Struktur repo

```
backend/          FastAPI: API, dashboard, webhook WA, reminder worker
frontend/         Dashboard (index.html + assets)
wa_bridge/        WhatsApp bridge (Node.js + Baileys)
laptop_agent/     Agent GPU 8002: OmniVoice + RVC, kamera, layar, remote input
android/
  TaskFlowApp/            App native (Kotlin)
  MahiruAssistantApp/     App WebView wrapper
apk/              APK siap install
docs/             Dokumentasi (arsitektur, setup, voice stack, dll)
```

Model suara **tidak** disertakan di repo (ukurannya ~1 GB). Lihat `docs/VOICE_STACK.md`.

---

## Setup (Windows / Linux / macOS)

### 1. Prasyarat

| Kebutuhan | Versi | Catatan |
|---|---|---|
| Python | 3.10–3.11 | 3.12+ biasanya masih jalan, tapi belum diuji |
| Node.js | 18+ | untuk WhatsApp bridge |
| ffmpeg | terbaru | streaming kamera/layar & konversi audio |
| GPU NVIDIA + CUDA | opsional | untuk jalur suara OmniVoice + RVC |
| Android Studio | opsional | hanya kalau mau build APK sendiri |

Install ffmpeg di Windows: `winget install Gyan.FFmpeg` (atau download dari ffmpeg.org lalu tambahkan ke PATH).

### 2. Clone & dependency

```bash
git clone https://github.com/royaldinan/mahiru-assistant.git
cd mahiru-assistant

python -m venv .venv
# Windows:
.venv\Scripts\activate
# Linux/macOS:
source .venv/bin/activate

pip install -r backend/requirements.txt

cd wa_bridge
npm install
cd ..
```

### 3. Jalankan

```bash
python backend/main.py --no-browser
```

Backend berjalan di **http://localhost:8000** dan otomatis menyalakan WhatsApp bridge (8001) serta laptop agent (8002) kalau port-nya kosong.

Di Windows bisa juga pakai `START_MAHIRU.bat`, lalu cek dengan `mahiru status`.

> Jangan start `wa_bridge/server.js` atau `laptop_agent/agent_server.py` manual kalau backend sudah jalan — port dan VRAM bisa bentrok.

### 4. Konfigurasi awal (lewat dashboard)

1. Buka http://localhost:8000.
2. **Settings** → isi nomor WhatsApp owner, API key Groq (untuk STT), webhook Discord (opsional).
3. **WhatsApp** → pairing, scan QR dari HP (WhatsApp → Perangkat Tertaut).
4. Setelah tersambung, chat ke nomor yang di-link (mode "Pesan ke diri sendiri").

### 5. Suara (opsional, butuh GPU)

Tanpa model suara, Mahiru tetap bisa bicara memakai Edge-TTS. Untuk suara hasil cloning:

1. Siapkan `rmvpe.pt`, model RVC (`.pth`) + index, dan prompt audio.
2. Taruh di `mahiru_model/` dan `RVC-beta/assets/weights/` sesuai path di `docs/VOICE_STACK.md`.
3. Install dependency RVC/OmniVoice (lihat repo masing-masing; butuh PyTorch + CUDA).
4. Jalankan agent: `python laptop_agent/agent_server.py`.

### 6. Akses dari HP

Pilih salah satu:

- **Satu Wi-Fi**: buka `http://<IP-laptop>:8000` dari browser HP.
- **Tailscale (disarankan)**: install Tailscale di laptop dan HP, login akun yang sama, lalu buka `http://<tailscale-ip-laptop>:8000`.
- **Funnel publik (opsional)**: `tailscale funnel 8000`. Hati-hati: backend belum punya login, jadi siapa pun yang punya URL bisa mengakses dashboard.

### 7. Aplikasi Android

**Pakai APK yang sudah ada:** install `apk/MahiruAssistant.apk` dan/atau `apk/Mahiru_TaskFlow_Native.apk`.

**Build sendiri:**

```bash
cd android/TaskFlowApp      # atau MahiruAssistantApp
./gradlew assembleDebug
```

Setelah install, buka menu **Ganti IP Server** dan isi alamat server milikmu, misalnya `http://192.168.1.10:8000` atau `http://100.x.y.z:8000`.

> APK bawaan repo memakai alamat default milik author. Wajib diganti ke alamat server kamu sendiri.

---

## Port

| Port | Service |
|---|---|
| 8000 | Backend + dashboard |
| 8001 | WhatsApp bridge |
| 8002 | Laptop agent (GPU voice + remote control) |
| 20128 | Gateway LLM (opsional, OpenAI-compatible) |

---

## Troubleshooting

| Masalah | Solusi |
|---|---|
| `mahiru` tidak dikenali | Tambahkan folder script ke PATH, atau jalankan `START_MAHIRU.bat` |
| Port sudah dipakai | Hentikan proses lama dulu (jangan start dua kali) |
| WhatsApp `connected:false` | Pairing ulang lewat dashboard |
| Bot tidak membalas | Nomor pengirim bukan owner, atau pesan kosong |
| Suara robot | Laptop agent mati → otomatis fallback Edge-TTS |
| APK tidak connect | Ganti IP server di app; pastikan HP satu jaringan / Tailscale aktif |
| Kamera/layar gagal | Pastikan ffmpeg ada di PATH dan tidak dipakai proses lain |

---

## Dokumentasi

- `docs/RINGKASAN_MAHIRU.md` — ringkasan produk & pipeline
- `docs/ARSITEKTUR.md` — komponen, port, alur data
- `docs/TASKFLOW_APP.md` — cara kerja app Android Task Flow
- `docs/VOICE_STACK.md` — RVC / OmniVoice / GPT-SoVITS
- `docs/SETUP_RUN.md` — setup detail & troubleshooting
- `docs/FILE_MAP.md` — peta file source & model

---

## Catatan legal

- Suara target adalah karakter anime (CV: Manaka Iwami). Model suara dibuat untuk pemakaian **pribadi/non-komersial**.
- Jangan publikasikan sebagai suara resmi karakter atau untuk komersialisasi tanpa izin.
- WhatsApp automation memakai Baileys (tidak resmi). Gunakan di akun sendiri dan dengan risiko sendiri.
