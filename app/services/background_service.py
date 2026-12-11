"""Background foto stok: rencana query oleh LLM, pencarian, unduh, dan pemilihan.

Alur:
1. LLM menyusun 2-3 query visual berbeda untuk tiap video dalam batch.
2. Query dicari ke Pexels, fallback Pixabay.
3. Foto difilter (portrait, tanpa teks/poster/logo) lalu diunduh ke
   storage/backgrounds/<provider>/.
4. Dalam satu batch tidak boleh ada background yang sama; aset yang belum pernah
   dipakai diprioritaskan, reuse lintas batch hanya kalau stok habis.
"""
import io
import json
import re
from datetime import datetime

import httpx
from PIL import Image
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..config import BACKGROUND_DIR, ROOT, relpath
from ..models import BackgroundAsset, Batch, Job, Niche, Question, Video, now
from ..providers import image as image_provider
from ..providers.base import (ProviderError, call_with_fallback, fallback_chain,
                              mark_failure, mark_success)
from ..providers.llm import generate_questions_text
from . import theme_service

MAX_DOWNLOAD = 30 * 1024 * 1024
BAD_WORDS = (
    "text", "quote", "typography", "lettering", "font", "logo", "poster",
    "screenshot", "banner", "template", "mockup", "watermark", "signboard",
    "newspaper", "document", "manuscript", "certificate",
)

PLAN_SYSTEM = """Kamu adalah art director untuk video kuis vertikal Facebook Reels.
Tugasmu menyusun rencana background FOTO STOK untuk tiap video dalam satu batch.

Aturan:
- Setiap video mendapat 2-3 query pencarian berbeda konsep visual.
- Query WAJIB bahasa Inggris, 2-5 kata, konkret dan mudah ditemukan di Pexels/Pixabay.
- Antar-video dalam batch WAJIB berbeda; jangan mengulang query atau variasi dekatnya.
- Fokus pada suasana/objek/lokasi yang relevan dengan topik soal, bukan wajah close-up.
- Setiap video punya SATU tema (kuliner, musik, tempat, tokoh, peristiwa, budaya).
  Query WAJIB menampilkan objek tema itu:
  kuliner = makanan/pasar makanan, musik = alat musik/pentas,
  tempat = lokasi/bangunan, tokoh = arsip/suasana tokoh,
  peristiwa = arsip/sejarah, budaya = kain/tari/tradisi.
- DILARANG memakai candi, bangunan kolonial, atau batik untuk video bertema kuliner/musik.
- DILARANG query yang cenderung menghasilkan teks, poster, screenshot, logo, template,
  dokumen, atau gambar orang menatap kamera.
- Utamakan foto portrait dengan ruang kosong di tengah (untuk teks soal).

Kembalikan HANYA JSON:
{"videos": {"1": ["query satu", "query dua"], "2": ["query tiga", "query empat"]}}
"""

CANDIDATE_SYSTEM = """Kamu adalah art director video kuis vertikal.
Buat 3 query foto stok BARU untuk satu video, berbeda dari background yang sudah dipakai.
Query bahasa Inggris, 2-5 kata, konkret, relevan dengan topik soal, dan bukan close-up wajah.
Ikuti tema video: kuliner = makanan, musik = alat musik, tempat = lokasi,
tokoh = arsip/suasana, peristiwa = arsip/sejarah, budaya = kain/tari/tradisi.
Hindari gambar yang mengandung teks, poster, screenshot, logo, atau dokumen.

Kembalikan HANYA JSON:
{"queries": ["query satu", "query dua", "query tiga"]}
"""

FALLBACK_QUERIES = {
    "sejarah-indonesia": [
        "vintage jakarta archive", "old indonesian newspaper", "colonial building indonesia",
        "heritage museum interior", "traditional market indonesia", "old street photography",
        "indonesian cultural festival", "historic temple indonesia",
        "antique books library", "warm heritage architecture",
    ],
    "dapur-rumah-tangga": [
        "cozy kitchen ingredients", "rustic kitchen counter", "laundryroom sunlight",
        "clean home interior", "spice jars kitchen", "warm cooking scene",
        "folded towels shelf", "fresh vegetables market", "soap bubbles close up",
        "wooden kitchen table",
    ],
    "keuangan-hemat": [
        "budget planning money desk", "coins jar savings", "calculator notebook budget",
        "grocery receipt table", "wallet cash indonesia", "family budget planning",
        "piggy bank savings", "shopping list notebook", "smartphone payment security",
        "market price vegetables",
    ],
}
GENERIC_QUERIES = [
    "indonesian daily life", "warm ambient background", "calm neutral texture",
    "soft morning light", "minimal desk workspace", "quiet street indonesia",
]


