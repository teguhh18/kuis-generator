"""SQLAlchemy engine/session dan inisialisasi database."""
import os
import re
from contextvars import ContextVar

from sqlalchemy import create_engine, text
from sqlalchemy.orm import declarative_base, sessionmaker

from .config import DB_PATH

# Session dibuat per request, lalu ditutup middleware di akhir request.
_sessions: ContextVar[list] = ContextVar("db_sessions", default=[])

engine = create_engine(
    f"sqlite:///{DB_PATH}",
    connect_args={"check_same_thread": False, "timeout": 30},
    future=True,
)
SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False, future=True)
Base = declarative_base()

CTA_SKOR_FOLLOW = "Tulis skormu di komentar & ikuti halaman ini untuk kuis berikutnya"


def get_db():
    db = db_session()
    try:
        yield db
    finally:
        try:
            db.close()
        except Exception:
            pass


def db_session():
    """Ambil session untuk request saat ini; ditutup otomatis oleh middleware."""
    db = SessionLocal()
    try:
        _sessions.get().append(db)
    except Exception:
        db.close()
        raise
    return db


def close_request_sessions():
    for db in _sessions.get():
        try:
            db.close()
        except Exception:
            pass


def _add_column(conn, table: str, name: str, ddl: str):
    cols = [r[1] for r in conn.execute(text(f"PRAGMA table_info({table})"))]
    if name not in cols:
        conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}"))


def _migrate_single_job_per_batch():
    """Satu batch hanya boleh punya satu job. Simpan job done terakhir, hapus sisanya."""
    import shutil
    from pathlib import Path

    from .config import AUDIO_DIR, ROOT, TMP_DIR
    from .models import Job  # noqa: F401  (tabel sudah terdaftar saat init_db)

    db = SessionLocal()
    try:
        grouped = {}
        for job in db.query(Job).order_by(Job.id).all():
            grouped.setdefault(job.batch_id, []).append(job)

        removed = 0
        for batch_id, jobs in grouped.items():
            if len(jobs) <= 1:
                continue
            jobs.sort(key=lambda j: (j.status == "done", j.id), reverse=True)
            keep = jobs[0]
            for job in jobs[1:]:
                for pattern in (AUDIO_DIR.glob(f"j{job.id}_*"), TMP_DIR.glob(f"job{job.id}_*")):
                    for p in pattern:
                        try:
                            shutil.rmtree(p) if p.is_dir() else p.unlink()
                        except OSError:
                            pass
                for v in job.videos:
                    for p in ([ROOT / v.path] +
                              ([ROOT / v.package.thumbnail_path] if v.package else [])):
                        try:
                            Path(p).unlink(missing_ok=True)
                        except OSError:
                            pass
                db.delete(job)
                removed += 1
            print(f"[migrasi] batch {batch_id}: simpan job #{keep.id}, hapus {len(jobs) - 1} job lama")
        db.commit()

        with engine.begin() as conn:
            conn.execute(text(
                "CREATE UNIQUE INDEX IF NOT EXISTS ux_jobs_batch_id ON jobs(batch_id)"
            ))
        if removed:
            print(f"[migrasi] total job duplikat dihapus: {removed}")
    finally:
        db.close()


def _migrate_single_pembahasan():
    """Gabungkan langkah lama (2 elemen) jadi SATU teks pembahasan. Idempoten."""
    from .models import Question
    db = SessionLocal()
    try:
        changed = 0
        for q in db.query(Question).all():
            parts = [str(x).strip().rstrip(". ") for x in (q.langkah or []) if str(x).strip()]
            if len(parts) <= 1:
                continue
            q.langkah = [". ".join(parts) + "."]
            changed += 1
        if changed:
            db.commit()
            print(f"[migrasi] {changed} soal: langkah digabung jadi satu pembahasan")
    finally:
        db.close()


def _migrate_video_paths():
    """Pindahkan video yang tercatat di DB ke video/<niche>/batch_<id>/batch_<no>.mp4."""
    import shutil
    from pathlib import Path

    from .config import ROOT, VIDEO_DIR
    from .models import Job, Niche, Video

    db = SessionLocal()
    try:
        moved = 0
        for v in db.query(Video).all():
            if not v.job_id:
                continue  # video tanpa job (arsip lama) tidak disentuh
            job = db.get(Job, v.job_id)
            if not job or not job.batch_id:
                continue
            niche = db.get(Niche, v.niche_id)
            if not niche:
                continue
            nick = re.sub(r"[^a-zA-Z0-9]+", "_", (niche.slug or niche.name or "video")).strip("_").lower() or "video"
            src = ROOT / v.path
            dest_dir = VIDEO_DIR / nick / f"batch_{job.batch_id}"
            dest = dest_dir / f"batch_{v.nomor_video or 1}.mp4"
            if dest.exists():
                continue  # jangan timpa file yang sudah ada
            if not src.exists() or src.resolve() == dest.resolve():
                continue
            dest_dir.mkdir(parents=True, exist_ok=True)
            shutil.move(str(src), str(dest))
            v.path = str(dest.relative_to(ROOT)).replace("\\", "/")
            v.filename = dest.name
            moved += 1
        if moved:
            db.commit()
            print(f"[migrasi] {moved} video dipindah ke struktur batch_<id>/batch_<no>.mp4")
    finally:
        db.close()


