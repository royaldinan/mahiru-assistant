import os
import sys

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
import asyncio
import tempfile
import webbrowser
import ctypes
from typing import Optional
from PIL import ImageGrab
import psutil
from fastapi import FastAPI, Request, HTTPException
from fastapi.responses import FileResponse, RedirectResponse, JSONResponse, StreamingResponse
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
PROJECT_DIR = os.path.dirname(BASE_DIR)
MODEL_DIR = os.path.join(PROJECT_DIR, "mahiru_model")
RMVPE_PATH = os.path.join(MODEL_DIR, "rmvpe.pt")
MODEL_PATH = os.path.join(MODEL_DIR, "kuma_extracted", "Mahiru Shiina", "MahiruShiina_e300_s900.pth")
INDEX_PATH = os.path.join(MODEL_DIR, "kuma_extracted", "Mahiru Shiina", "added_IVF26_Flat_nprobe_1_MahiruShiina_v2.index")

# Win32 Virtual Key Codes & Helpers
user32 = ctypes.windll.user32
KEYEVENTF_KEYUP = 0x0002

# Camera manager with strict PID tracking and process killing
class CameraManager:
    def __init__(self):
        self.lock = threading.Lock()
        self.active_proc = None

    def kill_all_ffmpeg(self):
        try:
            subprocess.run(["taskkill", "/F", "/IM", "ffmpeg.exe"], capture_output=True, timeout=2)
        except Exception:
            pass

    def stop_stream(self):
        with self.lock:
            if self.active_proc:
                try:
                    subprocess.run(["taskkill", "/F", "/T", "/PID", str(self.active_proc.pid)], capture_output=True, timeout=2)
                except Exception:
                    pass
                self.active_proc = None
            self.kill_all_ffmpeg()

camera_mgr = CameraManager()

_ringing_active = False
_ringing_thread = None

def capture_camera_frame_bytes(size: str = "640x480") -> Optional[bytes]:
    """Capture a single frame from the laptop webcam using ffmpeg directshow with clean process killing."""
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
            return out[start:end]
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
        # Hanya restore jika posisi jendela sedang di-minimize (IsIconic)
        # JANGAN gunakan SW_RESTORE jika jendela sudah Maximized agar tidak Restore Down!
        if user32.IsIconic(hwnd):
            user32.ShowWindow(hwnd, 9) # SW_RESTORE
            time.sleep(0.05)
        user32.SetForegroundWindow(hwnd)
        return True
    except Exception:
        return False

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

def focus_window_by_title(query: str) -> bool:
    q = query.lower().strip()
    target_hwnd = None
    WNDENUMPROC = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_int, ctypes.c_int)
    def enum_cb(hwnd, lparam):
        nonlocal target_hwnd
        if user32.IsWindowVisible(hwnd):
            length = user32.GetWindowTextLengthW(hwnd)
            if length > 0:
                buff = ctypes.create_unicode_buffer(length + 1)
                user32.GetWindowTextW(hwnd, buff, length + 1)
                t = buff.value.lower()
                if q in t:
                    target_hwnd = hwnd
                    return False
        return True
    user32.EnumWindows(WNDENUMPROC(enum_cb), 0)
    if target_hwnd:
        return activate_window_safely(target_hwnd)
    return False

