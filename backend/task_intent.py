"""Klasifikasi intent tugas dari bahasa natural (tanpa FastAPI/DB).

Dipisah dari main.py supaya bisa diuji tanpa menyalakan server, thread
reminder, atau menyentuh database.

Intent yang dikembalikan:
    "list"     -> user bertanya / minta daftar tugas
    "add"      -> user minta mencatat tugas baru
    "update"   -> user minta mengubah tugas
    "complete" -> user menandai tugas selesai
    "delete"   -> user minta menghapus tugas
    "none"     -> bukan urusan tugas (biar LLM yang jawab)
"""

import re

_TASK_NOUN = (
    r"(?:tugas(?:ku|mu|nya)?|todo|to\s*do|jadwal(?:ku|mu|nya)?|"
    r"deadline(?:ku|mu|nya)?|pengingat|reminder)"
)

_ADD_VERB = (
    r"(?:tambah(?:kan|in)?|bikin(?:kan|in)?|buat(?:kan|in)?|catat(?:kan|in)?|"
    r"ing(?:at|et)(?:in|kan)?|simpan|jadwal(?:kan|in)?|daftar(?:kan|in)?|set(?:in)?)"
)

_DELETE_RE = re.compile(
    r"\b(?:hapus|delete|batal(?:kan)?|buang)\b[^.?!]{0,40}\b" + _TASK_NOUN + r"\b"
    r"|\b" + _TASK_NOUN + r"\b[^.?!]{0,30}\b(?:dihapus|hapus)\b",
    re.I,
)

_COMPLETE_RE = re.compile(
    r"\b(?:selesai(?:kan)?|beres(?:in|kan)?|kelar(?:in)?|tuntas(?:kan)?|"
    r"centang|tandai\s+selesai|udah\s+selesai|sudah\s+selesai|done)\b",
    re.I,
)

_UPDATE_RE = re.compile(
    r"\b(?:ubah|ganti|edit|update|perbarui|undur(?:kan)?|majukan|geser)\b"
    r"[^.?!]{0,40}\b(?:deadline|batas\s+waktu|prioritas|judul|catatan|keterangan|tugas|jadwal)\b"
    r"|\b(?:deadline|prioritas|judul|catatan)\b[^.?!]{0,30}\b(?:jadi|diubah|diganti|diupdate)\b",
    re.I,
)

_LIST_RES = [
    # "cek tugas", "daftar tugas", "tampilkan tugas", "status tugas"
    re.compile(
        r"\b(?:daftar|list|cek|lihat|tampilkan|tunjuk(?:kan|in)?|kirim|info|status|"
        r"progres|progress|rekap|ringkas(?:an)?)\b[^.?!]{0,30}\b" + _TASK_NOUN + r"\b",
        re.I,
    ),
    # "tugas apa aja", "tugas gw apa", "deadline kapan", "tugas yang belum beres"
    re.compile(
        r"\b" + _TASK_NOUN + r"\b[^.?!]{0,40}\b"
        r"(?:apa|apaan|aja|saja|berapa|kapan|mana|belum|terdekat|terakhir)\b",
        re.I,
    ),
    # "apa tugas aku", "berapa tugas"
    re.compile(
        r"\b(?:apa|apaan|berapa|kapan)\b[^.?!]{0,30}\b" + _TASK_NOUN + r"\b",
        re.I,
    ),
    # "sisa waktu deadline", "berapa lama lagi"
    re.compile(
        r"\b(?:sisa(?:\s+waktu)?|berapa\s+lama)\b[^.?!]{0,30}\b(?:tugas|deadline|jadwal)\b",
        re.I,
    ),
    re.compile(r"\bto\s*do\s*list\b", re.I),
]

_QUESTION_RE = re.compile(
    r"\b(?:apa|apaan|apa\s*aja|apa\s*saja|berapa|kapan|mana|gimana|bagaimana|"
    r"siapa|kenapa|mengapa|adakah|bisa\s+(?:lihat|cek))\b",
    re.I,
)

_ACTION_VERB_RE = re.compile(
    r"\b(?:tandai|selesaikan|centang|hapus|ubah|ganti|edit|update|tambah|catat|"
    r"bikin|buat|ingetin|ingatkan)\b",
    re.I,
)

_ADD_EXPLICIT_RE = re.compile(
    r"\b" + _ADD_VERB + r"\b[^.?!]{0,40}\b" + _TASK_NOUN + r"\b",
    re.I,
)

_ADD_EXISTING_RE = re.compile(
    r"\bada\s+(?:tugas|jadwal|deadline|pengingat)\b",
    re.I,
)

_EMPTY_TAILS = {"baru", "nih", "dong", "deh", "sih", "ya", "yuk", "aja", "saja"}


def normalize(text: str) -> str:
    t = (text or "").strip().lower()
    t = re.sub(r"\s+", " ", t)
    return t


def mentions_task(t: str) -> bool:
    return bool(re.search(r"\b" + _TASK_NOUN + r"\b", t, re.I))


def classify_task_intent(text: str) -> str:
    t = normalize(text)
    if not t:
        return "none"

    # 1. Hapus selalu menang (imperatif jelas).
    if _DELETE_RE.search(t):
        return "delete"

    is_question = bool(_QUESTION_RE.search(t)) or t.rstrip().endswith("?")

    # 2. Pertanyaan tentang tugas -> daftar/status, BUKAN bikin tugas.
    #    Kecuali ada verb aksi eksplisit ("bisa selesaikan tugas X?").
    if is_question and mentions_task(t) and not _ACTION_VERB_RE.search(t):
        return "list"

    # 3. Tandai selesai.
    if mentions_task(t) and _COMPLETE_RE.search(t):
        return "complete"

    # 4. Ubah tugas.
    if _UPDATE_RE.search(t):
        return "update"

    # 5. Permintaan daftar (non-pertanyaan, mis. "cek tugas dong").
    for rx in _LIST_RES:
        if rx.search(t):
            return "list"

    # 6. Tambah tugas: harus ada verb eksplisit + kata tugas.
    if _ADD_EXPLICIT_RE.search(t):
        return "add"

    # 7. "ada tugas baru: ..." hanya dianggap tambah kalau ada isi setelahnya.
    m = _ADD_EXISTING_RE.search(t)
    if m and not is_question:
        rest = t[m.end():].strip(" :,-")
        rest_words = [w for w in rest.split() if w not in _EMPTY_TAILS]
        if len(rest_words) >= 2:
            return "add"

    return "none"
