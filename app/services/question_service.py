"""Generate soal menarik lewat LLM (9Router) dengan output JSON terstruktur + dedup topik."""
import difflib
import json
import re
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import Batch, Niche, Question, now
from ..providers.base import call_with_fallback
from ..providers.llm import generate_questions_text
from . import theme_service

SIM_THRESHOLD = 0.72
MAX_EXCLUSION = 150
CHUNK_SIZE = 10  # maks soal per panggilan LLM (respons besar memicu timeout)

# Kata seperti "asal/nama/kue/mula" sengaja DIPERTahankan: dalam niche sejarah/kuliner
# kata itu bagian dari frasa topik dan membantu mendeteksi variasi dekat.
STOPWORDS = {
    "yang", "dari", "si", "sang", "dan", "di", "ke", "untuk", "tentang", "apa", "kenapa",
    "tahu", "ngga", "nggak", "gak", "kah", "ya", "the", "adalah", "ini", "itu",
    "dalam", "pada", "dengan", "sebuah", "suatu", "para",
}


def norm_topik(text: str) -> str:
    s = re.sub(r"[^a-z0-9\s]", " ", (text or "").lower())
    tokens = [t for t in s.split() if len(t) > 1 and t not in STOPWORDS]
    return " ".join(tokens) or s.strip()


def similarity(a: str, b: str) -> float:
    na, nb = norm_topik(a), norm_topik(b)
    if not na or not nb:
        return 0.0
    return difflib.SequenceMatcher(None, na, nb).ratio()


BASE_PROMPT = """Kamu adalah penulis soal video pendek (Reels/TikTok) yang ahli di bidangnya.
Kuncinya: SINGKAT tapi TETAP JELAS. Penonton harus mengerti soal tanpa penjelasan tambahan.

Aturan menulis soal (terapkan semua):
1. SOAL: tepat SATU kalimat, maksimal 120 karakter, diakhiri tanda "?".
   Wajib menyebut SUBJEK/ENTITAS secara eksplisit. Boleh satu frasa konteks pendek di depan.
   DILARANG cerita panjang, latar belakang, atau kalimat pembuka seperti "Tahukah kamu bahwa...".
   Contoh BENAR: "Kenapa kue Bika Ambon jadi ikon Medan?"
   Contoh SALAH: "Namanya Bika Ambon tapi malah jadi ikon oleh-oleh Medan. Tahukah kamu kenapa kue ini disebut Ambon padahal asalnya dari Medan?"
2. PILIHAN: satu jawaban benar secara logis, empat pengecoh masuk akal, bentuk paralel.
3. PEMBAHASAN: SATU paragraf tunggal, maksimal 140 karakter. Berisi fakta kunci (sebut SUBJEK + NAMA/ANGKA, jangan "dia"/"itu"/"ini"), lalu kesimpulan diawali "Jadi, " yang menyebut jawaban benar.
   - DILARANG memecah jadi beberapa langkah/nomor, mengulang kalimat soal, membuat "tips cepat", atau catatan tambahan.
   Contoh BENAR: "Dibuat Lung Sin Wijaya di Medan. Jadi, Ambon = kualitas daging, bukan asal kota."
   Contoh SALAH: ["Dibuat Lung Sin Wijaya di Medan.", "Jadi, Ambon = kualitas daging, bukan asal kota."]
4. KETERKAITAN: kata kunci jawaban benar HARUS muncul di pembahasan.
5. TOPIK: field "topik" berisi 3-6 kata ENTITAS utama, misal "bika ambon medan", "indonesia raya 1928".
6. Bahasa natural, singkat, konkret. Hindari "mari kita", "dalam konteks", "penting untuk dicatat".
7. Jangan mengulang topik yang sama antar soal atau topik dari daftar larangan.

OUTPUT: kembalikan HANYA JSON array. Tanpa markdown, tanpa penjelasan, tanpa backtick.
Format setiap elemen:
{
  "topik": "bika ambon medan",
  "judul": "nama pendek (maks 6 kata)",
  "soal": "Satu kalimat, maks 120 karakter?",
  "opsi": {"A":"...", "B":"...", "C":"...", "D":"...", "E":"..."},
  "jawaban": "B",
  "pembahasan": "Fakta kunci singkat. Jadi, kesimpulan yang menyebut jawaban."
}
Isi E boleh dikosongkan "" untuk 4 pilihan. jawaban harus salah satu kunci yang diisi.
"""


