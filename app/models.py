"""Model database SQLite."""
from datetime import datetime, timezone

from sqlalchemy import Boolean, Column, DateTime, ForeignKey, Integer, JSON, String, Text
from sqlalchemy.orm import relationship

from .db import Base


def now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


class Niche(Base):
    __tablename__ = "niches"
    id = Column(Integer, primary_key=True)
    name = Column(String(120), nullable=False)
    slug = Column(String(120), unique=True, nullable=False, index=True)
    badge = Column(String(120), default="")
    tagline = Column(JSON, default=list)          # [["1","VIDEO"],["1","SOAL SKD"]]
    judul_soal = Column(String(80), default="Latihan Soal")
    judul_bahas = Column(String(80), default="Pembahasan")
    komentar = Column(String(160), default="Tulis jawabanmu di komentar!")
    cta = Column(String(160), default="Ikuti akun kami untuk soal berikutnya")
    warna = Column(JSON, default=dict)
    logo_path = Column(String(300), default="assets/logo.png")
    intro_audio_path = Column(String(300), default="")
    cta_audio_path = Column(String(300), default="")  # voice CTA reusable per niche
    system_prompt = Column(Text, default="")
    audiens = Column(String(200), default="")
    platform = Column(String(40), default="facebook_reels")
    waktu_berpikir = Column(Integer, default=7)

    # Format eksperimen per niche. Default = format lama supaya batch lama tidak berubah.
    jumlah_opsi = Column(Integer, default=5)                 # 3 | 4 | 5
    mode_pembahasan = Column(String(20), default="penuh")    # none | fakta | penuh
    detik_hitung = Column(Integer, default=0)                # 0 = pakai waktu_berpikir
    label_seri = Column(String(60), default="")              # mis. "KUIS SEJARAH"
    nomor_seri_mulai = Column(Integer, default=1)
    cta_komentar = Column(String(160), default="")
    akhir_skor = Column(Boolean, default=False)              # kartu skor di akhir video
    tanpa_intro = Column(Boolean, default=False)             # True = langsung soal, tanpa intro & cover

    # Background foto stok. "brief" hanya arahan tema; query pencarian tetap
    # divariasikan LLM per video supaya hasil tidak itu-itu saja.
    background_brief = Column(Text, default="")
    background_mode = Column(String(20), default="auto")     # auto | warna

    aktif = Column(Boolean, default=True)
    created_at = Column(DateTime, default=now)

    batches = relationship("Batch", back_populates="niche", cascade="all, delete-orphan")
    videos = relationship("Video", back_populates="niche", cascade="all, delete-orphan")


class Batch(Base):
    __tablename__ = "batches"
    id = Column(Integer, primary_key=True)
    niche_id = Column(Integer, ForeignKey("niches.id", ondelete="CASCADE"), nullable=False)
    target = Column(Integer, default=5)          # total soal (kompatibilitas lama)
    soal_per_video = Column(Integer, default=1)
    jumlah_video = Column(Integer, default=1)
    duplikat_dibuang = Column(Integer, default=0)
    catatan = Column(Text, default="")
    status = Column(String(30), default="draft")  # draft|review|approved|processing|done|error

    # Snapshot format saat batch dibuat: batch lama tetap dirender dengan format lamanya.
    label_seri = Column(String(60), default="")
    nomor_seri = Column(Integer, default=0)
    format_meta = Column(JSON, default=dict)
    # Rencana query background per video, dibuat sekali saat produksi pertama
    # supaya hasil stabil kalau batch diproduksi ulang.
    background_plan = Column(JSON, default=dict)

    created_at = Column(DateTime, default=now)

    niche = relationship("Niche", back_populates="batches")
    questions = relationship("Question", back_populates="batch", cascade="all, delete-orphan",
                             order_by="Question.urutan")
    job = relationship("Job", back_populates="batch", uselist=False,
                       cascade="all, delete-orphan")


class Question(Base):
    __tablename__ = "questions"
    id = Column(Integer, primary_key=True)
    niche_id = Column(Integer, ForeignKey("niches.id", ondelete="CASCADE"), nullable=False)
    batch_id = Column(Integer, ForeignKey("batches.id", ondelete="CASCADE"), nullable=True)
    urutan = Column(Integer, default=1)              # urutan global dalam batch
    nomor_video = Column(Integer, default=1)         # video ke-berapa (1..jumlah_video)
    urutan_dalam_video = Column(Integer, default=1)  # soal ke-berapa di dalam video
    judul = Column(String(160), default="")
    topik = Column(String(160), default="")            # normalisasi topik untuk dedup
    soal = Column(Text, nullable=False)
    opsi = Column(JSON, default=dict)     # {"A": "...", "B": "..."}
    jawaban = Column(String(1), default="A")
    langkah = Column(JSON, default=list)  # [satu teks pembahasan]
    tips = Column(Text, default="")
    status = Column(String(20), default="draft")  # draft|approved

    batch = relationship("Batch", back_populates="questions")

    def to_render_dict(self):
        letters = [k for k in "ABCDE" if self.opsi and self.opsi.get(k)]
        opts = [(k, self.opsi[k]) for k in letters]
        ans = letters.index(self.jawaban) if self.jawaban in letters else 0
        return {
            "nomor": str(self.urutan_dalam_video or self.urutan),
            "judul": self.judul or "",
            "soal": self.soal,
            "opts": opts,
            "ans": ans,
            "steps": self.langkah or [],
            "tip": self.tips or "",
        }


