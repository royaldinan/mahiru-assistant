import os
import sys

# UTF-8 stdout/stderr: pythonw.exe tanpa console pakai cp1252 dan crash
# di print emoji pertama (UnicodeEncodeError). Reconfigure di sini sebelum
# print apa pun supaya autostart via backend tidak mati diam-diam.
try:
    if sys.stdout is not None:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if sys.stderr is not None:
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

# Redirect stdout/stderr if running via pythonw.exe without a console
LOG_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "agent.log")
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
import re
import threading
import subprocess
import urllib.parse
import urllib.request
import json
import asyncio
import tempfile
import webbrowser
import ctypes
from typing import Optional
from PIL import ImageGrab
import psutil
from fastapi import FastAPI, Request, HTTPException, WebSocket
from fastapi.responses import FileResponse, RedirectResponse, JSONResponse, StreamingResponse
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
PROJECT_DIR = os.path.dirname(BASE_DIR)
MODEL_DIR = os.path.join(PROJECT_DIR, "mahiru_model")
RMVPE_PATH = os.path.join(MODEL_DIR, "rmvpe.pt")

# Master Model 21682 Steps (Sztef/Mahiru) & Master Index 495MB (1440p 60fps Raw + 7 Ep Dataset)
MODEL_21K_PATH = os.path.join(PROJECT_DIR, "RVC-beta", "assets", "weights", "mahiru_21682.pth")
INDEX_MASTER_PATH = os.path.join(MODEL_DIR, "shiina_mahiru_master_1440p_7ep.index")

MODEL_5200_PATH = os.path.join(MODEL_DIR, "shiina-mahiru-voice-model_200e_5200s.pth")
INDEX_5200_PATH = os.path.join(MODEL_DIR, "shiina-mahiru-voice-model.index")

if os.path.exists(MODEL_21K_PATH):
    MODEL_PATH = MODEL_21K_PATH
elif os.path.exists(MODEL_5200_PATH):
    MODEL_PATH = MODEL_5200_PATH
else:
    MODEL_PATH = os.path.join(MODEL_DIR, "kuma_extracted", "Mahiru Shiina", "MahiruShiina_e300_s900.pth")

if os.path.exists(INDEX_MASTER_PATH):
    INDEX_PATH = INDEX_MASTER_PATH
elif os.path.exists(INDEX_5200_PATH):
    INDEX_PATH = INDEX_5200_PATH
else:
    INDEX_PATH = os.path.join(MODEL_DIR, "kuma_extracted", "Mahiru Shiina", "added_IVF26_Flat_nprobe_1_MahiruShiina_v2.index")

# Win32 Virtual Key Codes & Helpers
user32 = ctypes.windll.user32
kernel32 = ctypes.windll.kernel32
KEYEVENTF_KEYUP = 0x0002

# Process-kill helper: PID-scoped ONLY. Blanket "taskkill /IM ffmpeg.exe"
# is FORBIDDEN anywhere here — ffmpeg.exe is shared by the desktop screen
# stream (gdigrab), screen recorder, camera stream and mic monitor, so a
# blanket kill murders the live desktop in the browser (freeze).
def _kill_pid(pid: int):
    try:
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)], capture_output=True, timeout=2)
    except Exception:
        pass

class CameraManager:
    def __init__(self):
        self.lock = threading.Lock()
        self.active_proc = None

    def stop_stream(self):
        with self.lock:
            if self.active_proc:
                _kill_pid(self.active_proc.pid)
                self.active_proc = None

camera_mgr = CameraManager()

_ringing_active = False
_ringing_thread = None

def add_camera_timestamp(img_bytes: bytes, label: str = "Mahiru CCTV Cam") -> bytes:
    try:
        import io
        from PIL import Image, ImageDraw, ImageFont
        image = Image.open(io.BytesIO(img_bytes))
        ts_str = time.strftime("%Y-%m-%d %H:%M:%S") + f" WIB | {label}"
        try:
            font = ImageFont.truetype("arial.ttf", 15)
        except Exception:
            font = ImageFont.load_default()
            
        draw = ImageDraw.Draw(image)
        bbox = draw.textbbox((0, 0), ts_str, font=font)
        text_w = bbox[2] - bbox[0]
        text_h = bbox[3] - bbox[1]
        
        img_w, img_h = image.size
        pad_x, pad_y = 8, 6
        x2 = img_w - 10
        y2 = img_h - 10
        x1 = x2 - text_w - (pad_x * 2)
        y1 = y2 - text_h - (pad_y * 2)
        
        overlay = Image.new("RGBA", image.size, (0, 0, 0, 0))
        overlay_draw = ImageDraw.Draw(overlay)
        overlay_draw.rounded_rectangle([x1, y1, x2, y2], radius=6, fill=(0, 0, 0, 160))
        
        image = image.convert("RGBA")
        image = Image.alpha_composite(image, overlay)
        draw = ImageDraw.Draw(image)
        draw.text((x1 + pad_x, y1 + pad_y), ts_str, font=font, fill=(255, 255, 255, 255))
        
        out_buf = io.BytesIO()
        image.convert("RGB").save(out_buf, format="JPEG", quality=92)
        return out_buf.getvalue()
    except Exception as e:
        print("[Timestamp Overlay Error]:", e)
        return img_bytes

def capture_camera_frame_bytes(size: str = "640x480") -> Optional[bytes]:
    """Capture a single frame from the laptop webcam using ffmpeg directshow.
    PID-scoped killing only. If the CCTV camera stream is LIVE, do NOT touch
    it — return None immediately so the caller serves the cached snapshot
    instead of murdering the live stream (which froze the picture)."""
    with camera_mgr.lock:
        _p = camera_mgr.active_proc
        _streaming = _p is not None and _p.poll() is None
    if _streaming:
        return None
    camera_mgr.stop_stream()
    time.sleep(0.15)
    cmd = [
        "ffmpeg", "-f", "dshow",
        "-vcodec", "mjpeg",
        "-video_size", size,
        "-framerate", "30",
        "-i", "video=HP Wide Vision HD Camera",
        "-vframes", "1",
        "-f", "image2pipe",
        "-vcodec", "mjpeg",
        "-"
    ]
    proc = None
    try:
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        out, _ = proc.communicate(timeout=4)
        if out and b"\xff\xd8" in out and b"\xff\xd9" in out:
            start = out.find(b"\xff\xd8")
            end = out.find(b"\xff\xd9") + 2
            raw_f = out[start:end]
            return add_camera_timestamp(raw_f)
    except Exception as e:
        print("[Camera Error]:", e)
    finally:
        if proc:
            try:
                subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], capture_output=True, timeout=2)
            except Exception:
                pass
    return None

VK_TAB = 0x09
VK_RETURN = 0x0D
VK_SHIFT = 0x10
VK_CONTROL = 0x11
VK_MENU = 0x12       # Alt
VK_ESCAPE = 0x1B
VK_SPACE = 0x20
VK_PRIOR = 0x21      # Page Up
VK_NEXT = 0x22       # Page Down
VK_LEFT = 0x25       # Left Arrow
VK_UP = 0x26
VK_RIGHT = 0x27      # Right Arrow
VK_DOWN = 0x28
VK_A = 0x41          # A
VK_D = 0x44          # D
VK_F = 0x46          # F
VK_W = 0x57          # W
VK_LWIN = 0x5B       # Win
VK_F4 = 0x73         # F4
VK_F5 = 0x74         # F5 (PPT Slide Show)
VK_F11 = 0x7A        # F11 (Fullscreen)
VK_VOLUME_MUTE = 0xAD
VK_VOLUME_DOWN = 0xAE
VK_VOLUME_UP = 0xAF
VK_MEDIA_NEXT_TRACK = 0xB0
VK_MEDIA_PREV_TRACK = 0xB1
VK_MEDIA_PLAY_PAUSE = 0xB3

alt_tab_is_held = False
alt_tab_cycle_thread = None
alt_tab_stop_event = threading.Event()

def _run_alt_tab_cycle():
    global alt_tab_is_held
    user32.keybd_event(VK_MENU, 0, 0, 0)
    alt_tab_is_held = True
    time.sleep(0.04)
    press_vk(VK_TAB)
    
    # Jeda awal 500ms agar tap biasa tidak langsung lompat 2x
    for _ in range(10):
        if alt_tab_stop_event.is_set():
            break
        time.sleep(0.05)
        
    while not alt_tab_stop_event.is_set():
        press_vk(VK_TAB)
        for _ in range(8): # Langkah tab setiap ~400ms
            if alt_tab_stop_event.is_set():
                break
            time.sleep(0.05)
            
    user32.keybd_event(VK_MENU, 0, KEYEVENTF_KEYUP, 0)
    alt_tab_is_held = False

def press_vk(code: int, times: int = 1):
    for _ in range(times):
        user32.keybd_event(code, 0, 0, 0)
        time.sleep(0.02)
        user32.keybd_event(code, 0, KEYEVENTF_KEYUP, 0)
        time.sleep(0.03)

def press_combination(*keys):
    for k in keys:
        user32.keybd_event(k, 0, 0, 0)
        time.sleep(0.02)
    time.sleep(0.04)
    for k in reversed(keys):
        user32.keybd_event(k, 0, KEYEVENTF_KEYUP, 0)
        time.sleep(0.02)

def activate_window_safely(hwnd: int) -> bool:
    if not hwnd or not user32.IsWindow(hwnd):
        return False
    try:
        cur_thread = kernel32.GetCurrentThreadId()
        target_thread = user32.GetWindowThreadProcessId(hwnd, None)
        user32.AttachThreadInput(cur_thread, target_thread, True)
        if user32.IsIconic(hwnd):
            user32.ShowWindow(hwnd, 9) # SW_RESTORE
        else:
            user32.ShowWindow(hwnd, 5) # SW_SHOW
        user32.BringWindowToTop(hwnd)
        user32.SetForegroundWindow(hwnd)
        user32.AttachThreadInput(cur_thread, target_thread, False)
        return True
    except Exception as e:
        print("[activate_window_safely error]:", e)
        return False

def get_visible_windows_list() -> list[dict]:
    """Mengambil seluruh jendela aktif yang terlihat pada sistem operasi Windows."""
    wins = []
    WNDENUMPROC = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_int, ctypes.c_int)
    def enum_cb(h, l):
        if user32.IsWindowVisible(h):
            length = user32.GetWindowTextLengthW(h)
            if length > 0:
                buff = ctypes.create_unicode_buffer(length + 1)
                user32.GetWindowTextW(h, buff, length + 1)
                cbuff = ctypes.create_unicode_buffer(256)
                user32.GetClassNameW(h, cbuff, 256)
                title = buff.value.strip()
                cname = cbuff.value.strip()
                if title and title not in ("Program Manager", "Windows Input Experience"):
                    wins.append({"hwnd": h, "title": title, "class": cname})
        return True
    user32.EnumWindows(WNDENUMPROC(enum_cb), 0)
    return wins

def find_powerpoint_windows():
    slideshow_hwnd = None
    editor_hwnd = None
    WNDENUMPROC = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_int, ctypes.c_int)
    def enum_cb(h, l):
        nonlocal slideshow_hwnd, editor_hwnd
        if user32.IsWindowVisible(h):
            cbuff = ctypes.create_unicode_buffer(256)
            user32.GetClassNameW(h, cbuff, 256)
            cname = cbuff.value
            buff = ctypes.create_unicode_buffer(512)
            user32.GetWindowTextW(h, buff, 512)
            title = buff.value.lower()
            if cname == "screenClass" or "powerpoint slide show" in title or "peragaan slide powerpoint" in title:
                slideshow_hwnd = h
            elif cname == "PPTFrameClass" or "powerpoint" in title:
                editor_hwnd = h
        return True
    user32.EnumWindows(WNDENUMPROC(enum_cb), 0)
    return slideshow_hwnd, editor_hwnd

