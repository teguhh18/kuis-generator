"""Hasil video: daftar, putar, download, hapus, ganti background."""
from pathlib import Path

from fastapi import APIRouter, Request
from fastapi.responses import FileResponse, RedirectResponse
from fastapi.templating import Jinja2Templates

from ..config import APP_DIR, abspath
from ..db import db_session
from ..models import BackgroundAsset, Job, Niche, Video
from ..services import background_service
from ..services.job_service import enqueue_background_change
from ..services.package_service import regenerate_package, update_video_cover

router = APIRouter(prefix="/videos", tags=["videos"])
templates = Jinja2Templates(directory=str(APP_DIR / "templates"))


def _back_to_background(video_id: int, message: str) -> RedirectResponse:
    return RedirectResponse(f"/videos/{video_id}/background?ok={message}", status_code=303)


def _back_to_batch(db, video: Video, message: str) -> RedirectResponse:
    """Kembali ke halaman video milik batch tempat video ini berada."""
    batch_id = 0
    if video and video.job_id:
        job = db.get(Job, video.job_id)
        if job:
            batch_id = job.batch_id
    return RedirectResponse(f"/videos?batch={batch_id}&ok={message}", status_code=303)


@router.get("/{video_id}/download")
async def download(video_id: int):
    db = db_session()
    v = db.get(Video, video_id)
    if not v:
        return RedirectResponse("/videos?error=video+tidak+ditemukan", status_code=303)
    p = abspath(v.path)
    if not p.exists():
        return RedirectResponse("/videos?error=file+tidak+ditemukan", status_code=303)
    return FileResponse(p, filename=v.filename, media_type="video/mp4")


@router.get("/{video_id}/file")
async def file(video_id: int):
    db = db_session()
    v = db.get(Video, video_id)
    if not v:
        return RedirectResponse("/videos", status_code=303)
    p = abspath(v.path)
    if not p.exists():
        return RedirectResponse("/videos", status_code=303)
    return FileResponse(p, media_type="video/mp4")


@router.post("/{video_id}/package/regenerate")
async def regenerate(video_id: int):
    db = db_session()
    v = db.get(Video, video_id)
    if v:
        niche = db.get(Niche, v.niche_id)
        if niche and v.package:
            regenerate_package(db, v)
    return _back_to_batch(db, v, "Paket+dibuat+ulang")


@router.post("/{video_id}/package/update-cover")
async def update_cover(video_id: int):
    db = db_session()
    v = db.get(Video, video_id)
    ok = False
    if v:
        ok = update_video_cover(db, v)
    pesan = "Cover+video+diperbarui" if ok else "Cover+gagal%3A+paket%2Fvideo+tidak+ditemukan"
    if not ok and v and v.package and int(v.package.cover_frame_sec or 0) == 0:
        pesan = "Cover+video+memakai+frame+soal%2C+tidak+ada+cover+terpisah"
    return _back_to_batch(db, v, pesan)


@router.get("/{video_id}/background")
def background_page(video_id: int, request: Request):
    db = db_session()
    v = db.get(Video, video_id)
    if not v:
        return RedirectResponse("/videos?error=video+tidak+ditemukan", status_code=303)
    current = db.get(BackgroundAsset, v.background_id) if v.background_id else None
    ids = [int(x) for x in (v.bg_candidates or []) if str(x).isdigit()]
    found = {a.id: a for a in db.query(BackgroundAsset).filter(
        BackgroundAsset.id.in_(ids)).all()} if ids else {}
    candidates = []
    for aid in ids:
        asset = found.get(aid)
        if not asset:
            continue
        candidates.append({
            "asset": asset,
            "preview": "/files/" + asset.file_path.split("storage/")[-1],
        })
    return templates.TemplateResponse(request=request, name="video_background.html", context={
        "request": request, "video": v, "current": current, "candidates": candidates,
        "msg": request.query_params.get("ok"), "error": request.query_params.get("error"),
    })


@router.post("/{video_id}/background/candidates")
def background_candidates(video_id: int):
    db = db_session()
    v = db.get(Video, video_id)
    if not v:
        return RedirectResponse("/videos?error=video+tidak+ditemukan", status_code=303)
    try:
        picked = background_service.candidates_for_video(db, v, limit=3)
        if not picked:
            return _back_to_background(video_id, "Tidak+ada+kandidat+baru.+Cek+filter%2Fkoneksi+unduh+foto.")
        return _back_to_background(video_id, "3+kandidat+background+siap+dipilih")
    except Exception as e:  # noqa: BLE001
        msg = str(e).replace(" ", "+").replace("&", "dan")[:180]
        return _back_to_background(video_id, "Gagal%3A+" + msg)


@router.post("/{video_id}/background/apply")
async def background_apply(video_id: int, request: Request):
    f = await request.form()
    db = db_session()
    v = db.get(Video, video_id)
    if not v:
        return RedirectResponse("/videos?error=video+tidak+ditemukan", status_code=303)
    try:
        asset_id = int(f.get("asset_id") or 0)
        enqueue_background_change(db, video_id, asset_id)
        return _back_to_background(video_id, "Render+ulang+background+dimulai")
    except Exception as e:  # noqa: BLE001
        msg = str(e).replace(" ", "+").replace("&", "dan")[:180]
        return _back_to_background(video_id, "Gagal%3A+" + msg)


@router.post("/{video_id}/delete")
async def delete(video_id: int):
    db = db_session()
    v = db.get(Video, video_id)
    if v:
        p = abspath(v.path)
        back = _back_to_batch(db, v, "Video+dihapus")
        db.delete(v); db.commit()
        try:
            p.unlink(missing_ok=True)
        except OSError:
            pass
        return back
    return RedirectResponse("/videos?error=video+tidak+ditemukan", status_code=303)
