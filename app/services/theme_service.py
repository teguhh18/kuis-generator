"""Deteksi tema per video dan metadata tampilan yang konsisten.

Satu video = satu tema. Tema dipakai bersama oleh:
- label/badge di dalam video,
- judul, caption, hashtag, dan thumbnail paket publish,
- query background foto stok.

Deteksi sengaja deterministik (tanpa LLM) supaya murah, cepat, dan hasilnya
selalu sama antara render, thumbnail, dan paket publish.
"""
from __future__ import annotations

import re

# Urutan ini juga dipakai sebagai prioritas kalau skor tema seri.
THEMES: dict[str, dict] = {
    "kuliner": {
        "label": "KUIS KULINER",
        "word": "kuliner",
        "thumb": "TEBAK KULINERNYA",
        "hashtag": "#KulinerNusantara",
        "queries": [
            "indonesian food dish", "traditional indonesian cuisine",
            "indonesian street food market",
        ],
        "keywords": [
            "rendang", "gudeg", "sate", "soto", "martabak", "kolak", "cendol",
            "kerak telor", "nasi", "mie", "bakso", "rujak", "pempek", "rawon",
            "opor", "sambal", "bumbu", "santan", "makanan", "masakan", "kuliner",
            "kue", "jajanan", "pasar", "dapur", "resep", "pedas", "manis",
            "gurih", "minuman", "kopi", "teh", "ketan", "tepung", "sayur",
            "bubur", "ayam", "ikan", "telur", "daging", "buah", "goreng",
            "bakar", "kuah", "lauk", "rempah", "gula", "kelapa", "pisang",
            "singkong", "ubi", "jagung", "tahu", "tempe", "warung", "camilan",
        ],
    },
    "musik": {
        "label": "KUIS MUSIK",
        "word": "musik",
        "thumb": "TEBAK ALAT MUSIK",
        "hashtag": "#AlatMusikNusantara",
        "queries": [
            "traditional indonesian musical instrument", "gamelan instrument",
            "angklung bamboo instrument",
        ],
        "keywords": [
            "suling", "gamelan", "angklung", "sasando", "gambus", "kecapi",
            "rebana", "kolintang", "gong", "alat musik", "musik", "lagu", "nada",
            "irama", "bunyi", "seruling", "tifa", "sampe", "gendang", "biola",
            "kendang", "talempong", "rindik", "rebab", "serunai", "saluang",
            "calung", "karinding", "gambang", "bonang", "siter", "kenong", "demung",
        ],
    },
    "tempat": {
        "label": "KUIS TEMPAT",
        "word": "tempat",
        "thumb": "TEBAK TEMPATNYA",
        "hashtag": "#WisataNusantara",
        "queries": [
            "indonesian landmark", "indonesian traditional house",
            "indonesian city street",
        ],
        "keywords": [
            "monas", "borobudur", "prambanan", "candi", "danau", "gunung",
            "pantai", "pulau", "kota", "provinsi", "museum", "rumah gadang",
            "jam gadang", "lawang sewu", "tanjung", "selat", "sungai", "lembah",
            "taman", "istana", "benteng", "pelabuhan", "bandara", "jalan",
            "daerah", "wilayah", "ibu kota", "kabupaten", "malioboro", "pinisi",
        ],
    },
    "tokoh": {
        "label": "KUIS TOKOH",
        "word": "tokoh",
        "thumb": "TEBAK TOKOHNYA",
        "hashtag": "#PahlawanNasional",
        "queries": [
            "indonesian hero statue", "vintage indonesian portrait archive",
            "indonesian history museum",
        ],
        "keywords": [
            "kartini", "soekarno", "hatta", "diponegoro", "sudirman",
            "imam bonjol", "pattimura", "cut nyak", "pahlawan", "tokoh", "raja",
            "sultan", "presiden", "wakil presiden", "gubernur", "pangeran",
            "ratu", "ulama", "ki hajar",
        ],
    },
    "peristiwa": {
        "label": "KUIS PERISTIWA",
        "word": "peristiwa",
        "thumb": "TEBAK PERISTIWANYA",
        "hashtag": "#SejarahIndonesia",
        "queries": [
            "indonesian independence monument", "vintage indonesia archive",
            "old indonesian newspaper",
        ],
        "keywords": [
            "proklamasi", "kemerdekaan", "sumpah pemuda", "perang", "revolusi",
            "reformasi", "orde", "pemberontakan", "kongres", "konferensi",
            "perjanjian", "tahun", "tanggal", "sejarah", "peristiwa",
            "penjajahan", "kolonial", "voc", "belanda", "jepang", "kerajaan",
            "kesultanan", "dinasti",
        ],
    },
    "budaya": {
        "label": "KUIS BUDAYA",
        "word": "budaya",
        "thumb": "TEBAK BUDAYANYA",
        "hashtag": "#BudayaNusantara",
        "queries": [
            "indonesian batik textile", "traditional indonesian dance",
            "indonesian cultural ceremony",
        ],
        "keywords": [
            "batik", "ulos", "ondel-ondel", "tari", "adat", "tradisi", "wayang",
            "rumah adat", "pakaian", "kain", "tenun", "songket", "upacara",
            "ritual", "festival", "kebudayaan", "seni", "ukiran", "motif",
            "sajojo", "kecak", "jaipong", "pencak silat",
        ],
    },
    "sejarah": {
        "label": "KUIS SEJARAH",
        "word": "sejarah",
        "thumb": "TEBAK SEJARAHNYA",
        "hashtag": "#SejarahIndonesia",
        "queries": [
            "indonesian heritage building", "historic temple indonesia",
            "vintage indonesia archive",
        ],
        "keywords": [
            "indonesia", "nusantara", "heritage", "warisan", "asal usul",
            "sejarah", "masa lalu", "kuno", "purba", "prasasti", "naskah",
        ],
    },
}