def switch_to_tab_or_window(target: str, fullscreen_after: bool = False) -> str:
    target_lower = target.lower().strip()
    # Strip unnecessary keywords like "tab", "jendela", "window", "ini", "itu"
    clean_target = re.sub(r"\b(tab|jendela|window|halaman|layar|ini|itu|ke|lagi)\b", " ", target_lower).strip()
    clean_target = re.sub(r"\s+", " ", clean_target).strip()
    if not clean_target:
        clean_target = target_lower

    found = focus_window_by_title(clean_target)
    
    # If not found directly, or if it's a known web tab like Canva, YouTube, Docs
    tab_keywords = ("canva", "youtube", "yt", "slide", "slides", "ppt", "docs", "sheets", "music", "github", "chatgpt", "hermes")
    if not found and any(k in clean_target for k in tab_keywords):
        # Coba fokus ke Chrome / Edge dulu
        if focus_window_by_title("chrome") or focus_window_by_title("edge") or focus_window_by_title("browser"):
            time.sleep(0.3)
            # Pakai Chrome/Edge Tab Search: Ctrl + Shift + A
            press_combination(VK_CONTROL, VK_SHIFT, VK_A)
            time.sleep(0.4)
            # Ketik nama tab target
            search_query = clean_target if len(clean_target) > 2 else "youtube"
            for ch in search_query:
                vk = user32.VkKeyScanW(ord(ch)) & 0xFF
                if vk:
                    press_vk(vk)
                    time.sleep(0.02)
            time.sleep(0.3)
            press_vk(VK_RETURN)
            time.sleep(0.5)
            found = True
            
    if fullscreen_after:
        time.sleep(0.4)
        if "canva" in clean_target:
            # Canva Present / Full Screen shortcut is Ctrl + Alt + P
            press_combination(VK_CONTROL, VK_MENU, 0x50)
            return f"Canva sudah Mahiru buka dan langsung Full Screen Presentasi (Ctrl+Alt+P) ya sayang! 🎨✨"
        else:
            press_vk(VK_F11)
            return f"Jendela '{target}' sudah Mahiru aktifkan dan langsung Full Screen ya sayang! 🖥️✨"
    
    if found:
        return f"Jendela '{target}' sudah Mahiru bawa ke depan ya sayang! 💻"
    else:
        return f"Jendela dengan kata '{target}' dicari dan dicoba dialihkan ya sayang."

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

# 1. Initialize RVC Converter (Mahiru Shiina v2 Fine-Tuned 300 Epochs, CV: Manaka Iwami)
rvc_converter = None
try:
    if os.path.exists(RMVPE_PATH) and os.path.exists(MODEL_PATH):
        from infer_rvc_python import BaseLoader
        rvc_converter = BaseLoader(only_cpu=False, rmvpe_path=RMVPE_PATH)
        rvc_converter.apply_conf(
            tag="mahiru",
            file_model=MODEL_PATH,
            pitch_algo="rmvpe+",
            pitch_lvl=0,
            file_index=INDEX_PATH if os.path.exists(INDEX_PATH) else "",
            index_influence=0.85,
            respiration_median_filtering=3,
            envelope_ratio=0.25,
            consonant_breath_protection=0.33
        )
        print("🌸 [Mahiru Agent] RVC Model Mahiru Shiina (300 Epochs / CV: Manaka Iwami) SIAP di GPU RTX 3050!")
except Exception as e:
    print("⚠️ [Mahiru Agent] RVC init note:", e)

# OmniVoice dinonaktifkan agar 100% VRAM RTX 3050 fokus pada RVC (mencegah suara robot/berat & error CUDA launch failure)
omnivoice_model = None
omnivoice_prompt = None
gpt_sovits_ready = False

class ActionRequest(BaseModel):
    action: str
    param: Optional[str] = ""

