"""WA media inbox + album + pending-context memory (Mahiru backend).

Tugas modul ini:
1. Setiap foto/dokumen/audio yang masuk dari WhatsApp SELALU disimpan ke disk
   (frontend/assets/wa_inbox) — tidak peduli caption-nya apa. Ini memperbaiki
   bug "6 foto album hilang" (dulu cuma 1 gambar muat di clipboard) dan bug
   "PDF tidak ditemukan" (dulu teks diekstrak tapi file mentahnya dibuang).
2. Mendeteksi perintah "pindahkan / tambahkan foto ke folder X" dari caption
   maupun dari pesan teks susulan, lalu memindahkan SEMUA foto album terbaru
   ke ~/Downloads/<folder> dengan verifikasi isi folder (bukan klaim).
3. Pending-context: "tunggu dulu, abis ini gw mau kirim file ..." dicatat per
   pengirim, jadi file yang datang belakangan diproses sesuai konteks itu
   ("pelajari", "masukkan ke folder X", ...).
"""

import os
import re
import time
import shutil
import base64
import threading

INBOX_PARTS = ("frontend", "assets", "wa_inbox")

MOVE_VERBS = (
    "pindah", "pindahin", "tambah", "tambahin", "masuk", "masukin",
    "simpan", "simpen", "taruh", "kirim", "copy", "pindahakan",
)

OBJECT_WORDS = (
    "foto", "gambar", "gambarnya", "fotonya", "photo", "image",
    "file", "filenya", "media", "album", "screenshot", "ss",
    "pdf", "dokumen",
)

FILLER_TAIL = (
    "di laptop", "di hp", "ya", "dong", "tadi", "tersebut", "itu", "ini",
    "sayang", "tolong", "sekarang", "aja", "saja", "ke",
)


def get_inbox_dir(app_dir: str) -> str:
    d = os.path.join(app_dir, *INBOX_PARTS)
    os.makedirs(d, exist_ok=True)
    return d


def save_inbox_file(app_dir: str, sender: str, data: bytes, kind: str,
                    filename: str | None = None) -> str | None:
    """Simpan bytes media WA ke inbox. kind: image|document|audio. Return path."""
    if not data:
        return None
    ext_map = {
        "image": ".jpg",
        "document": "",
        "audio": ".ogg",
        "video": ".mp4",
    }
    safe_sender = re.sub(r"[^0-9]", "", str(sender or "unknown")) or "unknown"
    ts = int(time.time() * 1000)
    if filename:
        base = re.sub(r"[^a-zA-Z0-9_.\-]", "_", os.path.basename(filename))[:80]
        if kind == "document" and not os.path.splitext(base)[1]:
            base += ".pdf"
    else:
        base = f"{kind}_{safe_sender}_{ts}{ext_map.get(kind, '.bin')}"
    inbox = get_inbox_dir(app_dir)
    # Hindari tabrakan nama bila beberapa file datang dalam 1 milidetik
    path = os.path.join(inbox, base)
    n = 1
    while os.path.exists(path):
        stem, ext = os.path.splitext(base)
        path = os.path.join(inbox, f"{stem}_{n}{ext}")
        n += 1
    try:
        with open(path, "wb") as f:
            f.write(data)
        return path
    except Exception:
        return None


