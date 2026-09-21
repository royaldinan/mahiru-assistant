import os
import sys
import time
import tempfile
import subprocess
import re

GPT_SOVITS_DIR = "C:/Users/User/Documents/Projects/To do list and reminder/new app(mahiru)/GPT-SoVITS"
if GPT_SOVITS_DIR not in sys.path:
    sys.path.insert(0, GPT_SOVITS_DIR)
gsv_sub = os.path.join(GPT_SOVITS_DIR, "GPT_SoVITS")
if gsv_sub not in sys.path:
    sys.path.insert(0, gsv_sub)

tts_instance = None
REF_AUDIO = os.path.join(GPT_SOVITS_DIR, "output", "mahiru_slices", "mahiru_raw_clips.wav_0000169280_0000275200.wav")
PROMPT_TEXT = "ちとせさんのリクエストでオムライスです。"
PROMPT_LANG = "ja"

def get_tts():
    global tts_instance
    if tts_instance is None:
        try:
            from GPT_SoVITS.TTS_infer_pack.TTS import TTS, TTS_Config
            config_path = os.path.join(GPT_SOVITS_DIR, "GPT_SoVITS", "configs", "tts_infer.yaml")
            cfg = TTS_Config(config_path)
            tts_instance = TTS(cfg)
            print("🌸 [GPT-SoVITS] Model Mahiru Shiina v2 berhasil dimuat ke GPU RTX 3050!")
        except Exception as e:
            print("⚠️ [GPT-SoVITS] Gagal memuat model:", e)
            tts_instance = None
    return tts_instance

def synthesize_voice(text: str, out_mp3: str) -> bool:
    tts = get_tts()
    if tts is None:
        return False
    
    # Deteksi apakah mengandung teks Jepang (Kanji, Hiragana, Katakana)
    has_japanese = bool(re.search(r'[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff]', text))
    
    if has_japanese:
        text_lang = "all_ja"
        synth_text = text
    else:
        # Teks Indonesia / Romaji -> gunakan mode Japanese phonetic
        text_lang = "all_ja"
        synth_text = text
        
    req = {
        "text": synth_text,
        "text_lang": text_lang,
        "ref_audio_path": REF_AUDIO,
        "prompt_text": PROMPT_TEXT,
        "prompt_lang": PROMPT_LANG,
        "top_k": 15,
        "top_p": 1.0,
        "temperature": 1.0,
        "speed_factor": 1.0
    }
    
    try:
        import soundfile as sf
        temp_wav = out_mp3 + ".wav"
        gen = tts.run(req)
        sr, audio_data = next(gen)
        sf.write(temp_wav, audio_data, sr)
        
        # Convert ke MP3 via ffmpeg
        subprocess.run(
            ["ffmpeg", "-y", "-i", temp_wav, "-c:a", "libmp3lame", "-q:a", "2", out_mp3],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=True
        )
        if os.path.exists(temp_wav):
            try:
                os.remove(temp_wav)
            except Exception:
                pass
        return os.path.exists(out_mp3) and os.path.getsize(out_mp3) > 1000
    except Exception as e:
        print("⚠️ [GPT-SoVITS] Error saat sintesis suara:", e)
        return False

if __name__ == "__main__":
    t0 = time.time()
    res = synthesize_voice("おかえりなさい、フェルディナンドくん！今日も一日お疲れ様でした。", "test_engine.mp3")
    print(f"Engine test result: {res} in {time.time()-t0:.2f}s")
