# Voice Stack — RVC, OmniVoice, GPT-SoVITS

## Rantai suara yang dipakai

```
Teks
 └─► laptop_agent (port 8002) /api/rvc_voice
       ├─ 1. OmniVoice (k2-fsa) zero-shot clone, auto-detect JP/ID
       │      prompt: mahiru_model/mahiru_prompt_6s.wav
       │      output 24 kHz, mastering MP3
       └─ 2. Fallback: Edge-TTS + RVC
              voice: id-ID-GadisNeural (+16Hz, +2%) / ja-JP-NanamiNeural (+8Hz, 0%)
              RVC: rmvpe+, pitch_lvl 0 (JP) / 1 (ID),
                   consonant_breath_protection 0.0–0.33
 └─► Kalau laptop/agent mati: backend memakai Edge-TTS langsung (tanpa RVC)
```

## File yang dibaca `laptop_agent/agent_server.py`

`MODEL_DIR` = `mahiru_model/` di root project.

| Prioritas | Model RVC | Index | Perkiraan ukuran |
|---|---|---|---|
| 1 | `RVC-beta/assets/weights/mahiru_21682.pth` | `mahiru_model/shiina_mahiru_master_1440p_7ep.index` | 55 MB + 495 MB |
| 2 | `mahiru_model/shiina-mahiru-voice-model_200e_5200s.pth` | `mahiru_model/shiina-mahiru-voice-model.index` | 55 MB + 123 MB |
| 3 | `mahiru_model/kuma_extracted/Mahiru Shiina/MahiruShiina_e300_s900.pth` | index tambahan | — |

Pitch extractor: `mahiru_model/rmvpe.pt` (sekitar 181 MB).

Prompt utama: `mahiru_model/mahiru_prompt_6s.wav`. Prompt emosi tambahan: `prompt_baka.wav`, `prompt_cheerful.wav`, `prompt_crying.wav`, `prompt_gentle*.pt` (kalau ada).

**Model tidak disertakan di repo** karena ukurannya besar dan berasal dari dataset pribadi. Kalau file tidak ada, agent otomatis jatuh ke Edge-TTS.

## Setup singkat

1. Install dependency RVC + OmniVoice (butuh PyTorch + CUDA; lihat repo masing-masing).
2. Taruh `rmvpe.pt`, model `.pth`, index, dan prompt audio di path di atas.
3. Jalankan `python laptop_agent/agent_server.py` (biasanya otomatis oleh backend).
4. Cek `GET http://localhost:8002/status` — field model/voice harus terisi.

Kalau GPU mati atau model gagal dimuat, backend tetap bisa menjawab dengan Edge-TTS. Kualitas suara turun, tapi Mahiru tidak diam.

## GPT-SoVITS — status jujur

- Checkpoint v2 ada di mesin pengembang (`GPT_weights_v2/`, `SoVITS_weights_v2/`), tapi **tidak dipakai**.
- GPT-SoVITS hanya mendukung zh/en/ja/yue/ko — tidak ada bahasa Indonesia.
- Di `agent_server.py`, `gpt_sovits_ready` masih `False`.
- Baru berguna kalau suatu saat hanya butuh line Jepang murni.

## Kenapa OmniVoice + RVC

- OmniVoice memberi warna suara zero-shot dari prompt 6 detik.
- RVC memperbaiki timbre agar lebih dekat ke karakter, bukan sekadar pitch shift.
- Edge-TTS dipertahankan sebagai jaring pengaman.

## Catatan legal

Suara target adalah karakter anime (CV: Manaka Iwami). Model dibuat untuk pemakaian pribadi/non-komersial. Jangan publikasikan sebagai suara resmi karakter atau untuk komersialisasi tanpa izin.