class VoiceRequest(BaseModel):
    text: str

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
        target_url = "https://www.youtube.com"
        if query:
            try:
                import urllib.parse
                import urllib.request
                import re
                search_url = f"https://www.youtube.com/results?search_query={urllib.parse.quote(query)}"
                req = urllib.request.Request(
                    search_url,
                    headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"}
                )
                html = urllib.request.urlopen(req, timeout=3.5).read().decode("utf-8")
                vids = re.findall(r'\"videoId\":\"([a-zA-Z0-9_-]{11})\"', html)
                if vids:
                    target_url = f"https://www.youtube.com/watch?v={vids[0]}&autoplay=1"
                else:
                    target_url = search_url
            except Exception as e:
                print("YouTube search error:", e)
                target_url = f"https://www.youtube.com/results?search_query={urllib.parse.quote(query)}"
        webbrowser.open(target_url)
        return {
            "status": True,
            "action": "play_youtube",
            "message": f"Mahiru sudah bukain dan putar '{query or 'YouTube'}' di laptop sayang! 🎵💕"
        }

    # 2. Buka Aplikasi
    elif act in ("open_app", "launch_app"):
        app_name = param.lower().strip() if param else "chrome"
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
    elif act in ("next_track", "media_next"):
        press_vk(VK_MEDIA_NEXT_TRACK, times=1)
        return {"status": True, "action": "next_track", "message": "Lagu di laptop sudah Mahiru ganti ke lagu berikutnya! ⏭️"}
    elif act in ("prev_track", "media_prev"):
        press_vk(VK_MEDIA_PREV_TRACK, times=1)
        return {"status": True, "action": "prev_track", "message": "Lagu di laptop sudah Mahiru putar yang sebelumnya! ⏮️"}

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
    elif act == "play_spotify":
        clean_param = (param or "").strip()
        try:
            import urllib.parse
            if clean_param:
                encoded_q = urllib.parse.quote(clean_param)
                subprocess.Popen(f'start spotify:search:{encoded_q}', shell=True)
            else:
                subprocess.Popen('start spotify:', shell=True)

            def _trigger_spotify_play():
                time.sleep(2.5)
                # Fokus ke window Spotify agar tombol Enter memutar lagu pertama
                focus_window_by_title("spotify")
                time.sleep(0.4)
                press_vk(VK_RETURN, times=1)
                time.sleep(0.6)
                press_vk(VK_MEDIA_PLAY_PAUSE, times=1)
            threading.Thread(target=_trigger_spotify_play, daemon=True).start()

            return {
                "status": True,
                "action": "play_spotify",
                "message": f"Mahiru sudah carikan dan putar '{clean_param or 'lagunya'}' di Spotify laptop sayang! 🎵💚"
            }
        except Exception as e:
            return {"status": False, "message": f"Gagal memutar Spotify: {e}"}

    # 7.1. Fitur Ringing Laptop (Alarm Pencarian Laptop Saling Mengontrol)
    elif act in ("ring_laptop", "ring", "alarm_laptop", "cari_laptop", "bunyikan_laptop"):
        _ringing_active = True
        
        # 1. Set volume Windows ke 100%
        press_vk(VK_VOLUME_UP, times=50)
        
        # 2. Putar nada dering Windows resmi secara looping selama 45 detik
        def _ring_worker():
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

        if not _ringing_thread or not _ringing_thread.is_alive():
            _ringing_thread = threading.Thread(target=_ring_worker, daemon=True)
            _ringing_thread.start()

        return {
            "status": True,
            "action": "ring_laptop",
            "message": "Laptop sekarang sedang berdering keras dengan volume maksimal! 🔔📢 Segera temukan laptopmu ya Ferdinand-kun~ Bilang 'stop alarm' jika sudah ketemu!"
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
            "message": "Alarm dering laptop sudah Mahiru matikan ya Ferdinand-kun! 🔕✨"
        }

    # 8. Kontrol Layar & Daya (Gelapkan Layar / Display Off vs Sleep)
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