BASE_PROMPT_3_PENUH = """Kamu adalah penulis soal video pendek (Reels/TikTok) yang ahli di bidangnya.
Kuncinya: mudah dipahami, 3 pilihan, dan pembahasan tetap satu blok singkat.

Aturan menulis soal (terapkan semua):
1. SOAL: tepat SATU kalimat, panjang 40-90 karakter, diakhiri tanda "?".
   Wajib menyebut SUBJEK/ENTITAS secara eksplisit DAN satu konteks singkat
   (waktu, tempat, kategori, atau peristiwa) supaya penonton paham tanpa mikir panjang.
   Contoh BENAR: "Pada 17 Agustus 1945, siapa yang membacakan Proklamasi Indonesia?"
   Contoh SALAH: "Siapa yang baca proklamasi?" (tanpa konteks).
   DILARANG cerita panjang atau pembuka "Tahukah kamu bahwa...".
2. TINGKAT KESULITAN: SEMUA soal mudah. 3 pertama sangat mudah (level SD), dua terakhir
   mudah atau sedang ringan. Kalau ragu, pilih yang LEBIH MUDAH.
3. PILIHAN: TEPAT 3 opsi (A, B, C), satu benar dan dua pengecoh masuk akal.
   Maksimal 26 karakter per opsi. Jangan membuat opsi D atau E.
4. PEMBAHASAN: SATU paragraf, maksimal 120 karakter. Fakta kunci dulu, lalu akhiri
   dengan "Jadi, ..." yang menyebut jawaban benar.
5. KETERKAITAN: kata kunci jawaban benar HARUS muncul di pembahasan.
6. Bahasa natural dan singkat. Hindari "mari kita", "dalam konteks", "penting untuk dicatat".
7. Jangan mengulang topik yang sama antar soal atau topik dari daftar larangan.

OUTPUT: kembalikan HANYA JSON array. Tanpa markdown, tanpa penjelasan, tanpa backtick.
Format setiap elemen:
{
  "topik": "borobudur jawa tengah",
  "judul": "nama pendek (maks 6 kata)",
  "soal": "Satu kalimat dengan konteks, 40-90 karakter?",
  "opsi": {"A":"...", "B":"...", "C":"..."},
  "jawaban": "B",
  "pembahasan": "Fakta kunci singkat. Jadi, kesimpulan yang menyebut jawaban."
}
"""


DEFAULT_SYSTEM = """Kamu ahli membuat soal pilihan ganda Bahasa Indonesia untuk video edukasi pendek."""


BASE_PROMPT_RINGKAS = """Kamu penulis kuis pendek untuk Reels/TikTok Indonesia.
Tujuannya: penonton merasa pintar dan bertahan sampai soal terakhir, bukan merasa diuji.

Aturan menulis soal (terapkan semua):
1. SOAL: tepat SATU kalimat, panjang 40-90 karakter, diakhiri "?". Sebut subjeknya jelas
   DAN sertakan satu konteks singkat (waktu/tempat/kategori/peristiwa).
   Contoh BENAR: "Pada 17 Agustus 1945, siapa yang membacakan Proklamasi Indonesia?"
   Contoh BENAR: "Candi Borobudur di Jawa Tengah dibangun oleh dinasti apa?"
   Contoh SALAH: "Candi Borobudur ada di provinsi mana?" (terlalu pendek, tanpa konteks)
   Contoh SALAH: "Tahukah kamu bahwa candi yang dibangun dinasti Syailendra dan terletak di Jawa Tengah ini bernama apa?"
2. TINGKAT KESULITAN: SEMUA soal WAJIB mudah. 3 pertama sangat mudah (level SD).
   Soal ke-4 dan ke-5 mudah atau sedang ringan. DILARANG hafalan sempit, tahun/angka rawan
   tertukar, atau tokoh daerah yang jarang terdengar. Kalau ragu, pilih yang LEBIH MUDAH.
3. PILIHAN: TEPAT 3 opsi (A, B, C). Satu benar, dua pengecoh masuk akal, bentuk paralel,
   maksimal 26 karakter per opsi. Jangan membuat opsi E.
4. PEMBAHASAN: kosongkan ("") atau satu fakta singkat maksimal 60 karakter tanpa kata "Jadi,".
   DILARANG menulis paragraf penjelasan panjang.
5. Bahasa manusia, bukan bahasa buku. Dilarang "mari kita", "dalam konteks", "penting untuk dicatat".
6. Jangan mengulang topik yang sama antar soal atau topik dari daftar larangan.

OUTPUT: kembalikan HANYA JSON array. Tanpa markdown, tanpa penjelasan, tanpa backtick.
Format setiap elemen:
{
  "topik": "borobudur jawa tengah",
  "judul": "nama pendek (maks 6 kata)",
  "soal": "Satu kalimat dengan konteks, 40-90 karakter?",
  "opsi": {"A":"...", "B":"...", "C":"..."},
  "jawaban": "B",
  "pembahasan": ""
}
"""


