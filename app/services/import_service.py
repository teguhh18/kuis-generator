"""Import soal dari Excel/CSV: template, parsing, validasi, dan pembuatan batch.

Aturan mengikuti soal buatan AI (question_service) supaya hasilnya aman dirender:
- soal 12-120 karakter dan diakhiri "?"
- opsi_a sampai opsi_d wajib, opsi_e opsional
- jawaban harus salah satu kunci opsi
- pembahasan satu paragraf, maks 140 karakter, memuat "Jadi,"
  dan menyebut kata kunci jawaban benar
Topik yang mirip tetap DIIZINKAN, tetapi dihitung sebagai peringatan.
"""
from __future__ import annotations

import csv
import io
import math
import re
from pathlib import Path
from typing import Any

from openpyxl import Workbook, load_workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.worksheet.datavalidation import DataValidation
from sqlalchemy.orm import Session

from ..models import Batch, Niche, Question, now
from .question_service import (
    SIM_THRESHOLD, existing_topics, format_snapshot, norm_topik, similarity,
)

MAX_ROWS = 200
MAX_VIDEOS = 20
MAX_FILE_BYTES = 2 * 1024 * 1024
MIN_SOAL = 12
MAX_SOAL = 120
MAX_PEMBAHASAN = 140

# Urutan kolom template. Alias membuat file lama / buatan sendiri tetap terbaca.
COLUMNS = [
    ("topik", ("topik", "topic", "tema")),
    ("judul", ("judul", "title", "nama")),
    ("soal", ("soal", "pertanyaan", "question")),
    ("opsi_a", ("opsi_a", "pilihan_a", "a", "option_a", "jawaban_a")),
    ("opsi_b", ("opsi_b", "pilihan_b", "b", "option_b", "jawaban_b")),
    ("opsi_c", ("opsi_c", "pilihan_c", "c", "option_c", "jawaban_c")),
    ("opsi_d", ("opsi_d", "pilihan_d", "d", "option_d", "jawaban_d")),
    ("opsi_e", ("opsi_e", "pilihan_e", "e", "option_e", "jawaban_e")),
    ("jawaban", ("jawaban", "kunci", "kunci_jawaban", "jawaban_benar", "answer")),
    ("pembahasan", ("pembahasan", "penjelasan", "bahas", "explanation")),
]
REQUIRED = ("soal", "opsi_a", "opsi_b", "opsi_c", "opsi_d", "jawaban", "pembahasan")
HEADERS = [key for key, _ in COLUMNS]

_ALIAS = {alias: key for key, aliases in COLUMNS for alias in aliases}


class ImportValidationError(ValueError):
    """Kumpulan error import; tidak ada batch yang dibuat saat ini dilempar."""

    def __init__(self, errors, filename: str = ""):
        self.errors = [str(e) for e in errors]
        self.filename = filename
        super().__init__(" | ".join(self.errors))


def _clean(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    return str(value).replace("\xa0", " ").strip()


def _norm_header(value: Any) -> str:
    s = str(value or "").strip().lower()
    s = re.sub(r"[^a-z0-9]+", "_", s)
    return s.strip("_")


def _read_xlsx(data: bytes):
    try:
        wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    except Exception as e:  # noqa: BLE001
        raise ImportValidationError(
            [f"File Excel tidak bisa dibuka ({type(e).__name__}). Simpan ulang sebagai .xlsx."])
    try:
        ws = wb["Soal"] if "Soal" in wb.sheetnames else wb[wb.sheetnames[0]]
        return [[_clean(v) for v in row] for row in ws.iter_rows(values_only=True)]
    finally:
        wb.close()


def _read_csv(data: bytes):
    text = None
    for encoding in ("utf-8-sig", "utf-8", "cp1252"):
        try:
            text = data.decode(encoding)
            break
        except UnicodeDecodeError:
            continue
    if text is None:
        raise ImportValidationError(
            ["File CSV tidak bisa dibaca. Simpan sebagai CSV UTF-8 lalu coba lagi."])
    sample = text[:8192]
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=",;\t")
    except csv.Error:
        dialect = csv.excel
    reader = csv.reader(io.StringIO(text), dialect)
    return [[_clean(c) for c in row] for row in reader]