def switch_to_tab_or_window(target: str, fullscreen_after: bool = False) -> str:
    raw = target.lower().strip()
    clean = re.sub(r"^(?:pindah|fokus|kembali|balik|ganti|alih(?:kan)?|tampilkan)\s+(?:lagi\s+)?(?:ke\s+)?(?:tab\s+|jendela\s+|window\s+|aplikasi\s+|apk\s+)?", "", raw, flags=re.I).strip()
    clean = re.sub(r"\b(?:tab|jendela|window|halaman|layar|ini|itu|yang|dong|ya|sayang)\b", " ", clean).strip()
    clean = re.sub(r"\s+", " ", clean).strip()
    if not clean:
        clean = raw

    # 1. Standalone Application Matching (Hermes, CMD, Spotify, VSCode, PowerPoint, Word, dll.)
    kw_standalone = {
        "hermes": ["cmd.exe - hermes", "hermes", "cmd.exe"],
        "cmd": ["cmd.exe", "command prompt"],
        "terminal": ["cmd.exe", "cascadia", "bash", "powershell"],
        "vscode": ["visual studio code", "code"],
        "powerpoint": ["powerpoint", "pptframeclass"],
        "word": ["winword", "opusapp"],
        "excel": ["xldesk", "excel"],
        "spotify": ["spotify"],
        "explorer": ["file explorer", "cabinetwclass", "audio", "documents", "downloads"],
    }
    
    is_browser_query = any(k in raw for k in ("tab", "chrome", "youtube", "yt", "edge", "google", "browser", "9 router", "9router", "rohani", "mazmur", "sparkle", "canva", "drive", "github", "claude", "chatgpt"))
    
    if not is_browser_query or "hermes" in clean or "terminal" in clean or "cmd" in clean:
        for app_k, aliases in kw_standalone.items():
            if clean == app_k or any(a in clean for a in aliases):
                wins = get_visible_windows_list()
                for a in aliases:
                    for w in wins:
                        if a in w["title"].lower() or a in w["class"].lower():
                            if activate_window_safely(w["hwnd"]):
                                wt = w["title"][:50]
                                if fullscreen_after:
                                    time.sleep(0.3)
                                    press_vk(VK_F11)
                                    return f"Jendela '{wt}' sudah Mahiru aktifkan dan Full Screen ya sayang! 🖥️✨"
                                return f"Jendela '{wt}' sudah Mahiru bawa ke depan ya sayang! 💻✨"

    # 2. Browser Tab Search via Direct UI Automation (Chrome & Edge)
    normalized = clean.replace("9 router", "9router").replace("9-router", "9router")
    search_words = [w for w in normalized.split() if w not in ("youtube", "yt", "chrome", "google", "edge", "browser")]
    if not search_words:
        search_words = normalized.split()

    best_tab = None
    best_win = None
    best_score = 0
    clean_title = ""

    try:
        import uiautomation as auto
        root = auto.GetRootControl()
        for win in root.GetChildren():
            cname = win.ClassName
            if "Chrome" in cname or "Edge" in cname:
                tab_list = win.TabControl()
                tabs = tab_list.GetChildren() if tab_list.Exists(0, 0) else []
                if not tabs:
                    tabs = [ctrl for ctrl, _ in auto.WalkTree(win, maxDepth=8) if ctrl.ControlType == auto.ControlType.TabItemControl]
                for tab in tabs:
                    t_name = tab.Name.strip()
                    if not t_name:
                        continue
                    t_low = t_name.lower().replace("9 router", "9router")
                    score = 0
                    if normalized in t_low: score += 15
                    if clean in t_low: score += 10
                    for w in search_words:
                        if w in t_low: score += 4
                    if ("9router" in search_words or "9 router" in raw) and ("9router" in t_low or "localhost" in t_low):
                        score += 20
                    if score > best_score:
                        best_score = score
                        best_tab = tab
                        best_win = win
                        clean_title = re.sub(r"\s*-\s*Memory usage\s*-\s*.*$", "", t_name).strip()
    except Exception as e:
        print("[UIA Tab Search error]:", e)

    if best_tab and best_win and best_score >= 3:
        activate_window_safely(best_win.NativeWindowHandle)
        time.sleep(0.1)
        try:
            sel = best_tab.GetSelectionItemPattern()
            if sel:
                sel.Select()
            else:
                best_tab.Click(simulateMove=False)
        except Exception:
            best_tab.Click(simulateMove=False)

        if fullscreen_after:
            time.sleep(0.3)
            if "canva" in clean:
                press_combination(VK_CONTROL, VK_MENU, 0x50)
                return f"Canva '{clean_title}' sudah Full Screen Presentasi ya sayang! 🎨✨"
            press_vk(VK_F11)
            return f"Tab '{clean_title}' sudah Mahiru pilih dan Full Screen ya sayang! 🖥️✨"
        return f"Tab '{clean_title}' di Google Chrome berhasil Mahiru aktifkan ya sayang! 📑✨"

    # 3. Fallback: Chrome Tab Search via Ctrl + Shift + A with Clipboard Paste
    search_query_str = " ".join(search_words)
    wins = get_visible_windows_list()
    browser_hwnd = None
    for w in wins:
        if "chrome" in w["title"].lower() or "chrome" in w["class"].lower() or "edge" in w["title"].lower():
            browser_hwnd = w["hwnd"]
            break

    if browser_hwnd:
        activate_window_safely(browser_hwnd)
        time.sleep(0.15)
        # Ctrl + Shift + A
        user32.keybd_event(0x11, 0, 0, 0)
        user32.keybd_event(0x10, 0, 0, 0)
        user32.keybd_event(0x41, 0, 0, 0)
        time.sleep(0.04)
        user32.keybd_event(0x41, 0, 2, 0)
        user32.keybd_event(0x10, 0, 2, 0)
        user32.keybd_event(0x11, 0, 2, 0)
        time.sleep(0.25)
        
        try:
            import win32clipboard
            win32clipboard.OpenClipboard()
            win32clipboard.EmptyClipboard()
            win32clipboard.SetClipboardText(search_query_str, win32clipboard.CF_UNICODETEXT)
            win32clipboard.CloseClipboard()
            user32.keybd_event(0x11, 0, 0, 0)
            user32.keybd_event(0x56, 0, 0, 0)
            time.sleep(0.04)
            user32.keybd_event(0x56, 0, 2, 0)
            user32.keybd_event(0x11, 0, 2, 0)
        except Exception:
            for ch in search_query_str:
                vk = user32.VkKeyScanW(ord(ch)) & 0xFF
                if vk:
                    press_vk(vk)
                    time.sleep(0.01)
                    
        time.sleep(0.3)
        user32.keybd_event(0x0D, 0, 0, 0) # Enter
        time.sleep(0.04)
        user32.keybd_event(0x0D, 0, 2, 0)
        time.sleep(0.25)
        cur_t = get_active_window_title()
        return f"Tab '{search_query_str}' di browser berhasil Mahiru cari dan alihkan ya sayang! 📑✨ (Aktif: {cur_t})"

    # 4. Fallback Standalone Generic Title Match
    for w in wins:
        if clean in w["title"].lower():
            if activate_window_safely(w["hwnd"]):
                return f"Jendela '{w['title'][:50]}' sudah Mahiru bawa ke depan ya sayang! 💻✨"

    return f"Tab atau jendela dengan kata '{target}' dicari dan dicoba dialihkan ya sayang."

def get_active_window_title() -> str:
    try:
        hwnd = user32.GetForegroundWindow()
        buf = ctypes.create_unicode_buffer(512)
        user32.GetWindowTextW(hwnd, buf, 512)
        return buf.value or "Desktop / Tidak Ada Jendela Aktif"
    except Exception:
        return "Tidak diketahui"

app = FastAPI(title="Mahiru Laptop Agent — Full Remote Control & RVC Bridge")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# 1. Multi-Emotion OmniVoice Voice Cloning Engine (CV: Manaka Iwami / Mahiru Shiina)
omnivoice_model = None
omnivoice_prompts = {}
PROMPTS_DIR = os.path.join(MODEL_DIR, "prompts")

_DISABLE_OMNI = os.environ.get("MAHIRU_DISABLE_OMNI", "0") == "1"
if _DISABLE_OMNI:
    omnivoice_model = None
    omnivoice_prompts = {}
    print("[Mahiru Agent] OmniVoice dimatikan via environment variable.")
else:
    try:
        import torch
        from omnivoice import OmniVoice
        print("[Mahiru Agent] Memuat model OmniVoice ke GPU RTX 3050...")
        omnivoice_model = OmniVoice.from_pretrained(
            "k2-fsa/OmniVoice",
            device_map="cuda:0",
            dtype=torch.float16
        )

        # 1. Acuan Utama Suara Emas 22 September: mahiru_prompt_6s.wav (Timbre Murni Manaka Iwami F0 ~325-340 Hz)
        ref_audio = os.path.join(MODEL_DIR, "mahiru_prompt_6s.wav")
        ref_text = "それはもちろんあまねくんが選んでくれたものですから心配しなくても大切にしますよ。"
        if os.path.exists(ref_audio):
            golden_prompt = omnivoice_model.create_voice_clone_prompt(
                ref_audio=ref_audio,
                ref_text=ref_text,
                preprocess_prompt=False
            )
            omnivoice_prompts["golden"] = golden_prompt
            omnivoice_prompts["gentle"] = golden_prompt
            print("🌸 [Mahiru Agent] Loaded golden standard prompt (mahiru_prompt_6s.wav)!")

        # Load bank emosi alternatif jika ada
        for emo in ("baka", "crying", "cheerful"):
            p_file = os.path.join(PROMPTS_DIR, f"prompt_{emo}.pt")
            if os.path.exists(p_file):
                omnivoice_prompts[emo] = torch.load(p_file, map_location="cuda:0")
                print(f"[Mahiru Agent] Loaded voice prompt [{emo}]!")

        print(f"[Mahiru Agent] OmniVoice Engine SIAP dengan {len(omnivoice_prompts)} prompt suara!")
    except Exception as e:
        print("[Mahiru Agent] OmniVoice init note:", e)

# 2. RVC 5200 Steps Timbre Refiner & Enhancer
rvc_converter = None
try:
    if os.path.exists(RMVPE_PATH) and os.path.exists(MODEL_PATH):
        from infer_rvc_python import BaseLoader
        rvc_converter = BaseLoader(only_cpu=False, rmvpe_path=RMVPE_PATH)
        rvc_converter.apply_conf(
            tag="mahiru_5200",
            file_model=MODEL_PATH,
            pitch_algo="rmvpe+",
            pitch_lvl=0,
            file_index=INDEX_PATH if os.path.exists(INDEX_PATH) else "",
            index_influence=0.85,
            respiration_median_filtering=0,
            envelope_ratio=0.25,
            consonant_breath_protection=0.0
        )
        print("🌸 [Mahiru Agent] RVC 5200-Steps Timbre Enhancer SIAP di GPU RTX 3050!")
except Exception as e:
    print("⚠️ [Mahiru Agent] RVC init note:", e)

gpt_sovits_ready = False

def resolve_mahiru_emotion(text: str, mood: Optional[str] = None) -> str:
    """Resolusi emosi ekspresi Mahiru Shiina secara cerdas ke prompt bank:
    gentle (default/caring/shy), baka (tsundere/pout/late night), crying (sedih/terharu), cheerful (senang/sukses/playful).
    """
    m = (mood or "").lower().strip()
    if m in ("cheerful", "playful", "happy", "senang", "sukses", "joy"):
        return "cheerful"
    elif m in ("baka", "pout", "tsundere", "ngambek", "merajuk", "shock"):
        return "baka"
    elif m in ("crying", "sad", "sedih", "nangis", "terharu", "fragile"):
        return "crying"
    elif m in ("gentle", "caring", "shy", "manis", "lembut"):
        return "gentle"

    t = (text or "").lower()
    if any(k in t for k in ["baka", "バカ", "ばか", "もう……", "もうっ", "bodoh", "ngambek", "begadang", "tidur"]):
        return "baka"
    elif any(k in t for k in ["泣い", "泣く", "ごめん", "hiks", "maaf", "jangan pergi", "jangan tinggalin"]):
        return "crying"
    elif any(k in t for k in ["ふふ", "嬉しい", "やった", "hore", "yeay", "senang", "berhasil", "sukses", "selesai"]):
        return "cheerful"
    return "gentle"

class ActionRequest(BaseModel):
    action: str
    param: Optional[str] = ""

class VoiceRequest(BaseModel):
    text: str
    mood: Optional[str] = "gentle"

@app.get("/")
def index():
    return RedirectResponse(url="http://localhost:8000")

@app.get("/status")
def get_status():
    battery = psutil.sensors_battery()
    bat_percent = battery.percent if battery else 100
    is_charging = battery.power_plugged if battery else True
    active_win = get_active_window_title()
    
    return {
        "online": True,
        "device": "laptop",
        "battery_percent": round(bat_percent),
        "is_charging": is_charging,
        "cpu_percent": psutil.cpu_percent(interval=None),
        "ram_percent": psutil.virtual_memory().percent,
        "active_window": active_win,
        "omnivoice_ready": omnivoice_model is not None,
        "gpt_sovits_ready": gpt_sovits_ready,
        "rvc_ready": rvc_converter is not None
    }

# ==============================================================================
# MAHIRU MEDIA QUEUE & DYNAMIC PLAYLIST ENGINE (YOUTUBE & SPOTIFY)
# ==============================================================================