class ApiProvider(Base):
    __tablename__ = "api_providers"
    id = Column(Integer, primary_key=True)
    kind = Column(String(10), nullable=False)     # llm | tts | image
    type = Column(String(24), nullable=False)     # 9router | voxcpm | gemini_tts | google_tts | pexels | pixabay
    name = Column(String(120), nullable=False)
    base_url = Column(String(300), default="")
    model = Column(String(160), default="")
    voice = Column(String(120), default="")
    language_code = Column(String(20), default="id-ID")
    secret_env = Column(String(80), default="")   # legacy, dipakai sekali saat migrasi
    api_key_enc = Column(Text, default="")        # API key terenkripsi
    tanpa_api_key = Column(Boolean, default=False)  # centang = hanya pakai endpoint
    priority = Column(Integer, default=100)
    enabled = Column(Boolean, default=True)
    cooldown_until = Column(DateTime, nullable=True)
    last_error = Column(Text, default="")
    last_success_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, default=now)


class Job(Base):
    __tablename__ = "jobs"
    id = Column(Integer, primary_key=True)
    batch_id = Column(Integer, ForeignKey("batches.id", ondelete="CASCADE"),
                      nullable=False, unique=True)
    kind = Column(String(30), default="render")
    status = Column(String(20), default="queued")  # queued|running|done|error
    progress = Column(Integer, default=0)
    step = Column(String(120), default="")
    error = Column(Text, default="")
    created_at = Column(DateTime, default=now)
    updated_at = Column(DateTime, default=now, onupdate=now)

    batch = relationship("Batch", back_populates="job")
    videos = relationship("Video", back_populates="job", cascade="all, delete-orphan")


class BackgroundAsset(Base):
    """Satu foto stok yang sudah diunduh dan dipakai sebagai background video."""
    __tablename__ = "background_assets"
    id = Column(Integer, primary_key=True)
    provider = Column(String(24), nullable=False)      # pexels | pixabay
    provider_id = Column(String(80), nullable=False)
    query = Column(String(200), default="")
    page_url = Column(String(500), default="")
    author = Column(String(160), default="")
    file_path = Column(String(400), nullable=False)
    width = Column(Integer, default=0)
    height = Column(Integer, default=0)
    created_at = Column(DateTime, default=now)
    last_used_at = Column(DateTime, nullable=True)


class Video(Base):
    __tablename__ = "videos"
    id = Column(Integer, primary_key=True)
    job_id = Column(Integer, ForeignKey("jobs.id", ondelete="SET NULL"), nullable=True)
    niche_id = Column(Integer, ForeignKey("niches.id", ondelete="CASCADE"), nullable=False)
    question_id = Column(Integer, ForeignKey("questions.id", ondelete="SET NULL"), nullable=True)
    filename = Column(String(240), nullable=False)
    path = Column(String(400), nullable=False)
    nomor_video = Column(Integer, default=1)
    duration = Column(Integer, default=0)
    size = Column(Integer, default=0)
    created_at = Column(DateTime, default=now)

    # Background yang sedang dipakai, kandidat untuk "Ganti background", dan
    # status render ulang. Video lama tanpa background tetap memakai gradien.
    background_id = Column(Integer, ForeignKey("background_assets.id", ondelete="SET NULL"),
                           nullable=True)
    background_query = Column(String(200), default="")
    bg_candidates = Column(JSON, default=list)
    bg_target_id = Column(Integer, ForeignKey("background_assets.id", ondelete="SET NULL"),
                          nullable=True)
    bg_status = Column(String(20), default="")   # ""|queued|running|done|error
    bg_error = Column(Text, default="")

    niche = relationship("Niche", back_populates="videos")
    job = relationship("Job", back_populates="videos")
    background = relationship("BackgroundAsset", foreign_keys=[background_id])
    bg_target = relationship("BackgroundAsset", foreign_keys=[bg_target_id])
    package = relationship("VideoPackage", back_populates="video", uselist=False,
                           cascade="all, delete-orphan")


class VideoPackage(Base):
    __tablename__ = "video_packages"
    id = Column(Integer, primary_key=True)
    video_id = Column(Integer, ForeignKey("videos.id", ondelete="CASCADE"),
                      nullable=False, unique=True)
    niche_id = Column(Integer, ForeignKey("niches.id", ondelete="CASCADE"), nullable=False)
    judul = Column(String(200), default="")
    caption = Column(Text, default="")
    hashtags = Column(JSON, default=list)
    keywords = Column(JSON, default=list)
    pinned_comment = Column(Text, default="")
    thumbnail_path = Column(String(400), default="")
    thumbnail_text = Column(String(120), default="")
    cover_frame_sec = Column(Integer, default=0)  # disimpan dalam milidetik (300 = 0,3 dtk)
    created_at = Column(DateTime, default=now)

    video = relationship("Video", back_populates="package")
