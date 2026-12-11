"""Adapter penyedia foto stok: Pexels dan Pixabay.

Pexels dipakai lebih dulu (kualitas & orientasi portrait bagus), Pixabay menjadi
fallback otomatis lewat rantai provider. Keduanya hanya butuh API key gratis.
"""
from dataclasses import dataclass

import httpx

from .base import ProviderError, api_key, classify_http_error

TIMEOUT = httpx.Timeout(connect=10.0, read=30.0, write=15.0, pool=10.0)
PEXELS_URL = "https://api.pexels.com/v1/search"
PIXABAY_URL = "https://pixabay.com/api/"


@dataclass
class ImageHit:
    provider: str
    provider_id: str
    url: str
    page_url: str = ""
    author: str = ""
    width: int = 0
    height: int = 0
    alt: str = ""


def _key(provider) -> str:
    key = api_key(provider)
    if not key:
        raise ProviderError(
            f"API key {provider.type} belum diisi. Buka API Provider → Gambar — background."
        )
    return key


def pexels_search(provider, query: str, per_page: int = 15) -> list[ImageHit]:
    headers = {"Authorization": _key(provider)}
    params = {"query": query, "orientation": "portrait",
              "per_page": max(1, min(per_page, 80)), "page": 1}
    try:
        with httpx.Client(timeout=TIMEOUT) as client:
            r = client.get(PEXELS_URL, headers=headers, params=params)
    except (httpx.TimeoutException, httpx.ConnectError) as e:
        raise ProviderError(f"Pexels tidak merespons ({type(e).__name__})") from e
    if r.status_code != 200:
        raise classify_http_error(r.status_code, r.text)
    data = r.json() if r.content else {}
    out: list[ImageHit] = []
    for photo in data.get("photos") or []:
        src = photo.get("src") or {}
        # Utamakan ukuran menengah: cukup besar untuk 1080x1920, tapi jauh lebih
        # ringan dari `original` (bisa puluhan MB dan sering kena timeout).
        url = (src.get("large2x") or src.get("large") or src.get("portrait")
               or src.get("original"))
        if not url:
            continue
        out.append(ImageHit(
            provider="pexels",
            provider_id=str(photo.get("id") or ""),
            url=url,
            page_url=str(photo.get("url") or ""),
            author=str(photo.get("photographer") or ""),
            width=int(photo.get("width") or 0),
            height=int(photo.get("height") or 0),
            alt=str(photo.get("alt") or ""),
        ))
    return [h for h in out if h.provider_id and h.url]


def pixabay_search(provider, query: str, per_page: int = 15) -> list[ImageHit]:
    params = {
        "key": _key(provider), "q": query, "image_type": "photo",
        "orientation": "vertical", "safesearch": "true",
        "per_page": max(3, min(per_page, 200)), "page": 1,
    }
    try:
        with httpx.Client(timeout=TIMEOUT) as client:
            r = client.get(PIXABAY_URL, params=params)
    except (httpx.TimeoutException, httpx.ConnectError) as e:
        raise ProviderError(f"Pixabay tidak merespons ({type(e).__name__})") from e
    if r.status_code != 200:
        raise classify_http_error(r.status_code, r.text)
    data = r.json() if r.content else {}
    out: list[ImageHit] = []
    for hit in data.get("hits") or []:
        url = (hit.get("largeImageURL") or hit.get("fullHDURL")
               or hit.get("webformatURL"))
        if not url:
            continue
        out.append(ImageHit(
            provider="pixabay",
            provider_id=str(hit.get("id") or ""),
            url=url,
            page_url=str(hit.get("pageURL") or ""),
            author=str(hit.get("user") or ""),
            width=int(hit.get("imageWidth") or 0),
            height=int(hit.get("imageHeight") or 0),
            alt=str(hit.get("tags") or ""),
        ))
    return [h for h in out if h.provider_id and h.url]


def search(provider, query: str, per_page: int = 15) -> list[ImageHit]:
    kind = (provider.type or "").strip().lower()
    if kind == "pexels":
        return pexels_search(provider, query, per_page)
    if kind == "pixabay":
        return pixabay_search(provider, query, per_page)
    raise ProviderError(f"Tipe provider gambar '{provider.type}' belum didukung")


def test_connection(provider) -> str:
    hits = search(provider, "indonesia heritage", per_page=3)
    if not hits:
        return "OK, tetapi pencarian uji tidak mengembalikan foto. Coba kata kunci lain."
    contoh = hits[0].alt or hits[0].provider_id
    return f"OK. {len(hits)} foto uji ditemukan (contoh: {contoh[:48]!r})."
