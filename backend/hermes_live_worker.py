import os
import sys
import time
import json
import re
import subprocess

def strip_ansi(text: str) -> str:
    """Menghapus kode warna ANSI / escape sequence terminal."""
    return re.sub(r'\x1b\[[0-9;]*[mK]', '', text)

def snapshot_directory_files(dirs):
    """Mengambil snapshot mtime file di folder target (depth 1) untuk deteksi file baru."""
    files_map = {}
    for d in dirs:
        if not os.path.exists(d):
            continue
        try:
            for item in os.listdir(d):
                fp = os.path.normpath(os.path.join(d, item))
                if os.path.isfile(fp):
                    try:
                        files_map[fp] = os.path.getmtime(fp)
                    except Exception:
                        pass
        except Exception:
            pass
    return files_map

def find_newly_created_files(dirs, initial_snapshot, start_time):
    """Mencari file yang baru dibuat atau diubah selama pengerjaan tugas."""
    created = []
    allowed_exts = (
        ".pdf", ".docx", ".xlsx", ".pptx", ".txt", ".csv",
        ".png", ".jpg", ".jpeg", ".zip", ".py", ".mp3", ".html"
    )
    ignored_names = {
        "hermes_task_output.log", "hermes_task_input.txt", "hermes_task_result.json",
        "wa_bridge.log", "wa_bridge.pid", "todo_app.db"
    }

    for d in dirs:
        if not os.path.exists(d):
            continue
        try:
            for item in os.listdir(d):
                lower_item = item.lower()
                if item in ignored_names or item.startswith("~") or item.endswith(".tmp") or "log" in lower_item or "webhook" in lower_item or "panduan" in lower_item:
                    continue
                fp = os.path.normpath(os.path.join(d, item))
                if os.path.isfile(fp):
                    _, ext = os.path.splitext(lower_item)
                    if ext in allowed_exts:
                        try:
                            mtime = os.path.getmtime(fp)
                            if fp not in initial_snapshot or mtime > initial_snapshot.get(fp, 0) + 0.5 or mtime >= start_time - 2:
                                created.append((mtime, fp))
                        except Exception:
                            pass
        except Exception:
            pass

    # Sort descending by mtime (terbaru paling awal)
    created.sort(key=lambda x: x[0], reverse=True)
    return [fp for _, fp in created]

def extract_paths_from_text(text: str):
    """Ekstrak path file Windows / absolute dari teks atau logs."""
    pattern = r'[a-zA-Z]:[\\/][^ \r\n\t<>\"]+?\.(?:pdf|docx|xlsx|pptx|png|jpg|jpeg|txt|csv|zip|py|mp3|html)'
    matches = re.findall(pattern, text, re.I)
    valid_paths = []
    for m in matches:
        norm = os.path.normpath(m)
        if os.path.exists(norm) and os.path.isfile(norm) and norm not in valid_paths:
            valid_paths.append(norm)
    return valid_paths

