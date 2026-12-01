# Mahiru AI Assistant

Asisten pribadi **local-first** dengan voice cloning anime (**OmniVoice + RVC**), terintegrasi ke **WhatsApp** (Baileys), **dashboard web** (Tasks, Studio & CCTV, Chat, Voice Call), dan **aplikasi Android** (WebView & Native offline-first). Semua data (tugas, riwayat chat, kontak, sesi WhatsApp) tersimpan lokal di mesin sendiri dan dapat diakses dari HP lewat jaringan privat **Tailscale** tanpa port forwarding.

> Project ini dirancang untuk pemakaian pribadi/workstation lokal. Pengaturan sensitif (`auth_phone`, API key Groq, LLM gateway, webhook Discord) diatur melalui dashboard dan disimpan lokal di SQLite — tidak di-hardcode di repositori.

---

## Arsitektur Sistem

![Mahiru System Architecture](docs/architecture.png)

### Ringkasan Layanan & Port

| Port | Komponen | File Utama | Peran |
|---|---|---|---|
| `8000` | Backend + Web UI | `backend/main.py`, `frontend/index.html` | FastAPI REST API, webhook WA, fast-path router, adaptive `reminder_worker()`, static UI, supervisi port `8001` & `8002` |
| `8001` | WhatsApp Bridge | `wa_bridge/server.js` | Node.js + Baileys: pairing QR, kirim teks/gambar/dokumen/VN OGG, forward pesan masuk owner ke `:8000` |
| `8002` | Laptop GPU Agent | `laptop_agent/agent_server.py` | Agent GPU CUDA (RTX 3050): sintesis suara OmniVoice -> RVC, DirectShow kamera CCTV + audio VU, stream layar, remote input Win32 |
| `20128` | LLM Gateway *(opsional)* | Eksternal (OpenAI-compatible) | Percakapan bebas, ekstraksi aksi terstruktur, dan delegasi tugas coding/analisis ke Hermes CLI (`hermes_live_worker.py`) |

---

## Alur Eksekusi & Data (Flowchart)

![Mahiru Execution and Data Flowcharts](docs/flowchart.png)

1. **Pesan & Intent Routing (Flow A)**: Input dari WhatsApp, `/api/chat`, atau Voice Call (transkripsi Groq Whisper STT) terlebih dahulu melewati gerbang otorisasi `auth_phone` (untuk WhatsApp), lalu masuk ke `fast_intent_detection()` dan `backend/task_intent.py` dengan urutan prioritas ketat (`delete -> question/list -> complete -> update -> list -> add`). Perintah yang cocok langsung dieksekusi dengan **0 token LLM**; percakapan bebas atau tugas kompleks diteruskan ke LLM Gateway (`:20128`) yang juga dapat mendelegasikan pekerjaan ke Hermes CLI (`delegate_hermes`).
2. **Voice Synthesis Cascade & Call Guard (Flow B)**: Jika GPU Agent (`:8002`) aktif, suara dibangkitkan memakai **OmniVoice** (zero-shot 24 kHz dari prompt 6 detik) dengan fallback otomatis ke **Edge-TTS + RVC (`rmvpe+`)**. Jika agent mati, backend langsung memakai **Edge-TTS** agar balasan tetap bersuara. Di sisi browser, `Voice Call` menggunakan `voiceCallEpoch` + `AbortController` dan mengecek ulang epoch setelah setiap `await` sehingga menutup panggilan langsung menghentikan fetch, rekaman mikrofon, dan timer secara tuntas.
3. **Adaptive Reminder & Offline Android Sync (Flow C)**: `reminder_worker()` memantau tenggat di `mahiru.db` dan menaikkan frekuensi pengingat saat deadline makin dekat atau terlewat, lalu mengirim notifikasi ke WhatsApp (`:8001`) dan Discord webhook. Pada Android, `Mahiru_TaskFlow_Native.apk` menyimpan data secara offline-first di SQLite lokal, melakukan sinkronisasi 2 arah (`push mutasi -> pull GET /api/tasks`), dan menjadwalkan alarm presisi lewat `AlarmManager`.

---

## Fitur Utama

- **Dashboard Web (`frontend/index.html`)**:
  - Terdiri dari 2 destinasi utama (`Tugas` dan `Studio & CCTV`, dengan panel `Chat` terintegrasi di dalam tab Studio) serta modal `Voice Call`.
  - Mendukung 2 tema hangat (**Warm Oat** terang dan **Roasted Dusk** gelap) dengan palet matte dan kontras tinggi.
