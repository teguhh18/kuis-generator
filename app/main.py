"""Aplikasi web Generator Video Soal — FastAPI + Jinja2 + HTMX."""
import csv
import io
import json

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from sqlalchemy import func, select

from . import config
from .config import ROOT, STORAGE, relpath
from .db import SessionLocal, _sessions, close_request_sessions, db_session, init_db
from .models import ApiProvider, Batch, Job, Niche, Video, VideoPackage, now
from .routers import batches, niches, providers, videos
from .security import decrypt, mask
from .services.job_service import (requeue_pending_background_jobs,
                                   requeue_pending_jobs, start_worker)

app = FastAPI(title="Generator Video Soal", version="2.0")
app.mount("/static", StaticFiles(directory=config.APP_DIR / "static"), name="static")
app.mount("/files", StaticFiles(directory=STORAGE), name="files")
templates = Jinja2Templates(directory=str(config.APP_DIR / "templates"))

app.include_router(niches.router)
app.include_router(providers.router)
app.include_router(batches.router)
app.include_router(videos.router)


@app.middleware("http")
async def close_db_sessions(request, call_next):
    token = _sessions.set([])
    try:
        return await call_next(request)
    finally:
        close_request_sessions()
        _sessions.reset(token)


@app.on_event("startup")
def startup():
    init_db()
    _seed()
    start_worker()
    requeue_pending_jobs()
    requeue_pending_background_jobs()


def _seed():
    db = SessionLocal()
    if db.execute(select(func.count()).select_from(Niche)).scalar() == 0:
        db.add(Niche(
            name="SKD CPNS", slug="skd-cpns", badge="SKD CPNS KEDINASAN",
            tagline=[["1", "VIDEO"], ["1", "SOAL SKD"]],
            judul_soal="Latihan Soal", judul_bahas="Pembahasan",
            komentar="Tulis jawabanmu di komentar!",
            cta="Ikuti Poin CPNS untuk soal berikutnya",
            logo_path="assets/logo.png", intro_audio_path="",
            audiens="Peserta CPNS / ASN",
            system_prompt=(
                "Buat soal SKD CPNS (TWKPPU, Penalaran, Pengetahuan Umum) yang relevan untuk latihan Reels. "
                "Fokus pada soal aplikatif dan analogi, bukan hafalan Trivia sempit. "
                "Gunakan Bahasa Indonesia yang santai tapi tetap benar secara materi."
            ),
            warna={
                "aksen": "#FFC83D", "benar": "#2EE59D", "tua": "#0E1440", "lembut": "#C4BAFF",
                "latar1": "#0B1042", "latar2": "#221664", "latar3": "#3E1C70",
            },
            platform="facebook_reels", waktu_berpikir=7, aktif=True, created_at=now(),
        ))
    if db.execute(select(func.count()).select_from(ApiProvider)).scalar() == 0:
        seeds = [
            ApiProvider(kind="llm", type="9router", name="9Router (Lokal)",
                        base_url="http://localhost:20128/v1", model="auto",
                        secret_env="NINEROUTER_API_KEY", priority=10, enabled=True, created_at=now()),
            ApiProvider(kind="tts", type="voxcpm", name="VoxCPM2 Colab",
                        base_url="", voice="", secret_env="TTS_COLAB_API_KEY",
                        priority=10, enabled=True, created_at=now()),
            ApiProvider(kind="tts", type="gemini_tts", name="Gemini TTS",
                        model="gemini-3.8-flash-tts", voice="Kore", language_code="id-ID",
                        secret_env="GEMINI_TTS_API_KEY", priority=20, enabled=True, created_at=now()),
            ApiProvider(kind="tts", type="google_tts", name="Google Cloud TTS",
                        voice="id-ID-Chirp3-HD-Kore", language_code="id-ID",
                        secret_env="GOOGLE_TTS_API_KEY", priority=30, enabled=True, created_at=now()),
        ]
        db.add_all(seeds)
    # Placeholder provider gambar: tinggal isi API key lalu centang Aktif.
    if not db.execute(select(ApiProvider).where(ApiProvider.kind == "image")).first():
        db.add_all([
            ApiProvider(kind="image", type="pexels", name="Pexels",
                        priority=10, enabled=False, tanpa_api_key=False, created_at=now()),
            ApiProvider(kind="image", type="pixabay", name="Pixabay",
                        priority=20, enabled=False, tanpa_api_key=False, created_at=now()),
        ])
    db.commit()
    db.close()


