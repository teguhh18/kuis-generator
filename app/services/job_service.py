"""Worker background untuk produksi video (TTS → render → simpan hasil)."""
import os
import queue
import re
import shutil
import threading
import time
import traceback
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..config import AUDIO_DIR, ROOT, TMP_DIR, VIDEO_DIR, relpath
from ..core import render as R
from ..db import SessionLocal
from ..models import BackgroundAsset, Batch, Job, Niche, Question, Video, now
from . import (background_service, format_service, package_service,
               theme_service)
from .tts_service import ensure_cta_audio, narration_texts, synthesize_question

_q: "queue.Queue[int]" = queue.Queue()
_worker_started = False
_bg_q: "queue.Queue[int]" = queue.Queue()
_bg_worker_started = False
_cancel_lock = threading.Lock()
_cancel_events: dict[int, threading.Event] = {}
_active_lock = threading.Lock()
_active_job_id: int | None = None


def _event_for(job_id: int) -> threading.Event:
    with _cancel_lock:
        ev = _cancel_events.get(job_id)
        if ev is None:
            ev = threading.Event()
            _cancel_events[job_id] = ev
        return ev


def _drop_event(job_id: int):
    with _cancel_lock:
        _cancel_events.pop(job_id, None)


def cancel_job(job_id: int):
    """Minta worker menghentikan job. Worker yang menulis status akhir."""
    ev = _event_for(job_id)
    ev.set()
    # Hanya pasang ke renderer bila job ini yang benar-benar sedang dirender.
    with _active_lock:
        if _active_job_id == job_id:
            R.set_cancel_event(ev)


def cancel_batch(db: Session, batch_id: int) -> Job:
    batch = db.get(Batch, batch_id)
    if not batch:
        raise ValueError("Batch tidak ditemukan")
    job = batch.job
    if not job or job.status not in ("queued", "running"):
        raise ValueError("Tidak ada job yang sedang berjalan untuk batch ini.")
    cancel_job(job.id)
    try:
        job.step = "Membatalkan ..."
        job.updated_at = datetime.utcnow()
        db.commit()
    except Exception:  # noqa: BLE001
        db.rollback()
    return job


def _slug(s: str) -> str:
    s = re.sub(r"[^a-zA-Z0-9]+", "_", s or "").strip("_").lower()
    return s[:40] or "soal"


def enqueue_render(db: Session, batch_id: int) -> Job:
    batch = db.get(Batch, batch_id)
    if not batch:
        raise ValueError("Batch tidak ditemukan")
    approved = [q for q in batch.questions if q.status == "approved"]
    if not approved:
        raise ValueError("Tidak ada soal yang disetujui. Setujui minimal satu soal di langkah review.")
    job = batch.job
    if job:
        if job.status in ("queued", "running"):
            raise ValueError("Job masih berjalan. Tunggu selesai sebelum mengulang produksi.")
        # ulangi job yang sama (tidak membuat job baru)
        job.status = "queued"
        job.progress = 0
        job.error = ""
        job.step = "Menunggu antrean"
        job.updated_at = datetime.utcnow()
    else:
        job = Job(batch_id=batch_id, kind="render", status="queued", progress=0,
                  step="Menunggu antrean", created_at=now(), updated_at=now())
        db.add(job)
    batch.status = "processing"
    db.commit()
    db.refresh(job)
    _drop_event(job.id)
    _q.put(job.id)
    start_worker()
    return job


def start_worker():
    global _worker_started
    if _worker_started:
        return
    _worker_started = True
    t = threading.Thread(target=_loop, name="video-worker", daemon=True)
    t.start()


def start_bg_worker():
    global _bg_worker_started
    if _bg_worker_started:
        return
    _bg_worker_started = True
    t = threading.Thread(target=_bg_loop, name="background-worker", daemon=True)
    t.start()


def requeue_pending_background_jobs():
    """Lanjutkan render ulang background yang tertinggal setelah restart."""
    db = SessionLocal()
    try:
        rows = db.execute(
            select(Video).where(Video.bg_status.in_(["queued", "running"]))
        ).scalars().all()
        for video in rows:
            video.bg_status = "queued"
            video.bg_error = ""
            db.commit()
            _bg_q.put(video.id)
        if rows:
            start_bg_worker()
            print(f"[worker] {len(rows)} ganti background dilanjutkan setelah restart")
    finally:
        db.close()