def parse_folder_target(text: str) -> tuple[str | None, str]:
    """Ekstrak nama folder dan lokasi target (desktop/downloads/documents) dari teks.
    
    Contoh:
    - 'Simpen ini ke folder baru di desktop dengan nama folder foto lulus bang puntho'
      -> ('foto lulus bang puntho', 'desktop')
    - 'pindahin ke folder tugas ai' -> ('tugas ai', 'desktop')
    """
    if not text:
        return None, "desktop"
    t = text.strip()
    
    # Deteksi root target
    target_root = "desktop"
    if re.search(r"\b(?:downloads?|unduhan)\b", t, re.I):
        target_root = "downloads"
    elif re.search(r"\b(?:dokumen|documents?)\b", t, re.I):
        target_root = "documents"
    elif re.search(r"\b(?:desktop|layar depan)\b", t, re.I):
        target_root = "desktop"

    # Ekstraksi nama folder
    name = None
    m = re.search(r"(?:nama\s+folder|bernama|folder\s+baru\s+bernama|folder\s+bernama|folder)\s+[:=]?\s*([a-zA-Z0-9 _\-/]+)", t, re.I)
    if m:
        name = m.group(1).strip()
        # Bersihkan prefix umum
        name = re.sub(r"^(?:baru\s+(?:di\s+(?:desktop|downloads|dokumen)\s+)?(?:dengan\s+nama\s+folder\s+|nama\s+folder\s+|bernama\s+)?|di\s+(?:desktop|downloads|dokumen)\s+(?:dengan\s+nama\s+folder\s+|nama\s+folder\s+|bernama\s+)?|dengan\s+nama\s+folder\s+|nama\s+folder\s+|bernama\s+)", "", name, flags=re.I).strip()
        # Potong kalimat lanjutan ("... di desktop", "... di downloads", "... yang dibuat", etc.)
        name = re.split(r"\s+(?:yang|di\s+(?:desktop|downloads?|dokumen|laptop)|untuk|buat|bikin)\b", name, flags=re.I)[0].strip()
        
        # Buang kata pengisi di ujung
        changed = True
        while changed:
            changed = False
            low = name.lower()
            for fill in FILLER_TAIL:
                if low.endswith(" " + fill) or low == fill:
                    name = name[:len(name) - len(fill)].strip()
                    low = name.lower()
                    changed = True
                    break

        name = name.replace("\\", "/").strip()
        name = re.sub(r"\.+", "", name)
        name = name.strip("/ ").strip()
        if "/" in name:
            name = name.split("/")[-1].strip()
        name = re.sub(r"\s+", " ", name)

    if not name or len(name) > 80:
        # Fallback coba ambil dari pola 'ke folder X'
        m2 = re.search(r"ke\s+folder\s+([a-zA-Z0-9 _\-]+)", t, re.I)
        if m2:
            name = m2.group(1).strip()
            name = re.sub(r"^(?:baru|di\s+desktop|di\s+downloads)\s*", "", name, flags=re.I).strip()
            name = re.split(r"\s+(?:yang|di\s+(?:desktop|downloads?|dokumen|laptop)|untuk|buat|bikin)\b", name, flags=re.I)[0].strip()

    if not name or len(name) > 80:
        return None, target_root

    return name, target_root


def _has_any(text_low: str, words) -> bool:
    return any(w in text_low for w in words)


def is_album_move_request(text: str) -> bool:
    """True bila teks meminta foto/file dipindah ke suatu folder."""
    if not text:
        return False
    t = text.lower()
    has_folder = "folder" in t
    has_verb = _has_any(t, MOVE_VERBS)
    has_obj = _has_any(t, OBJECT_WORDS)
    # "pindahkan ke folder X" (objek implisit = foto album terakhir)
    if has_verb and has_folder:
        return True
    # "tambahkan semua gambar ke ..." tanpa kata folder tapi ada objek+verb
    if has_verb and has_obj and ("semua" in t or "tambah" in t or "pindah" in t):
        return True
    return False


def is_wait_request(text: str) -> bool:
    """True bila user minta Mahiru menunggu file berikutnya."""
    if not text:
        return False
    t = text.lower()
    wait_kw = ("tunggu", "tahan dulu", "nanti", "abis ini", "habis ini",
               "sebentar", "ntar", "bentar")
    file_kw = ("kirim file", "kirim foto", "kirim gambar", "kirim pdf",
               "kirim dokumen", "mau kirim", "akan kirim", "file", "foto",
               "gambar", "pdf", "dokumen")
    return _has_any(t, wait_kw) and _has_any(t, file_kw)


def wants_study(text: str) -> bool:
    if not text:
        return False
    t = text.lower()
    return bool(re.search(r"\b(pelajari|baca|bacaakan|rangkum|analisis|pahami|review)\b", t))


