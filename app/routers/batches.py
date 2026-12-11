"""Wizard produksi: pilih niche → AI/import soal → review → generate → hasil."""
import shutil
from pathlib import Path
from urllib.parse import quote_plus

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, RedirectResponse, Response
from fastapi.templating import Jinja2Templates
from starlette.concurrency import run_in_threadpool

from ..config import APP_DIR, AUDIO_DIR, ROOT, TMP_DIR
from ..core import render as R
from ..db import db_session
from ..models import Batch, Niche, Question
from ..services import format_service, import_service, theme_service
from ..services.job_service import _niche_dict, cancel_batch, enqueue_render
from ..services.question_service import format_snapshot, generate_questions

router = APIRouter(prefix="/batches", tags=["batches"])
error_templates = Jinja2Templates(directory=str(APP_DIR / "templates"))


def _import_error_page(request: Request, err: import_service.ImportValidationError):
    return error_templates.TemplateResponse(
        request=request, name="import_errors.html",
        context={"request": request, "errors": err.errors,
                 "filename": err.filename, "msg": "", "error": ""},
        status_code=400,
    )


@router.post("/create")
async def create(request: Request):
    f = await request.form()
    db = db_session()
    try:
        niche = db.get(Niche, int(f.get("niche_id", 0)))
        if not niche:
            raise ValueError("Niche tidak ditemukan")
        spv = max(1, min(10, int(f.get("soal_per_video", 1) or 1)))
        nvid = max(1, min(20, int(f.get("jumlah_video", 1) or 1)))
        target = spv * nvid
        catatan = str(f.get("catatan", "") or "")
        # LLM bisa memakan waktu lama; jalankan di threadpool agar event loop UI tetap hidup.
        batch = await run_in_threadpool(generate_questions, db, niche, target, catatan, spv, nvid)
        return RedirectResponse(
            f"/wizard/{batch.id}?ok={target}+soal+untuk+{nvid}+video+dibuat+oleh+AI", status_code=303)
    except Exception as e:  # noqa: BLE001
        msg = str(e).replace(" ", "+").replace("&", "dan")[:180]
        return RedirectResponse(f"/?error={msg}", status_code=303)


@router.get("/import/template.xlsx")
async def import_template(niche_id: int = 0):
    """Template Excel berisi sheet Soal + Petunjuk, mengikuti format niche."""
    db = db_session()
    niche = db.get(Niche, niche_id) if niche_id else None
    if niche:
        fmt = format_snapshot(niche)
        wajib = fmt["mode_pembahasan"] == "penuh"
        data = import_service.build_template(fmt["jumlah_opsi"], wajib)
    else:
        data = import_service.build_template()
    return Response(
        content=data,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": 'attachment; filename="template_import_soal.xlsx"'},
    )


@router.post("/import")
async def import_batch(request: Request):
    """Import file .xlsx/.csv → Batch + soal, lalu langsung ke review."""
    f = await request.form(max_part_size=import_service.MAX_FILE_BYTES)
    db = db_session()
    try:
        niche = db.get(Niche, int(f.get("niche_id", 0) or 0))
        if not niche:
            raise import_service.ImportValidationError(["Pilih niche terlebih dahulu."])
        spv = max(1, min(10, int(f.get("soal_per_video", 1) or 1)))
        upload = f.get("file")
        if not upload or not getattr(upload, "filename", ""):
            raise import_service.ImportValidationError(["File import belum dipilih."])
        filename = Path(upload.filename).name
        size = getattr(upload, "size", None)
        if size and size > import_service.MAX_FILE_BYTES:
            raise import_service.ImportValidationError(
                [f"Ukuran file {size / 1024 / 1024:.1f} MB, maksimal 2 MB."], filename)
        data = await upload.read()
        if not data:
            raise import_service.ImportValidationError(
                ["File kosong. Isi soal di template lalu unggah ulang."], filename)
        if len(data) > import_service.MAX_FILE_BYTES:
            raise import_service.ImportValidationError(
                [f"Ukuran file {len(data) / 1024 / 1024:.1f} MB, maksimal 2 MB."], filename)

        batch, stats = import_service.import_questions(db, niche, filename, data, spv)
        msg = f"{stats['total']} soal diimport · {stats['videos']} video"
        if stats["duplikat"]:
            msg += f" · {stats['duplikat']} topik mirip (diizinkan)"
        return RedirectResponse(f"/wizard/{batch.id}?ok={quote_plus(msg)}", status_code=303)
    except import_service.ImportValidationError as e:
        return _import_error_page(request, e)
    except Exception as e:  # noqa: BLE001
        return _import_error_page(request, import_service.ImportValidationError(
            [f"Gagal memproses file: {type(e).__name__}: {e}"]))