def is_ringkas(niche: Niche) -> bool:
    """Format pendek: tanpa pembahasan penuh atau maksimal 3 pilihan."""
    mode = (niche.mode_pembahasan or "penuh").strip().lower()
    return int(niche.jumlah_opsi or 5) <= 3 or mode in ("none", "fakta")


def build_system_prompt(niche: Niche) -> str:
    niche_part = (niche.system_prompt or "").strip() or DEFAULT_SYSTEM
    mode = (niche.mode_pembahasan or "penuh").strip().lower()
    jumlah = 3 if mode != "penuh" else int(niche.jumlah_opsi or 5)
    if mode != "penuh":
        base = BASE_PROMPT_RINGKAS
    elif jumlah <= 3:
        base = BASE_PROMPT_3_PENUH
    else:
        base = BASE_PROMPT
    aturan_opsi = (
        f"- Format video: tepat {jumlah} pilihan, mode pembahasan '{niche.mode_pembahasan or 'penuh'}'.\n"
        "- Soal panjang 40-90 karakter, satu kalimat, memuat subjek + satu konteks singkat "
        "(waktu/tempat/kategori/peristiwa), tetap mudah."
    )
    context = f"""
BIKIN SOAL UNTUK NICHE INI:
- Nama niche: {niche.name}
- Tagline brand: {json.dumps(niche.tagline or [], ensure_ascii=False)}
- Badge: {niche.badge}
- Audiens: {niche.audiens or 'umum'}
- CTA di akhir video: {niche.cta}
{aturan_opsi}

PENGETAHUAN NICHE / PANDUAN KHUSUS (WAJIB dipatuhi):
{niche_part}
"""
    return base + context


def _extract_json(text: str):
    text = (text or "").strip()
    text = re.sub(r"^```(?:json)?\s*", "", text, flags=re.I)
    text = re.sub(r"\s*```$", "", text)
    start = min([i for i in (text.find("["), text.find("{")) if i >= 0] or [-1])
    if start < 0:
        raise ValueError("LLM tidak mengembalikan JSON")
    opening = text[start]
    closing = "]" if opening == "[" else "}"
    end = text.rfind(closing)
    if end < start:
        raise ValueError("JSON tidak lengkap")
    return json.loads(text[start:end + 1])


def existing_topics(db: Session, niche_id: int) -> list:
    rows = db.execute(
        select(Question.topik, Question.judul, Question.soal)
        .where(Question.niche_id == niche_id)
        .order_by(Question.id.desc())
        .limit(MAX_EXCLUSION)
    ).all()
    out = []
    for topik, judul, soal in rows:
        val = (topik or judul or soal or "").strip()
        if val:
            out.append(val)
    return out


def is_duplicate(candidate: str, used: list) -> bool:
    nc = norm_topik(candidate)
    if not nc:
        return False
    for u in used:
        if similarity(nc, u) >= SIM_THRESHOLD:
            return True
    return False


