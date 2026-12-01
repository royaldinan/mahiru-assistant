"""Unit test untuk backend/task_intent.py (tanpa import main.py).

Jalankan: python tests/test_task_intent.py
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "backend"))

from task_intent import classify_task_intent  # noqa: E402

CASES = [
    # --- bug yang dilaporkan: pertanyaan jangan jadi tugas baru ---
    ("Aku Ada tugas apa aja?", "list"),
    ("aku ada tugas apa aja", "list"),
    ("tugas apa aja sih", "list"),
    ("tugasku apa aja ya", "list"),
    ("tugasnya apa aja", "list"),
    ("ada tugas apa", "list"),
    ("cek tugas dong", "list"),
    ("daftar tugas", "list"),
    ("lihat tugas", "list"),
    ("list tugas", "list"),
    ("status tugas", "list"),
    ("progres tugas gimana", "list"),
    ("deadline terdekat kapan", "list"),
    ("tugas yang belum beres apa aja", "list"),
    ("berapa lama lagi deadline", "list"),
    ("sisa tugas apa", "list"),
    ("to do list", "list"),

    # --- tambah tugas yang benar ---
    ("tambah tugas laporan fisika deadline besok jam 9", "add"),
    ("bikin tugas baru: presentasi kampus jumat", "add"),
    ("catat tugas: beli kado ulang tahun", "add"),
    ("ingetin aku tugas bayar kos tanggal 5", "add"),
    ("ada tugas baru nih: revisi proposal skripsi", "add"),

    # --- update / selesai / hapus ---
    ("ubah deadline laporan fisika jadi jumat", "update"),
    ("ganti prioritas tugas presentasi jadi P4", "update"),
    ("tugas laporan fisika udah selesai", "complete"),
    ("tandai selesai tugas presentasi", "complete"),
    ("selesaikan tugas bayar kos", "complete"),
    ("hapus tugas laporan fisika", "delete"),

    # --- bukan urusan tugas: biar LLM jawab ---
    ("aku lagi ngerjain tugas", "none"),
    ("tugas itu penting banget", "none"),
    ("halo mahiru", "none"),
    ("lagi ngapain", "none"),
    ("ada tugas", "none"),
]

failures = []
for text, expected in CASES:
    got = classify_task_intent(text)
    status = "OK " if got == expected else "FAIL"
    if got != expected:
        failures.append((text, expected, got))
    print(f"[{status}] {text!r:<62} -> {got:<8} (expect {expected})")

print()
if failures:
    print(f"{len(failures)} FAIL dari {len(CASES)} kasus")
    sys.exit(1)
print(f"SEMUA LULUS ({len(CASES)} kasus)")