THEME_ORDER = ["kuliner", "musik", "tempat", "tokoh", "peristiwa", "budaya", "sejarah"]
MIN_SCORE = 4

# Tema cadangan kalau soal tidak cukup jelas. Niche di luar daftar ini berarti
# "tanpa tema" (label niche dipakai apa adanya), bukan dipaksa jadi sejarah.
_NICHE_THEME = {
    "dapur-rumah-tangga": "kuliner",
    "sejarah-indonesia": "sejarah",
}


def default_theme(slug: str | None) -> str:
    """Tema cadangan untuk sebuah niche; string kosong = jangan ganti label."""
    return _NICHE_THEME.get((slug or "").strip().lower(), "")

# Kata tema yang tidak boleh muncul di judul kalau tema video berbeda.
_WRONG_THEME_WORDS = {
    "kuliner": ("sejarah", "musik", "tempat", "tokoh", "peristiwa", "budaya"),
    "musik": ("sejarah", "kuliner", "tempat", "tokoh", "peristiwa", "budaya"),
    "tempat": ("sejarah", "kuliner", "musik", "tokoh", "peristiwa", "budaya"),
    "tokoh": ("sejarah", "kuliner", "musik", "tempat", "peristiwa", "budaya"),
    "peristiwa": ("kuliner", "musik", "tempat", "tokoh", "budaya"),
    "budaya": ("sejarah", "kuliner", "musik", "tempat", "tokoh", "peristiwa"),
    "sejarah": ("kuliner", "musik", "tempat", "tokoh", "peristiwa", "budaya"),
}

_GENERIC_TOPIC_WORDS = {
    "yang", "dan", "di", "ke", "dari", "untuk", "dengan", "pada", "adalah",
    "itu", "ini", "khas", "indonesia", "nusantara", "daerah", "sebuah", "para",
}


def meta(theme: str) -> dict:
    """Metadata tampilan untuk satu tema (selalu mengembalikan dict valid)."""
    return THEMES.get(theme) or THEMES["sejarah"]


def label(theme: str) -> str:
    return meta(theme)["label"]


def theme_word(theme: str) -> str:
    return meta(theme)["word"]


def thumb_text(theme: str) -> str:
    return meta(theme)["thumb"]


def hashtag(theme: str) -> str:
    return meta(theme)["hashtag"]


def queries(theme: str) -> list[str]:
    return list(meta(theme)["queries"])


def _get(q, key, default=""):
    if isinstance(q, dict):
        return q.get(key) or default
    return getattr(q, key, default) or default


def _option_texts(q) -> list[str]:
    opts = _get(q, "opsi", None)
    if not opts:
        opts = _get(q, "opts", None)
    if isinstance(opts, dict):
        return [str(v) for v in opts.values() if str(v).strip()]
    if isinstance(opts, (list, tuple)):
        out = []
        for item in opts:
            if isinstance(item, (list, tuple)) and len(item) > 1:
                out.append(str(item[1]))
            else:
                out.append(str(item))
        return out
    return []