def enqueue_background_change(db: Session, video_id: int, asset_id: int) -> Video:
    video = db.get(Video, video_id)
    asset = db.get(BackgroundAsset, asset_id)
    if not video or not asset:
        raise ValueError("Video atau background tidak ditemukan")
    if not video.path:
        raise ValueError("Video belum selesai dirender")
    if video.bg_status in ("queued", "running"):
        raise ValueError("Render background video ini masih berjalan")
    video.bg_target_id = asset.id
    video.bg_status = "queued"
    video.bg_error = ""
    db.commit()
    db.refresh(video)
    _bg_q.put(video.id)
    start_bg_worker()
    return video


def requeue_pending_jobs():
    """Antrekan ulang job queued/running yang tertinggal setelah restart."""
    db = SessionLocal()
    try:
        rows = db.execute(
            select(Job).where(Job.status.in_(["queued", "running"])).order_by(Job.id)
        ).scalars().all()
        for job in rows:
            _drop_event(job.id)
            job.status = "queued"
            job.progress = 0
            job.step = "Dilanjutkan setelah restart"
            job.updated_at = datetime.utcnow()
            db.commit()
            _q.put(job.id)
        if rows:
            start_worker()
            print(f"[worker] {len(rows)} job dilanjutkan setelah restart")
    finally:
        db.close()


def cleanup_job_videos(db: Session, job_id: int):
    """Hapus hasil lama milik job supaya render ulang tidak menduplikat data."""
    rows = db.execute(select(Video).where(Video.job_id == job_id)).scalars().all()
    for v in rows:
        try:
            (ROOT / v.path).unlink(missing_ok=True)
        except OSError:
            pass
        db.delete(v)
    db.commit()


def cleanup_partial_videos(db: Session, job_id: int):
    """Hapus baris video yang belum selesai dirender (path kosong)."""
    rows = db.execute(
        select(Video).where(Video.job_id == job_id, Video.path == "")
    ).scalars().all()
    thumbs = []
    for v in rows:
        pkg = v.package
        if pkg and pkg.thumbnail_path:
            thumbs.append(ROOT / pkg.thumbnail_path)
        db.delete(v)
    db.commit()
    for p in thumbs:
        try:
            p.unlink(missing_ok=True)
        except OSError:
            pass


def _set(job: Job, db: Session, progress: int, step: str):
    job.progress = int(progress)
    job.step = step[:180]
    job.status = "running"
    job.updated_at = datetime.utcnow()
    db.commit()


def _finish_cancelled(db: Session, job: Job, batch: Batch):
    """Status akhir pembatalan: batch kembali ke review agar bisa dijalankan ulang."""
    try:
        cleanup_partial_videos(db, job.id)
    except Exception:  # noqa: BLE001
        db.rollback()
    job.status = "cancelled"
    job.step = "Dibatalkan pengguna"
    job.error = ""
    job.updated_at = datetime.utcnow()
    if batch:
        batch.status = "review"
    db.commit()


def _niche_dict(niche: Niche, batch: Batch | None = None) -> dict:
    return format_service.niche_dict(niche, batch)