- **Task & Pengingat Adaptif**: CRUD tugas, prioritas `P1`–`P4`, kategori tema, parser tanggal/jam natural Bahasa Indonesia (`besok`, `jumat`, `jam 9`, `tanggal 5`), pengingat bertahap otomatis, dan tombol kirim pengingat instan.
- **Chat, Voice Note & Voice Call**: Balasan teks + voice note OGG di WhatsApp, mode panggilan suara langsung di dashboard dengan deteksi suara (VAD) dan pemutusan sesi bersih saat hangup.
- **WhatsApp Bridge (Baileys)**: Pairing QR lewat dashboard, manajemen kontak, kirim file/dokumen/gambar/VN, serta allowlist ketat agar hanya merespons nomor owner.
- **Remote Laptop & Pengawasan**: Kamera CCTV (snapshot, live MJPEG, rekam MP4, push-to-talk ke speaker laptop, VU meter audio), live screen stream & rekaman layar, touchpad mouse + remote keyboard Win32, dan sinkronisasi clipboard laptop-HP.
- **Aplikasi Android**:
  - `apk/MahiruAssistant.apk` (`android/MahiruAssistantApp`) — WebView wrapper ke dashboard dengan izin mikrofon dan bridge `Android.syncReminders`.
  - `apk/Mahiru_TaskFlow_Native.apk` (`android/TaskFlowApp`) — Aplikasi manajemen tugas native Kotlin (offline-first SQLite, sinkron 2 arah, alarm exact & layar popup).
- **Daftar perintah lengkap** (tugas, laptop, media, WhatsApp, endpoint API): lihat [`docs/COMMANDS.md`](docs/COMMANDS.md).

---

## Struktur Repositori

```text
backend/
  main.py                       # FastAPI server (:8000), webhook WA, reminder worker, supervisi proses
  task_intent.py                # Klasifikasi intent tugas deterministik (tanpa side-effect DB/server)
  clipboard_manager.py          # Manajemen & sinkronisasi clipboard teks/gambar
  wa_media_memory.py            # Memori konteks media WhatsApp
  catholic_verse_dispatcher.py  # Dispatcher bacaan/ayat harian terjadwal
  hermes_live_worker.py         # Worker delegasi tugas asinkron ke Hermes CLI
  requirements.txt
frontend/
  index.html                    # Dashboard web single-file (Tugas, Studio & CCTV, Chat, Voice Call)
  assets/                       # Avatar, ekspresi karakter, aset statis UI
wa_bridge/
  server.js                     # WhatsApp bridge (Node.js + Express + @whiskeysockets/baileys)
  package.json
laptop_agent/
  agent_server.py               # GPU Agent (:8002): OmniVoice + RVC, DirectShow CCTV, Screen & Win32 Input
android/
  MahiruAssistantApp/           # Kotlin WebView wrapper
  TaskFlowApp/                  # Kotlin native offline-first task & alarm manager
apk/
  MahiruAssistant.apk
  Mahiru_TaskFlow_Native.apk
docs/
  architecture.png              # Diagram arsitektur sistem
  flowchart.png                 # Diagram alur pesan, suara, call guard & sync
  COMMANDS.md                   # Inventaris lengkap perintah & endpoint API
  VOICE_STACK.md                # Detail arsitektur OmniVoice, RVC, GPT-SoVITS & path model
tests/
  test_task_intent.py           # Unit test klasifikasi intent tugas (33 kasus)
```

> Bobot model suara (~1 GB) **tidak** disertakan di repositori. Lihat [`docs/VOICE_STACK.md`](docs/VOICE_STACK.md) untuk struktur folder dan pengaturan suara.

---

## Setup & Menjalankan

### 1. Prasyarat

| Kebutuhan | Versi / Catatan |
|---|---|
| Python | 3.10–3.11 (disarankan untuk backend & kompatibilitas stack audio) |
| Node.js | 18+ (untuk `wa_bridge`) |
| ffmpeg | Terbaru di `PATH` (streaming kamera/layar & konversi audio OGG/MP3) |
| GPU NVIDIA + CUDA | Opsional — untuk voice cloning lokal **OmniVoice + RVC** di `:8002` |
| Android Studio | Opsional — hanya jika ingin kompilasi APK sendiri |

Install `ffmpeg` di Windows:

```powershell
winget install Gyan.FFmpeg
```

### 2. Clone & Instalasi Dependensi

```bash
git clone https://github.com/royaldinan/mahiru-assistant.git
cd mahiru-assistant

python -m venv .venv
# Windows:
.venv\Scripts\activate
# Linux / macOS:
source .venv/bin/activate

pip install -r backend/requirements.txt

cd wa_bridge
npm install
cd ..
```

### 3. Menjalankan Server

```bash
python backend/main.py --no-browser
```

Backend berjalan di **http://localhost:8000** dan fungsi `ensure_services_running()` otomatis menyalakan WhatsApp bridge (`8001`) serta laptop agent (`8002`) bila port-nya belum terpakai.

Di Windows tersedia juga `START_MAHIRU.bat`, `STOP_MAHIRU.bat`, serta CLI `mahiru start|stop|restart|status|ts`.

