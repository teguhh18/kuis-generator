"""Sintesis narasi soal dengan fallback provider TTS.

Audio dipecah jadi clip terpisah supaya jeda antar bagian dijamin oleh timeline,
bukan bergantung pada word-timing/TTS provider:
  - soal        : pertanyaan (opsi tidak dibacakan)
  - jawaban     : "Jawaban yang benar X."
  - pembahasan  : fakta + "Jadi, ..."
  - CTA         : aset per niche, dibuat sekali lalu dipakai ulang
"""
import re
import threading

from sqlalchemy.orm import Session

from ..config import AUDIO_DIR, abspath, relpath
from ..models import Niche, Question
from ..providers.base import call_with_fallback
from ..providers.tts import ADAPTERS

# Render video berjalan paralel (2 thread), tapi panggilan TTS diserialkan supaya
# tidak memicu 429 → cooldown bersama pada semua provider.
_TTS_SEM = threading.Semaphore(1)


def _clean(text: str, limit: int) -> str:
    text = re.sub(r"\s+", " ", (text or "").strip())
    return text[:limit]


def narration_texts(q: Question, mode: str = "penuh"):
    """Kembalikan 3 teks terpisah: soal, jawaban, pembahasan.

    mode "none" tidak membuat audio pembahasan; mode "fakta" hanya membaca
    kalimat pertama supaya audio tetap sinkron dengan kartu di layar.
    """
    soal = _clean(q.soal or "", 200)
    jawaban = _clean(f"Jawaban yang benar {q.jawaban}.", 80)
    parts = [str(x or "").strip().rstrip(". ") for x in (q.langkah or []) if str(x).strip()]
    pembahasan = _clean(". ".join(parts) + ".", 350) if parts else ""
    if mode == "none":
        pembahasan = ""
    elif mode == "fakta" and pembahasan:
        pembahasan = _clean(pembahasan.split(". ")[0].strip().rstrip(".") + ".", 120)
    return soal, jawaban, pembahasan


def synthesize(db: Session, text: str, filename: str, voice: str = "") -> dict:
    """Simpan audio hasil TTS dan kembalikan metadata path."""
    def call(provider):
        fn = ADAPTERS.get(provider.type, (None, None))[0]
        if fn is None:
            raise RuntimeError(f"Tipe provider TTS '{provider.type}' tidak dikenal")
        return fn(provider, text, voice or provider.voice)

    with _TTS_SEM:
        result, provider = call_with_fallback(db, "tts", call)
    AUDIO_DIR.mkdir(parents=True, exist_ok=True)
    path = AUDIO_DIR / filename
    path.write_bytes(result.audio)
    return {
        "path": str(path),
        "rel": relpath(path),
        "duration": round(result.duration, 3),
        "sample_rate": result.sample_rate,
        "words": result.words,
        "words_source": result.words_source,
        "provider": provider.name,
    }


def synthesize_question(db: Session, q: Question, niche: Niche, prefix: str,
                        include_cta: bool = False, mode_pembahasan: str = "penuh") -> dict:
    """Buat 3 clip audio terpisah untuk satu soal.

    `include_cta` diterima untuk kompatibilitas; CTA kini diambil dari aset niche
    lewat ensure_cta_audio() dan dioverlay terpisah di renderer.
    """
    soal_text, jawaban_text, bahas_text = narration_texts(q, mode_pembahasan)
    out = {
        "soal": synthesize(db, soal_text, f"{prefix}_soal.wav") if soal_text else None,
        "jawaban": synthesize(db, jawaban_text, f"{prefix}_jawab.wav") if jawaban_text else None,
        "bahas": synthesize(db, bahas_text, f"{prefix}_bahas.wav") if bahas_text else None,
    }
    return out


def ensure_cta_audio(db: Session, niche: Niche, force: bool = False):
    """Pastikan voice CTA niche tersedia; kembalikan path file audio.

    Audio disimpan sebagai <slug>_cta.wav dan path-nya disimpan di niche,
    sehingga dipakai ulang untuk semua video berikutnya.
    """
    teks = _clean(niche.cta or "", 200)
    if not teks:
        return None
    existing = (niche.cta_audio_path or "").strip()
    if existing and not force:
        p = abspath(existing)
        if p.exists():
            return str(p)
    slug = re.sub(r"[^a-z0-9]+", "-", (niche.slug or niche.name or "niche").lower()).strip("-") or "niche"
    res = synthesize(db, teks, f"{slug}_cta.wav")
    niche.cta_audio_path = relpath(AUDIO_DIR / f"{slug}_cta.wav")
    db.commit()
    return res["path"]