def decode_rows(filename: str, data: bytes):
    suffix = Path(filename or "").suffix.lower()
    if suffix == ".xlsx":
        return _read_xlsx(data)
    if suffix == ".csv":
        return _read_csv(data)
    if suffix in (".xls", ".xlsm"):
        raise ImportValidationError(
            [f"Format {suffix} belum didukung. Buka di Excel lalu simpan sebagai .xlsx."])
    raise ImportValidationError(
        ["Format file harus .xlsx atau .csv."], filename)


def _find_header(rows) -> int:
    for i, row in enumerate(rows):
        if any(_clean(c) for c in row):
            return i
    return -1


def _validate_row(pick, seq: int, min_opsi: int = 4, wajib_pembahasan: bool = True) -> dict:
    soal = pick("soal")
    if not soal:
        raise ValueError("kolom soal masih kosong")
    if len(soal) < MIN_SOAL:
        raise ValueError(f"soal terlalu pendek ({len(soal)} karakter, minimal {MIN_SOAL})")
    if not soal.endswith("?"):
        soal += "?"
    batas_soal = 70 if min_opsi <= 3 else MAX_SOAL
    if len(soal) > batas_soal:
        raise ValueError(f"soal terlalu panjang ({len(soal)} karakter, maksimal {batas_soal})")

    opsi = {}
    for letter in "ABCDE":
        value = pick("opsi_" + letter.lower())
        if value:
            opsi[letter] = value
    required = "ABC" if min_opsi <= 3 else "ABCD"
    missing = [letter for letter in required if letter not in opsi]
    if missing:
        raise ValueError(f"opsi_{', opsi_'.join(missing)} wajib diisi")
    if len(opsi) < min_opsi:
        raise ValueError(f"butuh {min_opsi} opsi, baru terisi {len(opsi)}")
    if len(opsi) > min_opsi:
        opsi = {k: opsi[k] for k in [L for L in "ABCDE" if L in opsi][:min_opsi]}

    jawaban = pick("jawaban").upper()
    jawaban = re.sub(r"[^A-Z0-9]", "", jawaban)
    if jawaban and jawaban[0].isdigit() and 1 <= int(jawaban[0]) <= 5:
        jawaban = "ABCDE"[int(jawaban[0]) - 1]
    else:
        jawaban = jawaban[:1]
    if not jawaban:
        raise ValueError("kolom jawaban masih kosong")
    if jawaban not in opsi:
        raise ValueError(f'jawaban "{jawaban}" tidak ada di opsi yang diisi')

    pembahasan = re.sub(r"\s+", " ", pick("pembahasan")).strip()
    if not pembahasan and wajib_pembahasan:
        raise ValueError("kolom pembahasan masih kosong")
    if pembahasan:
        if len(pembahasan) > MAX_PEMBAHASAN:
            raise ValueError(
                f"pembahasan {len(pembahasan)} karakter (maksimal {MAX_PEMBAHASAN})")
        if wajib_pembahasan:
            if "jadi" not in pembahasan.lower():
                raise ValueError('pembahasan harus memuat "Jadi,"')
            if not re.search(r"jadi\s*,", pembahasan, flags=re.I):
                raise ValueError('pembahasan harus memakai bentuk "Jadi, ..."')
            kata_jawaban = [t for t in norm_topik(opsi[jawaban]).split() if len(t) > 2][:3]
            if kata_jawaban and not any(k in norm_topik(pembahasan) for k in kata_jawaban):
                raise ValueError("kata kunci jawaban tidak muncul di pembahasan")
        pembahasan = pembahasan.rstrip(". ") + "."

    raw_judul = pick("judul")
    judul = raw_judul or f"Soal {seq}"
    topik = pick("topik") or raw_judul or soal
    return {
        "topik": topik[:160],
        "judul": judul[:160],
        "soal": soal,
        "opsi": opsi,
        "jawaban": jawaban,
        "pembahasan": pembahasan,
    }


