"""Konfigurasi path untuk aplikasi web."""
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent
ROOT = APP_DIR.parent
DATA_DIR = APP_DIR / "data"
DB_PATH = DATA_DIR / "app.db"
STORAGE = ROOT / "storage"
LOGO_DIR = STORAGE / "logo"
AUDIO_DIR = STORAGE / "audio"
VIDEO_DIR = STORAGE / "video"
TMP_DIR = STORAGE / "tmp"
CACHE_DIR = STORAGE / "cache"
BACKGROUND_DIR = STORAGE / "backgrounds"

for _p in (DATA_DIR, LOGO_DIR, AUDIO_DIR, VIDEO_DIR, TMP_DIR, CACHE_DIR, BACKGROUND_DIR):
    _p.mkdir(parents=True, exist_ok=True)


def relpath(path: Path) -> str:
    try:
        return str(path.resolve().relative_to(ROOT)).replace("\\", "/")
    except ValueError:
        return str(path).replace("\\", "/")


def abspath(value: str) -> Path:
    p = Path(value)
    return p if p.is_absolute() else ROOT / p