def _render_one_video(job_id: int, niche_id: int, batch_id: int, vidx: int,
                      question_ids: list, nd: dict, nick: str, intro_audio,
                      cta_audio, progress_q: queue.Queue, cancel_event,
                      bg_map: dict | None = None):
    """Render SATU video di thread sendiri, dengan session DB sendiri."""
    db = SessionLocal()
    work = TMP_DIR / f"job{job_id}_v{vidx}"
    try:
        niche = db.get(Niche, niche_id)
        if not niche:
            raise ValueError("Niche tidak ditemukan")
        questions = [q for qid in question_ids if (q := db.get(Question, qid))]
        if not questions:
            raise ValueError("Tidak ada soal untuk dirender")
        # Salin konfigurasi per video: label & nomor seri mengikuti tema video,
        # dan jangan pernah mengubah nd asli yang dipakai thread lain.
        theme = theme_service.detect_theme(
            questions, theme_service.default_theme(niche.slug))
        nd = format_service.apply_theme(nd, theme, vidx)

        def report(pct, step):
            progress_q.put((vidx, pct, step))

        report(0, f"Video {vidx} — menyiapkan suara")
        qdicts, audios = [], []
        total = len(questions)
        mode_bahas = str((nd.get("format") or {}).get("mode_pembahasan") or "penuh")
        for k, q in enumerate(questions, 1):
            if cancel_event.is_set():
                raise R.RenderCancelled("Render dibatalkan")
            report(int(40 * k / max(total, 1)),
                   f"Video {vidx}: TTS soal {k}/{total} — {q.judul or q.soal[:26]}")
            a = synthesize_question(db, q, niche, f"j{job_id}_v{vidx}_q{q.id}",
                                    mode_pembahasan=mode_bahas)
            audios.append(a)
            qdicts.append(q.to_render_dict())

        if cancel_event.is_set():
            raise R.RenderCancelled("Render dibatalkan")
        report(45, f"Video {vidx} — menyiapkan paket & thumbnail")
        work.mkdir(parents=True, exist_ok=True)
        filename = f"batch_{vidx}.mp4"
        out = VIDEO_DIR / nick / f"batch_{batch_id}" / filename
        out.parent.mkdir(parents=True, exist_ok=True)
        row = Video(job_id=job_id, niche_id=niche_id, question_id=None,
                    filename=filename, path="", nomor_video=vidx,
                    duration=0, size=0, created_at=now())
        bg = (bg_map or {}).get(vidx) or {}
        if bg.get("asset_id"):
            row.background_id = bg["asset_id"]
            row.background_query = bg.get("query") or ""
        db.add(row)
        db.commit()
        db.refresh(row)

        pkg = package_service.build_package(db, row, niche)
        cover_path = ROOT / pkg.thumbnail_path
        bg_path = None
        if bg.get("file_path"):
            candidate = ROOT / bg["file_path"]
            bg_path = str(candidate) if candidate.exists() else None

        report(50, f"Video {vidx} — render")
        info = R.render_video(
            questions=qdicts, audios=audios, niche=nd,
            out_path=str(out), work_dir=str(work),
            cache_dir=str(TMP_DIR / "cache" / nick),
            music=True, intro_audio=intro_audio, cta_audio=cta_audio,
            with_intro=not bool((nd.get("format") or {}).get("tanpa_intro", False)),
            cover_image=str(cover_path), cover_sec=pkg.cover_frame_sec / 1000.0,
            background_image=bg_path,
            log=lambda msg: progress_q.put((vidx, None, str(msg)[:180])),
        )
        row.path = relpath(out)
        row.duration = info["duration"]
        row.size = info["size"]
        db.commit()
        report(100, f"Video {vidx} selesai")
        return {"vidx": vidx, "ok": True, "path": row.path}
    except R.RenderCancelled:
        db.rollback()
        report(-1, f"Video {vidx} dibatalkan")
        return {"vidx": vidx, "ok": False, "cancelled": True, "error": ""}
    except Exception as e:  # noqa: BLE001
        db.rollback()
        report(-1, f"Video {vidx} gagal: {str(e)[:120]}")
        return {"vidx": vidx, "ok": False,
                "error": f"Video {vidx}: {e}\n{traceback.format_exc()}"}
    finally:
        shutil.rmtree(work, ignore_errors=True)
        db.close()


