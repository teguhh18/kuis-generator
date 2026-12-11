"""Abstraksi provider + rantai fallback untuk LLM dan TTS."""
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Callable, List

import httpx
from sqlalchemy import select

from ..models import ApiProvider
from ..security import decrypt


class ProviderError(Exception):
    pass


class RateLimitError(ProviderError):
    """Limit kuota / 429 → cooldown lebih panjang."""


@dataclass
class TTSResult:
    audio: bytes
    sample_rate: int
    duration: float
    words: list = field(default_factory=list)
    words_source: str = "estimated"
    mime: str = "audio/wav"
    provider_name: str = ""


@dataclass
class LLMResult:
    text: str
    model: str = ""
    provider_name: str = ""


@dataclass
class ProviderConfig:
    """Config ringan untuk test sebelum data provider disimpan."""
    type: str
    name: str = ""
    base_url: str = ""
    model: str = ""
    voice: str = ""
    language_code: str = "id-ID"
    secret: str = ""
    tanpa_api_key: bool = False


def api_key(provider) -> str:
    """Kunci dari DB (terdekripsi) atau dari form test. Kosong = tanpa auth."""
    if isinstance(provider, ProviderConfig):
        return "" if provider.tanpa_api_key else provider.secret
    if getattr(provider, "tanpa_api_key", False):
        return ""
    return decrypt(getattr(provider, "api_key_enc", "") or "")


def mark_success(db, provider: ApiProvider):
    provider.last_error = ""
    provider.last_success_at = datetime.utcnow()
    provider.cooldown_until = None
    db.commit()


def mark_failure(db, provider: ApiProvider, err: Exception):
    provider.last_error = f"{type(err).__name__}: {err}"[:500]
    if isinstance(err, RateLimitError):
        seconds = 120
    elif isinstance(err, (httpx.TimeoutException, httpx.ConnectError, ConnectionError, OSError)):
        seconds = 15  # gangguan sementara: cepat pulih, jangan memblokir retry
    else:
        seconds = 30
    provider.cooldown_until = datetime.utcnow() + timedelta(seconds=seconds)
    db.commit()


def fallback_chain(db, kind: str) -> List[ApiProvider]:
    return list(db.execute(
        select(ApiProvider)
        .where(ApiProvider.kind == kind, ApiProvider.enabled.is_(True))
        .order_by(ApiProvider.priority.asc(), ApiProvider.id.asc())
    ).scalars().all())


def call_with_fallback(db, kind: str, call: Callable[[ApiProvider], object]):
    """
    Coba provider berdasarkan priority. Yang sedang cooldown dilewati.
    on failure: catat error + cooldown, lanjut ke provider berikutnya.
    """
    providers = fallback_chain(db, kind)
    if not providers:
        raise ProviderError(f"Tidak ada provider {kind.upper()} yang aktif. Tambahkan lewat menu API Provider.")

    errors = []
    now = datetime.utcnow()
    candidates = []
    for p in providers:
        if p.cooldown_until and p.cooldown_until > now:
            errors.append(f"{p.name}: cooldown")
        else:
            candidates.append(p)
    if not candidates:
        # Jangan berhenti hanya karena cooldown: kalau semua provider sedang cooldown,
        # tetap coba yang pertama (lebih baik from timeout 15 dtk daripada gagal instan).
        candidates = providers[:1]
        errors.append(f"{candidates[0].name}: cooldown diabaikan (tidak ada provider siap)")
    for p in candidates:
        try:
            result = call(p)
            mark_success(db, p)
            return result, p
        except Exception as e:  # noqa: BLE001 - setiap provider boleh gagal beda cara
            errors.append(f"{p.name}: {type(e).__name__}: {e}")
            mark_failure(db, p, e)
    raise ProviderError("Semua provider gagal → " + " | ".join(errors[:6]))


def classify_http_error(status: int, body: str = "") -> Exception:
    if status in (401, 403):
        return ProviderError(
            f"Endpoint menolak akses ({status}). Isi API key di menu API Provider, "
            f"atau matikan 'Require API key' pada 9Router/local server. {body[:160]}"
        )
    if status in (429, 402):
        return RateLimitError(f"Kuota habis / rate limit ({status}). {body[:160]}")
    if status >= 500:
        return ProviderError(f"Server error {status}. {body[:160]}")
    return ProviderError(f"HTTP {status}. {body[:240]}")