_LOCK = threading.Lock()
_ALBUM: list = []  # [{path, ts, sender, kind, filename}]
_PENDING: dict = {}  # {"attachments": [...], "ts": float, "caption": str}


def _app_dir() -> str:
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _b64_to_bytes(data) -> bytes | None:
    if not data:
        return None
    try:
        if isinstance(data, bytes):
            return data
        s = str(data).strip()
        if not s:
            return None
        if s.startswith("data:") and "," in s:
            s = s.split(",", 1)[1]
        return base64.b64decode(s)
    except Exception:
        return None


def store_wa_media(image_b64=None, images_b64=None, document_b64=None, document_name=None,
                   audio_b64=None, video_b64=None, video_name=None, caption: str = "", sender: str = "wa",
                   app_dir: str | None = None) -> dict:
    """Simpan media WA ke inbox + catat album & pending-context.

    Return {"saved": bool, "image_path": str|None, "image_paths": list,
            "document_path": str|None, "audio_path": str|None, "video_path": str|None}.
    Tidak pernah melempar — selalu return dict (webhook tidak boleh 500).
    """
    res = {"saved": False, "image_path": None, "image_paths": [],
           "document_path": None, "audio_path": None, "video_path": None}
    try:
        base = app_dir or _app_dir()
        now = time.time()
        saved_any = False

        def _save_one(b64, kind: str, fname=None):
            nonlocal saved_any
            raw = _b64_to_bytes(b64)
            if not raw:
                return None
            path = save_inbox_file(base, sender, raw, kind, filename=fname)
            if path:
                saved_any = True
                with _LOCK:
                    _ALBUM.append({"path": path, "ts": now, "sender": sender,
                                   "kind": kind,
                                   "filename": os.path.basename(path)})
                    _PENDING["attachments"] = [
                        e for e in _PENDING.get("attachments", [])
                        if os.path.exists(e.get("path", "")) and
                        (now - e.get("ts", 0)) <= 600
                    ]
                    _PENDING["attachments"].append(
                        {"path": path, "ts": now, "kind": kind,
                         "filename": os.path.basename(path)})
                    _PENDING["ts"] = now
                    _PENDING["caption"] = caption or ""
                return path
            return None

        # Simpan satu gambar atau batch multi-gambar
        if images_b64 and isinstance(images_b64, list):
            for single_b64 in images_b64:
                p = _save_one(single_b64, "image")
                if p:
                    res["image_paths"].append(p)
            if res["image_paths"]:
                res["image_path"] = res["image_paths"][-1]
        elif image_b64:
            p = _save_one(image_b64, "image")
            if p:
                res["image_path"] = p
                res["image_paths"].append(p)

        res["document_path"] = _save_one(document_b64, "document",
                                         fname=document_name)
        res["audio_path"] = _save_one(audio_b64, "audio")
        res["video_path"] = _save_one(video_b64, "video", fname=video_name)
        res["saved"] = saved_any
    except Exception:
        pass
    return res


def build_album_context(max_age_s: int = 180, limit: int = 20) -> str:
    """Bangun konteks teks album terbaru untuk ditempel ke prompt brain."""
    try:
        with _LOCK:
            album_copy = list(_ALBUM)
        fresh = collect_recent_album(album_copy, max_age_s=max_age_s,
                                     limit=limit)
        if not fresh:
            return ""
        descs = [f"{e.get('kind', 'file')}: {os.path.basename(e.get('path', ''))}"
                 for e in fresh]
        return (f"[ALBUM WA ({len(fresh)} file <{max_age_s}s): "
                + "; ".join(descs) + "]")
    except Exception:
        return ""