def _normalize(item: dict, idx: int, jumlah_opsi: int = 5,
               wajib_pembahasan: bool = True, maks_soal: int = 120,
               min_soal: int = 12) -> dict:
    if not isinstance(item, dict):
        raise ValueError(f"Soal ke-{idx} bukan objek")
    soal = str(item.get("soal") or "").strip()
    if len(soal) < min_soal:
        raise ValueError(
            f"Soal ke-{idx} terlalu pendek ({len(soal)} < {min_soal} karakter). "
            "Tambahkan konteks waktu/tempat/kategori, jangan hanya 'X siapa?'")
    if len(soal) > maks_soal:
        raise ValueError(f"Soal ke-{idx} terlalu panjang ({len(soal)} > {maks_soal})")
    judul = str(item.get("judul") or f"soal {idx}")[:160]
    topik = str(item.get("topik") or "").strip() or judul
    raw_opsi = item.get("opsi") or item.get("opsi_jawaban") or {}
    if isinstance(raw_opsi, list):
        raw_opsi = {chr(65 + i): str(v) for i, v in enumerate(raw_opsi)}
    opsi = {}
    for k, v in raw_opsi.items():
        key = str(k).strip().upper()[:1]
        text = str(v).strip()
        if key in "ABCDE" and text:
            opsi[key] = text
    if len(opsi) < 2:
        raise ValueError(f"Soal ke-{idx} harus punya minimal 2 opsi")

    # Baca jawaban sebelum memotong opsi supaya jawaban benar tidak ikut terbuang.
    raw_jawaban = str(item.get("jawaban") or "").strip().upper()
    jawaban = ""
    if raw_jawaban:
        if raw_jawaban in opsi:
            jawaban = raw_jawaban
        elif raw_jawaban.isdigit() and 1 <= int(raw_jawaban) <= 5:
            jawaban = "ABCDE"[int(raw_jawaban) - 1]
        else:
            m = re.match(r"^([A-E])", raw_jawaban)
            if m:
                jawaban = m.group(1)
    if jawaban not in opsi:
        # Sebagian model mengirim teks jawaban, bukan huruf.
        for k, v in opsi.items():
            if norm_topik(v) == norm_topik(raw_jawaban):
                jawaban = k
                break
    if jawaban not in opsi:
        raise ValueError(f"Soal ke-{idx}: jawaban '{raw_jawaban or '-'}' tidak ada di opsi")

    order = [k for k in "ABCDE" if k in opsi]
    if len(order) > jumlah_opsi:
        # Pertahankan jawaban benar, ambil pengecoh pertama, lalu rapikan huruf A..C.
        pilihan = [k for k in order if k != jawaban][:max(0, jumlah_opsi - 1)]
        pilihan.append(jawaban)
        pilihan = [k for k in order if k in set(pilihan)]
        opsi = {chr(65 + i): opsi[k] for i, k in enumerate(pilihan)}
        jawaban = chr(65 + pilihan.index(jawaban))
    elif len(opsi) != jumlah_opsi:
        raise ValueError(f"Soal ke-{idx}: butuh {jumlah_opsi} opsi, dapat {len(opsi)}")
    # rapikan urutan kunci A..E
    opsi = {k: opsi[k] for k in [x for x in "ABCDE" if x in opsi]}
    pembahasan = str(item.get("pembahasan") or "").strip()
    if not pembahasan:
        # fallback transisi: LLM lama masih mengirim array "langkah"
        lama = [str(x).strip().rstrip(". ") for x in (item.get("langkah") or []) if str(x).strip()]
        if lama:
            pembahasan = ". ".join(lama) + "."
    if not pembahasan and wajib_pembahasan:
        raise ValueError(f"Soal ke-{idx} pembahasan kosong")
    if pembahasan:
        if len(pembahasan) > 140:
            raise ValueError(f"Soal ke-{idx} pembahasan >140 karakter ({len(pembahasan)})")
        if wajib_pembahasan:
            if "jadi" not in pembahasan.lower():
                raise ValueError(f"Soal ke-{idx} pembahasan harus memuat 'Jadi,'")
            # Guard keterkaitan: kata kunci jawaban benar harus muncul di pembahasan
            jawaban_teks = opsi.get(jawaban, "")
            kata_jawaban = [t for t in norm_topik(jawaban_teks).split() if len(t) > 2][:3]
            gabung = norm_topik(pembahasan)
            if kata_jawaban and not any(k in gabung for k in kata_jawaban):
                raise ValueError(f"Soal ke-{idx}: jawaban tidak muncul di pembahasan")
        pembahasan = pembahasan.rstrip(". ") + "."

    return {
        "urutan": idx,
        "topik": topik[:160],
        "judul": judul,
        "soal": soal,
        "opsi": opsi,
        "jawaban": jawaban,
        "langkah": [pembahasan] if pembahasan else [],
        "tips": "",
        "status": "draft",
    }