def ctx(request: Request, **kw):
    d = {"request": request, "json": json, "len": len, "enumerate": enumerate,
         "cancel_enabled": True}
    d.update(kw)
    return d


@app.get("/", response_class=HTMLResponse)
async def dashboard(request: Request):
    db = db_session()
    niches = db.execute(select(Niche).order_by(Niche.id)).scalars().all()
    recent = db.execute(select(Video).order_by(Video.id.desc()).limit(6)).scalars().all()
    jobs = db.execute(select(Job).order_by(Job.id.desc()).limit(4)).scalars().all()
    pending = db.execute(
        select(Batch).where(Batch.status.in_(["draft", "review", "approved", "processing", "error"]))
        .order_by(Batch.id.desc()).limit(10)
    ).scalars().all()
    return templates.TemplateResponse(request=request, name="index.html", context=ctx(
        request, niches=niches, niche_names={n.id: n.name for n in niches},
        recent=recent, jobs=jobs, pending=pending,
        msg=request.query_params.get("ok"), error=request.query_params.get("error")))


@app.get("/niches", response_class=HTMLResponse)
async def niche_page(request: Request):
    db = db_session()
    niches = db.execute(select(Niche).order_by(Niche.id)).scalars().all()
    edit_id = int(request.query_params.get("edit") or 0)
    editing = db.get(Niche, edit_id) if edit_id else None
    files_logo = [
        {"name": p.name, "path": "assets/" + p.name}
        for p in sorted((ROOT / "assets").glob("*")) if p.suffix.lower() in (".png", ".jpg", ".jpeg")
    ]
    files_logo += [
        {"name": p.name, "path": relpath(p)}
        for p in sorted((STORAGE / "logo").glob("*")) if p.suffix.lower() in (".png", ".jpg", ".jpeg")
    ]
    from .routers.niches import tagline_text as _tagline_text
    return templates.TemplateResponse(request=request, name="niches.html", context=ctx(
        request, niches=niches, editing=editing, tagline_text=_tagline_text(editing),
        files_logo=files_logo,
        msg=request.query_params.get("ok"), error=request.query_params.get("error")))


@app.get("/providers", response_class=HTMLResponse)
async def provider_page(request: Request):
    db = db_session()
    rows = db.execute(select(ApiProvider).order_by(ApiProvider.kind, ApiProvider.priority)).scalars().all()
    edit_id = int(request.query_params.get("edit") or 0)
    editing = db.get(ApiProvider, edit_id) if edit_id else None
    tab = request.query_params.get("tab") or (editing.kind if editing else "llm")
    key_hints = {p.id: mask(decrypt(p.api_key_enc or "")) for p in rows}
    return templates.TemplateResponse(request=request, name="providers.html", context=ctx(
        request, providers=rows, editing=editing, tab=tab, key_hints=key_hints,
        msg=request.query_params.get("ok"), error=request.query_params.get("error")))


@app.get("/wizard/{batch_id}", response_class=HTMLResponse)
async def wizard(request: Request, batch_id: int):
    db = db_session()
    batch = db.get(Batch, batch_id)
    if not batch:
        return RedirectResponse("/?error=batch+tidak+ditemukan", status_code=303)
    niche = db.get(Niche, batch.niche_id)
    job = batch.job
    vids = (db.execute(select(Video).where(Video.job_id == job.id).order_by(Video.id.desc()).limit(20)).scalars().all()
            if job else [])
    groups = []
    by_video = {}
    for q in batch.questions:
        by_video.setdefault(q.nomor_video or 1, []).append(q)
    for num in sorted(by_video):
        groups.append({"nomor": num, "questions": by_video[num]})
    return templates.TemplateResponse(request=request, name="wizard.html", context=ctx(
        request, batch=batch, niche=niche, questions=batch.questions, groups=groups, job=job, videos=vids,
        msg=request.query_params.get("ok"), error=request.query_params.get("error"),
        job_id=request.query_params.get("job")))