def _is_duplicate(topic: str, used) -> bool:
    normalized = norm_topik(topic)
    if not normalized:
        return False
    return any(similarity(normalized, u) >= SIM_THRESHOLD for u in used)


def parse_and_validate(db: Session, niche: Niche, filename: str, data: bytes,
                       min_opsi: int = 4, wajib_pembahasan: bool = True):
    """Baca file, validasi semua baris, kembalikan (items, nomor baris duplikat).

    Melempar ImportValidationError berisi semua masalah sekaligus.
    """
    rows = decode_rows(filename, data)
    header_index = _find_header(rows)
    if header_index < 0:
        raise ImportValidationError(
            ["File kosong — tidak ada baris header. Unduh template untuk memulai."], filename)

    header = rows[header_index]
    mapping = {}
    for idx, value in enumerate(header):
        key = _ALIAS.get(_norm_header(value))
        if key:
            mapping.setdefault(key, idx)

    required = ("soal", "opsi_a", "opsi_b", "jawaban")
    if min_opsi >= 3:
        required += ("opsi_c",)
    if min_opsi >= 4:
        required += ("opsi_d",)
    if wajib_pembahasan:
        required += ("pembahasan",)
    missing = [key for key in required if key not in mapping]
    if missing:
        raise ImportValidationError(
            [f"Kolom wajib tidak ditemukan: {', '.join(missing)}. "
             "Unduh template agar nama kolomnya sesuai."], filename)

    raw_rows = []
    for row_no, row in enumerate(rows[header_index + 1:], start=header_index + 2):
        if not any(_clean(c) for c in row):
            continue
        raw_rows.append((row_no, row))
    if not raw_rows:
        raise ImportValidationError(
            ["Tidak ada baris soal di file. Isi mulai baris 2 di sheet Soal."], filename)
    if len(raw_rows) > MAX_ROWS:
        raise ImportValidationError(
            [f"File berisi {len(raw_rows)} baris soal, sedangkan maksimal {MAX_ROWS}."],
            filename)

    def picker(row):
        def pick(key):
            idx = mapping.get(key)
            return _clean(row[idx]) if idx is not None and idx < len(row) else ""
        return pick

    items, errors = [], []
    used = existing_topics(db, niche.id)
    duplicate_rows = []

    for seq, (row_no, row) in enumerate(raw_rows, 1):
        try:
            item = _validate_row(picker(row), seq, min_opsi=min_opsi,
                                 wajib_pembahasan=wajib_pembahasan)
        except ValueError as e:
            errors.append(f"Baris {row_no}: {e}")
            continue
        if _is_duplicate(item["topik"], used):
            duplicate_rows.append(row_no)
        used.append(item["topik"])
        items.append(item)

    if errors:
        extra = []
        if len(errors) > 40:
            extra = [f"... dan {len(errors) - 40} masalah lain. Perbaiki file lalu unggah ulang."]
        raise ImportValidationError(errors[:40] + extra, filename)
    if not items:
        raise ImportValidationError(["Tidak ada soal valid yang bisa diimport."], filename)

    return items, duplicate_rows