> Jangan jalankan `wa_bridge/server.js` atau `laptop_agent/agent_server.py` secara manual saat backend `:8000` sudah hidup — proses ganda akan bentrok pada port dan VRAM GPU.

### 4. Konfigurasi Awal Lewat Dashboard

1. Buka `http://localhost:8000`.
2. Masuk ke **Settings**: isi nomor WhatsApp owner (`auth_phone`), API key Groq (untuk STT voice note/call), URL LLM gateway, dan webhook Discord (opsional).
3. Masuk ke panel **WhatsApp**, mulai pairing, lalu scan QR dari HP (*WhatsApp -> Perangkat Tertaut*).
4. Chat ke nomor bot yang tertaut (atau mode self-chat bila menautkan akun sendiri).

### 5. Setup Voice Cloning (Opsional, GPU)

Tanpa model suara lokal, Mahiru tetap berbicara menggunakan **Edge-TTS**. Untuk mengaktifkan suara karakter:

1. Siapkan environment GPU + dependensi RVC / OmniVoice sesuai [`docs/VOICE_STACK.md`](docs/VOICE_STACK.md).
2. Letakkan `rmvpe.pt`, model `.pth`, file `.index`, dan prompt audio (`mahiru_prompt_6s.wav`) di `mahiru_model/` dan `RVC-beta/assets/weights/`.
3. Pastikan `GET http://localhost:8002/status` melaporkan `omnivoice_ready: true`.

### 6. Akses dari HP & Aplikasi Android

- **Satu Wi-Fi**: buka `http://<IP-laptop>:8000` di browser HP.
- **Tailscale (disarankan)**: pasang Tailscale di laptop dan HP pada akun yang sama, lalu akses `http://<tailscale-ip-laptop>:8000`.

Untuk aplikasi Android, install `apk/MahiruAssistant.apk` dan/atau `apk/Mahiru_TaskFlow_Native.apk`, atau build sendiri:

```bash
cd android/TaskFlowApp   # atau android/MahiruAssistantApp
./gradlew assembleDebug
```

> **Penting:** APK bawaan repositori memakai URL server default milik pengembang. Setelah instalasi, buka menu **Ganti IP Server** di aplikasi dan ubah ke alamat server milikmu sendiri (misalnya `http://100.x.y.z:8000` atau `http://192.168.1.10:8000`).

---

## Pengujian

Unit test router intent tugas dapat dijalankan langsung tanpa menjalankan server:

```bash
python tests/test_task_intent.py
```

---

## Troubleshooting

| Gejala | Penyebab Umum & Solusi |
|---|---|
| `Port already in use` / tab browser menampilkan app lain | Ada proses lain di port `8000`/`8001`/`8002`; hentikan proses lama atau pindahkan port aplikasi lain, lalu jalankan ulang Mahiru lewat satu entry point (`mahiru start` / `backend/main.py`) |
| WhatsApp `connected: false` | Sesi Baileys terputus/logout; buka Settings -> WhatsApp di dashboard lalu scan QR ulang |
| Bot WhatsApp diam tidak membalas | Pengirim bukan nomor `auth_phone` di Settings, atau pesan kosong (history sync) |
| Suara terdengar standar / bukan RVC | Laptop agent `:8002` belum siap atau model suara belum terpasang -> otomatis fallback ke Edge-TTS |
| APK tidak tersambung ke laptop | Ubah IP server di menu pengaturan APK ke IP Tailscale/LAN aktif, pastikan perangkat berada di jaringan/tailnet yang sama |
| Kamera atau stream layar gagal | Pastikan `ffmpeg` ada di `PATH` dan kamera tidak sedang dikunci aplikasi lain |

---

## Dokumentasi Terkait

- [`docs/COMMANDS.md`](docs/COMMANDS.md) — daftar lengkap perintah teks, kontrol laptop, endpoint REST, dan route download
- [`docs/VOICE_STACK.md`](docs/VOICE_STACK.md) — detail arsitektur OmniVoice, RVC, Edge-TTS, status GPT-SoVITS, dan path model
- [`docs/architecture.png`](docs/architecture.png) — diagram arsitektur komponen & port
- [`docs/flowchart.png`](docs/flowchart.png) — diagram alur routing pesan, sintesis suara, guard panggilan, dan sinkronisasi Android

---

## Catatan Legal

- Target suara menggunakan karakter anime (CV: Manaka Iwami) dan disiapkan khusus untuk pemakaian **pribadi / non-komersial**. Jangan mempublikasikan hasil sintesis sebagai suara resmi karakter atau menggunakannya untuk tujuan komersial tanpa izin.
- Integrasi WhatsApp menggunakan Baileys (klien tidak resmi); gunakan pada akun sendiri dengan risiko sendiri.