def _process(job_id: int):
    global _active_job_id
    cancel_event = _event_for(job_id)
    with _active_lock:
        _active_job_id = job_id
    R.set_cancel_event(cancel_event)
    db = SessionLocal()
    job = db.get(Job, job_id)
    if not job:
        _drop_event(job_id)
        db.close()
        return
    batch = db.get(Batch, job.batch_id)
    niche = db.get(Niche, batch.niche_id)
    questions = [q for q in batch.questions if q.status == "approved"]
    by_video = {}
    for q in questions:
        by_video.setdefault(q.nomor_video or 1, []).append(q)
    try:
        if cancel_event.is_set():
            _finish_cancelled(db, job, batch)
            return
        R.check_ffmpeg()
        cleanup_job_videos(db, job_id)
        nd = _niche_dict(niche, batch)
        nick = _slug(niche.slug or niche.name)
        intro_audio = None
        if niche.intro_audio_path:
            from ..config import abspath
            p = abspath(niche.intro_audio_path)
            intro_audio = str(p) if p.exists() else None
        niche_id, batch_id = niche.id, batch.id
        # Voice CTA dibuat sekali di thread utama supaya tidak race antar worker.
        cta_audio = ensure_cta_audio(db, niche)
        if cancel_event.is_set():
            _finish_cancelled(db, job, batch)
            return

        tasks = [(vidx, [q.id for q in by_video[vidx]]) for vidx in sorted(by_video)]
        _set(job, db, 3, "Menyiapkan background foto ...")
        bg_map = {}
        try:
            bg_map = background_service.assign_for_batch(
                db, batch, niche, [vidx for vidx, _ in tasks])
            if bg_map:
                _set(job, db, 4, f"Background siap untuk {len(bg_map)} video")
        except Exception as e:  # noqa: BLE001 - background gagal tidak menghentikan produksi
            print("[background] gagal disiapkan:", e)
            db.rollback()
        progress_q = queue.Queue()
        persen = {vidx: 0 for vidx, _ in tasks}
        pesan = {vidx: "" for vidx, _ in tasks}

        def drain():
            while True:
                try:
                    vidx, pct, step = progress_q.get_nowait()
                except queue.Empty:
                    break
                if vidx in persen:
                    if pct is not None and pct >= 0:
                        persen[vidx] = max(persen[vidx], pct)
                    if step:
                        pesan[vidx] = step[:180]

        started = time.monotonic()
        _set(job, db, 5, "Memulai produksi — menyiapkan suara")

        def sync_progress():
            drain()
            rata = sum(persen.values()) / max(len(persen), 1)
            nilai = min(96, 5 + int(85 * rata / 100))
            terakhir = next((v for _, v in sorted(pesan.items(), reverse=True) if v), "")
            if not terakhir:
                terakhir = f"Memproses ... {int(time.monotonic() - started)} dtk"
            _set(job, db, nilai, terakhir)

        errors = []
        cancelled = False
        with ThreadPoolExecutor(max_workers=2, thread_name_prefix="video-render") as pool:
            futures = {
                pool.submit(_render_one_video, job_id, niche_id, batch_id,
                            vidx, ids, nd, nick, intro_audio, cta_audio,
                            progress_q, cancel_event, bg_map): vidx
                for vidx, ids in tasks
            }
            pending = set(futures)
            while pending:
                try:
                    for fut in as_completed(pending, timeout=2):
                        sync_progress()
                        res = fut.result()
                        if res.get("cancelled"):
                            cancelled = True
                        elif not res["ok"]:
                            errors.append(res["error"])
                        pending.discard(fut)
                except TimeoutError:
                    sync_progress()
                    continue

        drain()
        if cancel_event.is_set() or cancelled:
            _finish_cancelled(db, job, batch)
        elif errors:
            job.status = "error"
            job.error = ("\n".join(errors))[:4000]
            batch.status = "error"
            job.updated_at = datetime.utcnow()
            db.commit()
        else:
            _set(job, db, 100, "Selesai")
            job.status = "done"
            batch.status = "done"
            job.updated_at = datetime.utcnow()
            db.commit()
    except R.RenderCancelled:
        db.rollback()
        _finish_cancelled(db, job, batch)
    except Exception as e:  # noqa: BLE001
        if cancel_event.is_set():
            db.rollback()
            _finish_cancelled(db, job, batch)
        else:
            job.status = "error"
            job.error = (str(e) + "\n" + traceback.format_exc())[:4000]
            job.updated_at = datetime.utcnow()
            batch.status = "error"
            db.commit()
    finally:
        with _active_lock:
            _active_job_id = None
        R.set_cancel_event(None)
        _drop_event(job_id)
        db.close()


def _cached_question_audio(job_id: int, vidx: int, q: Question, mode: str):
    """Pakai ulang audio TTS lama kalau semua clip yang dibutuhkan masih ada."""
    base = f"j{job_id}_v{vidx}_q{q.id}"
    soal_text, jawaban_text, bahas_text = narration_texts(q, mode)
    out = {}
    for key, suffix, text in (("soal", "soal", soal_text),
                              ("jawaban", "jawab", jawaban_text),
                              ("bahas", "bahas", bahas_text)):
        if not text:
            out[key] = None
            continue
        p = AUDIO_DIR / f"{base}_{suffix}.wav"
        if not p.exists():
            return None
        out[key] = str(p)
    return out


