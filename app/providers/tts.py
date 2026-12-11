"""Adapter TTS: VoxCPM2 (Colab), Gemini TTS, Google Cloud TTS."""
import base64
import io
import wave

import httpx

from .base import TTSResult, api_key, classify_http_error


def _wav_info(data: bytes):
    try:
        with wave.open(io.BytesIO(data), "rb") as w:
            sr = w.getframerate()
            n = w.getnframes()
            return sr, (n / sr if sr else 0.0)
    except Exception:
        return 24000, 0.0


def _wrap_pcm(data: bytes, sr: int = 24000) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(sr)
        w.writeframes(data)
    return buf.getvalue()


# --------------------------------------------------------------- VoxCPM2
def voxcpm_synthesize(provider, text: str, voice: str = "", speed: float = 1.0) -> TTSResult:
    base = (provider.base_url or "").rstrip("/")
    if not base:
        raise RuntimeError("base_url belum diisi (URL Cloudflare Tunnel VoxCPM2)")
    url = base + "/tts"
    headers = {"Content-Type": "application/json"}
    key = api_key(provider)
    if key:
        headers["X-API-Key"] = key
    with httpx.Client(timeout=300) as client:
        r = client.post(url, params={"format": "json"}, headers=headers,
                        json={"text": text, "voice": voice or None, "speed": speed})
    if r.status_code != 200:
        raise classify_http_error(r.status_code, r.text)
    d = r.json()
    audio = base64.b64decode(d.get("audioB64", ""))
    if not audio:
        raise RuntimeError("Respons VoxCPM tidak mengandung audioB64")
    sr = int(d.get("sampleRate") or 48000)
    dur = float(d.get("durationSec") or 0) or _wav_info(audio)[1]
    return TTSResult(audio=audio, sample_rate=sr, duration=dur,
                     words=d.get("words") or [], words_source=d.get("wordsSource") or "estimated",
                     mime="audio/wav", provider_name=provider.name)


def voxcpm_test(provider) -> str:
    base = (provider.base_url or "").rstrip("/")
    if not base:
        raise RuntimeError("base_url belum diisi")
    headers = {}
    key = api_key(provider)
    if key:
        headers["X-API-Key"] = key
    with httpx.Client(timeout=25) as client:
        r = client.get(base + "/health", headers=headers)
    if r.status_code != 200:
        raise classify_http_error(r.status_code, r.text)
    d = r.json()
    return f"OK. engine={d.get('engine', '?')}, voices={len(d.get('voices') or [])}"


# --------------------------------------------------------------- Gemini
def gemini_synthesize(provider, text: str, voice: str = "", speed: float = 1.0) -> TTSResult:
    key = api_key(provider)
    if not key:
        raise RuntimeError("API key Gemini kosong. Isi field API key di menu API Provider.")
    model = provider.model or "gemini-3.8-flash-tts"
    v = voice or "Kore"
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
    payload = {
        "contents": [{"role": "user", "parts": [{"text": text}]}],
        "generationConfig": {
            "responseModalities": ["AUDIO"],
            "speechConfig": {
                "voiceConfig": {"voice": v},
                "languageCode": provider.language_code or "id-ID",
            },
        },
    }
    with httpx.Client(timeout=180) as client:
        r = client.post(url, headers={"x-goog-api-key": key, "Content-Type": "application/json"}, json=payload)
    if r.status_code != 200:
        raise classify_http_error(r.status_code, r.text)
    data = r.json()
    audio = None
    mime = "audio/wav"
    for cand in data.get("candidates") or []:
        for part in (cand.get("content") or {}).get("parts") or []:
            inline = part.get("inlineData") or part.get("inline_data")
            if inline and inline.get("data"):
                audio = base64.b64decode(inline["data"])
                mime = inline.get("mimeType") or inline.get("mime_type") or mime
                break
        if audio:
            break
    if not audio:
        raise RuntimeError("Respons Gemini tidak mengandung audio: " + str(data)[:300])
    if "wav" not in mime.lower() and "x-wav" not in mime.lower():
        audio = _wrap_pcm(audio, 24000)
    sr, dur = _wav_info(audio)
    return TTSResult(audio=audio, sample_rate=sr or 24000, duration=dur,
                     words_source="estimated", mime="audio/wav", provider_name=provider.name)


def gemini_test(provider) -> str:
    res = gemini_synthesize(provider, "Halo, ini tes koneksi.", voice=provider.voice)
    return f"OK. model={provider.model or 'gemini-3.8-flash-tts'}, audio {int(res.duration * 1000)} ms"


# --------------------------------------------------------------- Google Cloud
def google_synthesize(provider, text: str, voice: str = "", speed: float = 1.0) -> TTSResult:
    key = api_key(provider)
    if not key:
        raise RuntimeError("API key Google Cloud kosong. Isi field API key di menu API Provider.")
    url = "https://texttospeech.googleapis.com/v1/text:synthesize"
    payload = {
        "input": {"text": text},
        "voice": {
            "languageCode": provider.language_code or "id-ID",
            "name": voice or provider.voice or "id-ID-Chirp3-HD-Kore",
        },
        "audioConfig": {"audioEncoding": "LINEAR16", "speakingRate": speed},
    }
    with httpx.Client(timeout=120) as client:
        r = client.post(url, params={"key": key}, json=payload)
    if r.status_code != 200:
        raise classify_http_error(r.status_code, r.text)
    d = r.json()
    audio = base64.b64decode(d.get("audioContent", ""))
    if not audio:
        raise RuntimeError("Respons Google TTS tidak mengandung audioContent")
    sr, dur = _wav_info(audio)
    return TTSResult(audio=audio, sample_rate=sr or 24000, duration=dur,
                     words_source="estimated", mime="audio/wav", provider_name=provider.name)


def google_test(provider) -> str:
    key = api_key(provider)
    if not key:
        raise RuntimeError("API key Google Cloud kosong")
    with httpx.Client(timeout=25) as client:
        r = client.get("https://texttospeech.googleapis.com/v1/voices", params={"key": key, "languageCode": "id-ID"})
    if r.status_code != 200:
        raise classify_http_error(r.status_code, r.text)
    voices = [v.get("name") for v in (r.json().get("voices") or [])[:6]]
    return "OK. Voice id-ID: " + ", ".join(voices)


ADAPTERS = {
    "voxcpm": (voxcpm_synthesize, voxcpm_test),
    "gemini_tts": (gemini_synthesize, gemini_test),
    "google_tts": (google_synthesize, google_test),
}
