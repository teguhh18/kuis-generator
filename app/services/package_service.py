"""Buat paket publish per video: judul, caption, hashtag, keyword, thumbnail."""
import hashlib
import json
import os
import re
import shutil
import subprocess
import time
from pathlib import Path

from PIL import Image, ImageDraw
from sqlalchemy.orm import Session

from ..config import ROOT, STORAGE, relpath
from ..core import render as R
from ..models import Batch, Job, Niche, Question, Video, VideoPackage, now
from ..providers.base import call_with_fallback
from ..providers.llm import generate_questions_text
from . import format_service, theme_service

THUMB_DIR = STORAGE / "thumbnails"
THUMB_DIR.mkdir(parents=True, exist_ok=True)
COVER_MS = 300  # 0,3 detik

SYSTEM = """Kamu adalah content strategist Facebook Reels Indonesia.
Buat SATU paket publish untuk video kuis pendek. Jangan pakai template bertele-tele.

Aturan:
- JUDUL: maksimal 60 karakter, hook Facebook yang bikin penasaran. Sertakan topik nyata dari soal.
  DILARANG angka dengan slash seperti "5/5" atau "4/4" — penonton bisa bingung.
  Contoh BENAR: "5 Soal Sejarah, Bisa Benar Semua?"
- CAPTION: MAKSIMAL 3 baris pendek, bahasa manusia.
  Baris 1: isi video + topik konkret, misal "5 soal sejarah: Proklamasi sampai Garuda, bisa benar semua?".
  Baris 2: pertanyaan ringan yang bikin penasaran, misal "Soal mana yang paling bikin mikir?".
  JANGAN menulis ajakan komentar atau skor — CTA dari pengaturan ditambahkan otomatis.
  DILARANG: "Video ini membahas", "Ikuti ... untuk trik dan fakta tiap hari", angka slash seperti "3/5".
- HASHTAGS: 3 hashtag PascalCase relevan dengan topik. Dua tag pertama akan ditambahkan sistem
  (#LangsungNgerti + tag seri), jadi kirim satu tag topik yang spesifik, bukan tag umum.
  DILARANG #fyp, #viral, #trending, #reels, #TahuIndonesia, dan tag yang tidak nyambung.
- KEYWORDS: 5 sampai 8 frasa pendek yang menggambarkan isi video (arsip/internal, bukan tag platform).
- THUMBNAIL_TEXT: 3 sampai 5 kata paling menusuk untuk cover. Singkat, besar, mudah dibaca.
  DILARANG pola "5/5", "4/4", atau kalimat generik. Pakai topik video atau pertanyaan seperti
  "BENAR SEMUA?", "TEBAK DULU!", "YAKIN TAHU?", "MANA YANG SALAH?", "{TOPIK}?".

Kembalikan HANYA JSON:
{
  "judul": "...",
  "caption": "...",
  "hashtags": ["#TopikSpesifik"],
  "keywords": ["frasa satu", "frasa dua"],
  "thumbnail_text": "BENAR SEMUA?"
}
"""

BRAND_TAG = "#LangsungNgerti"
SERI_TAGS = {
    "sejarah-indonesia": "#KuisSejarah",
    "dapur-rumah-tangga": "#KuisDapur",
    "keuangan-hemat": "#KuisHemat",
}
TOPIC_TAGS = {
    "sejarah-indonesia": [
        "#Proklamasi1945", "#KulinerNusantara", "#BudayaNusantara", "#LaguDaerah",
        "#PahlawanNasional", "#GeografiIndonesia", "#TokohNasional", "#KemerdekaanRI",
    ],
    "dapur-rumah-tangga": [
        "#TrikDapur", "#CuciBaju", "#DapurHemat", "#NasiEnak", "#BumbuRumah", "#BersihRumah",
    ],
    "keuangan-hemat": [
        "#UangBelanja", "#WaspadaOTP", "#DanaDarurat", "#CicilanAman", "#BelanjaCerdas",
        "#TabungHemat",
    ],
}
TEMA = {
    "sejarah-indonesia": "sejarah",
    "dapur-rumah-tangga": "trik dapur",
    "keuangan-hemat": "keuangan",
}
JUDUL_TEMPLATES = [
    "{total} soal {tema}: {topik}?",
    "{tema} {topik}: {total} soal, bisa semua?",
    "{tema}: {topik}. Berani coba?",
    "{total} kuis {tema}: {topik}",
]
CAPTION_TEMPLATES = [
    "{total} soal {tema}, bisa benar semua?",
    "{total} fakta {tema}, mana yang bikin nyerah?",
    "{total} kuis {tema}, berani coba tanpa salah?",
    "{total} soal {tema}: {topik}. Tebak dulu!",
    "{tema} edition: {total} soal, bisa semua?",
    "Siap? {total} soal {tema} tanpa contekan.",
]
LINE2_TEMPLATES = [
    "Soal mana yang paling bikin mikir?",
    "Tebak dulu, baru cek jawaban.",
    "Bagian mana yang paling bikin ngeh?",
    "Satu soal saja yang bikin ragu, mana?",
    "Coba jawab sebelum lihat kunci.",
]
THUMB_TEMPLATES = [
    "BENAR SEMUA?",
    "TEBAK DULU!",
    "YAKIN TAHU?",
    "MANA YANG SALAH?",
    "{TOPIK}?",
    "{TOPIK}, BENAR?",
]
GENERIC_TAGS = {
    "#fyp", "#viral", "#trending", "#reels", "#tahuindonesia", "#faktaindonesia",
    "#trikharian", "#kuis", "#indonesia",
}
GENERIC_THUMBS = {
    "TEBAK DULU JADI TAHU", "TEBAK DULU, JADI TAHU", "YAKIN TAHU SEJARAH INI?",
    "YAKIN TAHU SEJARAH KITA?", "BISA BENAR SEMUA?", "BENAR SEMUA?",
}
SLASH_RE = re.compile(r"(?i)\b(\d+)\s*/\s*(\d+)\b")