def import_questions(db: Session, niche: Niche, filename: str, data: bytes,
                     soal_per_video: int = 1):
    """Validasi file lalu buat Batch + Question. Semua-atau-tidak-sama-sekali."""
    spv = max(1, min(10, int(soal_per_video or 1)))
    fmt = format_snapshot(niche)
    min_opsi = int(fmt["jumlah_opsi"])
    wajib_bahas = fmt["mode_pembahasan"] == "penuh"
    items, duplicate_rows = parse_and_validate(
        db, niche, filename, data, min_opsi=min_opsi, wajib_pembahasan=wajib_bahas)
    total = len(items)
    jumlah_video = math.ceil(total / spv)
    if jumlah_video > MAX_VIDEOS:
        raise ImportValidationError(
            [f"{total} soal dengan {spv} soal per video membutuhkan {jumlah_video} video, "
             f"sedangkan maksimal {MAX_VIDEOS} video. Naikkan soal per video atau kurangi soal."],
            filename)

    catatan = f"Import dari {Path(filename).name or 'file'}"
    if duplicate_rows:
        shown = ", ".join(str(n) for n in duplicate_rows[:12])
        if len(duplicate_rows) > 12:
            shown += ", ..."
        catatan += f" · {len(duplicate_rows)} topik mirip diizinkan (baris {shown})"

    batch = Batch(
        niche_id=niche.id, target=total, soal_per_video=spv, jumlah_video=jumlah_video,
        duplikat_dibuang=0, catatan=catatan[:2000], status="review",
        label_seri=fmt["label_seri"], nomor_seri=fmt["nomor_seri"],
        format_meta=fmt, created_at=now(),
    )
    try:
        db.add(batch)
        db.flush()
        for i, item in enumerate(items, 1):
            db.add(Question(
                niche_id=niche.id, batch_id=batch.id,
                urutan=i,
                nomor_video=(i - 1) // spv + 1,
                urutan_dalam_video=(i - 1) % spv + 1,
                judul=item["judul"], topik=item["topik"], soal=item["soal"],
                opsi=item["opsi"], jawaban=item["jawaban"],
                langkah=[item["pembahasan"]] if item["pembahasan"] else [],
                tips="", status="draft",
            ))
        db.commit()
        db.refresh(batch)
    except Exception:
        db.rollback()
        raise

    return batch, {
        "total": total, "videos": jumlah_video, "soal_per_video": spv,
        "duplikat": len(duplicate_rows), "duplikat_baris": duplicate_rows,
    }


def _style_header(ws):
    fill = PatternFill("solid", fgColor="1B224A")
    font = Font(bold=True, color="FFFFFF", size=11)
    border = Border(bottom=Side(style="medium", color="FFC83D"))
    for cell in ws[1]:
        cell.fill = fill
        cell.font = font
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        cell.border = border
    ws.row_dimensions[1].height = 30


SAMPLE_ROWS = [
    {
        "topik": "bika ambon medan", "judul": "Bika Ambon",
        "soal": "Kenapa kue Bika Ambon jadi ikon oleh-oleh Medan?",
        "opsi_a": "Karena dibuat di Ambon",
        "opsi_b": "Karena teksturnya khas dan tahan lama",
        "opsi_c": "Karena harganya paling murah",
        "opsi_d": "Karena hanya dijual saat Lebaran", "opsi_e": "",
        "jawaban": "B",
        "pembahasan": "Bika Ambon dibuat di Medan dengan tekstur bersarang khas. "
                      "Jadi, jawabannya tekstur khas dan tahan lama.",
    },
    {
        "topik": "proklamasi 17 agustus 1945", "judul": "Proklamasi",
        "soal": "Siapa yang membacakan teks Proklamasi pada 17 Agustus 1945?",
        "opsi_a": "Mohammad Hatta", "opsi_b": "Soekarno",
        "opsi_c": "Sutan Sjahrir", "opsi_d": "Ahmad Soebardjo", "opsi_e": "",
        "jawaban": "B",
        "pembahasan": "Teks Proklamasi dibacakan Soekarno didampingi Mohammad Hatta. "
                      "Jadi, jawabannya Soekarno.",
    },
]