@app.get("/performance/export.csv")
async def export_performance():
    """CSV pelacakan performa: data video + kolom metrik Meta untuk diisi manual."""
    db = SessionLocal()
    try:
        buf = io.StringIO()
        w = csv.writer(buf)
        w.writerow([
            "tanggal_upload", "batch", "part", "niche", "video_id", "file",
            "durasi_detik", "jumlah_soal", "jumlah_opsi", "pembahasan", "label_seri",
            "judul", "caption", "views", "tayangan_3_detik", "hold_3s_persen",
            "rata_rata_tonton_detik", "retensi_persen", "reaksi", "komentar",
            "bagikan", "pengikut_baru", "catatan",
        ])
        for batch in db.execute(select(Batch).order_by(Batch.id)).scalars().all():
            job = batch.job
            if not job:
                continue
            fmt = dict(batch.format_meta or {})
            if not fmt:
                fmt = {"jumlah_opsi": 5, "mode_pembahasan": "penuh",
                       "label_seri": batch.label_seri or "",
                       "nomor_seri": batch.nomor_seri or 0}
            niche = db.get(Niche, batch.niche_id)
            for v in sorted(job.videos, key=lambda x: x.nomor_video or 0):
                pkg = v.package
                w.writerow([
                    (v.created_at.strftime("%Y-%m-%d") if v.created_at else ""),
                    f"#{batch.id}", fmt.get("nomor_seri") or "",
                    niche.name if niche else "", v.id, v.filename,
                    v.duration or 0, len(batch.questions), fmt.get("jumlah_opsi", 5),
                    fmt.get("mode_pembahasan", "penuh"), fmt.get("label_seri", ""),
                    pkg.judul if pkg else "", pkg.caption if pkg else "",
                    "", "", "", "", "", "", "", "", "", "",
                ])
        data = "\ufeff" + buf.getvalue()
    finally:
        db.close()
    return Response(
        content=data,
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="performa_reels.csv"'},
    )


@app.get("/videos", response_class=HTMLResponse)
async def video_page(request: Request):
    db = db_session()
    niches = {n.id: n.name for n in db.execute(select(Niche)).scalars().all()}
    jobs = {j.batch_id: j for j in db.execute(select(Job)).scalars().all()}
    jobs_by_id = {j.id: j for j in jobs.values()}
    counts = {}
    for v in db.execute(select(Video)).scalars().all():
        job = jobs_by_id.get(v.job_id) if v.job_id else None
        key = job.batch_id if job else 0
        counts[key] = counts.get(key, 0) + 1

    selected = int(request.query_params.get("batch") or 0)
    if selected or selected == 0 and "batch" in request.query_params:
        orphan = selected == 0
        batch = None if orphan else db.get(Batch, selected)
        if not batch and not orphan:
            return RedirectResponse("/videos?error=batch+tidak+ditemukan", status_code=303)
        job = batch.job if batch else None
        if orphan:
            videos = db.execute(select(Video).where(Video.job_id.is_(None)).order_by(Video.id.desc())).scalars().all()
        else:
            videos = (db.execute(select(Video).where(Video.job_id == job.id)
                                 .order_by(Video.id.desc())).scalars().all() if job else [])
        packages = {p.video_id: p for p in db.execute(select(VideoPackage)).scalars().all()}
        # Versi file dipakai sebagai cache-buster supaya preview thumbnail langsung
        # menampilkan hasil "Buat ulang paket" tanpa perlu hard refresh browser.
        thumb_ver = {}
        for p in packages.values():
            if not p.thumbnail_path:
                continue
            fp = ROOT / p.thumbnail_path
            try:
                thumb_ver[p.video_id] = int(fp.stat().st_mtime)
            except OSError:
                thumb_ver[p.video_id] = 0
        return templates.TemplateResponse(request=request, name="batch_videos.html", context=ctx(
            request, batch=batch, job=job, videos=videos, niches=niches, packages=packages,
            thumb_ver=thumb_ver, msg=request.query_params.get("ok"),
            error=request.query_params.get("error")))

    items = []
    for b in db.execute(select(Batch).order_by(Batch.id.desc())).scalars().all():
        items.append({
            "batch": b, "job": jobs.get(b.id), "niche": niches.get(b.niche_id, "-"),
            "count": counts.get(b.id, 0),
        })
    if counts.get(0):
        items.append({"batch": None, "job": None, "niche": "Arsip tanpa batch",
                      "count": counts[0], "orphan": True})
    return templates.TemplateResponse(request=request, name="videos.html", context=ctx(
        request, batches=items,
        msg=request.query_params.get("ok"), error=request.query_params.get("error")))


@app.get("/health")
async def health():
    return {"status": "ok", "version": "2.0"}