def _slug(niche: Niche) -> str:
    return (getattr(niche, "slug", "") or "").strip().lower()


def _seed(niche: Niche, video: Video, batch: Batch | None = None) -> str:
    """Kunci stabil untuk rotasi: sama kalau paket di-regenerate, beda antar video."""
    return "|".join(str(x or "") for x in (
        getattr(batch, "id", 0), getattr(video, "id", 0),
        getattr(video, "nomor_video", 1), getattr(niche, "id", 0), _slug(niche) or niche.name,
    ))


def _stable_int(text: str) -> int:
    return int(hashlib.md5(text.encode("utf-8")).hexdigest()[:8], 16)


def _pick(seed: str, salt: str, templates: list[str]) -> str:
    if not templates:
        return ""
    parts = seed.split("|")
    urutan = int(parts[2]) if len(parts) > 2 and parts[2].isdigit() else 0
    idx = (_stable_int(f"{seed}|{salt}") + urutan) % len(templates)
    return templates[idx]


def _tema(niche: Niche) -> str:
    return TEMA.get(_slug(niche), (niche.name or "Indonesia").lower())


def _theme_meta(questions: list, niche: Niche, batch: Batch | None = None,
                fmt: dict | None = None) -> dict:
    """Tema tampilan untuk satu video.

    Batch baru (``theme_per_video``) memakai deteksi tema dari soal. Batch lama
    tetap memakai label niche seperti semula.
    """
    fmt = fmt or _batch_format(batch, niche)
    if fmt.get("theme_per_video") and questions:
        theme = theme_service.detect_theme(
            questions, theme_service.default_theme(niche.slug))
        if theme:
            info = dict(theme_service.meta(theme))
            info["theme"] = theme
            info["dynamic"] = True
            return info
    slug = _slug(niche)
    return {
        "theme": "",
        "label": (fmt.get("label_seri") or niche.label_seri or "").strip(),
        "word": _tema(niche),
        "thumb": "",
        "hashtag": SERI_TAGS.get(slug) or _pascal_tag(f"Kuis {niche.slug or niche.name}") or "#Kuis",
        "dynamic": False,
    }


def _option_letters(n_opsi: int) -> str:
    n = max(2, min(5, int(n_opsi or 3)))
    return "/".join("ABCDE"[:n])


def _caption_line1(questions: list, total: int, word: str) -> str:
    """Satu baris natural: '5 soal musik: dari gendang sampai talempong.'"""
    topics = theme_service.topic_keywords(questions, 10)
    if len(topics) >= 2:
        isi = f"dari {topics[0]} sampai {topics[-1]}"
    elif topics:
        isi = topics[0]
    else:
        isi = ""
    return (f"{total} soal {word}: {isi}." if isi else f"{total} soal {word} Nusantara.")


def _caption_dynamic(questions: list, total: int, theme_meta: dict,
                     n_opsi: int) -> str:
    """Caption 2 baris deterministik: isi konkret + CTA komentar.

    Tidak memakai kalimat LLM dan tidak menumpuk daftar kata kunci.
    """
    baris1 = _caption_line1(questions, total, theme_meta["word"])
    baris2 = (f"Jawab {_option_letters(n_opsi)} di komentar, "
              "kunci jawaban ada di komentar pin.")
    return "\n".join([baris1, baris2])[:480]


def _topik_pendek(questions: list, niche: Niche) -> str:
    if questions:
        q = questions[0]
        val = (getattr(q, "topik", "") or "").strip()
        if not val:
            val = re.sub(r"[?.!].*$", "", (getattr(q, "soal", "") or "")).strip()
        val = re.sub(r"\s+", " ", val).strip()
        if val:
            return " ".join(val.split()[:4])[:38]
    return (niche.name or "Indonesia")[:38]