def _extract_json(text: str) -> dict:
    text = (text or "").strip()
    text = re.sub(r"^```(?:json)?\s*", "", text, flags=re.I)
    text = re.sub(r"\s*```$", "", text)
    start = text.find("{")
    end = text.rfind("}")
    if start < 0 or end < start:
        raise ValueError("LLM tidak mengembalikan JSON")
    return json.loads(text[start:end + 1])


def _clean_query(value) -> str:
    q = re.sub(r"\s+", " ", str(value or "")).strip().strip('"\'')
    q = re.sub(r"[^A-Za-z0-9 &'+-]", " ", q)
    q = re.sub(r"\s+", " ", q).strip()
    return " ".join(q.split()[:6])[:80]


def _niche_defaults(niche: Niche) -> list[str]:
    slug = (niche.slug or "").strip().lower()
    queries = list(FALLBACK_QUERIES.get(slug) or [])
    brief = (niche.background_brief or "").strip()
    for part in re.split(r"[,;\n]+", brief):
        q = _clean_query(part)
        if q and q.lower() not in {x.lower() for x in queries}:
            queries.append(q)
    return queries or list(GENERIC_QUERIES)


def _theme_for(questions: list[Question], batch: Batch | None = None) -> str:
    """Tema video kalau batch memakai label dinamis; selain itu string kosong."""
    if batch is None:
        return ""
    fmt = batch.format_meta or {}
    if not fmt.get("theme_per_video"):
        return ""
    niche = getattr(batch, "niche", None)
    fallback = theme_service.default_theme(getattr(niche, "slug", "") if niche else "")
    return theme_service.detect_theme(questions, fallback)


def _guard_queries(queries: list[str], theme: str,
                   questions: list[Question] | None = None) -> list[str]:
    """Pastikan minimal satu query benar-benar relevan dengan tema video."""
    if not theme or not queries:
        return queries
    if any(theme_service.matches_theme(q, theme) for q in queries):
        # Taruh query yang cocok di depan supaya dipilih lebih dulu.
        cocok = [q for q in queries if theme_service.matches_theme(q, theme)]
        lain = [q for q in queries if not theme_service.matches_theme(q, theme)]
        return (cocok + lain)[:3]
    cadangan = theme_service.fallback_queries(theme, questions, 3)
    out: list[str] = []
    seen: set[str] = set()
    for q in cadangan + queries:
        key = q.lower()
        if key not in seen:
            out.append(q)
            seen.add(key)
    return out[:3]


def _fallback_plan(niche: Niche, video_indexes: list[int],
                   batch: Batch | None = None,
                   by_video: dict[int, list[Question]] | None = None) -> dict:
    pool = _niche_defaults(niche)
    videos = {}
    for pos, vidx in enumerate(sorted(video_indexes)):
        questions = (by_video or {}).get(vidx) or []
        theme = _theme_for(questions, batch)
        if theme:
            picks = theme_service.fallback_queries(theme, questions, 3)
        else:
            start = (pos * 3) % len(pool)
            picks = [pool[(start + k) % len(pool)] for k in range(3)]
        videos[str(vidx)] = picks
    return {"videos": videos}


def _video_topics(questions: list[Question], limit: int = 4) -> str:
    rows = []
    for q in questions[:limit]:
        topic = (q.topik or q.judul or q.soal or "").strip()
        if topic:
            rows.append("- " + topic[:110])
    return "\n".join(rows) or "-"


