"""Enkripsi API key lokal dengan Fernet (kunci disimpan di app/data/secret.key)."""
from cryptography.fernet import Fernet

from .config import DATA_DIR

KEY_PATH = DATA_DIR / "secret.key"


def _fernet() -> Fernet:
    if not KEY_PATH.exists():
        KEY_PATH.write_bytes(Fernet.generate_key())
    return Fernet(KEY_PATH.read_bytes())


def encrypt(value: str) -> str:
    if not value:
        return ""
    return _fernet().encrypt(value.strip().encode("utf-8")).decode("ascii")


def decrypt(token: str) -> str:
    if not token:
        return ""
    try:
        return _fernet().decrypt(token.encode("ascii")).decode("utf-8")
    except Exception:
        return ""


def mask(value: str) -> str:
    if not value:
        return ""
    if len(value) <= 4:
        return "••••"
    return "••••••" + value[-4:]