def _potong_kata(text: str, maks: int) -> str:
    """Potong di spasi terakhir supaya tidak ada kata terpenggal di thumbnail/judul."""
    s = str(text or "").strip()
    if len(s) <= maks:
        return s
    potong = s[:maks]
    if " " in potong:
        potong = potong[:potong.rfind(" ")]
    return potong.strip(" ,.-") or s[:maks]


def _clarify_skor(text: str) -> str:
    """Ubah '5/5' jadi 'benar semua' supaya tidak dibaca sebagai pecahan/waktu."""
    s = str(text or "").strip()

    def ganti(m):
        a, b = m.group(1), m.group(2)
        return "benar semua" if a == b else f"{a} dari {b}"

    s = SLASH_RE.sub(ganti, s)
    return re.sub(r"\s+", " ", s).strip(" .")


def _pascal_tag(value: str) -> str:
    s = str(value or "")
    s = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", s)  # TahuIndonesia → Tahu Indonesia
    s = re.sub(r"[^A-Za-z0-9]+", " ", s)
    parts = [p for p in s.split() if p]
    if not parts:
        return ""
    return "#" + "".join(p[:1].upper() + p[1:].lower() for p in parts)[:32]


def _normalize_hashtags(niche: Niche, raw, topik: str, seed: str,
                        theme_meta: dict | None = None) -> list[str]:
    slug = _slug(niche)
    tm = theme_meta or {}
    if tm.get("dynamic"):
        seri = tm.get("hashtag") or "#Kuis"
    else:
        seri = (SERI_TAGS.get(slug)
                or _pascal_tag(f"Kuis {niche.slug or niche.name}") or "#Kuis")
    if not isinstance(raw, (list, tuple)):
        raw = [raw] if raw else []
    topic = ""
    for item in raw:
        tag = _pascal_tag(item)
        low = tag.lower()
        if not tag or low in GENERIC_TAGS or low in (BRAND_TAG.lower(), seri.lower()):
            continue
        topic = tag
        break
    if not topic:
        if tm.get("dynamic"):
            topic = _pascal_tag(f"Kuis {tm.get('word') or topik}") or seri
        else:
            topic = _pick(seed, "tag", TOPIC_TAGS.get(slug, [])) or _pascal_tag(topik) or seri

    out: list[str] = []
    seen: set[str] = set()
    for tag in (BRAND_TAG, seri, topic):
        low = tag.lower()
        if tag and low not in seen:
            out.append(tag)
            seen.add(low)
    if len(out) < 3:
        for tag in (TOPIC_TAGS.get(slug, []) + [_pascal_tag(niche.name),
                    _pascal_tag(f"Kuis {tm.get('word') or 'Indonesia'}")]):
            if tag and tag.lower() not in seen:
                out.append(tag)
                seen.add(tag.lower())
                break
    return out[:3]


def _line1(niche: Niche, questions: list, total: int, seed: str,
           theme_meta: dict | None = None) -> str:
    tm = theme_meta or {}
    if tm.get("dynamic"):
        return _caption_line1(questions, total, tm["word"])[:80]
    tpl = _pick(seed, "line1", CAPTION_TEMPLATES)
    return tpl.format(
        total=total, tema=_tema(niche), topik=_topik_pendek(questions, niche).lower()
    )[:80]


def _line2_fallback(seed: str) -> str:
    return _pick(seed, "line2", LINE2_TEMPLATES)


def _thumb_variant(raw: str, niche: Niche, questions: list, seed: str,
                   theme_meta: dict | None = None) -> str:
    tm = theme_meta or {}
    if tm.get("dynamic"):
        # Teks thumbnail selalu dari tema video, bukan karangan LLM/generik.
        return (tm.get("thumb") or "TEBAK DULU!")[:40]
    teks = str(raw or "").strip()
    if not teks or SLASH_RE.search(teks) or teks.upper() in GENERIC_THUMBS:
        topik = _potong_kata(_topik_pendek(questions, niche).upper(), 26)
        tpl = _pick(seed, "thumb", THUMB_TEMPLATES)
        return tpl.format(TOPIK=topik)[:40]
    return _clarify_skor(teks)[:40]


def _judul_variant(raw: str, niche: Niche, questions: list, total: int, seed: str,
                   theme_meta: dict | None = None) -> str:
    """Pakai judul LLM kalau sudah menyebut topik; kalau generik, rotasi dari template."""
    tm = theme_meta or {}
    dinamis = bool(tm.get("dynamic"))
    teks = str(raw or "").strip()
    if dinamis and teks:
        low = teks.lower()
        if any(w in low for w in theme_service.wrong_title_words(tm["theme"])):
            teks = ""
    topik = _topik_pendek(questions, niche).lower()
    kata_kunci = [k for k in topik.split() if len(k) > 3][:2]
    if (teks and len(teks) >= 12 and not SLASH_RE.search(teks)
            and kata_kunci and all(k in teks.lower() for k in kata_kunci)):
        return _clarify_skor(teks)[:60]
    tpl = _pick(seed, "judul", JUDUL_TEMPLATES)
    tema = tm["word"] if dinamis else _tema(niche)
    hasil = tpl.format(total=total, tema=tema, topik=_potong_kata(topik, 32))
    return (hasil[:1].upper() + hasil[1:])[:60]