def _migrate_format_eksperimen():
    """Sekali saja: set format uji retensi untuk niche Sejarah Indonesia.

    Idempoten: hanya jalan kalau niche masih memakai format lama (penuh + tanpa label seri).
    """
    from .models import Niche
    db = SessionLocal()
    try:
        n = db.query(Niche).filter(Niche.slug == "sejarah-indonesia").first()
        if not n or (n.label_seri or "").strip() or (n.mode_pembahasan or "penuh") != "penuh":
            return
        n.jumlah_opsi = 3
        n.mode_pembahasan = "none"
        n.detik_hitung = 4
        n.label_seri = "KUIS SEJARAH"
        n.nomor_seri_mulai = 1
        n.cta_komentar = "Berapa skor kamu? Tulis di komentar"
        n.akhir_skor = True
        if (n.cta or "").strip() != n.cta_komentar:
            n.cta = n.cta_komentar
            n.cta_audio_path = ""  # teks berubah → VO harus dibuat ulang
        db.commit()
        print("[migrasi] format uji retensi aktif untuk niche Sejarah Indonesia")
    finally:
        db.close()


def _migrate_detik_eksperimen_4():
    """Naikkan timer niche sejarah-indonesia dari 3 ke 4 detik (idempoten)."""
    from .models import Niche
    db = SessionLocal()
    try:
        n = db.query(Niche).filter(Niche.slug == "sejarah-indonesia").first()
        if not n or (n.label_seri or "").strip() != "KUIS SEJARAH":
            return
        if int(n.detik_hitung or 0) != 3:
            return
        n.detik_hitung = 4
        db.commit()
        print("[migrasi] timer KUIS SEJARAH dinaikkan ke 4 detik")
    finally:
        db.close()