def build_plan(db: Session, batch: Batch, niche: Niche,
               video_indexes: list[int]) -> dict:
    """Rencana query per video; disimpan di batch supaya stabil saat produksi ulang."""
    plan = dict(batch.background_plan or {})
    videos = dict(plan.get("videos") or {})
    by_video: dict[int, list[Question]] = {}
    for q in batch.questions:
        by_video.setdefault(q.nomor_video or 1, []).append(q)
    need = [v for v in video_indexes if not videos.get(str(v))]
    if need:
        daftar = []
        for vidx in video_indexes:
            questions = by_video.get(vidx, [])
            theme = _theme_for(questions, batch)
            tema = f"\nTema video: {theme}" if theme else ""
            daftar.append(f"Video {vidx}:{tema}\n{_video_topics(questions)}")
        used = sorted({str(q) for qs in videos.values() for q in (qs or [])})
        user = f"""Niche: {niche.name}
Arahan tema dari pemilik akun: {(niche.background_brief or '-').strip() or '-'}
Jumlah video: {len(video_indexes)}

Topik tiap video:
{chr(10).join(daftar)}

Query yang sudah pernah dipakai (hindari mengulang):
{chr(10).join('- ' + q for q in used) or '-'}
"""
        try:
            result, _ = call_with_fallback(
                db, "llm",
                lambda p: generate_questions_text(p, PLAN_SYSTEM, user, timeout=45))
            data = _extract_json(result.text)
            raw_videos = data.get("videos") or {}
            fallback = _fallback_plan(niche, video_indexes, batch, by_video).get("videos") or {}
            for vidx in video_indexes:
                key = str(vidx)
                queries = []
                for item in (raw_videos.get(key) or raw_videos.get(vidx) or []):
                    q = _clean_query(item)
                    if q and q.lower() not in {x.lower() for x in queries}:
                        queries.append(q)
                if len(queries) < 2:
                    queries = list(fallback.get(key) or [])
                theme = _theme_for(by_video.get(vidx, []), batch)
                queries = _guard_queries(queries, theme, by_video.get(vidx, []))
                videos[key] = queries[:3]
            # Pastikan tidak ada query identik antar video DAN tiap video tetap
            # punya minimal 2 query cadangan setelah dedupe.
            seen = set()
            for vidx in video_indexes:
                key = str(vidx)
                uniq = []
                for q in videos.get(key, []):
                    if q.lower() in seen:
                        continue
                    uniq.append(q)
                    seen.add(q.lower())
                if len(uniq) < 2:
                    theme = _theme_for(by_video.get(vidx, []), batch)
                    cadangan = list(fallback.get(key) or [])
                    if theme:
                        cadangan += theme_service.fallback_queries(
                            theme, by_video.get(vidx, []), 3)
                    cadangan += _niche_defaults(niche)
                    for q in cadangan:
                        if q.lower() in seen:
                            continue
                        uniq.append(q)
                        seen.add(q.lower())
                        if len(uniq) >= 2:
                            break
                theme = _theme_for(by_video.get(vidx, []), batch)
                videos[key] = _guard_queries(uniq, theme, by_video.get(vidx, []))[:3]
        except Exception:  # noqa: BLE001 - LLM gagal tidak boleh menghentikan produksi
            videos.update(_fallback_plan(niche, need, batch, by_video).get("videos") or {})
        plan["videos"] = videos
        plan["created_at"] = datetime.utcnow().isoformat(timespec="seconds")
        batch.background_plan = plan
        db.commit()
    # lengkapi video yang belum ada
    videos = dict((batch.background_plan or {}).get("videos") or {})
    missing = [v for v in video_indexes if not videos.get(str(v))]
    if missing:
        videos.update(_fallback_plan(niche, missing, batch, by_video).get("videos") or {})
        batch.background_plan = dict(batch.background_plan or {}, videos=videos)
        db.commit()
    return videos


def _search(db: Session, query: str, per_page: int = 15):
    """Cari ke provider gambar sesuai prioritas; lanjut provider lain kalau kosong."""
    providers = fallback_chain(db, "image")
    if not providers:
        raise ProviderError(
            "Belum ada provider Gambar aktif. Buka API Provider → Gambar — background.")
    now_ts = datetime.utcnow()
    errors = []
    responded = False
    for p in providers:
        if p.cooldown_until and p.cooldown_until > now_ts:
            errors.append(f"{p.name}: cooldown")
            continue
        try:
            hits = image_provider.search(p, query, per_page=per_page)
        except Exception as e:  # noqa: BLE001 - coba provider berikutnya
            errors.append(f"{p.name}: {type(e).__name__}: {e}")
            mark_failure(db, p, e)
            continue
        responded = True
        if hits:
            mark_success(db, p)
            return hits
        errors.append(f"{p.name}: 0 hasil")
    if not responded:
        # Semua provider error (key salah/limit) → jangan coba 10 query lagi.
        raise ProviderError("Semua provider gambar gagal: " + " | ".join(errors[:3]))
    print("[background] pencarian kosong:", " | ".join(errors[:4]))
    return []


def _bad(hit) -> bool:
    alt = (hit.alt or "").lower()
    if any(word in alt for word in BAD_WORDS):
        return True
    if hit.width and hit.height and hit.height < hit.width * 0.95:
        return True  # bukan portrait
    if hit.height and hit.height < 900:
        return True
    return False


def _score(hit, query: str) -> float:
    score = 0.0
    if hit.width and hit.height:
        ratio = hit.height / max(hit.width, 1)
        score += 2.0 if ratio >= 1.25 else (1.0 if ratio >= 1.0 else 0.0)
        if hit.width >= 1200:
            score += 1.0
    alt = (hit.alt or "").lower()
    for token in query.lower().split():
        if len(token) > 3 and token in alt:
            score += 1.5
    if hit.provider == "pexels":
        score += 0.25
    return score