def _texts(questions) -> list[tuple[str, int]]:
    """(teks, bobot): topik paling menentukan, lalu judul/soal, opsi paling lemah."""
    rows: list[tuple[str, int]] = []
    for q in questions or []:
        rows.append((str(_get(q, "topik", "")), 3))
        rows.append((str(_get(q, "judul", "")), 2))
        rows.append((str(_get(q, "soal", "")), 2))
        for text in _option_texts(q):
            rows.append((text, 1))
    return [(t.lower(), w) for t, w in rows if t.strip()]


def score(questions) -> dict[str, float]:
    rows = _texts(questions)
    scores = {name: 0.0 for name in THEME_ORDER}
    for name in THEME_ORDER:
        kws = meta(name)["keywords"]
        for text, weight in rows:
            hits = 0
            for kw in kws:
                if kw in text:
                    hits += 1
            if hits:
                scores[name] += hits * weight
    return scores


def detect_theme(questions, fallback: str = "sejarah") -> str:
    """Tema video dari kumpulan soal. Skor rendah -> fallback.

    ``fallback`` boleh string kosong, artinya video ini tidak punya tema
    (label niche dipakai apa adanya).
    """
    base = fallback if (not fallback or fallback in THEMES) else "sejarah"
    if not questions:
        return base
    scores = score(questions)
    best = max(THEME_ORDER, key=lambda name: (scores[name], -THEME_ORDER.index(name)))
    if scores[best] < MIN_SCORE:
        return base
    return best


def wrong_title_words(theme: str) -> tuple[str, ...]:
    return _WRONG_THEME_WORDS.get(theme, ())


def short_topic(q, limit: int = 32) -> str:
    """Topik ringkas untuk caption/judul: buang kata umum dan potong di spasi."""
    raw = str(_get(q, "topik", "")).strip()
    if not raw:
        raw = str(_get(q, "soal", "")).strip()
    raw = re.sub(r"[?.!].*$", "", raw)
    words = [w for w in re.split(r"\s+", raw) if w and w.lower() not in _GENERIC_TOPIC_WORDS]
    text = " ".join(words)
    if len(text) > limit:
        text = text[:limit]
        if " " in text:
            text = text[:text.rfind(" ")]
    return text.strip(" ,.-") or "Indonesia"


def topic_keywords(questions, count: int = 3) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for q in questions or []:
        topic = short_topic(q, 30).lower()
        if topic and topic not in seen:
            out.append(topic)
            seen.add(topic)
        if len(out) >= count:
            break
    return out


def matches_theme(query: str, theme: str) -> bool:
    """True kalau query background mengandung kata yang relevan dengan tema."""
    text = (query or "").lower()
    if not text:
        return False
    for kw in meta(theme)["keywords"]:
        if kw in text:
            return True
    # kata umum bahasa Inggris yang sering dipakai query foto
    anchors = {
        "kuliner": ("food", "dish", "cuisine", "meal", "market", "cook", "noodle", "rice"),
        "musik": ("music", "instrument", "gamelan", "drum", "guitar", "flute", "song"),
        "tempat": ("landmark", "house", "city", "street", "temple", "mountain", "beach", "lake"),
        "tokoh": ("portrait", "statue", "hero", "museum", "archive", "leader"),
        "peristiwa": ("history", "historic", "archive", "monument", "vintage", "war", "newspaper"),
        "budaya": ("batik", "textile", "dance", "culture", "ceremony", "tradition", "costume"),
        "sejarah": ("history", "historic", "heritage", "archive", "museum", "temple", "vintage"),
    }
    return any(a in text for a in anchors.get(theme, ()))


def fallback_queries(theme: str, questions=None, limit: int = 3) -> list[str]:
    """Query cadangan: query tema + satu query yang menyebut topik konkret."""
    out = queries(theme)
    keywords = topic_keywords(questions, 1)
    if keywords:
        topic = keywords[0]
        # Buang kata yang terlalu umum untuk pencarian foto.
        topic = re.sub(r"\b(masakan|makanan|khas|tradisional|alat|musik|budaya)\b", "", topic).strip()
        if topic:
            out.insert(0, f"{topic} {theme if theme != 'tempat' else 'indonesia'}")
    # unik, pertahankan urutan
    uniq: list[str] = []
    seen: set[str] = set()
    for q in out:
        key = q.lower()
        if key not in seen:
            uniq.append(q)
            seen.add(key)
    return uniq[:limit]