def _migrate_format_pendek_lainnya():
    """Aktifkan format pendek + prompt mudah untuk dapur dan keuangan (idempoten).

    Hanya jalan kalau niche masih memakai format lama (tanpa label seri).
    Batch lama tidak tersentuh karena sudah menyimpan format_meta masing-masing.
    """
    from .models import Niche

    prompts = {
        "dapur-rumah-tangga": (
            "Domain: trik dapur dan urusan rumah tangga harian Indonesia (cuci baju, noda, bau, "
            "dapur, nasi, minyak, bumbu, menyimpan makanan, listrik/air ringan).\n"
            "Audiens: ibu rumah tangga dan orang dewasa 25-55 yang tiap hari berurusan dengan dapur dan rumah.\n"
            "Setiap soal berupa SATU skenario konkret 40-90 karakter yang pernah dialami "
            "(\"Baju kena kopi di dapur, langkah pertama apa?\"), lalu tanyakan LANGKAH PERTAMA yang benar.\n"
            "Jawaban harus langsung jelas dan bisa dipraktikkan sekarang, tanpa hitungan rumit atau hafalan merek.\n"
            "Gunakan bahan yang ada di dapur/warung (air hangat, sabun, baking soda, cuka, garam). "
            "Hindari nama produk mahal dan teknik restoran.\n"
            "WAJIB: jangan pernah menyarankan mencampur pemutih dengan cuka/asam, dan jangan memberi saran medis.\n"
            "Tambahkan satu detail lokal kecil (harga di warung, musim hujan, anak kos, Lebaran) "
            "supaya terasa \"ini orang Indonesia\".\n"
            "Format TANPA pembahasan: jangan mengandalkan kejutan di pembahasan. "
            "Kejutannya justru dari trik yang ternyata sederhana."
        ),
        "keuangan-hemat": (
            "Domain: uang belanja harian keluarga Indonesia — dana darurat, prioritas kebutuhan, "
            "diskon, cicilan vs tunai, bunga, menabung kecil, dan ciri penipuan transfer/OTP.\n"
            "Audiens: keluarga usia 25-55 dengan anggaran terbatas, karyawan, dan pelaku usaha kecil.\n"
            "Wajib pakai angka rupiah konkret dan kasus sehari-hari (Rp50.000-Rp500.000, 3 hari, "
            "12x cicilan) dalam SATU kalimat soal 40-90 karakter.\n"
            "Jawaban harus satu hitungan atau keputusan yang langsung jelas, tanpa pembahasan panjang.\n"
            "Hindari: investasi, utang, judi, sponsor produk, janji keuntungan, dan saran finansial final.\n"
            "Selalu tekankan prinsip aman: \"jangan pernah bagikan OTP/PIN\", \"cek dulu sebelum transfer\".\n"
            "Contoh sudut: \"Diskon 50% dari Rp100.000, bayar berapa?\", "
            "\"OTP diminta orang lain, apa yang dilakukan?\".\n"
            "Format TANPA pembahasan: jangan bergantung pada langkah di pembahasan."
        ),
    }
    labels = {"dapur-rumah-tangga": "KUIS DAPUR", "keuangan-hemat": "KUIS HEMAT"}
    old_starts = {
        "dapur-rumah-tangga": "Domain: trik dapur dan urusan rumah tangga harian Indonesia",
        "keuangan-hemat": "Domain: uang belanja harian keluarga Indonesia",
    }

    db = SessionLocal()
    try:
        changed = False
        for slug, label in labels.items():
            n = db.query(Niche).filter(Niche.slug == slug).first()
            if not n or (n.label_seri or "").strip():
                continue  # sudah pernah diaktifkan atau diedit user
            prompt = (n.system_prompt or "").strip()
            if ((n.mode_pembahasan or "penuh") != "penuh"
                    or "Format TANPA pembahasan" in prompt):
                continue  # prompt/format sudah diperbarui, jangan diulang
            n.jumlah_opsi = 3
            n.mode_pembahasan = "none"
            n.detik_hitung = 4
            n.label_seri = label
            n.nomor_seri_mulai = 1
            n.akhir_skor = True
            n.cta_komentar = CTA_SKOR_FOLLOW
            if (n.cta or "").strip() != CTA_SKOR_FOLLOW:
                n.cta = CTA_SKOR_FOLLOW
                n.cta_audio_path = ""  # teks berubah → VO harus dibuat ulang
            if prompt.startswith(old_starts[slug]):
                n.system_prompt = prompts[slug]
            changed = True
        if changed:
            db.commit()
            print("[migrasi] format pendek aktif untuk niche Dapur & Rumah Tangga / Keuangan & Hemat")
    finally:
        db.close()


def _migrate_cta_sejarah_follow():
    """Perluas CTA sejarah: skor di komentar + ikuti halaman (idempoten)."""
    from .models import Niche
    old_cta = "Berapa skor kamu? Tulis di komentar"
    db = SessionLocal()
    try:
        n = db.query(Niche).filter(Niche.slug == "sejarah-indonesia").first()
        if not n:
            return
        cta_komentar = (n.cta_komentar or "").strip()
        cta = (n.cta or "").strip()
        if cta_komentar not in (old_cta, CTA_SKOR_FOLLOW):
            return  # user mengubah CTA sendiri, jangan ditimpa
        if cta_komentar == CTA_SKOR_FOLLOW and cta == CTA_SKOR_FOLLOW:
            return
        n.cta_komentar = CTA_SKOR_FOLLOW
        if cta in (old_cta, "", CTA_SKOR_FOLLOW):
            n.cta = CTA_SKOR_FOLLOW
        if cta != CTA_SKOR_FOLLOW:
            n.cta_audio_path = ""  # teks berubah → VO dibuat ulang saat produksi berikutnya
        db.commit()
        print("[migrasi] CTA sejarah diperbarui: skor + ikuti halaman")
    finally:
        db.close()


def _migrate_pin_kunci_jawaban():
    """Ubah 'Kunci: ...' jadi 'Kunci jawaban: ...' hanya untuk batch #19 dan #20."""
    from .models import Batch
    db = SessionLocal()
    try:
        changed = 0
        for batch_id in (19, 20):
            batch = db.get(Batch, batch_id)
            if not batch or not batch.job:
                continue
            for video in batch.job.videos:
                pkg = video.package
                if not pkg:
                    continue
                text = pkg.pinned_comment or ""
                if text.startswith("Kunci: "):
                    pkg.pinned_comment = "Kunci jawaban: " + text[len("Kunci: "):]
                    changed += 1
        if changed:
            db.commit()
            print(f"[migrasi] {changed} pin komentar batch #19/#20 -> 'Kunci jawaban:'")
    finally:
        db.close()