def _download(db: Session, hit, query: str) -> BackgroundAsset | None:
    folder = BACKGROUND_DIR / (hit.provider or "other")
    folder.mkdir(parents=True, exist_ok=True)
    safe_id = re.sub(r"[^A-Za-z0-9._-]+", "_", hit.provider_id)[:80]
    dest = folder / f"{safe_id}.jpg"
    try:
        # httpx mewajibkan `default` atau keempat parameter connect/read/write/pool.
        with httpx.Client(timeout=httpx.Timeout(connect=10.0, read=60.0,
                                                write=10.0, pool=10.0),
                          follow_redirects=True) as client:
            r = client.get(hit.url)
        if r.status_code != 200:
            return None
        if len(r.content) > MAX_DOWNLOAD or not r.content:
            return None
        im = Image.open(io.BytesIO(r.content))
        im.load()
        im = im.convert("RGB")
        if im.width < 600 or im.height < 800:
            return None
        im.save(dest, "JPEG", quality=90, optimize=True)
    except Exception as e:  # noqa: BLE001 - satu foto rusak, coba foto lain
        print(f"[background] unduh gagal {hit.provider}:{hit.provider_id}: {e}")
        return None
    asset = db.execute(
        select(BackgroundAsset).where(
            BackgroundAsset.provider == hit.provider,
            BackgroundAsset.provider_id == hit.provider_id)
    ).scalars().first()
    if asset:
        asset.file_path = relpath(dest)
        asset.width, asset.height = im.width, im.height
        asset.page_url = hit.page_url or asset.page_url
        asset.author = hit.author or asset.author
    else:
        asset = BackgroundAsset(
            provider=hit.provider, provider_id=hit.provider_id, query=query,
            page_url=hit.page_url, author=hit.author, file_path=relpath(dest),
            width=im.width, height=im.height, created_at=now(),
        )
        db.add(asset)
    db.commit()
    db.refresh(asset)
    return asset


def _pick_asset(db: Session, query: str, exclude_ids: set[int]) -> BackgroundAsset | None:
    hits = [h for h in _search(db, query) if not _bad(h)]
    hits.sort(key=lambda h: _score(h, query), reverse=True)
    used = None
    for hit in hits:
        if not hit.provider_id:
            continue
        asset = db.execute(
            select(BackgroundAsset).where(
                BackgroundAsset.provider == hit.provider,
                BackgroundAsset.provider_id == hit.provider_id)
        ).scalars().first()
        if asset and asset.id in exclude_ids:
            continue
        if asset and not (ROOT / asset.file_path).exists():
            asset = _download(db, hit, query)  # file hilang → unduh ulang
        elif not asset:
            asset = _download(db, hit, query)
        if not asset or asset.id in exclude_ids:
            continue
        if asset.last_used_at is None:
            return asset
        if used is None:
            used = asset
    return used


def assign_for_batch(db: Session, batch: Batch, niche: Niche,
                     video_indexes: list[int]) -> dict:
    """Pilih background unik per video. Gagal API → video memakai gradien."""
    if (niche.background_mode or "auto").strip().lower() == "warna":
        return {}
    if not fallback_chain(db, "image"):
        print("[background] belum ada provider gambar aktif; memakai gradien")
        return {}
    try:
        plan = build_plan(db, batch, niche, video_indexes)
    except Exception as e:  # noqa: BLE001
        print("[background] rencana gagal:", e)
        plan = _fallback_plan(niche, video_indexes).get("videos") or {}
    assigned: set[int] = set()
    out: dict[int, dict] = {}
    provider_down = False
    for vidx in video_indexes:
        queries = list(plan.get(str(vidx)) or _niche_defaults(niche)[:3])
        chosen = None
        for query in queries:
            try:
                asset = _pick_asset(db, query, assigned)
            except ProviderError as e:
                print(f"[background] provider gambar gagal: {e}")
                provider_down = True
                break
            except Exception as e:  # noqa: BLE001
                print(f"[background] video {vidx} query '{query}' gagal: {e}")
                asset = None
            if asset:
                chosen = (asset, query)
                break
        if not chosen and not provider_down:
            for query in _niche_defaults(niche):
                try:
                    asset = _pick_asset(db, query, assigned)
                except ProviderError as e:
                    print(f"[background] provider gambar gagal: {e}")
                    provider_down = True
                    break
                except Exception:  # noqa: BLE001
                    asset = None
                if asset:
                    chosen = (asset, query)
                    break
        if provider_down:
            break
        if not chosen:
            print(f"[background] video {vidx}: tidak ada foto, memakai gradien")
            continue
        asset, query = chosen
        assigned.add(asset.id)
        asset.last_used_at = now()
        out[vidx] = {"asset_id": asset.id, "query": query,
                     "file_path": asset.file_path}
    db.commit()
    return out


