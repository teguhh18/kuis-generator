"""CRUD API Provider (LLM & TTS) + test koneksi sebelum/sesudah simpan."""
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, RedirectResponse
from starlette.concurrency import run_in_threadpool

from ..db import db_session
from ..models import ApiProvider, now
from ..providers import image, llm, tts
from ..providers.base import ProviderConfig, api_key
from ..security import encrypt

router = APIRouter(prefix="/providers", tags=["providers"])

TESTERS = {
    "9router": llm.test_connection,
    "voxcpm": tts.voxcpm_test,
    "gemini_tts": tts.gemini_test,
    "google_tts": tts.google_test,
    "pexels": image.test_connection,
    "pixabay": image.test_connection,
}


def _config(kind, type_, base_url, model, voice, language_code, secret, tanpa):
    return ProviderConfig(
        type=type_, name="Draft " + type_, base_url=base_url, model=model,
        voice=voice, language_code=language_code or "id-ID",
        secret=secret, tanpa_api_key=bool(tanpa),
    )


@router.post("/create")
async def create(request: Request):
    f = await request.form()
    db = db_session()
    g = lambda k, d="": str(f.get(k, d) or "").strip()
    tanpa = "tanpa_api_key" in f
    key = "" if tanpa else g("api_key")
    p = ApiProvider(
        kind=g("kind", "tts"), type=g("type", "voxcpm"), name=g("name") or "Provider baru",
        base_url=g("base_url"), model=g("model"), voice=g("voice"),
        language_code=g("language_code", "id-ID"), secret_env="",
        api_key_enc=encrypt(key), tanpa_api_key=tanpa,
        priority=int(g("priority", "100") or 100), enabled="enabled" in f,
        created_at=now(),
    )
    db.add(p)
    db.commit()
    tab = p.kind
    return RedirectResponse(f"/providers?tab={tab}&ok=Provider+ditambahkan", status_code=303)


@router.post("/{pid}/update")
async def update(pid: int, request: Request):
    f = await request.form()
    db = db_session()
    p = db.get(ApiProvider, pid)
    if not p:
        return RedirectResponse("/providers?error=not+found", status_code=303)
    g = lambda k, d="": str(f.get(k, d) or "").strip()
    tanpa = "tanpa_api_key" in f
    key = g("api_key")
    if tanpa:
        p.api_key_enc = ""
        p.tanpa_api_key = True
    elif key:
        p.api_key_enc = encrypt(key)
        p.tanpa_api_key = False
    # key kosong & checkbox tidak dicentang -> pertahankan key lama
    for k, v in {
        "kind": g("kind", p.kind), "type": g("type", p.type), "name": g("name", p.name),
        "base_url": g("base_url"), "model": g("model"), "voice": g("voice"),
        "language_code": g("language_code", p.language_code),
        "priority": int(g("priority", str(p.priority)) or 100), "enabled": "enabled" in f,
    }.items():
        setattr(p, k, v)
    p.cooldown_until = None
    db.commit()
    return RedirectResponse(f"/providers?tab={p.kind}&edit={pid}&ok=Perubahan+disimpan", status_code=303)


@router.post("/{pid}/delete")
async def delete(pid: int):
    db = db_session()
    p = db.get(ApiProvider, pid)
    tab = p.kind if p else "llm"
    if p:
        db.delete(p)
        db.commit()
    return RedirectResponse(f"/providers?tab={tab}&ok=Provider+dihapus", status_code=303)


def _run_test(cfg: ProviderConfig):
    fn = TESTERS.get(cfg.type)
    if not fn:
        raise RuntimeError(f"Tipe provider '{cfg.type}' belum didukung")
    return fn(cfg)


@router.post("/test-draft")
async def test_draft(request: Request):
    """Test konfigurasi dari form modal sebelum disimpan."""
    d = await request.json()
    without = bool(d.get("tanpa_api_key"))
    secret = (d.get("api_key") or "").strip()
    pid = int(d.get("existing_id") or 0)
    if pid and not secret and not without:
        db = db_session()
        p = db.get(ApiProvider, pid)
        if p:
            secret = api_key(p)
    cfg = _config(
        d.get("kind", "tts"), d.get("type", "voxcpm"), d.get("base_url", ""),
        d.get("model", ""), d.get("voice", ""), d.get("language_code", "id-ID"),
        secret, without,
    )
    try:
        return {"ok": True, "detail": await run_in_threadpool(_run_test, cfg)}
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "detail": str(e)}


@router.post("/{pid}/test")
async def test(pid: int):
    db = db_session()
    p = db.get(ApiProvider, pid)
    if not p:
        return JSONResponse({"ok": False, "detail": "Provider tidak ditemukan"}, status_code=404)
    cfg = _config(
        p.kind, p.type, p.base_url, p.model, p.voice, p.language_code,
        api_key(p), p.tanpa_api_key,
    )
    try:
        msg = await run_in_threadpool(_run_test, cfg)
        p.last_error = ""
        p.last_success_at = now()
        p.cooldown_until = None
        db.commit()
        return {"ok": True, "detail": msg}
    except Exception as e:  # noqa: BLE001
        p.last_error = f"{type(e).__name__}: {e}"[:500]
        db.commit()
        return {"ok": False, "detail": str(e)}
