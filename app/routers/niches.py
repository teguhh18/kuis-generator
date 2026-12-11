"""CRUD Niche — setiap niche punya tagline, warna, logo, dan prompt AI sendiri."""
import json
import re
import shutil
from pathlib import Path

from fastapi import APIRouter, File, Form, Request, UploadFile
from fastapi.responses import RedirectResponse
from sqlalchemy import select

from ..config import AUDIO_DIR, LOGO_DIR, relpath
from ..core.render import DEFAULT_CFG
from ..db import db_session
from ..models import Niche

router = APIRouter(prefix="/niches", tags=["niches"])


def _slug(s: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", (s or "").lower()).strip("-")
    return s[:60] or "niche"


async def _form_data(request: Request) -> dict:
    f = await request.form()
    return dict(f)


def parse_tagline(text: str) -> list:
    """Tagline bebas, maksimal 3 baris. Angka opsional.

    '5 FAKTA | SATU TOPIK' -> [['5','FAKTA'],['','SATU TOPIK']]
    'BANYAK FAKTA'         -> [['','BANYAK FAKTA']]
    """
    parts = [p.strip() for p in re.split(r"[|\n]", text or "") if p.strip()][:3]
    if not parts:
        return [["", "VIDEO"], ["", "SOAL"]]
    out = []
    for part in parts:
        m = re.match(r"^(\d+)\s+(.+)$", part)
        if m:
            out.append([m.group(1), m.group(2).strip()])
        else:
            out.append(["", part])
    return out


def tagline_text(niche: Niche | None = None) -> str:
    if niche and niche.tagline:
        lines = []
        for pair in niche.tagline[:3]:
            if not isinstance(pair, (list, tuple)) or len(pair) < 2:
                continue
            num, txt = str(pair[0] or "").strip(), str(pair[1] or "").strip()
            lines.append(f"{num} {txt}".strip())
        if lines:
            return " | ".join(lines)
    return "BANYAK FAKTA | SATU TOPIK"


def _values(f: dict, existing: Niche | None = None) -> dict:
    g = lambda k, d="": str(f.get(k, d) or "").strip()

    def gi(k, d):
        try:
            return int(g(k, str(d)) or d)
        except (TypeError, ValueError):
            return int(d)

    tagline = parse_tagline(g("tagline", "1 VIDEO | 1 SOAL"))
    warna = dict(DEFAULT_CFG["warna"])
    for k in warna:
        v = g("warna_" + k)
        if v:
            warna[k] = v if v.startswith("#") else "#" + v
    mode = g("mode_pembahasan", "penuh").lower()
    if mode not in ("none", "fakta", "penuh"):
        mode = "penuh"
    bg_mode = g("background_mode", "auto").lower()
    if bg_mode not in ("auto", "warna"):
        bg_mode = "auto"
    return {
        "name": g("name") or (existing.name if existing else "Niche baru"),
        "slug": g("slug") or (existing.slug if existing else _slug(g("name"))),
        "badge": g("badge"),
        "tagline": tagline,
        "judul_soal": g("judul_soal", "Latihan Soal"),
        "judul_bahas": g("judul_bahas", "Pembahasan"),
        "komentar": g("komentar", "Tulis jawabanmu di komentar!"),
        "cta": g("cta", "Ikuti akun kami untuk soal berikutnya"),
        "warna": warna,
        "logo_path": g("logo_path", "assets/logo.png"),
        "intro_audio_path": g("intro_audio_path"),
        "cta_audio_path": g("cta_audio_path"),
        "system_prompt": g("system_prompt"),
        "audiens": g("audiens"),
        "platform": g("platform", "facebook_reels"),
        "waktu_berpikir": gi("waktu_berpikir", 7),
        "jumlah_opsi": max(2, min(5, gi("jumlah_opsi", 5))),
        "mode_pembahasan": mode,
        "detik_hitung": max(0, min(30, gi("detik_hitung", 0))),
        "label_seri": g("label_seri")[:60],
        "nomor_seri_mulai": max(0, gi("nomor_seri_mulai", 1)),
        "cta_komentar": g("cta_komentar")[:160],
        "background_brief": g("background_brief")[:600],
        "background_mode": bg_mode,
        "akhir_skor": "akhir_skor" in f and str(f.get("akhir_skor")).lower() not in ("false", "0", ""),
        "tanpa_intro": gi("tanpa_intro", 0) == 1,
        "aktif": "aktif" in f and str(f.get("aktif")).lower() not in ("false", "0", ""),
    }


@router.post("/create")
async def create(request: Request):
    f = await _form_data(request)
    db = db_session()
    vals = _values(f)
    if db.execute(select(Niche).where(Niche.slug == vals["slug"])).first():
        return RedirectResponse("/niches?error=slug+sudah+digunakan", status_code=303)
    db.add(Niche(**vals))
    db.commit()
    return RedirectResponse("/niches?ok=Niche+ditambahkan", status_code=303)


@router.post("/{niche_id}/update")
async def update(niche_id: int, request: Request):
    f = await _form_data(request)
    db = db_session()
    niche = db.get(Niche, niche_id)
    if not niche:
        return RedirectResponse("/niches?error=not+found", status_code=303)
    vals = _values(f, niche)
    for k, v in vals.items():
        setattr(niche, k, v)
    db.commit()
    return RedirectResponse(f"/niches?ok=Perubahan+disimpan&edit={niche_id}", status_code=303)


@router.post("/{niche_id}/delete")
async def delete(niche_id: int):
    db = db_session()
    niche = db.get(Niche, niche_id)
    if niche:
        db.delete(niche)
        db.commit()
    return RedirectResponse("/niches?ok=Niche+dihapus", status_code=303)


@router.post("/{niche_id}/upload")
async def upload(niche_id: int, request: Request, file: UploadFile = File(...), kind: str = Form("logo")):
    db = db_session()
    niche = db.get(Niche, niche_id)
    if not niche:
        return RedirectResponse("/niches?error=not+found", status_code=303)
    folder = LOGO_DIR if kind == "logo" else AUDIO_DIR
    folder.mkdir(parents=True, exist_ok=True)
    safe = re.sub(r"[^a-zA-Z0-9._-]+", "_", file.filename or "file")
    dest = folder / f"{niche.slug}_{safe}"
    with dest.open("wb") as out:
        shutil.copyfileobj(file.file, out)
    if kind == "logo":
        niche.logo_path = relpath(dest)
    elif kind == "cta":
        niche.cta_audio_path = relpath(dest)
    else:
        niche.intro_audio_path = relpath(dest)
    db.commit()
    return RedirectResponse(f"/niches?edit={niche_id}&ok=File+terunggah", status_code=303)


@router.post("/{niche_id}/cta/generate")
async def generate_cta(niche_id: int):
    """Buat/buat ulang voice CTA niche dari teks CTA (dipakai ulang tiap video)."""
    from ..services.tts_service import ensure_cta_audio
    db = db_session()
    niche = db.get(Niche, niche_id)
    if not niche:
        return RedirectResponse("/niches?error=not+found", status_code=303)
    try:
        ensure_cta_audio(db, niche, force=True)
        return RedirectResponse(
            f"/niches?edit={niche_id}&ok=Voice+CTA+dibuat", status_code=303)
    except Exception as e:  # noqa: BLE001
        msg = str(e).replace(" ", "+").replace("&", "dan")[:180]
        return RedirectResponse(f"/niches?edit={niche_id}&error={msg}", status_code=303)
