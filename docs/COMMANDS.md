# Daftar Fitur & Perintah Mahiru

Dicek langsung dari `backend/main.py`, `laptop_agent/agent_server.py`, dan route dashboard (1 Des 2026).

## Cara Mahiru membaca pesan

1. **Fast-path** — regex di `fast_intent_detection()` menangani perintah yang jelas (tugas, laptop, media, WhatsApp). Ini yang membuat balasan instan.
2. **LLM** — kalau tidak ada pola yang cocok, pesan diteruskan ke model bahasa. LLM boleh memilih aksi terstruktur (termasuk `delegate_hermes`).

Konsekuensinya: perintah tugas sebaiknya eksplisit. Pertanyaan seperti "aku ada tugas apa aja?" sekarang masuk **daftar tugas**, bukan bikin tugas baru.

---

## 1. Tugas & pengingat

| Mau apa | Contoh kalimat | Aksi |
|---|---|---|
| Lihat daftar | `cek tugas`, `daftar tugas`, `tugas apa aja`, `tugasku apa aja`, `deadline terdekat kapan`, `berapa lama lagi deadline` | `list_tasks` |
| Tambah tugas | `tambah tugas laporan fisika deadline besok jam 9` | `add_task` |
| Tambah (variasi) | `catat tugas: beli kado ulang tahun`, `bikin tugas baru: presentasi kampus jumat`, `ingetin aku tugas bayar kos tanggal 5`, `ada tugas baru: revisi proposal skripsi` | `add_task` |
| Tandai selesai | `tugas laporan fisika udah selesai`, `tandai selesai tugas presentasi`, `selesaikan tugas bayar kos` | `complete_task` |
| Ubah tugas | `ubah deadline laporan fisika jadi jumat`, `ganti prioritas tugas presentasi jadi P4` | `update_task` |
| Hapus tugas | `hapus tugas laporan fisika` | `delete_task` |

Yang otomatis diekstrak saat menambah tugas:

- **Deadline**: `hari ini`, `besok`, `lusa`, nama hari (`senin`–`minggu`), `jam 9`, `pukul 20:30`, `tanggal 5`.
- **Prioritas**: `p1`/`santai`, `p2`/`sedang`, `p3`/`penting`, `p4`/`darurat`/`urgent`.
- **Tema**: `kuliah` (default), `kerja`/`kantor`, `pribadi`.

Pengingat berjalan otomatis: makin dekat deadline, makin sering diingatkan. Bisa juga lewat dashboard (`Ingatkan sekarang`).

---

## 2. WhatsApp

| Mau apa | Contoh kalimat |
|---|---|
| Kirim pesan ke kontak | `kirim wa ke Budi: besok meeting jam 10` |
| Kirim pesan + voice note | `kirim wa dan vn ke Budi: jangan lupa bawa laporan` |
| Simpan kontak | `simpan nomor Budi 08123456789` |
| Kirim file | `kirim file laporan.pdf ke Budi` |
| Kirim screenshot / foto CCTV | `kirim screenshot ke Budi`, `kirim foto cctv` |

Catatan:

- Bridge WhatsApp memakai Baileys dan **hanya melayani nomor owner**.
- Pairing lewat dashboard: **WhatsApp → Pairing → scan QR**.
- Kalau sesi logout, `connected:false`; pairing ulang.

---

## 3. Laptop (dari WhatsApp atau dashboard)

### Daya & layar

| Perintah | Contoh |
|---|---|
| Kunci | `lock laptop`, `kunci layar` |
| Buka kunci | `unlock laptop` |
| Sleep | `sleep laptop`, `tidurin laptop` |
| Matikan | `matikan laptop`, `shutdown` |
| Batal matikan | `batal matiin`, `cancel shutdown` |
| Restart | `restart laptop` |
| Layar mati (server tetap hidup) | `gelapkan layar`, `matikan layar` |
| Layar hidup | `nyalakan layar` |

### Aplikasi, tab, jendela

| Perintah | Contoh |
|---|---|
| Buka aplikasi | `buka vscode`, `buka word`, `buka spotify` |
| Buka browser/web | `buka chrome`, `buka web https://example.com` |
| Tutup tab aktif | `tutup tab` |
| Navigasi tab | `next tab`, `prev tab` |
| Ganti jendela | `alt tab`, `pindah ke canva`, `fokus vscode` |
| Fullscreen | `fullscreen`, `full screen video`, `tekan esc` |
| Tutup aplikasi | `tutup chrome`, `tutup aplikasi` |
| Tutup jendela aktif | `tutup jendela`, `alt f4` |
| Slide PowerPoint | `next slide`, `prev slide`, `start ppt` |
| Canva presentasi | `canva full screen` |

### Media

| Perintah | Contoh |
|---|---|
| Putar lagu / YouTube | `putar lagu <judul>`, `putar youtube <judul>` |
| Spotify | `setel spotify <judul>` |
| Kontrol | `play lagu`, `pause lagu`, `next lagu`, `prev lagu` |
| Volume | `volume up`, `volume down`, `mute laptop` |
| Antrean | `antriin lagu <judul>`, `lihat antrean`, `cek queue` |
| Playlist | `bikin playlist <nama> isinya <lagu A> dan <lagu B>`, `putar playlist <nama>`, `lihat playlist` |