def _migrate():
    with engine.begin() as conn:
        _add_column(conn, "api_providers", "api_key_enc", "TEXT")
        _add_column(conn, "api_providers", "tanpa_api_key", "BOOLEAN DEFAULT 0")
        _add_column(conn, "batches", "soal_per_video", "INTEGER DEFAULT 1")
        _add_column(conn, "batches", "jumlah_video", "INTEGER DEFAULT 1")
        _add_column(conn, "questions", "nomor_video", "INTEGER DEFAULT 1")
        _add_column(conn, "questions", "urutan_dalam_video", "INTEGER DEFAULT 1")
        _add_column(conn, "videos", "nomor_video", "INTEGER DEFAULT 1")
        _add_column(conn, "questions", "topik", "VARCHAR(160) DEFAULT ''")
        _add_column(conn, "batches", "duplikat_dibuang", "INTEGER DEFAULT 0")
        _add_column(conn, "niches", "cta_audio_path", "VARCHAR(300) DEFAULT ''")
        # format eksperimen (retensi) — default lama supaya batch lama tidak berubah
        _add_column(conn, "niches", "jumlah_opsi", "INTEGER DEFAULT 5")
        _add_column(conn, "niches", "mode_pembahasan", "VARCHAR(20) DEFAULT 'penuh'")
        _add_column(conn, "niches", "detik_hitung", "INTEGER DEFAULT 0")
        _add_column(conn, "niches", "label_seri", "VARCHAR(60) DEFAULT ''")
        _add_column(conn, "niches", "nomor_seri_mulai", "INTEGER DEFAULT 1")
        _add_column(conn, "niches", "cta_komentar", "VARCHAR(160) DEFAULT ''")
        _add_column(conn, "niches", "akhir_skor", "BOOLEAN DEFAULT 0")
        _add_column(conn, "niches", "tanpa_intro", "BOOLEAN DEFAULT 0")
        _add_column(conn, "batches", "label_seri", "VARCHAR(60) DEFAULT ''")
        _add_column(conn, "batches", "nomor_seri", "INTEGER DEFAULT 0")
        _add_column(conn, "batches", "format_meta", "JSON DEFAULT '{}'")
        _add_column(conn, "video_packages", "pinned_comment", "TEXT DEFAULT ''")
        # background foto stok
        _add_column(conn, "niches", "background_brief", "TEXT DEFAULT ''")
        _add_column(conn, "niches", "background_mode", "VARCHAR(20) DEFAULT 'auto'")
        _add_column(conn, "batches", "background_plan", "JSON DEFAULT '{}'")
        _add_column(conn, "videos", "background_id", "INTEGER")
        _add_column(conn, "videos", "background_query", "VARCHAR(200) DEFAULT ''")
        _add_column(conn, "videos", "bg_candidates", "JSON DEFAULT '[]'")
        _add_column(conn, "videos", "bg_target_id", "INTEGER")
        _add_column(conn, "videos", "bg_status", "VARCHAR(20) DEFAULT ''")
        _add_column(conn, "videos", "bg_error", "TEXT DEFAULT ''")
        conn.execute(text(
            "CREATE UNIQUE INDEX IF NOT EXISTS ux_background_provider "
            "ON background_assets(provider, provider_id)"
        ))

    # backfill topik dari judul untuk soal lama
    from .models import Question
    db = SessionLocal()
    try:
        for q in db.query(Question).all():
            if not (q.topik or "").strip():
                q.topik = (q.judul or q.soal or "")[:160]
        db.commit()
    finally:
        db.close()

    _migrate_single_pembahasan()
    _migrate_single_job_per_batch()
    _migrate_video_paths()
    _migrate_format_eksperimen()
    _migrate_detik_eksperimen_4()
    _migrate_format_pendek_lainnya()
    _migrate_cta_sejarah_follow()
    _migrate_pin_kunci_jawaban()

    # Migrasi sekali: pindahkan key dari environment lama ke DB terenkripsi
    from .models import ApiProvider
    from .security import encrypt
    db = SessionLocal()
    try:
        changed = False
        for p in db.query(ApiProvider).all():
            legacy = (getattr(p, "secret_env", "") or "").strip()
            if legacy and not p.api_key_enc:
                old = os.environ.get(legacy, "").strip()
                # field lama sering diisi API key literal, bukan nama envvar
                if not old and not re.fullmatch(r"[A-Z][A-Z0-9_]*", legacy):
                    old = legacy
                if old:
                    p.api_key_enc = encrypt(old)
                    p.tanpa_api_key = False
                    changed = True
                p.secret_env = ""
            if not p.api_key_enc and not p.tanpa_api_key:
                p.tanpa_api_key = True
                changed = True
        if changed:
            db.commit()
    finally:
        db.close()


def init_db():
    from . import models  # noqa: F401  (daftarkan tabel)
    Base.metadata.create_all(engine)
    _migrate()