@router.post("/{batch_id}/questions/{qid}/update")
async def update_q(batch_id: int, qid: int, request: Request):
    f = await request.form()
    db = db_session()
    q = db.get(Question, qid)
    batch = db.get(Batch, batch_id)
    if not q or not batch or q.batch_id != batch_id:
        return RedirectResponse(f"/wizard/{batch_id}?error=soal+tidak+ditemukan", status_code=303)
    fmt = dict(batch.format_meta or {})
    if not fmt:
        niche = db.get(Niche, batch.niche_id)
        fmt = format_snapshot(niche) if niche else {}
    n_opsi = int(fmt.get("jumlah_opsi") or 5)
    mode = str(fmt.get("mode_pembahasan") or "penuh")
    wajib_bahas = mode == "penuh"

    g = lambda k, d="": str(f.get(k, d) or "").strip()
    opsi = {L: g("opsi_" + L.lower()) for L in "ABCDE" if g("opsi_" + L.lower())}
    if len(opsi) > n_opsi:
        opsi = {L: opsi[L] for L in [x for x in "ABCDE" if x in opsi][:n_opsi]}
    if len(opsi) < 2:
        return RedirectResponse(f"/wizard/{batch_id}?error=Minimal+2+opsi", status_code=303)
    jawaban = g("jawaban", q.jawaban).upper()[:1]
    if jawaban not in opsi:
        jawaban = next(iter(opsi))

    soal = g("soal")
    batas = 90 if n_opsi <= 3 else 140
    if len(soal) > batas:
        return RedirectResponse(
            f"/wizard/{batch_id}?error=Soal+terlalu+panjang+(maks+{batas}+karakter)",
            status_code=303)

    pembahasan = g("pembahasan")[:140]
    if wajib_bahas and not pembahasan:
        return RedirectResponse(
            f"/wizard/{batch_id}?error=Pembahasan+wajib+untuk+format+ini", status_code=303)
    if wajib_bahas and pembahasan and "jadi" not in pembahasan.lower():
        return RedirectResponse(
            f"/wizard/{batch_id}?error=Pembahasan+harus+memuat+Jadi", status_code=303)

    q.topik = g("topik", q.topik or "")
    q.judul = g("judul")
    q.soal = soal
    q.opsi = opsi
    q.jawaban = jawaban
    q.langkah = [pembahasan.rstrip(". ") + "."] if pembahasan else []
    q.tips = ""  # tips sudah tidak dipakai
    db.commit()
    return RedirectResponse(f"/wizard/{batch_id}?ok=Soal+disimpan", status_code=303)


@router.post("/{batch_id}/questions/{qid}/status")
async def status_q(batch_id: int, qid: int, request: Request):
    f = await request.form()
    db = db_session()
    q = db.get(Question, qid)
    if q and q.batch_id == batch_id:
        q.status = str(f.get("status", "draft"))
        db.commit()
    return RedirectResponse(f"/wizard/{batch_id}", status_code=303)


@router.post("/{batch_id}/questions/{qid}/delete")
async def delete_q(batch_id: int, qid: int):
    db = db_session()
    q = db.get(Question, qid)
    if q and q.batch_id == batch_id:
        db.delete(q); db.commit()
    return RedirectResponse(f"/wizard/{batch_id}", status_code=303)


@router.post("/{batch_id}/approve-all")
async def approve_all(batch_id: int):
    db = db_session()
    batch = db.get(Batch, batch_id)
    if batch:
        for q in batch.questions:
            q.status = "approved"
        db.commit()
    return RedirectResponse(f"/wizard/{batch_id}?ok=Semua+soal+disetujui", status_code=303)