def _extract_json(text: str) -> dict:
    text = (text or "").strip()
    text = re.sub(r"^```(?:json)?\s*", "", text, flags=re.I)
    text = re.sub(r"\s*```$", "", text)
    start = min([i for i in (text.find("{"), text.find("[")) if i >= 0] or [-1])
    if start < 0:
        raise ValueError("LLM tidak mengembalikan JSON")
    end = text.rfind("}")
    if end < start:
        raise ValueError("JSON tidak lengkap")
    return json.loads(text[start:end + 1])


def _questions_for_video(db: Session, video: Video):
    if not video.job_id:
        return []
    job = db.get(Job, video.job_id)
    if not job:
        return []
    batch = db.get(Batch, job.batch_id)
    if not batch:
        return []
    return [q for q in batch.questions if (q.nomor_video or 1) == (video.nomor_video or 1)]


def _batch_for_video(db: Session, video: Video):
    if not video.job_id:
        return None
    job = db.get(Job, video.job_id)
    return db.get(Batch, job.batch_id) if job else None


def _batch_format(batch: Batch | None, niche: Niche) -> dict:
    """Format yang dipakai batch. Batch lama tanpa snapshot tetap 5 opsi + penuh."""
    if batch is not None and (batch.format_meta or {}):
        fmt = dict(batch.format_meta or {})
        if (batch.label_seri or "").strip():
            fmt["label_seri"] = batch.label_seri
        if batch.nomor_seri:
            fmt["nomor_seri"] = int(batch.nomor_seri)
        return fmt
    if batch is not None:
        return {
            "jumlah_opsi": 5,
            "mode_pembahasan": "penuh",
            "detik_hitung": int(niche.waktu_berpikir or 7),
            "label_seri": batch.label_seri or "",
            "nomor_seri": int(batch.nomor_seri or 0),
            "cta_komentar": "",
            "akhir_skor": False,
        }
    return {
        "jumlah_opsi": int(niche.jumlah_opsi or 5),
        "mode_pembahasan": niche.mode_pembahasan or "penuh",
        "detik_hitung": int(niche.detik_hitung or niche.waktu_berpikir or 7),
        "label_seri": niche.label_seri or "",
        "nomor_seri": int(niche.nomor_seri_mulai or 0),
        "cta_komentar": niche.cta_komentar or "",
        "akhir_skor": bool(niche.akhir_skor),
    }


def _short_caption(text: str, total: int, cta: str, line1: str,
                   line2_fallback: str) -> str:
    """Caption 3 baris: hook unik + pertanyaan ringan + CTA dari pengaturan.

    Baris 1 dibuat deterministik di kode supaya tidak jadi kalimat generik/angka slash.
    Baris 2 boleh memakai kalimat model, tapi ajakan komentar/skor dari model dibuang.
    """
    raw = re.sub(r"\s+", " ", (text or "").replace("\r", " ")).strip()
    raw = re.sub(r"(?i)video ini membahas[: ]*", "", raw)
    raw = re.sub(r"(?i)ikuti .*? untuk .*?(?=[.!?]|$)", "", raw).strip(" .")
    parts = [x.strip(" .") for x in re.split(r"(?<=[.!?])\s+|\n+", raw) if x.strip()]

    line2 = line2_fallback
    for part in parts:
        low = part.lower()
        if len(part) <= 8 or "komentar" in low or SLASH_RE.search(part):
            continue
        if low.startswith(("ikuti ", "tulis ", "berapa skor", "coba jawab dulu di kolom")):
            continue
        line2 = _clarify_skor(part)[:90]
        break

    cta_line = _clarify_skor(cta or f"Tulis skor {total} dari {total} di komentar")
    if line2.lower() == cta_line.lower():
        line2 = line2_fallback
    return "\n".join([line1, line2, cta_line])[:480]