@app.post("/api/rvc_voice")
async def generate_rvc_voice(req: VoiceRequest):
    text = req.text.strip()
    if not text:
        raise HTTPException(status_code=400, detail="Text is empty")
    
    clean_text = text.replace("*", "").replace("#", "").replace("_", "").replace("~", "").replace("`", "")
    if len(clean_text) > 280:
        clean_text = clean_text[:280]
        
    temp_dir = tempfile.gettempdir()
    now_ts = int(time.time() * 1000)
    edge_in = os.path.join(temp_dir, f"edge_{now_ts}.mp3")

    # Deteksi apakah teks adalah bahasa Jepang (Hiragana, Katakana, Kanji)
    is_japanese = bool(re.search(r'[\u3040-\u309F\u30A0-\u30FF\u4E00-\u9FFF]', clean_text))
    tts_voice = "ja-JP-NanamiNeural" if is_japanese else "id-ID-GadisNeural"
    # Pitch optimal untuk karakter Mahiru Shiina yang lembut, manis & imut
    pitch = "+8Hz" if is_japanese else "+16Hz"
    rate = "+0%" if is_japanese else "+2%"

    # 1. Prioritas Utama: Edge-TTS + Fine-Tuned RVC v2 Model (300 Epochs, Manaka Iwami)
    try:
        import edge_tts
        comm = edge_tts.Communicate(clean_text, tts_voice, pitch=pitch, rate=rate)
        await comm.save(edge_in)
        
        if rvc_converter:
            pitch_shift = 0 if is_japanese else 1
            rvc_converter.apply_conf(
                tag="mahiru",
                file_model=MODEL_PATH,
                pitch_algo="rmvpe+",
                pitch_lvl=pitch_shift,
                file_index=INDEX_PATH if os.path.exists(INDEX_PATH) else "",
                index_influence=0.85,
                respiration_median_filtering=3,
                envelope_ratio=0.25,
                consonant_breath_protection=0.33
            )
            res = await asyncio.to_thread(rvc_converter, edge_in, "mahiru", overwrite=True)
            out_file = res[0] if isinstance(res, list) and res else edge_in
            if os.path.exists(out_file) and os.path.getsize(out_file) > 1000:
                return FileResponse(out_file, media_type="audio/mpeg")
        
        if os.path.exists(edge_in) and os.path.getsize(edge_in) > 1000:
            return FileResponse(edge_in, media_type="audio/mpeg")
    except Exception as e:
        print("🌸 [Mahiru Agent] RVC synthesis note:", e)
        if os.path.exists(edge_in) and os.path.getsize(edge_in) > 1000:
            return FileResponse(edge_in, media_type="audio/mpeg")
        raise HTTPException(status_code=500, detail=str(e))

@app.get("/api/camera/snapshot")
def get_camera_snapshot():
    img_bytes = capture_camera_frame_bytes()
    if img_bytes:
        from fastapi.responses import Response
        return Response(content=img_bytes, media_type="image/jpeg")
    raise HTTPException(status_code=503, detail="Kamera laptop sedang sibuk atau tidak tersedia.")

@app.get("/api/camera/download")
def download_camera_snapshot():
    img_bytes = capture_camera_frame_bytes()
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
    raise HTTPException(status_code=503, detail="Kamera laptop sedang sibuk.")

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
            "ffmpeg", "-f", "dshow",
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
                chunk = proc.stdout.read(4096)
                if not chunk:
                    break
                buf += chunk
                a = buf.find(b"\xff\xd8")
                b = buf.find(b"\xff\xd9")
                if a != -1 and b != -1 and b > a:
                    frame = buf[a:b+2]
                    buf = buf[b+2:]
                    yield (b"--frame\r\n"
                           b"Content-Type: image/jpeg\r\n\r\n" + frame + b"\r\n")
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
        with self.lock:
            if self.stream_proc:
                try:
                    subprocess.run(["taskkill", "/F", "/T", "/PID", str(self.stream_proc.pid)], capture_output=True, timeout=2)
                except Exception:
                    pass
                self.stream_proc = None

    def start_record(self, out_path: str) -> bool:
        with self.lock:
            if self.record_proc:
                self.stop_record()
            
            cmd = [
                "ffmpeg", "-y", "-f", "gdigrab",
                "-framerate", "15",
                "-video_size", "1280x720",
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
        screen_mgr.stop_stream()
        time.sleep(0.15)
        cmd = [
            "ffmpeg", "-f", "gdigrab",
            "-framerate", "12",
            "-video_size", "1280x720",
            "-i", "desktop",
            "-f", "image2pipe",
            "-vcodec", "mjpeg",
            "-q:v", "6",
            "-"
        ]
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        with screen_mgr.lock:
            screen_mgr.stream_proc = proc
        buf = b""
        try:
            while True:
                chunk = proc.stdout.read(8192)
                if not chunk:
                    break
                buf += chunk
                a = buf.find(b"\xff\xd8")
                b = buf.find(b"\xff\xd9")
                if a != -1 and b != -1 and b > a:
                    frame = buf[a:b+2]
                    buf = buf[b+2:]
                    yield (b"--frame\r\n"
                           b"Content-Type: image/jpeg\r\n\r\n" + frame + b"\r\n")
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