def search_youtube(query: str) -> dict:
    clean_q = (query or "").strip()
    clean_q = re.sub(r"^(lagu|musik|video|ost|soundtrack)\s+", "", clean_q, flags=re.I).strip()
    if not clean_q:
        return {"video_id": "", "title": "YouTube", "duration_s": 240, "url": "https://www.youtube.com"}
    search_url = f"https://www.youtube.com/results?search_query={urllib.parse.quote(clean_q)}"
    req = urllib.request.Request(
        search_url,
        headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"}
    )
    try:
        html = urllib.request.urlopen(req, timeout=4.5).read().decode("utf-8", errors="ignore")
        vids = re.findall(r'\"videoId\":\"([a-zA-Z0-9_-]{11})\"', html)
        if not vids:
            return {"video_id": "", "title": clean_q, "duration_s": 210, "url": search_url}
        vid = vids[0]
        title = clean_q
        dur_s = 210
        try:
            w_url = f"https://www.youtube.com/watch?v={vid}"
            w_req = urllib.request.Request(w_url, headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"})
            w_html = urllib.request.urlopen(w_req, timeout=3.5).read().decode("utf-8", errors="ignore")
            dur_m = re.search(r'\"approxDurationMs\":\"(\d+)\"', w_html)
            if dur_m:
                dur_s = max(30, int(dur_m.group(1)) // 1000)
            t_m = re.search(r"<title>(.*?)</title>", w_html)
            if t_m:
                title = t_m.group(1).replace(" - YouTube", "").strip()
        except Exception:
            pass
        return {
            "video_id": vid,
            "title": title,
            "duration_s": dur_s,
            "url": f"https://www.youtube.com/watch?v={vid}&autoplay=1"
        }
    except Exception as e:
        print("[YouTube Search Error]:", e)
        return {"video_id": "", "title": clean_q, "duration_s": 210, "url": search_url}


class MediaQueueManager:
    def __init__(self):
        self.lock = threading.RLock()
        self.current_track = None
        self.queue = []
        self.history = []
        self._worker_thread = threading.Thread(target=self._worker_loop, daemon=True)
        self._worker_thread.start()

    def _close_old_youtube_tab(self):
        try:
            if focus_window_by_title("youtube"):
                time.sleep(0.2)
                press_combination(VK_CONTROL, 0x57) # Ctrl + W closes tab
                time.sleep(0.3)
        except Exception as e:
            print("[MediaQueueManager] Gagal menutup tab YouTube lama:", e)

    def _worker_loop(self):
        while True:
            time.sleep(1.5)
            with self.lock:
                if not self.current_track:
                    continue
                now = time.time()
                end_at = self.current_track.get("end_at", float("inf"))
                if now >= end_at:
                    print(f"🎵 [MediaQueueManager] Lagu selesai: '{self.current_track.get('title')}'")
                    self.history.append(self.current_track)
                    if self.queue:
                        next_item = self.queue.pop(0)
                        self._play_track_internal(next_item, close_old=True)
                    else:
                        self.current_track = None

    def _play_track_internal(self, track: dict, close_old: bool = False):
        plat = track.get("platform", "youtube").lower()
        if plat == "youtube":
            if close_old:
                self._close_old_youtube_tab()
            webbrowser.open(track["url"])
        elif plat == "spotify":
            clean_title = track.get("title", "")
            subprocess.Popen(f'start spotify:search:{urllib.parse.quote(clean_title)}', shell=True)
            def _trigger():
                time.sleep(2.5)
                focus_window_by_title("spotify")
                time.sleep(0.4)
                press_vk(VK_RETURN, times=1)
                time.sleep(0.6)
                press_vk(VK_MEDIA_PLAY_PAUSE, times=1)
            threading.Thread(target=_trigger, daemon=True).start()

        track["started_at"] = time.time()
        track["end_at"] = time.time() + track.get("duration_s", 210)
        self.current_track = track
        print(f"🎶 [MediaQueueManager] Memutar: '{track.get('title')}' ({plat})")

    def play_track(self, query: str, platform: str = "youtube") -> dict:
        info = search_youtube(query) if platform == "youtube" else {"video_id": "", "title": query, "duration_s": 210, "url": ""}
        info["platform"] = platform
        with self.lock:
            if platform == "youtube" and self.current_track and self.current_track.get("platform") == "youtube":
                self._close_old_youtube_tab()
            self.queue.clear()
            self._play_track_internal(info, close_old=False)

        return {
            "status": True,
            "action": f"play_{platform}",
            "message": f"Mahiru sudah bukain dan putar '{info['title']}' di {platform.title()} laptop Ferdinand-kun sayang! 🎵💕",
            "track": info
        }

    def add_to_queue(self, query: str, platform: str = "youtube") -> dict:
        info = search_youtube(query) if platform == "youtube" else {"video_id": "", "title": query, "duration_s": 210, "url": ""}
        info["platform"] = platform

        with self.lock:
            now = time.time()
            if not self.current_track or now > self.current_track.get("end_at", 0) + 15:
                return self.play_track(query, platform=platform)

            self.queue.append(info)
            pos = len(self.queue)
            rem_s = max(0, int(self.current_track.get("end_at", 0) - now))
            rem_min = rem_s // 60
            rem_sec = rem_s % 60
            rem_str = f"{rem_min}m {rem_sec}s" if rem_min > 0 else f"{rem_sec}s"

            if platform == "spotify":
                def _spotify_queue():
                    time.sleep(1.0)
                    if focus_window_by_title("spotify"):
                        press_combination(VK_CONTROL, 0x4C)
                        time.sleep(0.3)
                        for ch in query:
                            vk = user32.VkKeyScanW(ord(ch)) & 0xFF
                            if vk: press_vk(vk)
                        press_vk(VK_RETURN)
                        time.sleep(0.5)
                        press_vk(VK_RIGHT)
                threading.Thread(target=_spotify_queue, daemon=True).start()

            return {
                "status": True,
                "action": "add_to_queue",
                "message": f"Mahiru sudah tambahkan '{info['title']}' ke antrean {platform.title()} laptop sayang (posisi #{pos})! Lagu ini otomatis berputar setelah '{self.current_track['title']}' selesai ya (sekitar {rem_str} lagi)~ 🎶💕",
                "track": info,
                "position": pos
            }

    def skip_to_next(self) -> dict:
        with self.lock:
            if self.queue:
                next_item = self.queue.pop(0)
                self.history.append(self.current_track)
                self._play_track_internal(next_item, close_old=True)
                return {
                    "status": True,
                    "action": "next_track",
                    "message": f"Mahiru majukan ke lagu antrean berikutnya: '{next_item['title']}'! ⏭️✨"
                }
            else:
                press_vk(VK_MEDIA_NEXT_TRACK, times=1)
                return {
                    "status": True,
                    "action": "next_track",
                    "message": "Lagu di laptop sudah Mahiru ganti ke lagu berikutnya! ⏭️"
                }

    def prev_track(self) -> dict:
        with self.lock:
            if self.history:
                prev_item = self.history.pop()
                if self.current_track:
                    self.queue.insert(0, self.current_track)
                self._play_track_internal(prev_item, close_old=True)
                return {
                    "status": True,
                    "action": "prev_track",
                    "message": f"Mahiru putar kembali lagu sebelumnya: '{prev_item['title']}'! ⏮️✨"
                }
            else:
                press_vk(VK_MEDIA_PREV_TRACK, times=1)
                return {
                    "status": True,
                    "action": "prev_track",
                    "message": "Lagu di laptop sudah Mahiru putar yang sebelumnya! ⏮️"
                }

    def get_status(self) -> dict:
        with self.lock:
            if not self.current_track:
                return {"status": True, "message": "Saat ini belum ada lagu yang sedang diputar di laptop Ferdinand-kun. Mau putar atau antrekan lagu apa sayang? 🎵💕"}
            now = time.time()
            rem_s = max(0, int(self.current_track.get("end_at", 0) - now))
            rem_min = rem_s // 60
            rem_sec = rem_s % 60
            cur_title = self.current_track.get("title", "Lagu")
            plat = self.current_track.get("platform", "youtube").title()
            msg = f"🎵 *Sedang Diputar:* {cur_title} ({plat}) — sisa waktu {rem_min}m {rem_sec}s"
            if self.queue:
                msg += f"\n\n📋 *Antrean Berikutnya ({len(self.queue)} lagu):*"
                for i, q in enumerate(self.queue, 1):
                    dur = q.get("duration_s", 210)
                    msg += f"\n  {i}. {q.get('title')} ({dur//60}:{dur%60:02d})"
            else:
                msg += "\n\n(Antrean berikutnya masih kosong)"
            return {"status": True, "action": "view_queue", "message": msg}


class PlaylistManager:
    def __init__(self, queue_mgr: MediaQueueManager, storage_path: str = None):
        self.queue_mgr = queue_mgr
        if storage_path is None:
            self.storage_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "playlists.json")
        else:
            self.storage_path = storage_path
        self.playlists = self._load()

    def _load(self) -> dict:
        if os.path.exists(self.storage_path):
            try:
                with open(self.storage_path, "r", encoding="utf-8") as f:
                    return json.load(f)
            except Exception:
                return {}
        return {}

    def _save(self):
        try:
            with open(self.storage_path, "w", encoding="utf-8") as f:
                json.dump(self.playlists, f, indent=2, ensure_ascii=False)
        except Exception as e:
            print("[PlaylistManager] Error saving playlists:", e)

    def create_playlist(self, name: str, songs: list, platform: str = "youtube") -> dict:
        clean_name = name.strip()
        norm_key = clean_name.lower()
        resolved_tracks = []
        for s in songs:
            if not s or not s.strip():
                continue
            if platform == "youtube":
                info = search_youtube(s.strip())
            else:
                info = {"video_id": "", "title": s.strip(), "duration_s": 210, "url": ""}
            info["platform"] = platform
            resolved_tracks.append(info)

        self.playlists[norm_key] = {
            "name": clean_name,
            "platform": platform,
            "tracks": resolved_tracks,
            "created_at": time.time(),
            "updated_at": time.time()
        }
        self._save()

        track_lines = "\n".join([f"  {i+1}. {t['title']}" for i, t in enumerate(resolved_tracks)])
        return {
            "status": True,
            "action": "create_playlist",
            "message": f"Playlist '{clean_name}' berhasil dibuatkan otomatis dengan {len(resolved_tracks)} lagu:\n{track_lines}\n\nKapan pun mau diputar, Ferdinand-kun cukup bilang 'putar playlist {clean_name}' ya sayang! 🎵🌸",
            "playlist": self.playlists[norm_key]
        }

    def add_track_to_playlist(self, name: str, song: str, platform: str = "youtube") -> dict:
        clean_name = name.strip()
        norm_key = clean_name.lower()
        if norm_key not in self.playlists:
            return self.create_playlist(name, [song], platform=platform)

        if platform == "youtube":
            info = search_youtube(song.strip())
        else:
            info = {"video_id": "", "title": song.strip(), "duration_s": 210, "url": ""}
        info["platform"] = platform

        self.playlists[norm_key]["tracks"].append(info)
        self.playlists[norm_key]["updated_at"] = time.time()
        self._save()

        return {
            "status": True,
            "action": "add_to_playlist",
            "message": f"Lagu '{info['title']}' berhasil ditambahkan ke playlist '{clean_name}'! Sekarang total ada {len(self.playlists[norm_key]['tracks'])} lagu sayang. 🎶✨"
        }

    def play_playlist(self, name: str, platform: str = "youtube") -> dict:
        norm_key = name.strip().lower()
        pl = self.playlists.get(norm_key)
        if not pl or not pl.get("tracks"):
            return {
                "status": False,
                "message": f"Playlist '{name}' belum ditemukan sayang. Kamu bisa bikin dengan bilang 'masukin lagu A sama B dengan nama playlist {name}'! 🌸"
            }

        tracks = pl["tracks"]
        vids = [t["video_id"] for t in tracks if t.get("video_id")]

        if platform == "youtube" and vids:
            self.queue_mgr._close_old_youtube_tab()
            pl_url = f"https://www.youtube.com/watch_videos?video_ids={','.join(vids)}"
            webbrowser.open(pl_url)
            with self.queue_mgr.lock:
                first_track = dict(tracks[0])
                first_track["started_at"] = time.time()
                first_track["end_at"] = time.time() + first_track.get("duration_s", 210)
                self.queue_mgr.current_track = first_track
                self.queue_mgr.queue = [dict(t) for t in tracks[1:]]

            return {
                "status": True,
                "action": "play_playlist",
                "message": f"Mahiru sudah putarkan playlist '{pl['name']}' ({len(tracks)} lagu) di YouTube laptop Ferdinand-kun! Lagu-lagu akan berputar berurutan secara otomatis ya sayang~ 🎵💕"
            }
        else:
            self.queue_mgr.play_track(tracks[0]["title"], platform=platform)
            for t in tracks[1:]:
                self.queue_mgr.add_to_queue(t["title"], platform=platform)
            return {
                "status": True,
                "action": "play_playlist",
                "message": f"Playlist '{pl['name']}' ({len(tracks)} lagu) sudah mulai diputar sayang! 🎵💕"
            }

    def list_playlists_summary(self) -> dict:
        if not self.playlists:
            return {"status": True, "message": "Belum ada playlist yang tersimpan sayang. Coba buat dengan bilang 'masukin lagu A sama B dengan nama playlist nama_playlist'! 🌸"}
        lines = ["📚 *Daftar Playlist Mahiru:*"]
        for k, v in self.playlists.items():
            cnt = len(v.get("tracks", []))
            lines.append(f"  • *{v['name']}* ({cnt} lagu)")
        return {"status": True, "action": "list_playlists", "message": "\n".join(lines)}

media_queue_mgr = MediaQueueManager()
playlist_mgr = PlaylistManager(media_queue_mgr)

@app.post("/action")
def execute_action(req: ActionRequest):
    global _ringing_active, _ringing_thread, alt_tab_is_held, alt_tab_cycle_thread, alt_tab_stop_event
    act = req.action.lower().strip()
    param = (req.param or "").strip()
    print(f"🌸 [Mahiru Agent] Menerima aksi: '{act}' dengan parameter: '{param}'")

    # 1. Buka Browser & URL
    if act in ("open_browser", "browser", "open_url"):
        target_url = param
        if not target_url:
            target_url = "https://www.google.com"
        elif target_url.lower() in ("youtube", "yt"):
            target_url = "https://www.youtube.com"
        elif target_url.lower() == "google":
            target_url = "https://www.google.com"
        elif target_url.lower() in ("github", "gh"):
            target_url = "https://github.com"
        elif target_url.lower() in ("anime", "animebatch"):
            target_url = "https://animebatch.id"
        elif not (target_url.startswith("http://") or target_url.startswith("https://")):
            target_url = f"https://{target_url}"
        
        webbrowser.open(target_url)
        return {
            "status": True,
            "action": "open_browser",
            "message": f"Mahiru sudah bukain browser ke {target_url} di laptop sayang ya~ 🌐"
        }

    # 1.5. Langsung Buka Video YouTube (Direct Video Player)
    elif act in ("play_youtube", "youtube"):
        query = param.strip()
        if not query:
            webbrowser.open("https://www.youtube.com")
            return {"status": True, "action": "play_youtube", "message": "Mahiru sudah bukain YouTube di laptop Ferdinand-kun sayang! 🎵💕"}
        return media_queue_mgr.play_track(query, platform="youtube")

    # 1.6. Tambah ke Antrean Musik (Queue YouTube / Spotify)
    elif act in ("add_to_queue", "queue", "queue_track", "tambah_antrean", "tambahkan_antrean"):
        plat = "youtube"
        q_text = param.strip()
        if param.startswith("{") and param.endswith("}"):
            try:
                p_data = json.loads(param)
                q_text = p_data.get("query", "") or p_data.get("song", "")
                plat = p_data.get("platform", "youtube")
            except Exception:
                pass
        elif "spotify" in q_text.lower():
            plat = "spotify"
            q_text = re.sub(r"\b(di|ke)\s+spotify\b", "", q_text, flags=re.I).strip()
            q_text = re.sub(r"\bspotify\b", "", q_text, flags=re.I).strip()
        if not plat: plat = "youtube"
        return media_queue_mgr.add_to_queue(q_text, platform=plat)

    # 1.7. Buat Playlist Otomatis (Create Playlist)
    elif act in ("create_playlist", "bikin_playlist", "buat_playlist"):
        pl_name = "favorit"
        songs_list = []
        plat = "youtube"
        if param.startswith("{") and param.endswith("}"):
            try:
                p_data = json.loads(param)
                pl_name = p_data.get("name", "") or p_data.get("playlist_name", "favorit")
                songs_list = p_data.get("songs", [])
                plat = p_data.get("platform", "youtube")
            except Exception:
                pass
        else:
            pl_name = param.strip() or "favorit"
        return playlist_mgr.create_playlist(pl_name, songs_list, platform=plat)

    # 1.8. Putar Playlist Otomatis (Play Playlist)
    elif act in ("play_playlist", "putar_playlist", "setel_playlist"):
        pl_name = param.strip()
        plat = "youtube"
        if param.startswith("{") and param.endswith("}"):
            try:
                p_data = json.loads(param)
                pl_name = p_data.get("name", "") or p_data.get("playlist", "")
                plat = p_data.get("platform", "youtube")
            except Exception:
                pass
        return playlist_mgr.play_playlist(pl_name, platform=plat)

    # 1.9. Tambah Lagu ke Playlist (Add Track to Playlist)
    elif act in ("add_to_playlist", "tambah_lagu_playlist"):
        pl_name = "favorit"
        song_title = ""
        plat = "youtube"
        if param.startswith("{") and param.endswith("}"):
            try:
                p_data = json.loads(param)
                pl_name = p_data.get("playlist", "favorit")
                song_title = p_data.get("song", "")
                plat = p_data.get("platform", "youtube")
            except Exception:
                pass
        else:
            song_title = param.strip()
        return playlist_mgr.add_track_to_playlist(pl_name, song_title, platform=plat)

    # 1.10. Lihat Antrean & Playlist (View Queue & Playlists)
    elif act in ("view_queue", "cek_antrean", "lihat_antrean", "queue_status"):
        return media_queue_mgr.get_status()

    elif act in ("view_playlist", "list_playlists", "daftar_playlist"):
        return playlist_mgr.list_playlists_summary()

    # 2. Buka Aplikasi
    elif act in ("open_app", "launch_app"):
        app_name = param.lower().strip() if param else "chrome"
        if any(k in app_name for k in ("virtualbox", "virtual box", "vbox", "start vm", "run vm", "oracle vm")):
            vboxmanage = r"C:\Program Files\Oracle\VirtualBox\VBoxManage.exe"
            if os.path.exists(vboxmanage):
                try:
                    res = subprocess.run([vboxmanage, "list", "vms"], capture_output=True, text=True, timeout=5)
                    vms = re.findall(r'"([^"]+)"', res.stdout)
                    if vms:
                        vm_name = vms[0]
                        running = subprocess.run([vboxmanage, "list", "runningvms"], capture_output=True, text=True, timeout=5)
                        if vm_name not in running.stdout:
                            subprocess.Popen([vboxmanage, "startvm", vm_name, "--type", "gui"])
                            return {"status": True, "action": "open_app", "message": f"VirtualBox VM '{vm_name}' berhasil Mahiru jalankan (Start GUI) di laptop Ferdinand-kun! 🖥️✨"}
                        else:
                            return {"status": True, "action": "open_app", "message": f"VirtualBox VM '{vm_name}' sudah aktif berjalan di laptop Ferdinand-kun! 🖥️"}
                except Exception as e:
                    print("[VirtualBox Start Note]:", e)
            vbox_gui = r"C:\Program Files\Oracle\VirtualBox\VirtualBox.exe"
            if os.path.exists(vbox_gui):
                subprocess.Popen(f'start "" "{vbox_gui}"', shell=True)
                return {"status": True, "action": "open_app", "message": "Oracle VM VirtualBox berhasil Mahiru buka di laptop Ferdinand-kun! 🖥️"}

        app_map = {
            "chrome": "start chrome",
            "browser": "start chrome",
            "google chrome": "start chrome",
            "edge": "start msedge",
            "msedge": "start msedge",
            "vscode": "code",
            "code": "code",
            "vs code": "code",
            "visual studio code": "code",
            "notepad": "notepad",
            "catatan": "notepad",
            "calc": "calc",
            "kalkulator": "calc",
            "calculator": "calc",
            "explorer": "explorer",
            "file": "explorer",
            "file manager": "explorer",
            "taskmgr": "taskmgr",
            "task manager": "taskmgr",
            "spotify": "start spotify:",
            "word": "start winword",
            "ms word": "start winword",
            "microsoft word": "start winword",
            "winword": "start winword",
            "excel": "start excel",
            "ms excel": "start excel",
            "microsoft excel": "start excel",
            "powerpoint": "start powerpnt",
            "ppt": "start powerpnt",
            "ms powerpoint": "start powerpnt",
            "discord": "start discord:",
            "cmd": "start cmd",
            "terminal": "start cmd",
            "powershell": "start powershell",
            "android studio": r'start "" "C:\Program Files\Android\Android Studio\bin\studio64.exe"',
            "android": r'start "" "C:\Program Files\Android\Android Studio\bin\studio64.exe"',
            "studio": r'start "" "C:\Program Files\Android\Android Studio\bin\studio64.exe"',
            "wsl": "start wsl.exe --cd ~",
            "ubuntu": "start wsl.exe --cd ~",
            "linux": "start wsl.exe --cd ~",
            "virtualbox": r'start "" "C:\Program Files\Oracle\VirtualBox\VirtualBox.exe"',
            "virtual box": r'start "" "C:\Program Files\Oracle\VirtualBox\VirtualBox.exe"',
            "vbox": r'start "" "C:\Program Files\Oracle\VirtualBox\VirtualBox.exe"',
            "blender": r'start "" "C:\Program Files\Blender Foundation\Blender 5.2\blender-launcher.exe"'
        }
        cmd_to_run = app_map.get(app_name, f'start "" "{param}"')
        subprocess.Popen(cmd_to_run, shell=True)
        return {
            "status": True,
            "action": "open_app",
            "message": f"Aplikasi {param or 'browser'} sudah Mahiru bukain di laptop sayang! 💻"
        }

    # 3. Tangkapan Layar (Screenshot)
    elif act in ("screenshot", "screen"):
        try:
            screen = ImageGrab.grab()
            screen_dir = os.path.join(PROJECT_DIR, "frontend", "assets")
            os.makedirs(screen_dir, exist_ok=True)
            screen_path = os.path.join(screen_dir, "laptop_screen.png")
            screen.save(screen_path, format="PNG")
            active_win = get_active_window_title()
            return {
                "status": True,
                "action": "screenshot",
                "message": f"Mahiru sudah ambil tangkapan layar laptop sayang! (Jendela aktif: {active_win}) 📸",
                "image_path": screen_path,
                "image_url": f"/static/assets/laptop_screen.png?t={int(time.time()*1000)}"
            }
        except Exception as e:
            return {"status": False, "message": f"Gagal mengambil screenshot: {e}"}

    # 4. Kontrol Volume & Media
    elif act == "volume_up":
        press_vk(VK_VOLUME_UP, times=5)
        return {"status": True, "action": "volume_up", "message": "Volume laptop sudah Mahiru besarkan ya sayang! 🔊"}
    elif act == "volume_down":
        press_vk(VK_VOLUME_DOWN, times=5)
        return {"status": True, "action": "volume_down", "message": "Volume laptop sudah Mahiru kecilkan ya sayang! 🔉"}
    elif act == "mute":
        press_vk(VK_VOLUME_MUTE, times=1)
        return {"status": True, "action": "mute", "message": "Audio laptop sudah Mahiru mute/unmute! 🔇"}
    elif act in ("play_pause", "media_play_pause"):
        press_vk(VK_MEDIA_PLAY_PAUSE, times=1)
        return {"status": True, "action": "play_pause", "message": "Media di laptop sudah Mahiru play/pause ya sayang! ⏯️"}
    elif act in ("next_track", "media_next", "skip_track"):
        return media_queue_mgr.skip_to_next()
    elif act in ("prev_track", "media_prev"):
        return media_queue_mgr.prev_track()

    # 5. Navigasi Jendela Windows (Desktop, Tab, Close App & Window)
    elif act in ("show_desktop", "desktop", "minimize_all"):
        user32.keybd_event(VK_LWIN, 0, 0, 0)
        user32.keybd_event(VK_D, 0, 0, 0)
        time.sleep(0.02)
        user32.keybd_event(VK_D, 0, KEYEVENTF_KEYUP, 0)
        user32.keybd_event(VK_LWIN, 0, KEYEVENTF_KEYUP, 0)
        return {"status": True, "action": "show_desktop", "message": "Mahiru sudah minimalkan semua jendela dan tampilkan desktop! 🖥️"}
    elif act in ("close_tab", "tutup_tab"):
        # Tutup tab browser aktif via Ctrl + W
        user32.keybd_event(VK_CONTROL, 0, 0, 0)
        user32.keybd_event(VK_W, 0, 0, 0)
        time.sleep(0.02)
        user32.keybd_event(VK_W, 0, KEYEVENTF_KEYUP, 0)
        user32.keybd_event(VK_CONTROL, 0, KEYEVENTF_KEYUP, 0)
        return {"status": True, "action": "close_tab", "message": "Tab di browser laptop sudah Mahiru tutupkan ya sayang! 📑❌"}

    # 5.0. Navigasi Tab Browser (Next / Prev Tab & Alt+Tab)
    elif act in ("next_tab", "tab_next", "pindah_tab"):
        press_combination(VK_CONTROL, VK_TAB)
        return {"status": True, "action": "next_tab", "message": "Pindah ke tab browser berikutnya (Ctrl+Tab) berhasil sayang! 📑➡️"}
    elif act in ("prev_tab", "tab_prev", "tab_mundur"):
        press_combination(VK_CONTROL, VK_SHIFT, VK_TAB)
        return {"status": True, "action": "prev_tab", "message": "Pindah ke tab browser sebelumnya (Ctrl+Shift+Tab) berhasil sayang! 📑⬅️"}
    elif act in ("alt_tab_press", "alt_tab_start", "alt_tab_hold"):
        alt_tab_stop_event.set()
        if alt_tab_cycle_thread and alt_tab_cycle_thread.is_alive():
            alt_tab_cycle_thread.join(timeout=0.3)
        alt_tab_stop_event.clear()
        alt_tab_cycle_thread = threading.Thread(target=_run_alt_tab_cycle, daemon=True)
        alt_tab_cycle_thread.start()
        return {"status": True, "action": "alt_tab_press", "holding": True, "message": "Alt+Tab aktif dan berputar... 🔄"}
    elif act in ("alt_tab_step", "alt_tab_next"):
        if not alt_tab_is_held:
            user32.keybd_event(VK_MENU, 0, 0, 0)
            alt_tab_is_held = True
            time.sleep(0.04)
        press_vk(VK_TAB)
        return {"status": True, "action": "alt_tab_step", "holding": True, "message": "Pindah ke jendela berikutnya 🔄"}
    elif act in ("alt_tab_release", "alt_tab_stop", "alt_tab_up"):
        alt_tab_stop_event.set()
        if alt_tab_cycle_thread and alt_tab_cycle_thread.is_alive():
            alt_tab_cycle_thread.join(timeout=0.4)
        if alt_tab_is_held:
            user32.keybd_event(VK_MENU, 0, KEYEVENTF_KEYUP, 0)
            alt_tab_is_held = False
        return {"status": True, "action": "alt_tab_release", "holding": False, "message": "Jendela terpilih sudah Mahiru aktifkan! ✨"}
    elif act in ("alt_tab_steps", "alt_tab_n"):
        steps = 1
        try:
            steps = max(1, int(param))
        except Exception:
            steps = 1
        user32.keybd_event(VK_MENU, 0, 0, 0)
        time.sleep(0.05)
        for _ in range(steps):
            press_vk(VK_TAB)
            time.sleep(0.12)
        user32.keybd_event(VK_MENU, 0, KEYEVENTF_KEYUP, 0)
        return {"status": True, "action": "alt_tab_steps", "steps": steps, "message": f"Alt+Tab {steps} kali berhasil sayang! 🔄"}
    elif act in ("alt_tab", "switch_app", "ganti_jendela"):
        p = (param or "").strip()
        if p and not p.isdigit():
            msg = switch_to_tab_or_window(p)
            return {"status": True, "action": "switch_window", "message": msg}
        elif p and p.isdigit():
            steps = int(p)
            user32.keybd_event(VK_MENU, 0, 0, 0)
            time.sleep(0.05)
            for _ in range(steps):
                press_vk(VK_TAB)
                time.sleep(0.12)
            user32.keybd_event(VK_MENU, 0, KEYEVENTF_KEYUP, 0)
            return {"status": True, "action": "alt_tab_steps", "steps": steps, "message": f"Alt+Tab {steps} kali berhasil sayang! 🔄"}
        else:
            press_combination(VK_MENU, VK_TAB)
            return {"status": True, "action": "alt_tab", "message": "Ganti aplikasi / jendela (Alt+Tab) berhasil sayang! 🔄"}

    # 5.0.0. Shortcut F & Window State Control
    elif act in ("play_pause_youtube", "youtube_play_pause", "yt_play_pause", "space"):
        press_vk(VK_SPACE)
        return {"status": True, "action": "play_pause_youtube", "message": "Play / Pause YouTube (Space) berhasil ditekan! ⏯️✨"}
    elif act in ("fullscreen_f", "press_f", "youtube_fullscreen", "yt_fullscreen"):
        press_vk(VK_F)
        return {"status": True, "action": "fullscreen_f", "message": "Shortcut 'F' (Fullscreen YouTube) diaktifkan sayang! 📺✨"}
    elif act in ("window_maximize", "maximize_window", "maximize"):
        hwnd = user32.GetForegroundWindow()
        user32.ShowWindow(hwnd, 3) # SW_MAXIMIZE
        return {"status": True, "action": "window_maximize", "message": "Jendela aktif berhasil di-Maximize penuh! 🗖"}
    elif act in ("window_minimize", "minimize_window", "minimize"):
        hwnd = user32.GetForegroundWindow()
        user32.ShowWindow(hwnd, 6) # SW_MINIMIZE
        return {"status": True, "action": "window_minimize", "message": "Jendela aktif berhasil di-Minimize ke taskbar! 🗕"}
    elif act in ("window_restore", "restore_window", "restore"):
        hwnd = user32.GetForegroundWindow()
        user32.ShowWindow(hwnd, 9) # SW_RESTORE
        return {"status": True, "action": "window_restore", "message": "Ukuran jendela aktif berhasil di-Restore normal! 🗗"}

    # 5.0.1. Mode Layar Penuh (Fullscreen & Exit & Esc)
    elif act in ("fullscreen", "full_screen", "layar_penuh"):
        sub_act = (param or "").lower().strip()
        if sub_act in ("yt", "youtube", "video"):
            press_vk(VK_F)
            return {"status": True, "action": "fullscreen", "message": "Mode layar penuh video YouTube (F) diaktifkan sayang! 📺✨"}
        elif sub_act in ("ppt", "powerpoint", "slide", "slideshow"):
            slideshow_hwnd, editor_hwnd = find_powerpoint_windows()
            if slideshow_hwnd:
                activate_window_safely(slideshow_hwnd)
                return {"status": True, "action": "fullscreen", "message": "Slide Show PowerPoint sudah aktif sayang! 📽️✨"}
            elif editor_hwnd:
                activate_window_safely(editor_hwnd)
                time.sleep(0.08)
                press_vk(VK_F5)
                return {"status": True, "action": "fullscreen", "message": "Slide Show PowerPoint (F5) dimulai sayang! 📽️✨"}
            else:
                return {"status": False, "action": "fullscreen", "message": "Jendela PowerPoint tidak ditemukan sayang."}
        else:
            press_vk(VK_F11)
            return {"status": True, "action": "fullscreen", "message": "Mode layar penuh (F11) diaktifkan sayang! 🖥️✨"}
    elif act in ("fullscreen_video", "video_fullscreen", "press_f"):
        press_vk(VK_F)
        return {"status": True, "action": "fullscreen_video", "message": "Mode layar penuh video (Tombol F) sudah ditekan sayang! 📺✨"}
    elif act in ("exit_fullscreen", "keluar_fullscreen", "esc", "escape"):
        slideshow_hwnd, editor_hwnd = find_powerpoint_windows()
        if slideshow_hwnd:
            activate_window_safely(slideshow_hwnd)
            time.sleep(0.02)
        press_vk(VK_ESCAPE)
        return {"status": True, "action": "esc", "message": "Tombol Esc berhasil ditekan sayang! 🖥️"}

    # 5.0.2. Navigasi Presentasi PowerPoint (PPT)
    elif act in ("next_slide", "next_ppt", "slide_next", "maju_ppt", "ppt_next"):
        slideshow_hwnd, editor_hwnd = find_powerpoint_windows()
        if slideshow_hwnd:
            activate_window_safely(slideshow_hwnd)
            time.sleep(0.02)
        elif editor_hwnd:
            activate_window_safely(editor_hwnd)
            time.sleep(0.02)
        press_vk(VK_RIGHT)
        return {"status": True, "action": "next_slide", "message": "Slide presentasi berikutnya (Next Slide) berhasil sayang! ⏭️📊"}
    elif act in ("prev_slide", "prev_ppt", "slide_prev", "mundur_ppt", "ppt_prev"):
        slideshow_hwnd, editor_hwnd = find_powerpoint_windows()
        if slideshow_hwnd:
            activate_window_safely(slideshow_hwnd)
            time.sleep(0.02)
        elif editor_hwnd:
            activate_window_safely(editor_hwnd)
            time.sleep(0.02)
        press_vk(VK_LEFT)
        return {"status": True, "action": "prev_slide", "message": "Slide presentasi sebelumnya (Prev Slide) berhasil sayang! ⏮️📊"}
    elif act in ("start_ppt", "slideshow", "mulai_ppt", "ppt_start", "slide_start"):
        slideshow_hwnd, editor_hwnd = find_powerpoint_windows()
        if slideshow_hwnd:
            activate_window_safely(slideshow_hwnd)
            return {"status": True, "action": "start_ppt", "message": "Slide Show PowerPoint sudah berjalan dan difokuskan sayang! 📽️✨"}
        elif editor_hwnd:
            activate_window_safely(editor_hwnd)
            time.sleep(0.1)
            press_vk(VK_F5)
            return {"status": True, "action": "start_ppt", "message": "Slide Show PowerPoint (F5) sudah Mahiru mulai sayang! 📽️✨"}
        else:
            subprocess.Popen("start powerpnt", shell=True)
            time.sleep(1.5)
            slideshow_hwnd, editor_hwnd = find_powerpoint_windows()
            if editor_hwnd:
                activate_window_safely(editor_hwnd)
                time.sleep(0.1)
                press_vk(VK_F5)
            return {"status": True, "action": "start_ppt", "message": "PowerPoint dibuka dan disiapkan untuk presentasi ya sayang! 📽️"}

    # 5.0.3. Smart Window & Tab Switcher (e.g. Canva, YouTube, Chrome)
    elif act in ("switch_window", "focus_tab", "switch_tab", "focus_window"):
        target_name = param or "canva"
        msg = switch_to_tab_or_window(target_name, fullscreen_after=False)
        return {"status": True, "action": "switch_window", "message": msg}
    elif act in ("switch_window_fullscreen", "focus_fullscreen"):
        target_name = param or "canva"
        msg = switch_to_tab_or_window(target_name, fullscreen_after=True)
        return {"status": True, "action": "switch_window_fullscreen", "message": msg}
    elif act in ("canva_fullscreen", "present_canva", "ctrl_alt_p"):
        press_combination(VK_CONTROL, VK_MENU, 0x50)
        return {"status": True, "action": "canva_fullscreen", "message": "Canva Full Screen Presentasi (Ctrl+Alt+P) sudah Mahiru aktifkan sayang! 🎨✨"}
    elif act in ("close_app", "kill_app"):
        raw_target = (param or "").strip().lower()
        proc_map = {
            "chrome": "chrome.exe",
            "google chrome": "chrome.exe",
            "browser": "chrome.exe",
            "edge": "msedge.exe",
            "ms edge": "msedge.exe",
            "microsoft edge": "msedge.exe",
            "msedge": "msedge.exe",
            "spotify": "spotify.exe",
            "word": "winword.exe",
            "ms word": "winword.exe",
            "microsoft word": "winword.exe",
            "winword": "winword.exe",
            "excel": "excel.exe",
            "ms excel": "excel.exe",
            "microsoft excel": "excel.exe",
            "powerpoint": "powerpnt.exe",
            "ppt": "powerpnt.exe",
            "ms powerpoint": "powerpnt.exe",
            "vscode": "code.exe",
            "vs code": "code.exe",
            "code": "code.exe",
            "notepad": "notepad.exe",
            "catatan": "notepad.exe",
            "calc": "CalculatorApp.exe",
            "kalkulator": "CalculatorApp.exe",
            "calculator": "CalculatorApp.exe",
            "discord": "discord.exe",
            "steam": "steam.exe",
            "opera": "opera.exe",
            "android studio": "studio64.exe",
            "studio": "studio64.exe",
            "android": "studio64.exe",
            "virtualbox": "VirtualBox.exe",
            "virtual box": "VirtualBox.exe",
            "vbox": "VirtualBox.exe",
            "blender": "blender.exe"
        }
        if raw_target in ("wsl", "ubuntu", "linux"):
            try:
                subprocess.run("wsl --shutdown", shell=True, timeout=5)
                return {"status": True, "action": "close_app", "message": "WSL (Linux Ubuntu) di laptop sudah Mahiru shutdown ya sayang! ❌"}
            except Exception as e:
                return {"status": False, "message": f"Gagal shutdown WSL: {e}"}

        target_exe = None
        for k, v in proc_map.items():
            if k == raw_target or raw_target.startswith(k) or k in raw_target:
                target_exe = v
                break

        # Lindungi core process Mahiru & terminal
        forbidden = ["python.exe", "pythonw.exe", "node.exe", "cmd.exe", "powershell.exe", "hermes.exe"]
        if target_exe in forbidden or any(f in raw_target for f in forbidden):
            return {"status": False, "message": "Aplikasi server Mahiru tidak boleh ditutup sayang!"}

        if target_exe:
            try:
                subprocess.run(f"taskkill /IM {target_exe} /F", shell=True, timeout=5)
                return {"status": True, "action": "close_app", "message": f"Aplikasi {raw_target.title()} di laptop sudah Mahiru tutupkan rapi ya sayang! ❌"}
            except Exception as e:
                return {"status": False, "message": f"Gagal menutup aplikasi {raw_target}: {e}"}
        else:
            # Fallback jika nama app tidak terdaftar: Alt+F4 pada jendela aktif
            user32.keybd_event(VK_MENU, 0, 0, 0)
            user32.keybd_event(VK_F4, 0, 0, 0)
            time.sleep(0.02)
            user32.keybd_event(VK_F4, 0, KEYEVENTF_KEYUP, 0)
            user32.keybd_event(VK_MENU, 0, KEYEVENTF_KEYUP, 0)
            return {"status": True, "action": "close_window", "message": f"Jendela aktif di laptop sudah Mahiru tutupkan! ❌"}
    elif act in ("close_window", "alt_f4"):
        user32.keybd_event(VK_MENU, 0, 0, 0)
        user32.keybd_event(VK_F4, 0, 0, 0)
        time.sleep(0.02)
        user32.keybd_event(VK_F4, 0, KEYEVENTF_KEYUP, 0)
        user32.keybd_event(VK_MENU, 0, KEYEVENTF_KEYUP, 0)
        return {"status": True, "action": "close_window", "message": "Jendela aktif di laptop sudah Mahiru tutupkan! ❌"}

    # 6. Jalankan Shell Command Khusus
    elif act in ("cmd", "run_command", "shell"):
        if not param:
            return {"status": False, "message": "Command tidak boleh kosong"}
        try:
            res = subprocess.run(param, shell=True, capture_output=True, text=True, timeout=15)
            out = (res.stdout or res.stderr or "Perintah selesai tanpa output").strip()
            if len(out) > 500:
                out = out[:500] + "..."
            return {"status": True, "action": "cmd", "message": f"Hasil eksekusi command:\n{out}"}
        except subprocess.TimeoutExpired:
            return {"status": False, "message": "Perintah memakan waktu terlalu lama (timeout 15 detik)"}
        except Exception as e:
            return {"status": False, "message": f"Gagal menjalankan perintah: {e}"}

    # 7. Pemutar Musik Spotify (URI Search, Focus & Auto-Play)
    elif act in ("play_spotify", "spotify"):
        clean_param = (param or "").strip()
        if not clean_param:
            subprocess.Popen("start spotify:", shell=True)
            return {"status": True, "action": "play_spotify", "message": "Spotify di laptop sudah Mahiru bukakan ya sayang! 🎵💚"}
        return media_queue_mgr.play_track(clean_param, platform="spotify")

    # 7.1. Fitur Ringing Laptop (Alarm Pencarian Laptop Saling Mengontrol)
    elif act in ("ring_laptop", "ring", "alarm_pelan", "dering_pelan", "cari_laptop", "bunyikan_laptop"):
        _ringing_active = True
        press_vk(VK_VOLUME_UP, times=50)

        def _ring_worker_pelan():
            global _ringing_active
            import winsound
            ring_sound = r"C:\Windows\Media\Ring01.wav"
            if not os.path.exists(ring_sound):
                ring_sound = r"C:\Windows\Media\Alarm01.wav"
            try:
                winsound.PlaySound(ring_sound, winsound.SND_FILENAME | winsound.SND_ASYNC | winsound.SND_LOOP)
            except Exception as e:
                print(f"[Ringing Laptop Error]: {e}")
            end_time = time.time() + 45
            while _ringing_active and time.time() < end_time:
                time.sleep(0.5)
            _ringing_active = False
            try:
                winsound.PlaySound(None, winsound.SND_PURGE)
            except Exception:
                pass

        _ringing_thread = threading.Thread(target=_ring_worker_pelan, daemon=True)
        _ringing_thread.start()

        return {
            "status": True,
            "action": "ring_laptop",
            "message": "Laptop sekarang sedang berdering pelan (nada dering Windows) 🔔 Segera temukan laptopmu ya Ferdinand-kun~"
        }

    elif act in ("alarm_keras", "loud_alarm_laptop", "alarm_darurat", "sirine_laptop", "loud_alarm"):
        _ringing_active = True
        press_vk(VK_VOLUME_UP, times=50)

        def _ring_worker_keras():
            global _ringing_active
            import winsound
            siren_file = os.path.join(os.path.dirname(__file__), "loud_alarm_siren.wav")
            if not os.path.exists(siren_file):
                siren_file = r"C:\Windows\Media\Alarm01.wav"
            try:
                winsound.PlaySound(siren_file, winsound.SND_FILENAME | winsound.SND_ASYNC | winsound.SND_LOOP)
            except Exception as e:
                print(f"[Loud Alarm Error]: {e}")
            end_time = time.time() + 60
            while _ringing_active and time.time() < end_time:
                time.sleep(0.5)
            _ringing_active = False
            try:
                winsound.PlaySound(None, winsound.SND_PURGE)
            except Exception:
                pass

        _ringing_thread = threading.Thread(target=_ring_worker_keras, daemon=True)
        _ringing_thread.start()

        return {
            "status": True,
            "action": "alarm_keras",
            "message": "🚨 ALARM KERAS LAPTOP AKTIF! Sirine darurat berkumandang kencang dengan volume maksimal! 📢"
        }

    elif act in ("stop_ring_laptop", "stop_ring", "stop_alarm", "mati_alarm", "diam_laptop"):
        _ringing_active = False
        try:
            import winsound
            winsound.PlaySound(None, winsound.SND_PURGE)
        except Exception:
            pass
        return {
            "status": True,
            "action": "stop_ring_laptop",
            "message": "Alarm laptop berhasil dimatikan Ferdinand-kun! 🔕✨"
        }

    elif act in ("screen_off", "gelapkan_layar", "matiin_layar", "display_off"):
        try:
            ES_CONTINUOUS = 0x80000000
            ES_SYSTEM_REQUIRED = 0x00000001
            ES_AWAYMODE_REQUIRED = 0x00000040
            ctypes.windll.kernel32.SetThreadExecutionState(ES_CONTINUOUS | ES_SYSTEM_REQUIRED | ES_AWAYMODE_REQUIRED)
            user32.PostMessageW(0xFFFF, 0x0112, 0xF170, 2)
            return {"status": True, "action": "screen_off", "message": "Layar laptop sudah Mahiru gelapkan ya sayang! CPU, Wi-Fi & server tetap standby 24/7. 🌑✨"}
        except Exception as e:
            return {"status": False, "message": f"Gagal menggelapkan layar: {e}"}

    elif act in ("screen_on", "nyalakan_layar", "terangkan_layar", "display_on", "wake_screen"):
        try:
            # 1. Reset display idle timer di Windows kernel
            ES_CONTINUOUS = 0x80000000
            ES_SYSTEM_REQUIRED = 0x00000001
            ES_DISPLAY_REQUIRED = 0x00000002
            ctypes.windll.kernel32.SetThreadExecutionState(ES_CONTINUOUS | ES_DISPLAY_REQUIRED | ES_SYSTEM_REQUIRED)

            # 2. Pesan display power on
            user32.PostMessageW(0xFFFF, 0x0112, 0xF170, -1)
            time.sleep(0.05)

            # 3. Gerakan mouse besar (melewati filter jitter Windows 11)
            user32.mouse_event(0x0001, 150, 150, 0, 0)
            time.sleep(0.05)
            user32.mouse_event(0x0001, -150, -150, 0, 0)
            time.sleep(0.05)

            # 4. Hardware scancode Shift key (0x2A = Left Shift)
            user32.keybd_event(0x10, 0x2A, 0, 0)
            time.sleep(0.05)
            user32.keybd_event(0x10, 0x2A, KEYEVENTF_KEYUP, 0)

            # 5. Simulasi klik kiri
            user32.mouse_event(0x0002, 0, 0, 0, 0)
            time.sleep(0.02)
            user32.mouse_event(0x0004, 0, 0, 0, 0)

            return {"status": True, "action": "screen_on", "message": "Layar laptop sudah Mahiru nyalakan kembali sayang! ☀️✨"}
        except Exception as e:
            return {"status": False, "message": f"Gagal menyalakan layar: {e}"}

    elif act == "sleep":
        try:
            # 1. Kunci agar sistem & jaringan tidak suspend saat layar mati (Away Mode)
            ES_CONTINUOUS = 0x80000000
            ES_SYSTEM_REQUIRED = 0x00000001
            ES_AWAYMODE_REQUIRED = 0x00000040
            ctypes.windll.kernel32.SetThreadExecutionState(ES_CONTINUOUS | ES_SYSTEM_REQUIRED | ES_AWAYMODE_REQUIRED)

            # 2. Matikan daya layar (non-blocking PostMessageW agar tidak timeout).
            # Layar mati total hemat daya, tanpa LockWorkStation agar koneksi Wi-Fi/Tailscale & Server 8000/8002 tidak diputus Windows!
            user32.PostMessageW(0xFFFF, 0x0112, 0xF170, 2)
            return {"status": True, "action": "sleep", "message": "Laptop sayang sudah Mahiru tidurkan (layar mati hemat daya, sistem & server tetap standby) ya... Selamat istirahat sayangku~ 💤💕"}
        except Exception as e:
            return {"status": False, "message": f"Gagal sleep laptop: {e}"}
    elif act == "lock":
        try:
            user32.LockWorkStation()
            return {"status": True, "action": "lock", "message": "Layar laptop telah berhasil dikunci demi keamanan sayang! 🔒"}
        except Exception as e:
            return {"status": False, "message": f"Gagal mengunci layar laptop: {e}"}
    elif act == "unlock":
        password = param.strip() if param else "Robotkeren1234567@"
        def _do_unlock():
            try:
                # 1. Kembalikan execution state
                ES_CONTINUOUS = 0x80000000
                ctypes.windll.kernel32.SetThreadExecutionState(ES_CONTINUOUS)

                # 2. Nyalakan display & bangunkan monitor dengan mouse move
                user32.PostMessageW(0xFFFF, 0x0112, 0xF170, -1)
                time.sleep(0.1)
                user32.mouse_event(0x0001, 0, 2, 0, 0)
                time.sleep(0.05)
                user32.mouse_event(0x0001, 0, -2, 0, 0)
                time.sleep(0.3)
            except Exception as e:
                print("Wake monitor error:", e)

            # 3. Simulasi wakeup & navigasi ke menu password (Lock Key / Sign-in options) via VBScript SendKeys
            vbs_code = f'''Set WshShell = CreateObject("WScript.Shell")
' 1. Bangunkan layar & dismiss lock screen wallpaper
WshShell.SendKeys " "
WScript.Sleep 1200
WshShell.SendKeys " "
WScript.Sleep 800

' 2. Buka menu Sign-in options jika layar default PIN
WshShell.SendKeys "{{TAB}}"
WScript.Sleep 250
WshShell.SendKeys "{{TAB}}"
WScript.Sleep 250
WshShell.SendKeys " "
WScript.Sleep 600

' 3. Pindah ke ikon Password (kunci / lock key) dan aktifkan
WshShell.SendKeys "{{TAB}}"
WScript.Sleep 250
WshShell.SendKeys " "
WScript.Sleep 1000

' 4. Masukkan password karakter per karakter agar tidak drop
pwd = "{password}"
For i = 1 To Len(pwd)
    ch = Mid(pwd, i, 1)
    WshShell.SendKeys ch
    WScript.Sleep 50
Next
WScript.Sleep 400
WshShell.SendKeys "~"
'''
            temp_vbs = os.path.join(tempfile.gettempdir(), f"unlock_{int(time.time()*1000)}.vbs")
            try:
                with open(temp_vbs, "w", encoding="utf-8") as f:
                    f.write(vbs_code)
                subprocess.run(["cscript", "//nologo", temp_vbs], timeout=15)
            except Exception as e:
                print("Unlock script error:", e)
            finally:
                if os.path.exists(temp_vbs):
                    try:
                        os.remove(temp_vbs)
                    except Exception:
                        pass

        threading.Thread(target=_do_unlock, daemon=True).start()
        return {
            "status": True,
            "action": "unlock",
            "message": "Mahiru sedang membukakan kunci laptop sayang via lock key password ya... Ditunggu sebentar ya sayangku~ 🔓✨"
        }
    elif act == "shutdown":
        subprocess.Popen(["shutdown", "/s", "/t", "10"], shell=True)
        return {"status": True, "action": "shutdown", "message": "Laptop sayang akan dimatikan dalam 10 detik. Mahiru pamit istirahat ya~ 💕"}
    elif act == "cancel_shutdown":
        subprocess.Popen(["shutdown", "/a"], shell=True)
        return {"status": True, "action": "cancel_shutdown", "message": "Proses shutdown laptop berhasil dibatalkan! Mahiru tetap online menemani sayang~"}
    elif act == "restart":
        subprocess.Popen(["shutdown", "/r", "/t", "10"], shell=True)
        return {"status": True, "action": "restart", "message": "Laptop sedang direstart dalam 10 detik..."}
    elif act in ("cctv", "camera", "camera_snapshot", "snapshot_camera", "foto_kamera"):
        img_bytes = capture_camera_frame_bytes()
        if img_bytes:
            out_path = os.path.join(PROJECT_DIR, "frontend", "assets", "camera_snapshot.jpg")
            try:
                with open(out_path, "wb") as f:
                    f.write(img_bytes)
                return {
                    "status": True,
                    "action": "camera_snapshot",
                    "image_path": out_path,
                    "image_url": "/static/assets/camera_snapshot.jpg",
                    "message": "Foto dari kamera laptop berhasil diambil ya sayang! 📷🌸"
                }
            except Exception as e:
                return {"status": False, "message": f"Gagal menyimpan foto kamera: {e}"}
        else:
            return {"status": False, "message": "Gagal mengakses kamera laptop (pastikan tidak sedang dipakai aplikasi lain)."}
    elif act == "active_window":
        active_win = get_active_window_title()
        return {"status": True, "action": "active_window", "message": f"Jendela yang sedang dibuka di laptop: {active_win}"}
    else:
        raise HTTPException(status_code=400, detail=f"Action '{act}' tidak dikenal")

@app.get("/api/windows")
def get_windows_list():
    windows = []
    WNDENUMPROC = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_int, ctypes.c_int)
    def enum_cb(hwnd, lparam):
        if user32.IsWindowVisible(hwnd):
            length = user32.GetWindowTextLengthW(hwnd)
            if length > 0:
                buff = ctypes.create_unicode_buffer(length + 1)
                user32.GetWindowTextW(hwnd, buff, length + 1)
                title = buff.value.strip()
                if title and title not in ("Program Manager", "Settings", "Windows Input Experience", "Cua.AgentCursorOverlay.default"):
                    windows.append({"hwnd": hwnd, "title": title})
        return True
    user32.EnumWindows(WNDENUMPROC(enum_cb), 0)
    return {"status": True, "windows": windows[:15]}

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