### Kamera, layar, dokumen

| Perintah | Contoh |
|---|---|
| Foto kamera laptop | `cctv`, `kamera laptop`, `lihat kamar` |
| Screenshot | `screenshot`, `lagi buka apa` |
| Status laptop | `status laptop`, `baterai berapa` |
| Bikin Word | `bikin dokumen word tentang <topik>` |
| Bikin essay/makalah | `buat essay tentang <topik>` |
| Bikin + kirim | `bikin laporan tentang <topik> dan kirim ke Budi` |

Live view kamera/layar, rekam, dan talk (PTT) ada di dashboard, bukan lewat teks WhatsApp.

### Cari perangkat

| Perintah | Efek |
|---|---|
| `bunyiin laptop`, `cari laptop` | Laptop berbunyi keras |
| `stop alarm` | Hentikan dering laptop |
| `bunyiin hp`, `cari hp` | Kirim sinyal alarm ke HP (butuh app/agent HP) |

### Delegasi ke Hermes

Kalau butuh pekerjaan coding/analisis yang lebih panjang, minta lewat LLM:

```
hermes, bikin script python untuk rename file di folder Downloads
```

LLM memilih aksi `delegate_hermes`, menjalankan Hermes CLI di laptop, lalu hasil/file-nya dikirim ke WhatsApp. Progres bisa ditanya: `mana file nya?`.

---

## 4. Dashboard web

Buka `http://localhost:8000` (atau `http://<IP-laptop>:8000` dari HP).

| Panel | Fungsi |
|---|---|
| Chat | Chat teks/voice dengan Mahiru |
| Daftar Komitmen & Tugas | CRUD tugas, prioritas, deadline, "Ingatkan sekarang" |
| Kamera (CCTV) | Snapshot, live stream, rekam, talk |
| Layar | Live desktop, rekam, unduh screenshot |
| Remote | Mouse, keyboard, daftar jendela |
| Clipboard | Ambil/kirim teks & gambar, kirim ke WhatsApp |
| Audio & Status Laptop | Baterai, CPU, volume, kontrol media |
| Settings | Nomor owner, Groq API key, Discord webhook, Fonnte |
| WhatsApp | Status bridge, pairing QR, logout |
| Download | APK Mahiru Assistant, Task Flow, FinSmart, Catholic Bible |

Endpoint penting:

- `GET /api/tasks`, `POST /api/tasks`, `PUT/DELETE /api/tasks/{id}`, `POST /api/tasks/{id}/remind_now`
- `GET /api/mahiru/status`, `POST /api/mahiru/interact`
- `POST /api/chat`, `POST /api/voice_call`, `GET /api/chat/history`
- `GET /api/laptop/status`, `POST /api/laptop/action`, `GET /api/laptop/windows`
- `POST /api/clipboard/text`, `POST /api/clipboard/image`, `POST /api/clipboard/send-to-wa`
- `GET /api/wa_bridge/status`, `POST /api/wa_bridge/pair`, `POST /api/wa_bridge/logout`

---

## 5. Laptop agent (port 8002)

Biasanya dipanggil backend, bukan langsung dari browser.

| Endpoint | Fungsi |
|---|---|
| `GET /status` | Status agent, GPU, model suara |
| `POST /action` | Aksi laptop (lock, sleep, shutdown, dll) |
| `POST /api/rvc_voice` | Sintesis suara (OmniVoice → RVC, fallback Edge-TTS) |
| `GET /api/camera/snapshot`, `/api/camera/stream` | Kamera |
| `POST /api/camera/talk` | Talk ke speaker laptop |
| `GET /api/screen/stream`, `/api/screen/screenshot/download` | Layar |
| `POST /api/mouse/move`, `/api/mouse/click`, `/api/mouse/scroll` | Mouse |
| `POST /api/keyboard/type`, `/api/keyboard/key` | Keyboard |

Detail voice stack: `docs/VOICE_STACK.md`. Model suara tidak disertakan di repo (ukurannya besar).

---

## 6. Aplikasi Android

| App | Fungsi |
|---|---|
| `MahiruAssistant.apk` | WebView ke dashboard + izin mikrofon |
| `Mahiru_TaskFlow_Native.apk` | Task manager native, offline-first, sinkron dua arah, alarm exact |
| `FinSmart.apk` | Aplikasi keuangan (unduhan terpisah) |
| `CatholicBible.apk` | Alkitab Katolik (unduhan terpisah) |

Download dari dashboard atau:

- `GET /download/mahiru` / `/download/apk`
- `GET /download/taskflow`
- `GET /download/finsmart`
- `GET /download/alkitab`

Build sendiri:

```bash
cd android/TaskFlowApp
./gradlew assembleDebug
```

---

## 7. Batasan yang perlu diketahui

- WhatsApp hanya membalas nomor owner.
- Dashboard **belum punya login**; jangan buka ke internet publik. Pakai Tailscale atau satu Wi-Fi.
- Aksi laptop hanya jalan kalau laptop nyala dan backend/agent hidup.
- Suara cloning butuh GPU NVIDIA + model RVC/OmniVoice; tanpa itu fallback Edge-TTS.
- WhatsApp automation memakai Baileys (tidak resmi), risiko ban ada di akun sendiri.