def _process_background_change(video_id: int):
    db = SessionLocal()
    video = db.get(Video, video_id)
    work = TMP_DIR / f"bgchange_{video_id}"
    try:
        if not video or not video.bg_target_id:
            return
        target = db.get(BackgroundAsset, video.bg_target_id)
        niche = db.get(Niche, video.niche_id)
        job = db.get(Job, video.job_id) if video.job_id else None
        batch = db.get(Batch, job.batch_id) if job else None
        if not target or not niche or not job or not batch:
            raise ValueError("Data video/background tidak lengkap")
        bg_path = ROOT / target.file_path
        if not bg_path.exists():
            raise ValueError("File background tidak ditemukan")
        if not video.path or not (ROOT / video.path).exists():
            raise ValueError("File video tidak ditemukan")

        video.bg_status = "running"
        video.bg_error = ""
        db.commit()

        vidx = video.nomor_video or 1
        questions = sorted(
            [q for q in batch.questions
             if q.status == "approved" and (q.nomor_video or 1) == vidx],
            key=lambda q: (q.urutan_dalam_video or q.urutan or 0))
        if not questions:
            raise ValueError("Tidak ada soal disetujui untuk video ini")

        nd = _niche_dict(niche, batch)
        theme = theme_service.detect_theme(
            questions, theme_service.default_theme(niche.slug))
        nd = format_service.apply_theme(nd, theme, vidx)
        mode = str((nd.get("format") or {}).get("mode_pembahasan") or "penuh")

        qdicts, audios = [], []
        for q in questions:
            cached = _cached_question_audio(job.id, vidx, q, mode)
            if cached is None:
                cached = synthesize_question(
                    db, q, niche, f"j{job.id}_v{vidx}_q{q.id}", mode_pembahasan=mode)
            qdicts.append(q.to_render_dict())
            audios.append(cached)
        cta_audio = ensure_cta_audio(db, niche)

        # Tunggu produksi utama selesai supaya event cancel global tidak bertabrakan.
        for _ in range(300):
            with _active_lock:
                if _active_job_id is None:
                    break
            time.sleep(2)
        R.set_cancel_event(threading.Event())

        work.mkdir(parents=True, exist_ok=True)
        pkg = video.package
        temp_thumb = None
        if pkg and pkg.thumbnail_path:
            temp_thumb = work / "thumb.jpg"
            package_service.refresh_thumbnail(
                db, video, niche, out_path=temp_thumb, background_image=str(bg_path))

        temp_out = work / "new.mp4"
        info = R.render_video(
            questions=qdicts, audios=audios, niche=nd,
            out_path=str(temp_out), work_dir=str(work),
            cache_dir=str(TMP_DIR / "cache" / (niche.slug or "niche")),
            music=True, intro_audio=None, cta_audio=cta_audio,
            with_intro=not bool((nd.get("format") or {}).get("tanpa_intro", False)),
            cover_image=str(temp_thumb) if temp_thumb else None,
            cover_sec=(pkg.cover_frame_sec if pkg else 300) / 1000.0,
            background_image=str(bg_path),
        )

        src = ROOT / video.path
        old_types = package_service._stream_types(src)
        new_types = package_service._stream_types(temp_out)
        if "video" not in new_types:
            raise RuntimeError("Hasil render ulang tidak punya stream video")
        if "audio" in old_types and "audio" not in new_types:
            raise RuntimeError("Audio hilang pada hasil render ulang")

        backup_dir = TMP_DIR / "backup"
        backup_dir.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, backup_dir / f"video_{video.id}_{int(time.time())}_bg.mp4")
        os.replace(temp_out, src)

        video.background_id = target.id
        video.background_query = target.query or ""
        video.bg_target_id = None
        video.bg_status = "done"
        video.bg_error = ""
        video.size = src.stat().st_size
        video.duration = info.get("duration") or video.duration
        if pkg and temp_thumb:
            dest = ROOT / pkg.thumbnail_path
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(temp_thumb, dest)
        db.commit()
        print(f"[background] video {video.id}: background diganti -> {target.provider}:{target.provider_id}")
    except Exception as e:  # noqa: BLE001
        db.rollback()
        print(f"[background] video {video_id} gagal: {e}")
        try:
            v = db.get(Video, video_id)
            if v:
                v.bg_status = "error"
                v.bg_error = f"{type(e).__name__}: {e}"[:500]
                db.commit()
        except Exception:  # noqa: BLE001
            db.rollback()
    finally:
        with _active_lock:
            main_active = _active_job_id is not None
        if not main_active:
            R.set_cancel_event(None)
        shutil.rmtree(work, ignore_errors=True)
        db.close()


def _bg_loop():
    while True:
        video_id = _bg_q.get()
        try:
            _process_background_change(video_id)
        except Exception as e:  # noqa: BLE001
            print("[background worker] error fatal:", e)
        finally:
            _bg_q.task_done()


def _loop():
    while True:
        job_id = _q.get()
        try:
            _process(job_id)
        except Exception as e:  # noqa: BLE001
            print("[worker] error fatal:", e)
        finally:
            _q.task_done()