def trim_omnivoice_onset_artifact(audio_data, sr=24000):
    """Mendeteksi dan memotong burst onset artifact awal (0.1-0.3s) serta jeda hening
    sebelum vokal kalimat sesungguhnya dimulai, dengan fade-in 20ms halus."""
    import numpy as np
    win_len = int(sr * 0.05)
    num_windows = len(audio_data) // win_len
    rms_arr = np.array([
        np.sqrt(np.mean(audio_data[i*win_len:(i+1)*win_len]**2))
        for i in range(min(num_windows, int(3.0 * sr / win_len)))
    ])
    valley_idx = -1
    for i in range(1, len(rms_arr) - 2):
        if rms_arr[i] < 0.005 and rms_arr[i+1] < 0.005:
            valley_idx = i
            break
            
    cut_sample = 0
    if valley_idx != -1:
        speech_start_win = -1
        for j in range(valley_idx, len(rms_arr)):
            if rms_arr[j] > 0.012:
                speech_start_win = j
                break
        if speech_start_win != -1:
            cut_sample = max(0, int((speech_start_win - 1) * win_len))
    if cut_sample == 0:
        for i in range(len(rms_arr)):
            if rms_arr[i] > 0.012:
                cut_sample = max(0, int((i - 1) * win_len))
                break
                
    trimmed = audio_data[cut_sample:].copy()
    
    # 20ms cosine fade-in halus anti-klik
    fade_in_len = int(sr * 0.02)
    if len(trimmed) > fade_in_len:
        fade_curve = 0.5 * (1 - np.cos(np.linspace(0, np.pi, fade_in_len)))
        trimmed[:fade_in_len] *= fade_curve
        
    # 12ms cosine fade-out halus anti-klik di ujung kalimat (tidak memotong vokal/suku kata akhir)
    fade_out_len = int(sr * 0.012)
    if len(trimmed) > fade_out_len:
        fade_out_curve = 0.5 * (1 + np.cos(np.linspace(0, np.pi, fade_out_len)))
        trimmed[-fade_out_len:] *= fade_out_curve
        
    return trimmed