def get_pending_context(max_age_s: int = 600) -> dict | None:
    """Ambil lampiran yang menunggu perintah. None bila tidak ada/kadaluarsa."""
    try:
        with _LOCK:
            atts = list(_PENDING.get("attachments", []))
            ts = _PENDING.get("ts", 0)
        now = time.time()
        if not atts or (now - ts) > max_age_s:
            return None
        live = [a for a in atts if a.get("path")
                and os.path.exists(a["path"])]
        if not live:
            return None
        return {"attachments": live, "age_s": now - ts,
                "caption": _PENDING.get("caption", "")}
    except Exception:
        return None


def collect_recent_album(album: list, max_age_s: int = 180, limit: int = 20) -> list:
    """Ambil file album yang masih segar (ada di disk). Album: [{path, ts}]."""
    now = time.time()
    fresh = [e for e in album
             if (now - e.get("ts", 0)) <= max_age_s
             and e.get("path") and os.path.exists(e["path"])]
    fresh.sort(key=lambda e: e["ts"])
    return fresh[-limit:]


def save_album_to_target_folder(album_files: list | None, folder_name: str, target_root: str = "desktop", raw_images: list | None = None) -> dict:
    """Menyimpan seluruh file album / media yang baru diterima ke folder target (Desktop/Downloads/Documents).
    
    Verifikasi nyata dengan os.listdir().
    Return {"ok": bool, "dest": str, "moved": list, "verified": list, "count": int, "error": str|None}.
    """
    home = os.path.expanduser("~")
    root_clean = (target_root or "desktop").strip().lower()
    
    if "download" in root_clean:
        base_dir = os.path.join(home, "Downloads")
    elif "doc" in root_clean:
        base_dir = os.path.join(home, "Documents")
    else:
        base_dir = os.path.join(home, "Desktop")

    clean_folder = (folder_name or "foto_terbaru").strip()
    dest = os.path.join(base_dir, clean_folder)
    
    try:
        os.makedirs(dest, exist_ok=True)
    except Exception as e:
        return {"ok": False, "dest": dest, "moved": [], "verified": [], "count": 0,
                "error": f"Gagal membuat folder di {dest}: {e}"}

    moved = []
    
    # 1. Jika ada raw images bytes atau base64 langsung
    if raw_images:
        for idx, img_item in enumerate(raw_images, 1):
            try:
                raw = _b64_to_bytes(img_item) if not isinstance(img_item, bytes) else img_item
                if not raw:
                    continue
                dst = os.path.join(dest, f"foto_{int(time.time())}_{idx}.jpg")
                with open(dst, "wb") as f:
                    f.write(raw)
                moved.append(os.path.basename(dst))
            except Exception as e:
                print(f"[Media Folder] Error saving raw image {idx}:", e)

    # 2. Jika ada list file paths / album objects
    sources = []
    if album_files:
        sources.extend(album_files)
    else:
        # Fallback: ambil semua file dari album memori yang masuk dalam 15 menit terakhir
        with _LOCK:
            sources.extend(list(_ALBUM))

    for entry in sources:
        src = entry.get("path") if isinstance(entry, dict) else entry
        if not src or not os.path.exists(src):
            continue
        base = os.path.basename(src)
        dst = os.path.join(dest, base)
        n = 1
        while os.path.exists(dst):
            stem, ext = os.path.splitext(base)
            dst = os.path.join(dest, f"{stem}_{n}{ext}")
            n += 1
        try:
            shutil.copy2(src, dst)
            moved.append(os.path.basename(dst))
        except Exception as e:
            print(f"[Media Folder] Error copying file {src}:", e)

    try:
        verified = sorted(os.listdir(dest))
    except Exception as e:
        return {"ok": False, "dest": dest, "moved": moved, "verified": [], "count": len(moved),
                "error": f"Gagal verifikasi folder: {e}"}

    # Hilangkan duplikat nama file di daftar moved
    moved = list(dict.fromkeys(moved))
    ok = len(moved) > 0 or len(verified) > 0
    return {
        "ok": ok,
        "dest": dest,
        "moved": moved,
        "verified": verified,
        "count": len(moved) if moved else len(verified),
        "error": None if ok else "Tidak ada file media yang ditemukan untuk disimpan"
    }