def build_template(jumlah_opsi: int = 5, wajib_pembahasan: bool = True) -> bytes:
    """Buat template .xlsx: sheet Soal (header saja) + sheet Petunjuk."""
    min_opsi = max(2, min(5, int(jumlah_opsi or 5)))
    letters = "ABCDE"[:min_opsi]
    wb = Workbook()
    ws = wb.active
    ws.title = "Soal"
    ws.append(HEADERS)
    _style_header(ws)

    widths = {"A": 24, "B": 22, "C": 52, "D": 26, "E": 26,
              "F": 26, "G": 26, "H": 26, "I": 10, "J": 58}
    for col, width in widths.items():
        ws.column_dimensions[col].width = width
    # Sembunyikan kolom opsi yang tidak dipakai format ini.
    for idx in range(min_opsi, 5):
        ws.column_dimensions[chr(ord("A") + idx)].hidden = True
    ws.freeze_panes = "A2"
    ws.auto_filter.ref = "A1:J1"

    dropdown = DataValidation(
        type="list", formula1='"' + ",".join(letters) + '"', allow_blank=False,
        showErrorMessage=True, errorTitle="Jawaban tidak valid",
        error=f"Pilih {', '.join(letters[:-1])}, atau {letters[-1]} sesuai opsi yang benar.",
        showInputMessage=True, promptTitle="Jawaban",
        prompt=f"Ketik huruf opsi yang benar ({letters[0]}-{letters[-1]}).",
    )
    ws.add_data_validation(dropdown)
    dropdown.add("I2:I201")

    guide = wb.create_sheet("Petunjuk")
    guide.column_dimensions["A"].width = 52
    for col in "BCDEFGHIJ":
        guide.column_dimensions[col].width = 26
    guide["A1"] = "Panduan import soal"
    guide["A1"].font = Font(bold=True, size=16, color="1B224A")

    batas_soal = 90 if min_opsi <= 3 else 120
    lines = [
        ("A3", "Cara pakai"),
        ("A4", "1. Isi sheet 'Soal' mulai baris 2. Satu baris = satu soal."),
        ("A5", "2. Jangan mengubah nama kolom di baris 1."),
        ("A6", "3. Simpan sebagai .xlsx, lalu unggah di Dashboard → tab Import soal."),
        ("A7", "4. Jumlah video dihitung otomatis: ceil(jumlah soal / soal per video)."),
        ("A8", "5. Maksimal 200 soal dan 20 video. Video terakhir boleh berisi lebih sedikit soal."),
        ("A10", "Aturan isi"),
        ("A11", f"• soal: 12-{batas_soal} karakter, satu kalimat, memuat subjek + konteks singkat "
                "(waktu/tempat/kategori), diakhiri tanda tanya."),
        ("A12", f"• opsi_a sampai opsi_{letters[-1].lower()} wajib diisi ({min_opsi} pilihan)."),
        ("A13", f"• jawaban: {', '.join(letters)} dan harus ada di opsi yang diisi."),
    ]
    if wajib_pembahasan:
        lines += [
            ("A14", '• pembahasan: satu paragraf, maksimal 140 karakter, wajib memuat "Jadi,"'),
            ("A15", "  dan menyebut kata kunci jawaban benar."),
        ]
    else:
        lines += [("A14", "• pembahasan opsional: kosongkan atau satu fakta singkat (maks 60 karakter).")]
    lines += [
        ("A16", "• topik dan judul opsional. Topik dipakai untuk mendeteksi soal mirip."),
        ("A17", "• Topik yang mirip TETAP diizinkan, tetapi muncul sebagai peringatan."),
        ("A19", "Contoh baris (salin manual ke sheet 'Soal' — baris contoh ini tidak ikut terbaca)"),
    ]
    for cell, text in lines:
        guide[cell] = text
        guide[cell].alignment = Alignment(vertical="top", wrap_text=True)
        if cell in ("A3", "A10", "A19"):
            guide[cell].font = Font(bold=True, size=12, color="1B224A")

    sample_start = 21
    for col_idx, header in enumerate(HEADERS, start=1):
        cell = guide.cell(row=sample_start, column=col_idx, value=header)
        cell.font = Font(bold=True, color="FFFFFF", size=10)
        cell.fill = PatternFill("solid", fgColor="2C3566")
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
    for offset, sample in enumerate(SAMPLE_ROWS, start=1):
        row_sample = dict(sample)
        for idx, letter in enumerate("ABCDE"):
            if idx >= min_opsi:
                row_sample["opsi_" + letter.lower()] = ""
        if not wajib_pembahasan:
            row_sample["pembahasan"] = ""
        for col_idx, header in enumerate(HEADERS, start=1):
            cell = guide.cell(row=sample_start + offset, column=col_idx, value=row_sample[header])
            cell.alignment = Alignment(vertical="top", wrap_text=True)
        guide.row_dimensions[sample_start + offset].height = 54

    buffer = io.BytesIO()
    wb.save(buffer)
    wb.close()
    return buffer.getvalue()