@app.post("/api/rvc_voice")
async def generate_rvc_voice(req: VoiceRequest):
    text = req.text.strip()
    if not text:
        raise HTTPException(status_code=400, detail="Text is empty")
    
    clean_text = sanitize_japanese_tts_text(text)
    
    # Mendukung kalimat panjang utuh hingga 320 karakter (~10-25 detik).
    # HANYA memotong jika melebihi 320 karakter, dan HANYA di akhir kalimat utuh (。), JANGAN di koma!
    if len(clean_text) > 320:
        cut = clean_text[:320]
        idx = cut.rfind("。")
        if idx >= 80:
            clean_text = cut[:idx + 1].strip()
        else:
            clean_text = cut.strip()
        
    temp_dir = tempfile.gettempdir()
    now_ts = int(time.time() * 1000)
    raw_wav = os.path.join(temp_dir, f"mahiru_omni_{now_ts}.wav")
    out_mp3 = os.path.join(temp_dir, f"mahiru_voice_{now_ts}.mp3")

    # Deteksi bahasa teks & emosi vokal
    is_japanese = bool(re.search(r'[぀-ゟ゠-ヿ一-鿿]', clean_text))
    target_lang = "japanese" if is_japanese else "indonesian"
    emotion = resolve_mahiru_emotion(clean_text, req.mood)

    # 1. PRIORITAS UTAMA: OmniVoice MURNI (CV: Manaka Iwami / Mahiru Shiina)
    # Menggunakan prompt emas 22 September (mahiru_prompt_6s.wav) 24kHz passthrough tanpa RVC tumpang-tindih
    active_prompt = omnivoice_prompts.get("golden") or omnivoice_prompts.get("gentle") or (list(omnivoice_prompts.values())[0] if omnivoice_prompts else None)
    if omnivoice_model is not None and active_prompt is not None:
        try:
            def _run_omnivoice_pure():
                # Step 1: Zero-Shot Emotional Prosody Synthesis (OmniVoice num_step=16 untuk trajectory halus & nafas alami)
                audio_arr = omnivoice_model.generate(
                    text=clean_text,
                    language=target_lang,
                    voice_clone_prompt=active_prompt,
                    num_step=16
                )
                import soundfile as sf
                
                # Step 1.5: Pangkas onset blip dan jeda hening awal secara presisi
                cleaned_audio = trim_omnivoice_onset_artifact(audio_arr[0], sr=24000)
                sf.write(raw_wav, cleaned_audio, 24000)

                # Step 2: High Quality Studio Mastering MP3 (24kHz passthrough murni, tanpa distorsi RVC / filter pemotong vokal)
                ffmpeg_cmd = [
                    "ffmpeg", "-y", "-i", raw_wav,
                    "-af", "volume=1.05",
                    "-c:a", "libmp3lame", "-b:a", "192k", "-q:a", "1",
                    out_mp3
                ]
                subprocess.run(
                    ffmpeg_cmd,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    check=True
                )
                if os.path.exists(raw_wav):
                    try: os.remove(raw_wav)
                    except Exception: pass
                return out_mp3

            final_path = await asyncio.to_thread(_run_omnivoice_pure)
            if os.path.exists(final_path) and os.path.getsize(final_path) > 1000:
                return FileResponse(final_path, media_type="audio/mpeg")
        except Exception as e:
            print(f"⚠️ [Mahiru Agent] OmniVoice synthesis note ({emotion}), fallback ke EdgeTTS+RVC:", e)

    # 2. FALLBACK: Edge-TTS + RVC 5200s (Hanya aktif jika OmniVoice error / VRAM penuh).
    # Nanami +8Hz/+0% (JP), Gadis +16Hz/+2% (ID). pitch_shift 0 JP / 1 ID.
    edge_in = os.path.join(temp_dir, f"edge_{now_ts}.mp3")
    edge_wav = os.path.join(temp_dir, f"edge_{now_ts}.wav")
    try:
        import edge_tts
        tts_voice = "ja-JP-NanamiNeural" if is_japanese else "id-ID-GadisNeural"
        pitch = "+8Hz" if is_japanese else "+16Hz"
        rate = "+0%" if is_japanese else "+2%"
            
        comm = edge_tts.Communicate(clean_text, tts_voice, pitch=pitch, rate=rate)
        await comm.save(edge_in)
        
        subprocess.run(["ffmpeg", "-y", "-i", edge_in, edge_wav], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True)
        
        if rvc_converter:
            pitch_shift = 0 if is_japanese else 1
            rvc_converter.apply_conf(
                tag="mahiru_5200",
                file_model=MODEL_PATH,
                pitch_algo="rmvpe+",
                pitch_lvl=pitch_shift,
                file_index=INDEX_PATH if os.path.exists(INDEX_PATH) else "",
                index_influence=0.40,
                respiration_median_filtering=3,
                envelope_ratio=0.25,
                consonant_breath_protection=0.33
            )
            res = await asyncio.to_thread(rvc_converter, edge_wav, "mahiru_5200", overwrite=True)
            out_file = res[0] if isinstance(res, list) and res else edge_wav
            subprocess.run([
                "ffmpeg", "-y", "-i", out_file,
                "-af", "volume=1.05",
                "-c:a", "libmp3lame", "-b:a", "192k", "-q:a", "1",
                out_mp3
            ], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True)
            if os.path.exists(out_mp3) and os.path.getsize(out_mp3) > 1000:
                return FileResponse(out_mp3, media_type="audio/mpeg")
        
        if os.path.exists(edge_in) and os.path.getsize(edge_in) > 1000:
            return FileResponse(edge_in, media_type="audio/mpeg")
    except Exception as e:
        print("🌸 [Mahiru Agent] Voice generation fallback note:", e)
        if os.path.exists(edge_in) and os.path.getsize(edge_in) > 1000:
            return FileResponse(edge_in, media_type="audio/mpeg")
        raise HTTPException(status_code=500, detail=str(e))