@router.post("/{batch_id}/generate")
async def generate(batch_id: int):
    db = db_session()
    try:
        job = enqueue_render(db, batch_id)
        return RedirectResponse(f"/wizard/{batch_id}?job={job.id}&ok=Produksi+dimulai", status_code=303)
    except Exception as e:  # noqa: BLE001
        msg = str(e).replace(" ", "+").replace("&", "dan")[:180]
        return RedirectResponse(f"/wizard/{batch_id}?error={msg}", status_code=303)


@router.post("/{batch_id}/cancel")
async def cancel(batch_id: int):
    """Batalkan job yang sedang berjalan; batch kembali ke review, data tidak dihapus."""
    db = db_session()
    try:
        job = cancel_batch(db, batch_id)
        return RedirectResponse(
            f"/wizard/{batch_id}?ok=Permintaan+batal+dikirim+untuk+Job+%23{job.id}",
            status_code=303)
    except Exception as e:  # noqa: BLE001
        msg = str(e).replace(" ", "+").replace("&", "dan")[:180]
        return RedirectResponse(f"/wizard/{batch_id}?error={msg}", status_code=303)


@router.get("/{batch_id}/preview/{qid}.png")
async def preview(batch_id: int, qid: int):
    db = db_session()
    q = db.get(Question, qid)
    batch = db.get(Batch, batch_id)
    if not q or not batch or q.batch_id != batch_id:
        return JSONResponse({"detail": "not found"}, status_code=404)
    niche = db.get(Niche, batch.niche_id)
    nd = _niche_dict(niche, batch)
    # Pratinjau memakai label & tema yang sama dengan hasil render video ini.
    questions = [x for x in batch.questions
                 if (x.nomor_video or 1) == (q.nomor_video or 1)]
    theme = theme_service.detect_theme(
        questions, theme_service.default_theme(niche.slug))
    nd = format_service.apply_theme(nd, theme, q.nomor_video or 1)
    out = TMP_DIR / "previews" / f"q{qid}.png"
    R.preview_question(q.to_render_dict(), nd, str(out),
                       str(TMP_DIR / "cache" / niche.slug))
    from fastapi.responses import FileResponse
    return FileResponse(out, media_type="image/png")


@router.get("/jobs/{job_id}")
async def job_status(job_id: int):
    db = db_session()
    from ..models import Job
    j = db.get(Job, job_id)
    if not j:
        return JSONResponse({"detail": "not found"}, status_code=404)
    return {
        "id": j.id, "status": j.status, "progress": j.progress,
        "step": j.step, "error": j.error[:500] if j.error else "",
    }


def _remove_path(p: Path):
    """Hapus file atau folder dengan aman."""
    try:
        if p.is_dir():
            shutil.rmtree(p, ignore_errors=True)
        else:
            p.unlink(missing_ok=True)
    except OSError:
        pass


@router.post("/{batch_id}/delete")
async def delete_batch(batch_id: int):
    """Hapus batch beserta job, video, paket, soal, dan semua file terkait."""
    db = db_session()
    batch = db.get(Batch, batch_id)
    if not batch:
        return RedirectResponse("/videos?error=batch+tidak+ditemukan", status_code=303)

    job = batch.job
    if job and job.status in ("queued", "running"):
        return RedirectResponse(
            "/videos?error=Job+masih+berjalan.+Tunggu+selesai+sebelum+menghapus+batch",
            status_code=303)

    # Kumpulkan semua path file SEBELUM hapus baris DB (relasi jadi None setelah delete)
    files = []
    folders = set()
    job_id = job.id if job else None
    for v in (job.videos if job else []):
        p = ROOT / v.path
        files.append(p)
        folders.add(p.parent)
        pkg = v.package
        if pkg and pkg.thumbnail_path:
            files.append(ROOT / pkg.thumbnail_path)
    for q in batch.questions:
        files.append(TMP_DIR / "previews" / f"q{q.id}.png")
    if job_id is not None:
        files.extend(AUDIO_DIR.glob(f"j{job_id}_*"))
        files.extend(TMP_DIR.glob(f"job{job_id}_*"))

    db.delete(batch)
    db.commit()

    for p in files:
        _remove_path(p)
    for folder in folders:
        try:
            folder.rmdir()  # hapus folder batch kalau sudah kosong
        except OSError:
            pass
    return RedirectResponse("/videos?ok=Batch+dihapus", status_code=303)
