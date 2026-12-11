"""Adapter LLM: 9Router (OpenAI-compatible chat completions)."""
import time

import httpx

from .base import LLMResult, ProviderError, api_key, classify_http_error

# Generasi sejumlah soal bisa lama; chunk permintaan dibatasi 10 soal di service.
READ_TIMEOUT = 180.0
CHAT_TIMEOUT = httpx.Timeout(connect=10.0, read=READ_TIMEOUT, write=30.0, pool=10.0)
TEST_TIMEOUT = httpx.Timeout(connect=10.0, read=45.0, write=15.0, pool=10.0)


def _url(provider, suffix: str) -> str:
    base = (provider.base_url or "http://localhost:20128/v1").rstrip("/")
    return base if base.endswith(suffix) else base + "/" + suffix


def _headers(provider) -> dict:
    headers = {"Content-Type": "application/json"}
    key = api_key(provider)
    if key:
        headers["Authorization"] = "Bearer " + key
    return headers


def _model(provider) -> str:
    return provider.model or "auto"


def _text_from(data: dict) -> str:
    try:
        text = data["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError) as e:
        raise RuntimeError(f"Format respons LLM tidak dikenal: {str(data)[:300]}") from e
    if isinstance(text, list):  # sebagian model mengembalikan list of parts
        text = "".join(str(x.get("text", "")) if isinstance(x, dict) else str(x) for x in text)
    return str(text)


def generate_questions_text(provider, system_prompt: str, user_prompt: str,
                            timeout: float = READ_TIMEOUT) -> LLMResult:
    model = _model(provider)
    payload = {
        "model": model,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
        "temperature": 0.8,
        "stream": False,
    }
    try:
        with httpx.Client(timeout=httpx.Timeout(connect=10.0, read=timeout,
                                                write=30.0, pool=10.0)) as client:
            r = client.post(_url(provider, "chat/completions"),
                            headers=_headers(provider), json=payload)
    except (httpx.TimeoutException, httpx.ConnectError) as e:
        raise ProviderError(
            f"9Router tidak merespons untuk model '{model}' dalam {int(timeout)} dtk "
            f"({type(e).__name__}). Coba model lain di menu API Provider."
        ) from e
    if r.status_code != 200:
        raise classify_http_error(r.status_code, r.text)
    return LLMResult(text=_text_from(r.json()), model=model, provider_name=provider.name)


def test_connection(provider) -> str:
    """Uji chat completion nyata, bukan cuma daftar model (yang bisa tetap 200 saat chat mati)."""
    model = _model(provider)
    payload = {
        "model": model,
        "messages": [{"role": "user", "content": "Balas hanya: OK"}],
        "temperature": 0.2,
        "max_tokens": 16,
        "stream": False,
    }
    started = time.monotonic()
    try:
        with httpx.Client(timeout=TEST_TIMEOUT) as client:
            r = client.post(_url(provider, "chat/completions"),
                            headers=_headers(provider), json=payload)
    except (httpx.TimeoutException, httpx.ConnectError) as e:
        raise ProviderError(
            f"Chat tidak merespons untuk model '{model}' dalam 45 dtk ({type(e).__name__}). "
            "Model ini mungkin sedang bermasalah; coba combo lain."
        ) from e
    if r.status_code != 200:
        raise classify_http_error(r.status_code, r.text)
    contoh = " ".join(_text_from(r.json()).split())[:24] or "-"
    return (f"OK. Chat model '{model}' merespons {time.monotonic() - started:.1f} dtk "
            f"(contoh: {contoh!r}).")