def _ask(db: Session, niche: Niche, count: int, prompt_extra: str,
         note: str = ""):
    system_prompt = build_system_prompt(niche)
    extra = ""
    if prompt_extra:
        extra = (
            "\n\nDAFTAR TOPIK YANG SUDAH DIBAHAS / DITOLAK "
            "(DILARANG dipakai, termasuk variasi dekatnya):\n" + prompt_extra + "\n"
        )
    user_prompt = f"Buat {count} soal pilihan ganda untuk niche '{niche.name}'.\n{extra}"
    if prompt_extra:
        user_prompt += (
            "Setiap soal WAJIB punya field \"topik\" yang benar-benar berbeda dari daftar di atas. "
            "Kalau terpaksa mirip, ganti ke sudut/topik lain.\n"
        )
    if note:
        user_prompt += note.strip() + "\n"
    user_prompt += "Kembalikan HANYA JSON array berisi " + str(count) + " objek sesuai format."
    if is_ringkas(niche):
        user_prompt += (
            " Untuk setiap kelompok 5 soal: SEMUA soal WAJIB mudah (3 pertama sangat mudah), "
            "tiap soal memuat subjek + konteks singkat, panjang 40-90 karakter, "
            "tepat 3 opsi (A, B, C), tanpa opsi E."
        )
    result, _ = call_with_fallback(db, "llm", lambda p: generate_questions_text(
        p, system_prompt, user_prompt))
    raw = _extract_json(result.text)
    return raw if isinstance(raw, list) else [raw]


def _repair_video_themes(db: Session, niche: Niche, groups: list[list[dict]],
                         n_opsi: int, wajib_bahas: bool, maks_soal: int,
                         extra_base: str) -> list[list[dict]]:
    """Ganti soal yang beda tema supaya tiap video benar-benar satu tema.

    Hanya bertindak kalau mayoritas soal video sudah membentuk tema yang jelas.
    """
    for vi, group in enumerate(groups):
        if len(group) < 2:
            continue
        dominant = theme_service.detect_theme(group, "")
        if not dominant:
            continue
        off = [item for item in group
               if (t := theme_service.detect_theme([item], "")) and t != dominant]
        if not off:
            continue
        note = (
            f"VIDEO INI WAJIB SATU TEMA: {theme_service.label(dominant)}. "
            f"Semua {len(group)} soal harus tentang {dominant}. "
            "Jangan memakai topik dari tema lain (mis. kuliner di video musik)."
        )
        need = len(off)
        repl: list[dict] = []
        for _attempt in range(2):
            if len(repl) >= need:
                break
            try:
                items = _ask(db, niche, need - len(repl) + 1, extra_base, note=note)
            except Exception:  # noqa: BLE001 - gagal perbaikan jangan gagalkan batch
                continue
            for item in items:
                try:
                    data = _normalize(item, len(group) + len(repl) + 1,
                                      jumlah_opsi=n_opsi, wajib_pembahasan=wajib_bahas,
                                      maks_soal=maks_soal,
                                      min_soal=40 if n_opsi <= 3 else 12)
                except ValueError:
                    continue
                if theme_service.detect_theme([data], "") != dominant:
                    continue
                if is_duplicate(data["topik"], [x["topik"] for x in group]):
                    continue
                repl.append(data)
                if len(repl) >= need:
                    break
        for k, item in enumerate(off[:len(repl)]):
            group[group.index(item)] = repl[k]
    return groups


def format_snapshot(niche: Niche) -> dict:
    """Format yang dipakai untuk satu batch. Disimpan di Batch.format_meta."""
    mode = (niche.mode_pembahasan or "penuh").strip().lower()
    n_opsi = int(niche.jumlah_opsi or 5)
    if mode != "penuh" or n_opsi <= 3:
        n_opsi = 3
    n_opsi = max(2, min(5, n_opsi))
    pendek = mode != "penuh" and n_opsi <= 3
    return {
        "jumlah_opsi": n_opsi,
        "mode_pembahasan": mode,
        "detik_hitung": int(niche.detik_hitung or niche.waktu_berpikir or 7),
        "label_seri": niche.label_seri or "",
        "nomor_seri": int(niche.nomor_seri_mulai or 0),
        "cta_komentar": niche.cta_komentar or "",
        "akhir_skor": bool(niche.akhir_skor),
        "tanpa_intro": bool(niche.tanpa_intro),
        # Fitur baru (khusus format pendek): label mengikuti tema video,
        # frame 0 langsung kartu soal, thumbnail dari frame 0 yang sama.
        "theme_per_video": pendek,
        "static_scene1": pendek,
        "cover_from_question": pendek,
        "cta_hint": pendek,
        "light_theme": pendek,
    }