def _fallback_meta(niche: Niche, questions: list, video: Video,
                   fmt: dict | None = None, batch: Batch | None = None,
                   theme_meta: dict | None = None) -> dict:
    total = max(1, len(questions))
    fmt = fmt or {}
    tm = theme_meta or _theme_meta(questions, niche, batch, fmt)
    cta = (fmt.get("cta_komentar") or "").strip()
    label = (tm.get("label") if tm.get("dynamic") else
             (fmt.get("label_seri") or "").strip())
    base_seri = int(fmt.get("nomor_seri") or 0)
    part = base_seri + max(0, (video.nomor_video or 1) - 1) if base_seri else 0
    seed = _seed(niche, video, batch)
    topik = _topik_pendek(questions, niche)
    if tm.get("dynamic"):
        caption = _caption_dynamic(questions, total, tm,
                                   int(fmt.get("jumlah_opsi") or 3))
    else:
        caption = "\n".join([
            _line1(niche, questions, total, seed, tm),
            _line2_fallback(seed),
            _clarify_skor(cta or f"Tulis skor {total} dari {total} di komentar"),
        ])[:480]
    return {
        "judul": _judul_variant("", niche, questions, total, seed, tm),
        "caption": caption,
        "hashtags": _normalize_hashtags(niche, [], topik, seed, tm),
        "keywords": [topik.lower(), f"kuis {tm.get('word') or 'Indonesia'}",
                     "kuis Indonesia", niche.name.lower(), "video edukasi"],
        "thumbnail_text": _thumb_variant("", niche, questions, seed, tm),
        "_cta_komentar": cta,
        "_label_seri": label,
        "_nomor_seri": part,
    }


def _pinned_comment(questions: list, meta: dict) -> str:
    if not questions:
        return ""
    kunci = " ".join(f"{i}{q.jawaban}" for i, q in enumerate(questions, 1))
    cta = (meta.get("_cta_komentar") or "").strip()
    text = f"Kunci jawaban: {kunci}."
    if cta:
        text += f" {cta}"
    return text[:240]


def generate_meta(db: Session, niche: Niche, questions: list, video: Video,
                  batch: Batch | None = None) -> dict:
    fmt = _batch_format(batch, niche)
    tm = _theme_meta(questions, niche, batch, fmt)
    cta = (fmt.get("cta_komentar") or "").strip()
    label = (tm.get("label") if tm.get("dynamic") else
             (fmt.get("label_seri") or "").strip())
    mode = fmt.get("mode_pembahasan") or "penuh"
    seed = _seed(niche, video, batch)
    topik = _topik_pendek(questions, niche)
    baris1 = _line1(niche, questions, len(questions), seed, tm)
    baris2_default = _line2_fallback(seed)
    ringkas = "\n".join(
        f"- {q.soal} Jawaban: {q.jawaban}. Pembahasan: {' '.join(q.langkah or [])}"
        for q in questions[:10]
    )
    user = f"""Niche: {niche.name}
Badge: {niche.badge}
Audiens: {niche.audiens or 'umum'}
Tagline: {json.dumps(niche.tagline or [], ensure_ascii=False)}
CTA merek: {niche.cta}
Tema video: {tm.get('word') or '-'}
Label seri: {label or '-'}
Part: {fmt.get('nomor_seri') or '-'}
Format video: {len(questions)} soal, {fmt.get('jumlah_opsi', 5)} pilihan, pembahasan {mode}.
Video ke-{video.nomor_video or 1}.

Soal dalam video ini:
{ringkas or '-'}
"""
    try:
        result, _ = call_with_fallback(
            db, "llm", lambda p: generate_questions_text(p, SYSTEM, user))
        data = _extract_json(result.text)
        meta = {
            "judul": _judul_variant(str(data.get("judul") or ""), niche, questions,
                                    len(questions), seed, tm),
            "caption": (_caption_dynamic(questions, len(questions), tm,
                                         int(fmt.get("jumlah_opsi") or 3))
                        if tm.get("dynamic")
                        else _short_caption(str(data.get("caption") or ""),
                                            len(questions), cta, baris1, baris2_default)),
            "hashtags": _normalize_hashtags(niche, data.get("hashtags") or [],
                                            topik, seed, tm),
            "keywords": [str(x).strip() for x in (data.get("keywords") or []) if str(x).strip()][:8],
            "thumbnail_text": _thumb_variant(
                str(data.get("thumbnail_text") or ""), niche, questions, seed, tm),
            "_cta_komentar": cta,
            "_label_seri": label,
            "_nomor_seri": int(fmt.get("nomor_seri") or 0),
        }
        if not meta["judul"] or not meta["caption"]:
            raise ValueError("Metadata kosong")
        if len(meta["hashtags"]) != 3:
            raise ValueError("Hashtag tidak lengkap")
        return meta
    except Exception:
        return _fallback_meta(niche, questions, video, fmt, batch, tm)


def _background_path(video: Video) -> str | None:
    """Path absolut background yang sedang dipakai video, kalau ada dan file-nya valid."""
    try:
        asset = video.background if video.background_id else None
    except Exception:  # noqa: BLE001 - relasi opsional, jangan gagalkan paket
        asset = None
    if not asset or not asset.file_path:
        return None
    p = ROOT / asset.file_path
    return str(p) if p.exists() else None