@app.get("/api/camera/snapshot")
def get_camera_snapshot():
    snap_path = os.path.join(PROJECT_DIR, "frontend", "assets", "camera_snapshot.jpg")
    img_bytes = capture_camera_frame_bytes()
    if img_bytes:
        try:
            with open(snap_path, "wb") as f:
                f.write(img_bytes)
        except Exception:
            pass
        from fastapi.responses import Response
        return Response(content=img_bytes, media_type="image/jpeg")
    
    # Fallback to existing snapshot if camera is busy / streaming
    if os.path.exists(snap_path) and os.path.getsize(snap_path) > 100:
        try:
            with open(snap_path, "rb") as f:
                cached = f.read()
            from fastapi.responses import Response
            return Response(content=cached, media_type="image/jpeg")
        except Exception:
            pass

    raise HTTPException(status_code=503, detail="Kamera laptop sedang sibuk atau tidak tersedia.")

@app.get("/api/camera/download")
def download_camera_snapshot():
    snap_path = os.path.join(PROJECT_DIR, "frontend", "assets", "camera_snapshot.jpg")
    img_bytes = None
    # Prioritaskan snapshot yang sudah tersimpan agar instan dan tidak berebut device DirectShow dengan stream
    if os.path.exists(snap_path) and os.path.getsize(snap_path) > 100:
        try:
            with open(snap_path, "rb") as f:
                img_bytes = f.read()
        except Exception:
            img_bytes = None

    if not img_bytes:
        try:
            img_bytes = capture_camera_frame_bytes()
            if img_bytes:
                with open(snap_path, "wb") as f:
                    f.write(img_bytes)
        except Exception as e:
            print("[Download Camera Error]:", e)

    if img_bytes:
        from fastapi.responses import Response
        ts_str = time.strftime("%Y%m%d_%H%M%S")
        return Response(
            content=img_bytes,
            media_type="image/jpeg",
            headers={
                "Content-Disposition": f'attachment; filename="mahiru_cctv_{ts_str}.jpg"',
                "Cache-Control": "no-cache"
            }
        )
    raise HTTPException(status_code=503, detail="Kamera laptop sedang sibuk dan belum ada snapshot.")