def generate_questions(db: Session, niche: Niche, target: int, catatan: str = "",
                       soal_per_video: int = 1, jumlah_video: int = 1) -> Batch:
    target = max(1, min(200, int(target)))
    spv = max(1, min(10, int(soal_per_video)))
    nvid = max(1, min(20, int(jumlah_video)))

    fmt = format_snapshot(niche)
    mode = fmt["mode_pembahasan"]
    n_opsi = fmt["jumlah_opsi"]
    wajib_bahas = mode == "penuh"
    maks_soal = 90 if n_opsi <= 3 else 120

    used = existing_topics(db, niche.id)
    per_video_note = ""
    if nvid > 1:
        per_video_note = (
            f"\nSoal akan dikemas menjadi {nvid} video, tiap video {spv} soal. "
            "Beri tiap video SATU tema yang konsisten (contoh: semua kuliner, semua musik, "
            "semua tempat, semua tokoh, semua peristiwa, atau semua budaya). "
            "JANGAN mencampur kuliner dengan musik/tempat/tokoh dalam satu video. "
            "Antar-video dalam batch boleh berbeda tema. Urutan array mengelompok per video.\n"
        )

    base_extra = ""
    if used:
        base_extra = "\n".join(f"- {t}" for t in used[-MAX_EXCLUSION:])
    if catatan.strip():
        base_extra += f"\nCatatan user (wajib dipertimbangkan): {catatan.strip()}"
    if per_video_note:
        base_extra += per_video_note

    over = min(260, target + max(5, int(target * 0.3)))
    accepted, rejected = [], []
    used_dynamic = list(used)
    batas_permintaan = (over, min(over, target + 5))

    # Potong permintaan besar jadi maksimal 10 soal supaya tidak menabrak timeout 9Router.
    for attempt in range(2):
        if len(accepted) >= target:
            break
        sudah_diminta = 0
        while sudah_diminta < batas_permintaan[attempt] and len(accepted) < target:
            chunk = min(CHUNK_SIZE, batas_permintaan[attempt] - sudah_diminta)
            extra = base_extra
            if rejected:
                extra += "\n" + "\n".join(f"- {r}" for r in rejected[-60:])
            if accepted:
                extra += "\n" + "\n".join(f"- {d['topik']}" for d in accepted[-60:])
            try:
                items = _ask(db, niche, chunk, extra)
            except Exception:
                if accepted:
                    break  # pertahankan soal yang sudah valid, jangan buang semuanya
                raise
            sudah_diminta += chunk
            sebelum = len(accepted)
            for item in items:
                try:
                    data = _normalize(item, len(accepted) + 1, jumlah_opsi=n_opsi,
                                      wajib_pembahasan=wajib_bahas, maks_soal=maks_soal,
                                      min_soal=40 if n_opsi <= 3 else 12)
                except ValueError as e:
                    rejected.append(f"format ditolak: {e}")
                    continue
                if is_duplicate(data["topik"], used_dynamic):
                    rejected.append(data["topik"])
                    continue
                accepted.append(data)
                used_dynamic.append(data["topik"])
                if len(accepted) >= target:
                    break
            if len(accepted) == sebelum:
                break  # tidak ada kemajuan dari panggilan ini, hentikan attempt

    accepted = accepted[:target]
    if not accepted:
        raise ValueError("Semua soal terdeteksi duplikat. Coba ubah catatan/topik niche.")

    # Satu video = satu tema. LLM kadang menyelipkan satu soal beda tema;
    # ganti soal seperti itu supaya label video tidak menipu penonton.
    if fmt.get("theme_per_video") and spv >= 2 and len(accepted) > 1:
        groups = [accepted[i:i + spv] for i in range(0, len(accepted), spv)]
        groups = _repair_video_themes(db, niche, groups, n_opsi, wajib_bahas,
                                      maks_soal, base_extra)
        accepted = [d for g in groups for d in g]

    batch = Batch(
        niche_id=niche.id, target=target, soal_per_video=spv, jumlah_video=nvid,
        duplikat_dibuang=len(rejected), catatan=catatan[:2000], status="review",
        label_seri=fmt["label_seri"], nomor_seri=fmt["nomor_seri"],
        format_meta=fmt, created_at=now(),
    )
    db.add(batch)
    db.flush()
    for i, data in enumerate(accepted, 1):
        data["urutan"] = i
        data["nomor_video"] = min(nvid, ((i - 1) // spv) + 1)
        data["urutan_dalam_video"] = ((i - 1) % spv) + 1
        db.add(Question(niche_id=niche.id, batch_id=batch.id, **data))
    db.commit()
    db.refresh(batch)
    batch.provider_info = f"{niche.name}"
    return batch