def _candidate_queries(db: Session, video: Video, niche: Niche,
                       questions: list[Question], current_query: str,
                       batch: Batch | None = None) -> list[str]:
    pool = _niche_defaults(niche)
    theme = _theme_for(questions, batch)
    if theme:
        pool = theme_service.fallback_queries(theme, questions, 3) + pool
    topic = _video_topics(questions)
    used = {current_query.lower()} if current_query else set()
    tema_line = f"\nTema video: {theme}" if theme else ""
    user = f"""Niche: {niche.name}
Arahan tema: {(niche.background_brief or '-').strip() or '-'}{tema_line}
Topik video:
{topic}

Background sekarang: {current_query or '-'}
Buat 3 query alternatif yang masih nyambung dengan topik di atas.
"""
    try:
        result, _ = call_with_fallback(
            db, "llm",
            lambda p: generate_questions_text(p, CANDIDATE_SYSTEM, user, timeout=45))
        data = _extract_json(result.text)
        out = []
        for item in data.get("queries") or []:
            q = _clean_query(item)
            if q and q.lower() not in used:
                out.append(q)
                used.add(q.lower())
        if len(out) >= 3:
            return _guard_queries(out, theme, questions)
    except Exception:  # noqa: BLE001
        pass
    # fallback rotasi deterministik dari daftar niche + topic
    start = (int(video.nomor_video or 1) * 3) % max(len(pool), 1)
    out = []
    for k in range(len(pool)):
        q = pool[(start + k) % len(pool)]
        if q.lower() not in used:
            out.append(q)
            used.add(q.lower())
        if len(out) >= 3:
            break
    return _guard_queries(out, theme, questions)


def candidates_for_video(db: Session, video: Video, limit: int = 3) -> list[dict]:
    """Ambil 3 kandidat background baru untuk satu video, simpan id-nya di video."""
    niche = db.get(Niche, video.niche_id)
    if not niche:
        return []
    if not fallback_chain(db, "image"):
        return []
    batch = None
    if video.job_id:
        job = db.get(Job, video.job_id)
        batch = db.get(Batch, job.batch_id) if job else None
    questions = []
    if batch:
        questions = [q for q in batch.questions
                     if (q.nomor_video or 1) == (video.nomor_video or 1)]
    current = (video.background_query or "").strip()
    if not current and video.background_id:
        asset = db.get(BackgroundAsset, video.background_id)
        current = (asset.query if asset else "") or ""
    queries = _candidate_queries(db, video, niche, questions, current, batch)
    # Kalau LLM cuma kasih 1-2 query, tambah query cadangan supaya tetap 3 kandidat.
    theme = _theme_for(questions, batch)
    cadangan = (theme_service.fallback_queries(theme, questions, 3)
                if theme else []) + _niche_defaults(niche) + GENERIC_QUERIES
    for q in cadangan:
        if len(queries) >= limit:
            break
        if q.lower() not in {x.lower() for x in queries}:
            queries.append(q)
    exclude = {video.background_id} if video.background_id else set()
    picked: list[dict] = []
    issues: list[str] = []
    for query in queries:
        try:
            asset = _pick_asset(db, query, exclude)
        except ProviderError:
            # Error provider (key/limit/cooldown) harus tampil apa adanya, bukan
            # ditukar dengan pesan generik "cek API key".
            raise
        except Exception as e:  # noqa: BLE001
            print(f"[background] kandidat '{query}' gagal: {e}")
            issues.append(f"{query}: {type(e).__name__}")
            asset = None
        if not asset:
            issues.append(f"{query}: tidak ada foto lolos filter")
            continue
        exclude.add(asset.id)
        picked.append({
            "asset_id": asset.id, "query": query,
            "preview": "/files/" + asset.file_path.split("storage/")[-1],
            "author": asset.author or "", "provider": asset.provider,
            "page_url": asset.page_url or "",
        })
        if len(picked) >= limit:
            break
    if not picked:
        detail = " | ".join(issues[:3]) or "pencarian gambar kosong"
        raise ProviderError("Tidak ada kandidat baru. " + detail)
    video.bg_candidates = [p["asset_id"] for p in picked]
    video.bg_status = ""
    video.bg_error = ""
    db.commit()
    return picked
