"""Snapshot format batch + penerapan tema per video.

Dipisah dari job_service supaya package_service dan router bisa memakai
konfigurasi render yang sama tanpa saling impor melingkar.
"""
from __future__ import annotations

import copy

from ..core import render as R
from ..models import Batch, Niche
from . import theme_service

# Kunci baru yang harus mati untuk batch lama.
_NEW_KEYS = (
    "tanpa_intro", "theme_per_video", "static_scene1",
    "cover_from_question", "cta_hint", "light_theme",
)


def niche_dict(niche: Niche, batch: Batch | None = None) -> dict:
    """Konfigurasi render untuk niche + snapshot format batch."""
    warna = dict(niche.warna or {})
    base_warna = dict(R.DEFAULT_CFG["warna"])
    base_warna.update(warna)
    fmt = {
        "jumlah_opsi": int(niche.jumlah_opsi or 5),
        "mode_pembahasan": (niche.mode_pembahasan or "penuh"),
        "detik_hitung": int(niche.detik_hitung or niche.waktu_berpikir or 7),
        "label_seri": niche.label_seri or "",
        "nomor_seri": int(niche.nomor_seri_mulai or 0),
        "cta_komentar": niche.cta_komentar or "",
        "akhir_skor": bool(niche.akhir_skor),
        "tanpa_intro": bool(niche.tanpa_intro),
        "theme_per_video": False,
        "static_scene1": False,
        "cover_from_question": False,
        "cta_hint": False,
        "light_theme": False,
    }
    if batch is not None:
        snap = dict(batch.format_meta or {})
        if snap:
            for k, v in snap.items():
                if k in fmt and v is not None:
                    fmt[k] = v
        else:
            # Batch lama tanpa snapshot: format lama (5 opsi + pembahasan penuh).
            fmt.update({
                "jumlah_opsi": 5,
                "mode_pembahasan": "penuh",
                "detik_hitung": int(niche.waktu_berpikir or 7),
                "label_seri": "",
                "nomor_seri": 0,
                "cta_komentar": "",
                "akhir_skor": False,
            })
        # Kunci yang ditambahkan belakangan tidak boleh mewarisi nilai niche
        # saat ini: batch lama harus tetap memakai perilaku lamanya.
        for key in _NEW_KEYS:
            fmt[key] = bool(snap.get(key, False))
        if (batch.label_seri or "").strip():
            fmt["label_seri"] = batch.label_seri
        if batch.nomor_seri:
            fmt["nomor_seri"] = int(batch.nomor_seri)
    return {
        "platform": niche.platform or "facebook_reels",
        "waktu_berpikir": niche.waktu_berpikir or 7,
        "warna": base_warna,
        "format": fmt,
        "merek": {
            "badge": niche.badge or "",
            "logo": niche.logo_path or "assets/logo.png",
            "tagline": niche.tagline or [["1", "VIDEO"], ["1", "SOAL"]],
            "judul_soal": niche.judul_soal or "Latihan Soal",
            "judul_bahas": niche.judul_bahas or "Pembahasan",
            "judul_jawab": "Jawaban",
            "komentar": niche.komentar or "Tulis jawabanmu di komentar!",
            "cta": niche.cta or "Ikuti akun kami",
        },
    }


def apply_theme(nd: dict, theme: str, vidx: int | None = None) -> dict:
    """Salin konfigurasi lalu pasang label/nomor seri untuk satu video.

    Penting: jangan pernah mengubah ``nd`` asli karena objek yang sama dipakai
    beberapa thread render sekaligus.
    """
    out = copy.deepcopy(nd)
    fmt = dict(out.get("format") or {})
    if fmt.get("theme_per_video") and theme:
        fmt["label_seri"] = theme_service.label(theme)
    fmt["theme"] = theme
    if vidx is not None:
        base = int(fmt.get("nomor_seri") or 0)
        if base:
            fmt["nomor_seri"] = base + max(0, int(vidx) - 1)
    out["format"] = fmt
    return out