def main():
    if len(sys.argv) < 3:
        print("Usage: python hermes_live_worker.py <prompt_file> <log_file> [result_json_file]")
        sys.exit(1)

    prompt_file = sys.argv[1]
    log_file = sys.argv[2]
    result_file = sys.argv[3] if len(sys.argv) > 3 else os.path.join(os.path.dirname(log_file), "hermes_task_result.json")

    if not os.path.exists(prompt_file):
        print(f"Error: Prompt file '{prompt_file}' not found.")
        sys.exit(1)

    with open(prompt_file, "r", encoding="utf-8", errors="ignore") as f:
        task_prompt = f.read().strip()

    start_time = time.time()

    print("========================================================")
    print("   MAHIRU ASSISTANT - HERMES AGENT LIVE EXECUTION")
    print("========================================================")
    print(f"Perintah (FULL, tanpa dipotong): {task_prompt}")
    print("------------------------------------------------------------\n")

    hermes_bin = "hermes"
    venv_hermes = os.path.expanduser(r"~\AppData\Local\hermes\hermes-agent\venv\Scripts\hermes.exe")
    if os.path.exists(venv_hermes):
        hermes_bin = venv_hermes
    else:
        local_hermes = os.path.expanduser(r"~\AppData\Local\hermes\bin\hermes.exe")
        if os.path.exists(local_hermes):
            hermes_bin = local_hermes

    app_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

    target_dirs = [
        os.path.expanduser("~/Desktop"),
        os.path.expanduser("~/Documents"),
        os.path.expanduser("~/Downloads"),
        os.path.join(app_dir, "frontend", "assets", "generated"),
        app_dir
    ]

    initial_snapshot = snapshot_directory_files(target_dirs)

    final_clean_text = ""
    tool_mentioned_files = []
    raw_lines = []

    # Gunakan --query-file agar karakter khusus/kutip aman 100%.
    # PENTING: tanpa jendela console baru — output dipipe penuh agar
    # backend bisa membaca hasil nyata (perbaikan bug laporan 2-detik halu).
    # -Q menekan banner/spinner agar log hanya berisi jawaban + tool output.
    cmd = [hermes_bin, "chat", "--query-file", prompt_file, "--oneshot", "--yolo", "-Q"]

    exit_code = 1
    with open(log_file, "w", encoding="utf-8", errors="ignore") as out_f:
        try:
            proc = subprocess.Popen(
                cmd,
                cwd=app_dir,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="ignore",
                bufsize=1
            )

            for line in iter(proc.stdout.readline, ''):
                raw_lines.append(line)
                out_f.write(line)
                out_f.flush()

                # Tampilkan langsung ke terminal pemanggil secara real-time
                sys.stdout.write(line)
                sys.stdout.flush()

                # Deteksi penulisan file dari output tool
                if "write_file" in line or "Created file" in line or "Wrote" in line:
                    paths = extract_paths_from_text(line)
                    for p in paths:
                        if p not in tool_mentioned_files:
                            tool_mentioned_files.append(p)

            exit_code = proc.wait()

        except Exception as e:
            err_msg = f"\n[Error executing Hermes]: {e}\n"
            sys.stdout.write(err_msg)
            out_f.write(err_msg)

    # Ekstrak jawaban bersih dari output Hermes
    all_raw = "".join(raw_lines)
    clean_all = strip_ansi(all_raw)
    
    # 1. Cari di dalam box Hermes ╭─ ☤ Hermes ... ╰─
    box_match = re.search(r"[╭┌]\─+\s*☤\s*Hermes\s*\─+[╮┐](.*?)[╰└]\─+[╯┘]", clean_all, re.S)
    if box_match:
        final_clean_text = box_match.group(1).strip()
    else:
        # Fallback: Buang header dan footer session info
        parts = re.split(r"(?:Resume this session with:|Session:\s+[0-9a-zA-Z_]+)", clean_all, flags=re.I)
        candidate = parts[0].strip()
        lines = [l for l in candidate.splitlines() if not l.startswith("Query:") and not l.startswith("Initializing agent") and not l.startswith("────")]
        final_clean_text = "\n".join(lines).strip()

    success = (exit_code == 0) and bool(final_clean_text)
    if not final_clean_text:
        if exit_code != 0:
            final_clean_text = (
                f"Hermes gagal mengeksekusi tugas (exit code {exit_code}). "
                "Perintah TIDAK selesai — backend tidak boleh mengklaim sukses. "
                "Silakan coba lagi atau periksa log hermes_task_output.log."
            )
        else:
            final_clean_text = "Hermes selesai tapi tidak menghasilkan jawaban teks."

    # Deteksi file yang dihasilkan
    created_files = find_newly_created_files(target_dirs, initial_snapshot, start_time)

    # Cek juga file yang disebut dalam tool_use
    for tf in tool_mentioned_files:
        if os.path.exists(tf) and tf not in created_files:
            created_files.insert(0, tf)

    # Cek juga file yang disebut dalam teks jawaban akhir
    text_paths = extract_paths_from_text(final_clean_text)
    for tp in text_paths:
        if tp not in created_files:
            created_files.insert(0, tp)

    # Tentukan primary file:
    # Prioritaskan ekstensi dokumen yang diminta di prompt
    primary_file = None
    if created_files:
        prompt_lower = task_prompt.lower()
        if "pdf" in prompt_lower:
            pdfs = [f for f in created_files if f.lower().endswith(".pdf")]
            if pdfs:
                primary_file = pdfs[0]
        elif "word" in prompt_lower or "docx" in prompt_lower:
            words = [f for f in created_files if f.lower().endswith(".docx")]
            if words:
                primary_file = words[0]
        elif "excel" in prompt_lower or "xlsx" in prompt_lower:
            excels = [f for f in created_files if f.lower().endswith(".xlsx")]
            if excels:
                primary_file = excels[0]

        if not primary_file:
            # Prioritaskan format dokumen umum
            doc_exts = (".pdf", ".docx", ".xlsx", ".pptx", ".png", ".jpg", ".txt", ".zip", ".py")
            for ext in doc_exts:
                matched = [f for f in created_files if f.lower().endswith(ext)]
                if matched:
                    primary_file = matched[0]
                    break

        if not primary_file:
            primary_file = created_files[0]

    duration = int(time.time() - start_time)

    # Simpan hasil metadata ke result_file (JSON) — termasuk status JUJUR
    result_data = {
        "status": "success" if success else "error",
        "exit_code": exit_code,
        "clean_text": final_clean_text,
        "primary_file": primary_file,
        "created_files": created_files,
        "duration_s": duration
    }

    try:
        with open(result_file, "w", encoding="utf-8") as rf:
            json.dump(result_data, rf, ensure_ascii=False, indent=2)
    except Exception as e:
        print("[Error writing result JSON]:", e)

    print("\n========================================================")
    if success:
        print("   Pengerjaan selesai! Laporan dan hasil dikirim ke WhatsApp.")
    else:
        print("   Pengerjaan GAGAL — laporan kegagalan jujur dikirim ke WhatsApp.")
    if primary_file:
        print(f"   File: {os.path.basename(primary_file)}")
        print(f"   Lokasi: {primary_file}")
    print(f"   Durasi: {duration} detik")
    print("========================================================")

if __name__ == "__main__":
    main()