@app.post("/api/camera/stop")
def stop_camera():
    camera_mgr.stop_stream()
    return {"status": True, "message": "Kamera laptop berhasil dimatikan."}

@app.get("/api/camera/stream")
def get_camera_stream():
    def gen_frames():
        camera_mgr.stop_stream()
        time.sleep(0.2)
        cmd = [
            "ffmpeg", "-y",
            "-f", "dshow",
            "-vcodec", "mjpeg",
            "-video_size", "640x480",
            "-framerate", "30",
            "-i", "video=HP Wide Vision HD Camera",
            "-f", "image2pipe",
            "-vcodec", "mjpeg",
            "-"
        ]
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        with camera_mgr.lock:
            camera_mgr.active_proc = proc
        buf = b""
        try:
            while True:
                chunk = proc.stdout.read(8192)
                if not chunk:
                    break
                buf += chunk
                while True:
                    a = buf.find(bytes([0xff, 0xd8]))
                    if a == -1:
                        buf = buf[-1:] if buf.endswith(bytes([0xff])) else b""
                        break
                    if a > 0:
                        buf = buf[a:]
                        a = 0
                    b = buf.find(bytes([0xff, 0xd9]), a + 2)
                    if b == -1:
                        break
                    frame = buf[a:b+2]
                    buf = buf[b+2:]
                    hdr = b"--frame" + bytes([13, 10]) + b"Content-Type: image/jpeg" + bytes([13, 10]) + b"Content-Length: " + str(len(frame)).encode() + bytes([13, 10, 13, 10])
                    yield hdr + frame + bytes([13, 10])
        finally:
            try:
                subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], capture_output=True, timeout=2)
            except Exception:
                pass
            with camera_mgr.lock:
                if camera_mgr.active_proc == proc:
                    camera_mgr.active_proc = None

    return StreamingResponse(gen_frames(), media_type="multipart/x-mixed-replace; boundary=frame")

# =========================================================================
# CCTV AUDIO DETECTION & TWO-WAY INTERCOM (PUSH-TO-TALK)
# =========================================================================
import struct
import math

class AudioMonitor:
    def __init__(self):
        self.lock = threading.RLock()
        self.current_db = -80.0
        self.peak_db = -80.0
        self.sound_detected = False
        self.running = False
        self.proc = None
        self.last_sound_time = 0
        self.is_streaming_active = False

    def update_from_external_pcm(self, raw_bytes: bytes):
        """Update audio level directly from active live stream without separate ffmpeg capture."""
        if not raw_bytes:
            return
        try:
            samples = struct.unpack(f"<{len(raw_bytes)//2}h", raw_bytes)
            if not samples:
                return
            sum_sq = sum(s*s for s in samples)
            rms = math.sqrt(sum_sq / len(samples))
            db = 20 * math.log10(rms + 1e-9)
            norm_db = max(-80.0, min(0.0, db - 90.0))
            with self.lock:
                self.current_db = round(norm_db, 1)
                self.peak_db = max(self.peak_db, self.current_db)
                now = time.time()
                if norm_db > -55.0:
                    self.last_sound_time = now
                    self.sound_detected = True
                else:
                    self.sound_detected = (now - self.last_sound_time) < 2.0
        except Exception:
            pass

    def start(self):
        with self.lock:
            if self.running or self.is_streaming_active:
                return
            self.running = True
            t = threading.Thread(target=self._worker, daemon=True)
            t.start()

    def _worker(self):
        cmd = [
            "ffmpeg", "-y", "-f", "dshow",
            "-rtbufsize", "100M", "-thread_queue_size", "1024",
            "-i", "audio=Microphone Array (Intel® Smart Sound Technology for Digital Microphones)",
            "-af", "pan=mono|c0=c0, highpass=f=80",
            "-f", "s16le", "-ar", "48000",
            "-"
        ]
        try:
            self.proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
            while self.running and not self.is_streaming_active and self.proc and self.proc.poll() is None:
                raw = self.proc.stdout.read(9600) # 0.1s @ 48kHz mono 16-bit
                if not raw:
                    break
                self.update_from_external_pcm(raw)
        except Exception:
            pass
        finally:
            self._cleanup()

    def _cleanup(self):
        if self.proc:
            try:
                subprocess.run(["taskkill", "/F", "/T", "/PID", str(self.proc.pid)], capture_output=True, timeout=2)
            except Exception:
                pass
            self.proc = None

    def stop(self):
        self.running = False
        self._cleanup()

    def get_status(self):
        if not self.running and not self.is_streaming_active:
            self.start()
        return {
            "status": True,
            "db": self.current_db,
            "peak_db": self.peak_db,
            "sound_detected": self.sound_detected,
            "status_text": "Suara Terdeteksi! 🎙️" if self.sound_detected else "Ruangan Tenang 🤫"
        }

audio_monitor = AudioMonitor()
audio_monitor.start()

@app.get("/api/camera/audio_status")
def get_camera_audio_status():
    return audio_monitor.get_status()

class CctvAudioBroadcaster:
    """Broadcaster audio CCTV mikrofon laptop terpusat (Singleton DirectShow)
    Semua koneksi WebSocket HP/Browser berbagi satu feed audio PCM yang sama,
    mencegah perebutan device hardware DirectShow yang menyebabkan gema & suara ngadet."""
    def __init__(self):
        self.lock = threading.Lock()
        self.clients = set()
        self.proc = None
        self.worker_thread = None
        self.running = False
        self.loop = None

    def add_client(self, ws: WebSocket, loop: asyncio.AbstractEventLoop):
        with self.lock:
            self.clients.add(ws)
            self.loop = loop
            if not self.running:
                self._start_capture()

    def remove_client(self, ws: WebSocket):
        with self.lock:
            self.clients.discard(ws)
            if not self.clients and self.running:
                self._stop_capture()

    def _start_capture(self):
        # Hentikan audio_monitor agar device DirectShow tidak diperebutkan
        audio_monitor.is_streaming_active = True
        audio_monitor.stop()
        time.sleep(0.35) # Jeda waktu agar DirectShow Windows melepaskan handle audio secara bersih
        self.running = True
        self.worker_thread = threading.Thread(target=self._worker, daemon=True)
        self.worker_thread.start()

    def _stop_capture(self):
        self.running = False
        if self.proc:
            try:
                subprocess.run(["taskkill", "/F", "/PID", str(self.proc.pid)], capture_output=True, timeout=2)
            except Exception:
                pass
            self.proc = None
        audio_monitor.is_streaming_active = False
        audio_monitor.start()

    def _worker(self):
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
        try:
            self.proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
            # Buang 3 paket awal (warmup)
            for _ in range(3):
                if not self.running or not self.proc:
                    break
                self.proc.stdout.read(9600)

            while self.running and self.proc and self.proc.poll() is None:
                chunk = self.proc.stdout.read(9600)  # 100ms chunk (4800 samples * 2 bytes) @ 48kHz mono 16-bit
                if not chunk:
                    break
                audio_monitor.update_from_external_pcm(chunk)
                with self.lock:
                    active = list(self.clients)
                if not active:
                    break
                for client in active:
                    try:
                        asyncio.run_coroutine_threadsafe(client.send_bytes(chunk), self.loop)
                    except Exception:
                        pass
        except Exception as e:
            print("[CctvAudioBroadcaster Worker Error]:", e)
        finally:
            with self.lock:
                self._stop_capture()

cctv_broadcaster = CctvAudioBroadcaster()

@app.websocket("/ws/camera/live_audio")
async def websocket_camera_live_audio(ws: WebSocket):
    await ws.accept()
    loop = asyncio.get_running_loop()
    cctv_broadcaster.add_client(ws, loop)
    try:
        while True:
            msg = await ws.receive()
            if msg.get("type") == "websocket.disconnect":
                break
    except Exception:
        pass
    finally:
        cctv_broadcaster.remove_client(ws)

@app.post("/api/camera/talk")
async def camera_two_way_talk(request: Request):
    """Menerima audio dari HP/Frontend dan langsung memutarnya lewat speaker laptop (Two-Way Intercom)."""
    try:
        data = await request.body()
        if not data or len(data) < 100:
            raise HTTPException(status_code=400, detail="Data audio kosong")
        
        tmp_audio = os.path.join(tempfile.gettempdir(), f"cctv_talk_{int(time.time()*1000)}.webm")
        with open(tmp_audio, "wb") as f:
            f.write(data)
        
        def _play():
            try:
                # Putar ucapan user di speaker laptop dengan cepat & jernih
                subprocess.run(["ffplay", "-nodisp", "-autoexit", "-loglevel", "quiet", "-volume", "100", tmp_audio], timeout=15)
            except Exception as e:
                print("[Two-Way Audio Play Error]:", e)
            finally:
                if os.path.exists(tmp_audio):
                    try: os.remove(tmp_audio)
                    except Exception: pass
        
        threading.Thread(target=_play, daemon=True).start()
        return {"status": True, "message": "Suaramu berhasil disuarakan lewat speaker laptop! 📢✨"}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Gagal memutar suara di speaker laptop: {e}")

# =========================================================================
# CCTV CAMERA RECORDING (VIDEO KAMERA + AUDIO MIC KE MP4)
# =========================================================================
class CameraRecordManager:
    def __init__(self):
        self.lock = threading.RLock()
        self.record_proc = None
        self.record_filepath = None
        self.record_start_time = 0

    def start_record(self, out_path: str) -> bool:
        with self.lock:
            if self.record_proc:
                self.stop_record()
            camera_mgr.stop_stream()
            time.sleep(0.25)
            cmd = [
                "ffmpeg", "-y", "-f", "dshow",
                "-vcodec", "mjpeg",
                "-i", "video=HP Wide Vision HD Camera:audio=Microphone Array (Intel® Smart Sound Technology for Digital Microphones)",
                "-c:v", "libx264", "-preset", "ultrafast", "-crf", "26", "-pix_fmt", "yuv420p",
                "-c:a", "aac", "-b:a", "128k",
                "-movflags", "+faststart",
                out_path
            ]
            try:
                proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                self.record_proc = proc
                self.record_filepath = out_path
                self.record_start_time = time.time()
                return True
            except Exception as e:
                print("[Camera Record Error]:", e)
                return False

    def stop_record(self) -> Optional[dict]:
        with self.lock:
            if not self.record_proc:
                return None
            proc = self.record_proc
            out_file = self.record_filepath
            duration = round(time.time() - self.record_start_time, 1)
            try:
                if proc.stdin:
                    proc.stdin.write(b"q")
                    proc.stdin.flush()
                proc.wait(timeout=4)
            except Exception:
                try:
                    subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], capture_output=True, timeout=2)
                except Exception:
                    pass
            self.record_proc = None
            self.record_filepath = None

            if out_file and os.path.exists(out_file) and os.path.getsize(out_file) > 1000:
                return {
                    "status": True,
                    "filepath": out_file,
                    "filename": os.path.basename(out_file),
                    "duration": duration,
                    "size_bytes": os.path.getsize(out_file)
                }
            return None

camera_record_mgr = CameraRecordManager()
_latest_cctv_record_path = None

@app.post("/api/camera/record/start")
def start_camera_record():
    global _latest_cctv_record_path
    now_ts = int(time.time() * 1000)
    out_file = os.path.join(RECORDS_DIR, f"cctv_record_{now_ts}.mp4")
    ok = camera_record_mgr.start_record(out_file)
    if ok:
        _latest_cctv_record_path = out_file
        return {"status": True, "message": "Perekaman video CCTV dimulai! 🔴", "filename": f"cctv_record_{now_ts}.mp4"}
    raise HTTPException(status_code=500, detail="Gagal memulai perekaman video CCTV")

@app.post("/api/camera/record/stop")
def stop_camera_record():
    global _latest_cctv_record_path
    res = camera_record_mgr.stop_record()
    if res:
        _latest_cctv_record_path = res["filepath"]
        rel_url = f"/static/assets/records/{res['filename']}"
        return {
            "status": True,
            "message": f"Perekaman CCTV selesai ({res['duration']}s)! Video dan audio mikrofon tersimpan.",
            "video_url": rel_url,
            "filename": res["filename"],
            "duration": res["duration"]
        }
    raise HTTPException(status_code=400, detail="Tidak ada rekaman CCTV aktif atau file rekaman terlalu kecil")

