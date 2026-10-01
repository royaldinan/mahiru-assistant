import io
import os
import time
import struct
import ctypes
import tempfile
import threading
from typing import Optional
from PIL import Image, ImageGrab

user32 = ctypes.windll.user32
kernel32 = ctypes.windll.kernel32

# Configure 64-bit argument and return types
kernel32.GlobalAlloc.restype = ctypes.c_void_p
kernel32.GlobalAlloc.argtypes = [ctypes.c_uint, ctypes.c_size_t]
kernel32.GlobalLock.restype = ctypes.c_void_p
kernel32.GlobalLock.argtypes = [ctypes.c_void_p]
kernel32.GlobalUnlock.argtypes = [ctypes.c_void_p]
user32.GetClipboardData.restype = ctypes.c_void_p
user32.GetClipboardData.argtypes = [ctypes.c_uint]
user32.SetClipboardData.restype = ctypes.c_void_p
user32.SetClipboardData.argtypes = [ctypes.c_uint, ctypes.c_void_p]
user32.GetClipboardSequenceNumber.restype = ctypes.c_uint

CF_DIB = 8
CF_HDROP = 15
CF_UNICODETEXT = 13
GMEM_MOVEABLE = 0x0002

class WindowsClipboardManager:
    def __init__(self):
        self.last_seq = user32.GetClipboardSequenceNumber()
        self.last_synced_text = ""
        self.last_change_ts = time.time()
        self.lock = threading.Lock()
        self.on_change_callbacks = []
        
        import tempfile, struct, os
        # Folder penyimpanan rapi di Dokumen: "Documents/clipboard mahiru/"
        user_docs = os.path.join(os.path.expanduser("~"), "Documents", "clipboard mahiru")
        self.doc_dirs = {
            "foto": os.path.join(user_docs, "foto"),
            "video": os.path.join(user_docs, "video"),
            "dokumen": os.path.join(user_docs, "dokumen"),
            "audio": os.path.join(user_docs, "audio")
        }
        for d in self.doc_dirs.values():
            try:
                os.makedirs(d, exist_ok=True)
            except Exception:
                pass

        # Inisialisasi teks awal dari clipboard Windows
        try:
            self.last_synced_text = self.get_text()
        except Exception:
            pass

        self._start_watcher()

    def register_on_change(self, callback):
        """Mendaftarkan fungsi yang otomatis dipanggil saat user menyalin teks (Ctrl+C atau menu Salin)."""
        if callback not in self.on_change_callbacks:
            self.on_change_callbacks.append(callback)

    def _start_watcher(self):
        """Watcher latar belakang ringan (0.3s) memantau tombol Ctrl+C di Windows tanpa beban CPU."""
        def _watcher():
            while True:
                try:
                    curr_seq = user32.GetClipboardSequenceNumber()
                    if curr_seq != self.last_seq:
                        # Coba baca teks dengan retry agar tidak balapan saat aplikasi sumber sedang menulis clipboard
                        curr_text = ""
                        for _ in range(3):
                            curr_text = self.get_text()
                            if curr_text:
                                break
                            time.sleep(0.08)

                        if curr_text and curr_text != self.last_synced_text:
                            with self.lock:
                                self.last_synced_text = curr_text
                                self.last_change_ts = time.time()
                                self.last_seq = curr_seq
                            
                            # Eksekusi callback otomatis di thread terpisah agar watcher tetap responsif
                            for cb in list(self.on_change_callbacks):
                                try:
                                    threading.Thread(target=cb, args=(curr_text,), daemon=True).start()
                                except Exception as e:
                                    print("[Clipboard Watcher Callback Error]:", e)
                        else:
                            # Jika clipboard kosong, bukan teks (misal gambar), atau teks tidak berubah
                            self.last_seq = curr_seq
                except Exception:
                    pass
                time.sleep(0.3)

        t = threading.Thread(target=_watcher, daemon=True, name="Win32ClipboardWatcher")
        t.start()

    def set_text(self, text: str) -> bool:
        if not text:
            return False
        for _ in range(5):
            if user32.OpenClipboard(0):
                try:
                    user32.EmptyClipboard()
                    data = text.encode("utf-16le") + b"\x00\x00"
                    h_mem = kernel32.GlobalAlloc(GMEM_MOVEABLE, len(data))
                    ptr = kernel32.GlobalLock(h_mem)
                    ctypes.memmove(ptr, data, len(data))
                    kernel32.GlobalUnlock(h_mem)
                    user32.SetClipboardData(CF_UNICODETEXT, h_mem)
                    with self.lock:
                        self.last_synced_text = text
                        self.last_change_ts = time.time()
                        self.last_seq = user32.GetClipboardSequenceNumber()
                    return True
                finally:
                    user32.CloseClipboard()
            time.sleep(0.05)
        return False

    def get_text(self) -> str:
        for _ in range(5):
            if user32.OpenClipboard(0):
                try:
                    h_read = user32.GetClipboardData(CF_UNICODETEXT)
                    if not h_read:
                        return ""
                    ptr_read = kernel32.GlobalLock(h_read)
                    if not ptr_read:
                        return ""
                    try:
                        val = ctypes.c_wchar_p(ptr_read).value
                        return val or ""
                    finally:
                        kernel32.GlobalUnlock(h_read)
                finally:
                    user32.CloseClipboard()
            time.sleep(0.05)
        return ""

    def set_image(self, image_bytes: bytes, filename: Optional[str] = None) -> bool:
        if not image_bytes:
            return False
        import struct, os
        saved_path = None
        try:
            # Backup foto ke Documents/clipboard mahiru/foto/
            foto_dir = self.doc_dirs.get("foto")
            if foto_dir:
                os.makedirs(foto_dir, exist_ok=True)
                now_ts = int(time.time() * 1000)
                fname = filename or f"foto_{now_ts}.jpg"
                saved_path = os.path.abspath(os.path.join(foto_dir, fname))
                with open(saved_path, "wb") as f:
                    f.write(image_bytes)
        except Exception as e:
            print("[Clipboard Manager] Error saving foto to Documents:", e)

        try:
            img = Image.open(io.BytesIO(image_bytes))
            output = io.BytesIO()
            img.convert("RGB").save(output, "BMP")
            bmp_data = output.getvalue()
            output.close()
            dib_data = bmp_data[14:]

            hdrop_raw = None
            if saved_path:
                header = struct.pack("<IIIII", 20, 0, 0, 0, 1)
                paths_str = saved_path + "\0\0"
                hdrop_raw = header + paths_str.encode("utf-16le")

            for _ in range(5):
                if user32.OpenClipboard(0):
                    try:
                        user32.EmptyClipboard()
                        
                        # 1. Set CF_DIB (Bitmap)
                        h_mem = kernel32.GlobalAlloc(GMEM_MOVEABLE, len(dib_data))
                        ptr = kernel32.GlobalLock(h_mem)
                        ctypes.memmove(ptr, dib_data, len(dib_data))
                        kernel32.GlobalUnlock(h_mem)
                        user32.SetClipboardData(CF_DIB, h_mem)

                        # 2. Set CF_HDROP (File Drop)
                        if hdrop_raw:
                            h_hdrop = kernel32.GlobalAlloc(GMEM_MOVEABLE, len(hdrop_raw))
                            ptr_hdrop = kernel32.GlobalLock(h_hdrop)
                            ctypes.memmove(ptr_hdrop, hdrop_raw, len(hdrop_raw))
                            kernel32.GlobalUnlock(h_hdrop)
                            user32.SetClipboardData(CF_HDROP, h_hdrop)

                        with self.lock:
                            self.last_change_ts = time.time()
                            self.last_seq = user32.GetClipboardSequenceNumber()
                        return True
                    finally:
                        user32.CloseClipboard()
                time.sleep(0.05)
        except Exception as e:
            print("[Clipboard Manager] Error setting image:", e)
        return False

    def set_multiple_images(self, images_bytes_list: list[bytes]) -> bool:
        """Menyuntikkan beberapa gambar sekaligus ke clipboard Windows via CF_HDROP (File Drop List) & CF_DIB."""
        if not images_bytes_list:
            return False
        if len(images_bytes_list) == 1:
            return self.set_image(images_bytes_list[0])

        import struct, os
        saved_paths = []
        foto_dir = self.doc_dirs.get("foto") or os.path.join(os.path.expanduser("~"), "Documents", "clipboard mahiru", "foto")
        os.makedirs(foto_dir, exist_ok=True)
        now_ts = int(time.time() * 1000)

        for idx, img_data in enumerate(images_bytes_list, 1):
            if not img_data:
                continue
            try:
                fpath = os.path.join(foto_dir, f"foto_{now_ts}_{idx}.jpg")
                with open(fpath, "wb") as f:
                    f.write(img_data)
                saved_paths.append(os.path.abspath(fpath))
            except Exception as e:
                print(f"[Clipboard Manager] Error saving multi-image {idx}:", e)

        if not saved_paths:
            return False

        # Siapkan struktur DROPFILES untuk CF_HDROP (20 bytes header + UTF-16LE null-terminated paths)
        header = struct.pack("<IIIII", 20, 0, 0, 0, 1)
        paths_str = "\0".join(saved_paths) + "\0\0"
        hdrop_raw = header + paths_str.encode("utf-16le")

        # Siapkan juga CF_DIB gambar pertama agar aplikasi grafik langsung bisa paste bitmap
        dib_data = None
        try:
            img = Image.open(io.BytesIO(images_bytes_list[0]))
            output = io.BytesIO()
            img.convert("RGB").save(output, "BMP")
            bmp_data = output.getvalue()
            output.close()
            dib_data = bmp_data[14:]
        except Exception:
            pass

        for _ in range(5):
            if user32.OpenClipboard(0):
                try:
                    user32.EmptyClipboard()
                    
                    # 1. Set CF_HDROP (Daftar file lengkap untuk Explorer, Discord, Telegram, Office, WA Web)
                    h_hdrop = kernel32.GlobalAlloc(GMEM_MOVEABLE, len(hdrop_raw))
                    ptr_hdrop = kernel32.GlobalLock(h_hdrop)
                    ctypes.memmove(ptr_hdrop, hdrop_raw, len(hdrop_raw))
                    kernel32.GlobalUnlock(h_hdrop)
                    user32.SetClipboardData(CF_HDROP, h_hdrop)

                    # 2. Set CF_DIB (Gambar bitmap utama)
                    if dib_data:
                        h_dib = kernel32.GlobalAlloc(GMEM_MOVEABLE, len(dib_data))
                        ptr_dib = kernel32.GlobalLock(h_dib)
                        ctypes.memmove(ptr_dib, dib_data, len(dib_data))
                        kernel32.GlobalUnlock(h_dib)
                        user32.SetClipboardData(CF_DIB, h_dib)

                    with self.lock:
                        self.last_change_ts = time.time()
                        self.last_seq = user32.GetClipboardSequenceNumber()
                    return True
                finally:
                    user32.CloseClipboard()
            time.sleep(0.05)
        return False

    def set_file_path(self, filepath: str) -> bool:
        """Menyalin path file ke Clipboard sebagai teks + CF_HDROP agar bisa di-paste sebagai path maupun file."""
        if not filepath or not os.path.exists(filepath):
            return False
        import struct
        abs_path = os.path.abspath(filepath)
        header = struct.pack("<IIIII", 20, 0, 0, 0, 1)
        paths_str = abs_path + "\0\0"
        hdrop_raw = header + paths_str.encode("utf-16le")
        text_data = abs_path.encode("utf-16le") + b"\x00\x00"

        for _ in range(5):
            if user32.OpenClipboard(0):
                try:
                    user32.EmptyClipboard()

                    # 1. Set Text (Path)
                    h_text = kernel32.GlobalAlloc(GMEM_MOVEABLE, len(text_data))
                    ptr_t = kernel32.GlobalLock(h_text)
                    ctypes.memmove(ptr_t, text_data, len(text_data))
                    kernel32.GlobalUnlock(h_text)
                    user32.SetClipboardData(CF_UNICODETEXT, h_text)

                    # 2. Set File Drop
                    h_hdrop = kernel32.GlobalAlloc(GMEM_MOVEABLE, len(hdrop_raw))
                    ptr_h = kernel32.GlobalLock(h_hdrop)
                    ctypes.memmove(ptr_h, hdrop_raw, len(hdrop_raw))
                    kernel32.GlobalUnlock(h_hdrop)
                    user32.SetClipboardData(CF_HDROP, h_hdrop)

                    with self.lock:
                        self.last_synced_text = abs_path
                        self.last_change_ts = time.time()
                        self.last_seq = user32.GetClipboardSequenceNumber()
                    return True
                finally:
                    user32.CloseClipboard()
            time.sleep(0.05)
        return False

    def set_video(self, video_bytes: bytes, filename: Optional[str] = None) -> tuple[bool, str]:
        """Simpan video ke Documents/clipboard mahiru/video/ lalu salin path-nya ke clipboard."""
        if not video_bytes:
            return False, ""
        video_dir = self.doc_dirs.get("video") or os.path.join(os.path.expanduser("~"), "Documents", "clipboard mahiru", "video")
        os.makedirs(video_dir, exist_ok=True)
        now_ts = int(time.time() * 1000)
        fname = filename or f"video_{now_ts}.mp4"
        if not os.path.splitext(fname)[1]:
            fname += ".mp4"
        dest_path = os.path.abspath(os.path.join(video_dir, fname))
        try:
            with open(dest_path, "wb") as f:
                f.write(video_bytes)
            ok = self.set_file_path(dest_path)
            return ok, dest_path
        except Exception as e:
            print("[Clipboard Manager] Error saving video:", e)
            return False, ""

    def set_document(self, doc_bytes: bytes, filename: Optional[str] = None) -> tuple[bool, str]:
        """Simpan dokumen ke Documents/clipboard mahiru/dokumen/ lalu salin path-nya ke clipboard."""
        if not doc_bytes:
            return False, ""
        doc_dir = self.doc_dirs.get("dokumen") or os.path.join(os.path.expanduser("~"), "Documents", "clipboard mahiru", "dokumen")
        os.makedirs(doc_dir, exist_ok=True)
        now_ts = int(time.time() * 1000)
        fname = filename or f"dokumen_{now_ts}.pdf"
        dest_path = os.path.abspath(os.path.join(doc_dir, fname))
        try:
            with open(dest_path, "wb") as f:
                f.write(doc_bytes)
            ok = self.set_file_path(dest_path)
            return ok, dest_path
        except Exception as e:
            print("[Clipboard Manager] Error saving document:", e)
            return False, ""

    def set_audio(self, audio_bytes: bytes, filename: Optional[str] = None) -> tuple[bool, str]:
        """Simpan audio/VN ke Documents/clipboard mahiru/audio/ lalu salin path-nya ke clipboard."""
        if not audio_bytes:
            return False, ""
        aud_dir = self.doc_dirs.get("audio") or os.path.join(os.path.expanduser("~"), "Documents", "clipboard mahiru", "audio")
        os.makedirs(aud_dir, exist_ok=True)
        now_ts = int(time.time() * 1000)
        fname = filename or f"audio_{now_ts}.ogg"
        dest_path = os.path.abspath(os.path.join(aud_dir, fname))
        try:
            with open(dest_path, "wb") as f:
                f.write(audio_bytes)
            ok = self.set_file_path(dest_path)
            return ok, dest_path
        except Exception as e:
            print("[Clipboard Manager] Error saving audio:", e)
            return False, ""

    def get_image(self) -> Optional[bytes]:
        try:
            img = ImageGrab.grabclipboard()
            if isinstance(img, Image.Image):
                buf = io.BytesIO()
                img.save(buf, "PNG")
                return buf.getvalue()
        except Exception as e:
            print("[Clipboard Manager] Error grabbing image:", e)
        return None

clipboard_manager = WindowsClipboardManager()