def make_thumbnail(niche: Niche, meta: dict, out_path: Path, cache_dir: Path,
                   background_image: str | None = None, questions: list | None = None,
                   nd: dict | None = None, fmt: dict | None = None) -> Path:
    """Cover 1080x1920.

    Batch baru: thumbnail = frame kartu soal pertama (sama persis dengan frame 0).
    Batch lama: desain hook text seperti sebelumnya.
    """
    out_path.parent.mkdir(parents=True, exist_ok=True)
    cache_dir.mkdir(parents=True, exist_ok=True)
    fmt = fmt or {}
    if (fmt.get("cover_from_question") and questions and nd
            and int(fmt.get("jumlah_opsi") or 5) <= 3):
        first = questions[0]
        qdict = first.to_render_dict() if hasattr(first, "to_render_dict") else first
        # Samakan chip "SOAL 1/5" dengan frame 0 hasil render_video.
        qdict = dict(qdict, nomor="1", total=str(len(questions)))
        R.render_question_frame(qdict, nd, str(out_path), str(cache_dir),
                                background_image=background_image, t=0.0)
        return out_path
    warna = dict(niche.warna or {})
    if background_image and os.path.exists(background_image):
        bg = R.build_bg_image(background_image, warna, str(cache_dir))
    else:
        bg = R.build_bg(warna, str(cache_dir))
    im = Image.fromarray(bg[130:130 + R.H].copy()).convert("RGBA")

    overlay = Image.new("RGBA", im.size, (5, 7, 20, 120))
    im = Image.alpha_composite(im, overlay)

    aksen = warna.get("aksen", "#FFC83D")
    tua = warna.get("tua", "#0E1440")
    d = ImageDraw.Draw(im)
    W, H = im.size

    # badge niche / seri (y=380)
    label = (meta.get("_label_seri") or "").strip()
    nomor_seri = int(meta.get("_nomor_seri") or 0)
    if label and nomor_seri:
        badge = f"{label} • PART {nomor_seri}"
    else:
        badge = label or meta.get("judul") or niche.name
    bf, blines, _ = R.fit(badge[:48], "Bold", W - 160, 34, 20, 1)
    tw = int(bf.getlength(blines[0]) + 70)
    bx = (W - tw) // 2
    d.rounded_rectangle((bx, 360, bx + tw, 418), radius=29, fill=__hex_alpha(aksen, 45),
                        outline=__hex_alpha(aksen, 220), width=2)
    d.text((W // 2, 389), blines[0], font=bf, fill=__hex_alpha(tua, 255), anchor="mm")

    # hook besar di tengah (y ~700-1000)
    text = meta.get("thumbnail_text") or "TAHU NGGAK?"
    f, lines, size = R.fit(text, "Bold", W - 140, 132, 56, 3, gap=1.05)
    lh = int(size * 1.08)
    y0 = 820 - (len(lines) - 1) * lh / 2
    for i, line in enumerate(lines):
        d.text((W // 2, y0 + i * lh), line, font=f, fill=(255, 255, 255, 255),
               anchor="mm", stroke_width=5, stroke_fill=(0, 0, 0, 190))

    # penanda video
    nomor = meta.get("_nomor") or 1
    total = meta.get("_total") or 1
    sf = R.F("Bold", 34)
    d.text((W // 2, 1090), f"VIDEO {nomor} / {total}", font=sf,
           fill=__hex_alpha(aksen, 235), anchor="mm")

    # brand (y=1460)
    brand = (niche.name or "Langsung Ngerti").upper()
    gf, glines, _ = R.fit(brand, "Bold", W - 160, 52, 30, 1)
    d.text((W // 2, 1460), glines[0], font=gf, fill=(255, 255, 255, 255), anchor="mm")
    tagline = " · ".join(
        str(pair[1]).strip() for pair in (niche.tagline or [])
        if isinstance(pair, (list, tuple)) and len(pair) > 1 and str(pair[1]).strip()
    ) or "trik & fakta tiap hari"
    df, dlines, _ = R.fit(tagline, "Medium", W - 160, 26, 20, 1)
    d.text((W // 2, 1508), dlines[0], font=df, fill=(210, 216, 245, 230), anchor="mm")

    im.convert("RGB").save(out_path, "JPEG", quality=90, optimize=True)
    return out_path


def __hex_alpha(hex_color: str, alpha: int):
    s = (hex_color or "#FFC83D").lstrip("#")
    try:
        return tuple(int(s[i:i + 2], 16) for i in (0, 2, 4)) + (alpha,)
    except Exception:
        return (255, 200, 61, alpha)


def build_package(db: Session, video: Video, niche: Niche, out_dir: Path = THUMB_DIR) -> VideoPackage:
    questions = _questions_for_video(db, video)
    batch = _batch_for_video(db, video)
    fmt = _batch_format(batch, niche)
    tm = _theme_meta(questions, niche, batch, fmt)
    meta = generate_meta(db, niche, questions, video, batch=batch)
    meta["_nomor"] = video.nomor_video or 1
    meta["_total"] = _total_videos(db, video)

    nd = format_service.niche_dict(niche, batch)
    if tm.get("dynamic"):
        nd = format_service.apply_theme(nd, tm["theme"], video.nomor_video or 1)

    thumb_path = out_dir / f"thumb_{video.id:04d}_{video.nomor_video or 1:02d}.jpg"
    cache_dir = STORAGE / "tmp" / "cache" / (niche.slug or "niche")
    make_thumbnail(niche, meta, thumb_path, cache_dir, _background_path(video),
                   questions=questions, nd=nd, fmt=fmt)

    pkg = db.query(VideoPackage).filter(VideoPackage.video_id == video.id).first()
    if not pkg:
        pkg = VideoPackage(video_id=video.id, niche_id=niche.id, created_at=now())
        db.add(pkg)
    pkg.judul = meta["judul"]
    pkg.caption = meta["caption"]
    pkg.hashtags = meta["hashtags"]
    pkg.keywords = meta["keywords"]
    pkg.thumbnail_path = relpath(thumb_path)
    pkg.thumbnail_text = meta["thumbnail_text"]
    pkg.pinned_comment = _pinned_comment(questions, meta)
    pkg.cover_frame_sec = 0 if fmt.get("cover_from_question") else COVER_MS
    db.commit()
    db.refresh(pkg)
    return pkg


def _total_videos(db: Session, video: Video) -> int:
    if not video.job_id:
        return 1
    job = db.get(Job, video.job_id)
    if not job:
        return 1
    return db.query(Video).filter(Video.job_id == job.id).count()


def thumbnail_meta(db: Session, video: Video, niche: Niche) -> dict:
    """Metadata yang dibutuhkan make_thumbnail, disusun dari paket yang sudah ada."""
    pkg = video.package
    batch = _batch_for_video(db, video)
    fmt = _batch_format(batch, niche)
    nomor = video.nomor_video or 1
    base = int(fmt.get("nomor_seri") or 0)
    return {
        "judul": pkg.judul if pkg else "",
        "thumbnail_text": (pkg.thumbnail_text if pkg else "") or "TAHU NGGAK?",
        "_label_seri": (fmt.get("label_seri") or "").strip(),
        "_nomor_seri": (base + max(0, nomor - 1)) if base else 0,
        "_nomor": nomor,
        "_total": _total_videos(db, video),
    }


def refresh_thumbnail(db: Session, video: Video, niche: Niche | None = None,
                      out_path: Path | None = None,
                      background_image: str | None = None) -> Path | None:
    """Gambar ulang thumbnail tanpa memanggil LLM (teks paket tidak berubah)."""
    if not video.package:
        return None
    niche = niche or db.get(Niche, video.niche_id)
    if not niche:
        return None
    batch = _batch_for_video(db, video)
    fmt = _batch_format(batch, niche)
    questions = _questions_for_video(db, video)
    tm = _theme_meta(questions, niche, batch, fmt)
    nd = format_service.niche_dict(niche, batch)
    if tm.get("dynamic"):
        nd = format_service.apply_theme(nd, tm["theme"], video.nomor_video or 1)
    target = Path(out_path) if out_path else ROOT / video.package.thumbnail_path
    cache_dir = STORAGE / "tmp" / "cache" / (niche.slug or "niche")
    bg = background_image if background_image is not None else _background_path(video)
    make_thumbnail(niche, thumbnail_meta(db, video, niche), target, cache_dir, bg,
                   questions=questions, nd=nd, fmt=fmt)
    if out_path is None:
        db.commit()
    return target


def regenerate_package(db: Session, video: Video) -> VideoPackage | None:
    niche = db.get(Niche, video.niche_id)
    if not niche or not video.package:
        return None
    pkg = video.package
    pkg_path = ROOT / pkg.thumbnail_path
    if pkg_path.exists():
        pkg_path.unlink(missing_ok=True)
    return build_package(db, video, niche)


def _stream_types(path: Path) -> list[str]:
    try:
        out = subprocess.check_output(
            ["ffprobe", "-v", "error", "-show_entries", "stream=codec_type",
             "-of", "json", str(path)], text=True)
        return [s.get("codec_type", "") for s in json.loads(out).get("streams", [])]
    except Exception:
        return []


def _audio_params(path: Path) -> tuple[str, int] | None:
    """Ambil layout & sample rate audio supaya cover senyap bisa digabung mulus."""
    try:
        out = subprocess.check_output(
            ["ffprobe", "-v", "error", "-select_streams", "a:0",
             "-show_entries", "stream=channels,sample_rate", "-of", "json", str(path)],
            text=True)
        streams = json.loads(out).get("streams") or []
        if not streams:
            return None
        channels = int(streams[0].get("channels") or 1)
        rate = int(streams[0].get("sample_rate") or 44100)
        return ("mono" if channels == 1 else "stereo"), rate
    except Exception:
        return None


def update_video_cover(db: Session, video: Video) -> bool:
    """Ganti hanya 0,3 detik pertama MP4 dengan thumbnail terbaru.

    Sisa video disalin apa adanya (tanpa render ulang kuis/audio/subtitle).
    Cover baru diberi audio senyap yang parameternya sama dengan audio asli,
    supaya stream copy tidak membuang audio. MP4 lama dibackup dulu.
    """
    pkg = video.package
    if not pkg or not pkg.thumbnail_path or not video.path:
        return False
    thumb = ROOT / pkg.thumbnail_path
    src = ROOT / video.path
    if not thumb.exists() or not src.exists():
        return False

    cover_sec = (pkg.cover_frame_sec or COVER_MS) / 1000.0
    if cover_sec <= 0:
        # Batch baru: frame 0 sudah kartu soal, tidak ada cover branding yang
        # perlu diganti. Thumbnail cukup diperbarui sebagai file.
        return False
    audio = _audio_params(src)
    if not audio and "audio" in _stream_types(src):
        # ffprobe gagal baca detail, tapi audio ada → pakai default renderer.
        audio = ("mono", 44100)
    work = STORAGE / "tmp" / "cover_update" / str(video.id)
    work.mkdir(parents=True, exist_ok=True)
    cover_mp4 = work / "cover.mp4"
    tail_mp4 = work / "tail.mp4"
    merged = work / "merged.mp4"
    list_file = work / "concat.txt"

    # Cover harus punya stream audio yang sama dengan sisa video; kalau tidak,
    # ffmpeg concat -c copy akan menghasilkan video tanpa suara.
    cover_cmd = ["ffmpeg", "-v", "error", "-y", "-loop", "1", "-i", str(thumb)]
    if audio:
        layout, rate = audio
        cover_cmd += ["-f", "lavfi", "-i",
                      f"anullsrc=channel_layout={layout}:sample_rate={rate}"]
    cover_cmd += ["-t", f"{cover_sec:.3f}", "-r", "30", "-vf", "scale=1080:1920",
                  "-c:v", "libx264", "-crf", "20", "-preset", "veryfast",
                  "-pix_fmt", "yuv420p"]
    if audio:
        cover_cmd += ["-c:a", "aac", "-b:a", "128k", "-shortest"]
    cover_cmd.append(str(cover_mp4))
    R.run(cover_cmd, "encode cover baru")

    # Tiap segmen video awalnya di-encode terpisah, jadi batas 0,3 detik adalah
    # keyframe — aman untuk stream copy.
    R.run(["ffmpeg", "-v", "error", "-y", "-ss", f"{cover_sec:.3f}", "-i", str(src),
           "-c", "copy", str(tail_mp4)], "potong cover lama")

    list_file.write_text(
        f"file '{cover_mp4.as_posix()}'\nfile '{tail_mp4.as_posix()}'\n",
        encoding="utf-8",
    )
    try:
        R.run(["ffmpeg", "-v", "error", "-y", "-f", "concat", "-safe", "0",
               "-i", str(list_file), "-c", "copy", str(merged)], "gabung cover"),
    except Exception:
        # Fallback: parameter codec beda → re-encode ringan satu kali.
        R.run(["ffmpeg", "-v", "error", "-y", "-f", "concat", "-safe", "0",
               "-i", str(list_file), "-c:v", "libx264", "-crf", "20",
               "-preset", "veryfast", "-pix_fmt", "yuv420p",
               "-c:a", "aac", str(merged)], "gabung cover (re-encode)")

    # Jangan pernah menimpa video asli kalau audio hilang di hasil gabung.
    types = _stream_types(merged)
    if "video" not in types:
        raise RuntimeError("Hasil gabung cover tidak punya stream video")
    if audio and "audio" not in types:
        raise RuntimeError("Audio hilang saat menggabungkan cover")

    backup_dir = STORAGE / "tmp" / "backup"
    backup_dir.mkdir(parents=True, exist_ok=True)
    stamp = int(time.time())
    shutil.copy2(src, backup_dir / f"video_{video.id}_{stamp}.mp4")
    tmp_out = src.with_name(f"{src.stem}.cover{stamp}.mp4")
    shutil.move(str(merged), str(tmp_out))
    os.replace(tmp_out, src)

    video.size = src.stat().st_size
    try:
        dur = subprocess.check_output(
            ["ffprobe", "-v", "error", "-show_entries", "format=duration",
             "-of", "default=nw=1:nk=1", str(src)], text=True,
        ).strip()
        video.duration = float(dur)
    except Exception:
        pass  # durasi lama tetap dipakai kalau ffprobe gagal
    db.commit()
    db.refresh(video)
    return True