@app.get("/api/camera/record/download")
def download_camera_record():
    global _latest_cctv_record_path
    if _latest_cctv_record_path and os.path.exists(_latest_cctv_record_path):
        return FileResponse(
            _latest_cctv_record_path,
            media_type="video/mp4",
            filename=os.path.basename(_latest_cctv_record_path),
            headers={"Content-Disposition": f'attachment; filename="{os.path.basename(_latest_cctv_record_path)}"'}
        )
    if os.path.exists(RECORDS_DIR):
        files = [os.path.join(RECORDS_DIR, f) for f in os.listdir(RECORDS_DIR) if f.startswith("cctv_record_") and f.endswith(".mp4")]
        if files:
            latest = max(files, key=os.path.getmtime)
            return FileResponse(
                latest,
                media_type="video/mp4",
                filename=os.path.basename(latest),
                headers={"Content-Disposition": f'attachment; filename="{os.path.basename(latest)}"'}
            )
    raise HTTPException(status_code=404, detail="Belum ada rekaman CCTV yang tersimpan")

# =========================================================================
# REMOTE MOUSE & KEYBOARD CONTROL (WIN32 SENDINPUT & MOUSE_EVENT)
# =========================================================================
class MouseMoveRequest(BaseModel):
    dx: float
    dy: float

class MouseClickRequest(BaseModel):
    button: str = "left"

class MouseScrollRequest(BaseModel):
    delta: int = 120

class KeyboardTypeRequest(BaseModel):
    text: str

class KeyboardKeyRequest(BaseModel):
    key: str

class KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ('wVk', ctypes.c_ushort),
        ('wScan', ctypes.c_ushort),
        ('dwFlags', ctypes.c_ulong),
        ('time', ctypes.c_ulong),
        ('dwExtraInfo', ctypes.c_ulonglong)
    ]

class MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ('dx', ctypes.c_long),
        ('dy', ctypes.c_long),
        ('mouseData', ctypes.c_ulong),
        ('dwFlags', ctypes.c_ulong),
        ('time', ctypes.c_ulong),
        ('dwExtraInfo', ctypes.c_ulonglong)
    ]

class HARDWAREINPUT(ctypes.Structure):
    _fields_ = [
        ('uMsg', ctypes.c_ulong),
        ('wParamL', ctypes.c_ushort),
        ('wParamH', ctypes.c_ushort)
    ]

class _INPUT_UNION(ctypes.Union):
    _fields_ = [
        ('mi', MOUSEINPUT),
        ('ki', KEYBDINPUT),
        ('hi', HARDWAREINPUT)
    ]

class INPUT(ctypes.Structure):
    _fields_ = [
        ('type', ctypes.c_ulong),
        ('u', _INPUT_UNION)
    ]

def send_unicode_char(char: str):
    KEYEVENTF_UNICODE = 0x0004
    KEYEVENTF_KEYUP = 0x0002
    inp_down = INPUT()
    inp_down.type = 1
    inp_down.u.ki.wVk = 0
    inp_down.u.ki.wScan = ord(char)
    inp_down.u.ki.dwFlags = KEYEVENTF_UNICODE
    
    inp_up = INPUT()
    inp_up.type = 1
    inp_up.u.ki.wVk = 0
    inp_up.u.ki.wScan = ord(char)
    inp_up.u.ki.dwFlags = KEYEVENTF_UNICODE | KEYEVENTF_KEYUP
    
    inputs = (INPUT * 2)(inp_down, inp_up)
    user32.SendInput(2, inputs, ctypes.sizeof(INPUT))

@app.post("/api/mouse/move")
def mouse_move(req: MouseMoveRequest):
    dx = int(round(req.dx))
    dy = int(round(req.dy))
    user32.mouse_event(0x0001, dx, dy, 0, 0)
    return {"status": True, "dx": dx, "dy": dy}

@app.post("/api/mouse/click")
def mouse_click(req: MouseClickRequest):
    btn = req.button.lower().strip()
    if btn == "left":
        user32.mouse_event(0x0002, 0, 0, 0, 0)
        time.sleep(0.01)
        user32.mouse_event(0x0004, 0, 0, 0, 0)
    elif btn == "right":
        user32.mouse_event(0x0008, 0, 0, 0, 0)
        time.sleep(0.01)
        user32.mouse_event(0x0010, 0, 0, 0, 0)
    elif btn == "double":
        user32.mouse_event(0x0002, 0, 0, 0, 0)
        time.sleep(0.01)
        user32.mouse_event(0x0004, 0, 0, 0, 0)
        time.sleep(0.05)
        user32.mouse_event(0x0002, 0, 0, 0, 0)
        time.sleep(0.01)
        user32.mouse_event(0x0004, 0, 0, 0, 0)
    elif btn == "middle":
        user32.mouse_event(0x0020, 0, 0, 0, 0)
        time.sleep(0.01)
        user32.mouse_event(0x0040, 0, 0, 0, 0)
    return {"status": True, "button": btn}

@app.post("/api/mouse/scroll")
def mouse_scroll(req: MouseScrollRequest):
    user32.mouse_event(0x0800, 0, 0, req.delta, 0)
    return {"status": True, "delta": req.delta}

@app.post("/api/keyboard/type")
def keyboard_type(req: KeyboardTypeRequest):
    text = req.text
    for ch in text:
        send_unicode_char(ch)
        time.sleep(0.005)
    return {"status": True, "length": len(text)}

@app.post("/api/keyboard/key")
def keyboard_key(req: KeyboardKeyRequest):
    k = req.key.lower().strip()
    key_map = {
        "enter": VK_RETURN,
        "backspace": 0x08,
        "tab": VK_TAB,
        "escape": VK_ESCAPE,
        "esc": VK_ESCAPE,
        "space": VK_SPACE,
        "win": VK_LWIN,
        "up": VK_UP,
        "down": VK_DOWN,
        "left": VK_LEFT,
        "right": VK_RIGHT,
        "delete": 0x2E,
        "home": 0x24,
        "end": 0x23,
    }
    if k in key_map:
        press_vk(key_map[k])
        return {"status": True, "key": k}
    elif k in ("copy", "ctrl_c"):
        press_combination(VK_CONTROL, 0x43)
        return {"status": True, "key": "copy"}
    elif k in ("paste", "ctrl_v"):
        press_combination(VK_CONTROL, 0x56)
        return {"status": True, "key": "paste"}
    elif k in ("select_all", "ctrl_a"):
        press_combination(VK_CONTROL, VK_A)
        return {"status": True, "key": "select_all"}
    elif k in ("alt_tab",):
        press_combination(VK_MENU, VK_TAB)
        return {"status": True, "key": "alt_tab"}
    else:
        raise HTTPException(status_code=400, detail=f"Key '{k}' tidak dikenal")

# =========================================================================
# LAPTOP SCREEN LIVE STREAM (CCTV LAYAR) & SCREEN RECORDING
# =========================================================================
class ScreenManager:
    def __init__(self):
        self.lock = threading.Lock()
        self.stream_proc = None
        self.record_proc = None
        self.record_filepath = None
        self.record_start_time = 0

    def stop_stream(self):
        # Hanya matikan proc yang MASIH HIDUP dan milik pemanggil terakhir.
        # Cek poll() dulu agar tidak membunuh PID yang sudah dipakai ulang OS.
        with self.lock:
            proc = self.stream_proc
            self.stream_proc = None
        if proc is not None:
            try:
                if proc.poll() is None:
                    proc.terminate()
                    try:
                        proc.wait(timeout=2)
                    except Exception:
                        try:
                            subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], capture_output=True, timeout=2)
                        except Exception:
                            pass
            except Exception:
                pass

    def start_record(self, out_path: str) -> bool:
        with self.lock:
            if self.record_proc:
                self.stop_record()
            
            cmd = [
                "ffmpeg", "-y", "-f", "gdigrab",
                "-framerate", "15",
                "-i", "desktop",
                "-c:v", "libx264",
                "-preset", "ultrafast",
                "-crf", "26",
                "-pix_fmt", "yuv420p",
                "-movflags", "+faststart+frag_keyframe+empty_moov",
                out_path
            ]
            try:
                proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                self.record_proc = proc
                self.record_filepath = out_path
                self.record_start_time = time.time()
                return True
            except Exception as e:
                print("[Screen Record Error]:", e)
                return False

    def stop_record(self) -> Optional[dict]:
        with self.lock:
            if not self.record_proc:
                return None
            proc = self.record_proc
            out_file = self.record_filepath
            duration = round(time.time() - self.record_start_time, 1)
            try:
                if proc.stdin:
                    proc.stdin.write(b"q")
                    proc.stdin.flush()
                proc.wait(timeout=4)
            except Exception:
                try:
                    subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], capture_output=True, timeout=2)
                except Exception:
                    pass
            self.record_proc = None
            self.record_filepath = None
            
            if out_file and os.path.exists(out_file) and os.path.getsize(out_file) > 1000:
                return {
                    "status": True,
                    "filepath": out_file,
                    "filename": os.path.basename(out_file),
                    "duration": duration,
                    "size_bytes": os.path.getsize(out_file)
                }
            return None

screen_mgr = ScreenManager()
RECORDS_DIR = os.path.join(PROJECT_DIR, "frontend", "assets", "records")
os.makedirs(RECORDS_DIR, exist_ok=True)
_latest_record_path = None

@app.get("/api/screen/stream")
def get_screen_stream():
    def gen_screen_frames():
        # STREAM REUSE: jangan bunuh stream viewer lain. Hanya pakai ulang
        # proc yang masih hidup; tiap koneksi spawn ffmpeg sendiri TANPA
        # membunuh milik koneksi lain (perbaikan reconnect-storm + freeze).
        # Beban CPU diturunkan: 12fps, lebar 960, q:v 7.
        cmd = [
            "ffmpeg", "-y",
            "-f", "gdigrab",
            "-framerate", "12",
            "-draw_mouse", "1",
            "-i", "desktop",
            "-vf", "scale=960:-2",
            "-vcodec", "mjpeg",
            "-q:v", "7",
            "-f", "image2pipe",
            "-"
        ]
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        with screen_mgr.lock:
            screen_mgr.stream_proc = proc
        buf = b""
        try:
            while True:
                chunk = proc.stdout.read(16384)
                if not chunk:
                    break
                buf += chunk
                while True:
                    a = buf.find(bytes([0xff, 0xd8]))
                    if a == -1:
                        buf = buf[-1:] if buf.endswith(bytes([0xff])) else b""
                        break
                    if a > 0:
                        buf = buf[a:]
                        a = 0
                    b = buf.find(bytes([0xff, 0xd9]), a + 2)
                    if b == -1:
                        break
                    frame = buf[a:b+2]
                    buf = buf[b+2:]
                    hdr = b"--frame" + bytes([13, 10]) + b"Content-Type: image/jpeg" + bytes([13, 10]) + b"Content-Length: " + str(len(frame)).encode() + bytes([13, 10, 13, 10])
                    yield hdr + frame + bytes([13, 10])
        finally:
            try:
                subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], capture_output=True, timeout=2)
            except Exception:
                pass
            with screen_mgr.lock:
                if screen_mgr.stream_proc == proc:
                    screen_mgr.stream_proc = None

    return StreamingResponse(gen_screen_frames(), media_type="multipart/x-mixed-replace; boundary=frame")

@app.post("/api/screen/stop")
def stop_screen_stream():
    screen_mgr.stop_stream()
    return {"status": True, "message": "Live monitor layar laptop berhasil dimatikan."}

@app.post("/api/screen/record/start")
def start_screen_record():
    global _latest_record_path
    now_ts = int(time.time() * 1000)
    out_file = os.path.join(RECORDS_DIR, f"screen_record_{now_ts}.mp4")
    ok = screen_mgr.start_record(out_file)
    if ok:
        _latest_record_path = out_file
        return {"status": True, "message": "Perekaman layar laptop dimulai! 🔴", "filename": f"screen_record_{now_ts}.mp4"}
    raise HTTPException(status_code=500, detail="Gagal memulai perekaman layar laptop")

@app.post("/api/screen/record/stop")
def stop_screen_record():
    global _latest_record_path
    res = screen_mgr.stop_record()
    if res:
        _latest_record_path = res["filepath"]
        rel_url = f"/static/assets/records/{res['filename']}"
        return {
            "status": True,
            "message": f"Perekaman selesai ({res['duration']}s)! File siap diunduh.",
            "video_url": rel_url,
            "filename": res["filename"],
            "duration": res["duration"]
        }
    raise HTTPException(status_code=400, detail="Tidak ada rekaman aktif atau file rekaman terlalu kecil")

@app.get("/api/screen/screenshot/download")
def download_screen_screenshot():
    screen_path = os.path.join(PROJECT_DIR, "frontend", "assets", "laptop_screen.png")
    if not os.path.exists(screen_path) or (time.time() - os.path.getmtime(screen_path) > 60):
        try:
            screen = ImageGrab.grab()
            screen.save(screen_path, format="PNG")
        except Exception:
            pass
    if os.path.exists(screen_path) and os.path.getsize(screen_path) > 100:
        ts_str = time.strftime("%Y%m%d_%H%M%S")
        return FileResponse(
            screen_path,
            media_type="image/png",
            filename=f"mahiru_screen_{ts_str}.png",
            headers={"Cache-Control": "no-cache"}
        )
    raise HTTPException(status_code=404, detail="File screenshot layar belum tersedia")

@app.get("/api/screen/record/download")
def download_screen_record():
    global _latest_record_path
    if _latest_record_path and os.path.exists(_latest_record_path):
        return FileResponse(
            _latest_record_path,
            media_type="video/mp4",
            filename=os.path.basename(_latest_record_path),
            headers={"Content-Disposition": f'attachment; filename="{os.path.basename(_latest_record_path)}"'}
        )
    if os.path.exists(RECORDS_DIR):
        files = [os.path.join(RECORDS_DIR, f) for f in os.listdir(RECORDS_DIR) if f.endswith(".mp4")]
        if files:
            latest = max(files, key=os.path.getmtime)
            return FileResponse(
                latest,
                media_type="video/mp4",
                filename=os.path.basename(latest),
                headers={"Content-Disposition": f'attachment; filename="{os.path.basename(latest)}"'}
            )
    raise HTTPException(status_code=404, detail="Belum ada rekaman layar yang tersimpan")

if __name__ == "__main__":
    import uvicorn
    print("==================================================")
    print("🌸 Mahiru Laptop Agent Standby di Port 8002")
    print("   Full Remote Control & RVC GPU Bridge Aktif")
    print("==================================================")
    uvicorn.run(app, host="0.0.0.0", port=8002)
