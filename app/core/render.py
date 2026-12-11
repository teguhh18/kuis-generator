#!/usr/bin/env python3
"""Renderer video kuis vertikal (1080x1920) untuk aplikasi web.

Dipakai oleh app/services/job_service.py dan app/services/package_service.py.
Butuh: pillow, numpy, dan ffmpeg di PATH.
"""
import hashlib, json, math, os, shutil, subprocess, sys, threading, wave
from functools import lru_cache

import numpy as np
from PIL import Image, ImageDraw, ImageFont, ImageFilter

W, H = 1080, 1920
# app/core/render.py -> project root (naik 3 level)
HERE = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
FONT_DIR = os.path.join(HERE, "fonts")
VERSION = "2.1-web"
INTRO_TIMING = "intro-1s-v1"
SR = 44100

# Jeda antar clip voice (detik). Clip memang dibuat terpisah, jadi jeda ini pasti ada.
JAWABAN_GAP = 0.7   # setelah "Jawaban yang benar X." sebelum pembahasan
CTA_GAP = 0.5       # sebelum voice CTA (hanya soal terakhir tiap video)

# Cache bg/intro dipakai bersama oleh thread render yang berjalan paralel.
_CACHE_LOCK = threading.Lock()

# Area aman (piksel) pada kanvas 1080x1920. "side" = margin kiri/kanan konten.
PRESETS = {
    "facebook_reels": dict(top=270, bottom=670, side=100),
    "umum": dict(top=150, bottom=300, side=70),
}

DEFAULT_CFG = {
    "platform": "facebook_reels",
    "merek": {
        "badge": "SKD CPNS KEDINASAN",
        "logo": "assets/logo.png",
        "tagline": [["1", "VIDEO"], ["1", "SOAL SKD"]],
        "judul_soal": "Latihan Soal",
        "judul_bahas": "Pembahasan",
        "judul_jawab": "Jawaban",
        "komentar": "Tulis jawabanmu di komentar!",
        "cta": "Ikuti Poin CPNS untuk soal berikutnya",
    },
    "waktu_berpikir": 7,
    "format": {
        "jumlah_opsi": 5,
        "mode_pembahasan": "penuh",   # none | fakta | penuh
        "detik_hitung": 7,
        "label_seri": "",
        "nomor_seri": 0,
        "cta_komentar": "",
        "akhir_skor": False,
        "theme_per_video": False,
        "static_scene1": False,
        "cover_from_question": False,
        "cta_hint": False,
        "light_theme": False,
    },
    "musik": True,
    "warna": {
        "aksen": "#FFC83D", "benar": "#2EE59D", "tua": "#0E1440", "lembut": "#C4BAFF",
        "latar1": "#0B1042", "latar2": "#221664", "latar3": "#3E1C70",
    },
}


# ----------------------------------------------------------------- util
def deep_merge(a, b):
    out = dict(a)
    for k, v in b.items():
        out[k] = deep_merge(out[k], v) if isinstance(v, dict) and isinstance(out.get(k), dict) else v
    return out


def hexc(s):
    s = s.lstrip("#")
    return tuple(int(s[i:i + 2], 16) for i in (0, 2, 4))


def die(msg):
    print("\nGAGAL: " + msg, file=sys.stderr)
    sys.exit(1)


def path_in(base, p):
    return p if os.path.isabs(p) else os.path.join(base, p)


@lru_cache(maxsize=None)
def F(weight, size):
    return ImageFont.truetype(os.path.join(FONT_DIR, f"Poppins-{weight}.ttf"), int(size))


def shape(w, h, r, fill=None, outline=None, ow=2, ss=3):
    im = Image.new("RGBA", (int(w * ss), int(h * ss)), (0, 0, 0, 0))
    ImageDraw.Draw(im).rounded_rectangle((0, 0, w * ss - 1, h * ss - 1), r * ss, fill=fill, outline=outline, width=ow * ss)
    return im.resize((int(w), int(h)), Image.LANCZOS)


def circle(d, fill, ss=3):
    im = Image.new("RGBA", (d * ss, d * ss), (0, 0, 0, 0))
    ImageDraw.Draw(im).ellipse((0, 0, d * ss - 1, d * ss - 1), fill=fill)
    return im.resize((d, d), Image.LANCZOS)


def arr(im):
    return np.asarray(im.convert("RGBA")).copy()


def wrap(text, font, maxw):
    lines, cur = [], ""
    for word in text.split():
        t = (cur + " " + word).strip()
        if font.getlength(t) <= maxw or not cur:
            cur = t
        else:
            lines.append(cur)
            cur = word
    if cur:
        lines.append(cur)
    return lines


def fit(text, weight, maxw, max_size, min_size, max_lines, gap=1.25, max_h=None):
    """Cari ukuran huruf terbesar yang muat; kalau tidak muat dipotong dengan '...'."""
    for size in range(int(max_size), int(min_size) - 1, -2):
        f = F(weight, size)
        lines = wrap(text, f, maxw)
        if (len(lines) <= max_lines and all(f.getlength(l) <= maxw for l in lines)
                and (max_h is None or len(lines) * size * gap <= max_h)):
            return f, lines, size
    f = F(weight, min_size)
    lines = wrap(text, f, maxw)
    if len(lines) > max_lines:
        lines = lines[:max_lines]
        lines[-1] = lines[-1].rstrip(" .,") + "…"
    for i, l in enumerate(lines):
        while f.getlength(l) > maxw and len(l) > 3:
            l = l[:-2].rstrip() + "…"
        lines[i] = l
    return f, lines, min_size


def ease(x):
    x = min(max(x, 0), 1)
    return 1 - (1 - x) ** 3


def seg(t, a, d):
    return ease((t - a) / d)


def back(x):
    c1, c3 = 1.4, 2.4
    return 1 + c3 * (x - 1) ** 3 + c1 * (x - 1) ** 2


def blit(fr, im, x, y, a=1.0):
    if a <= 0.003:
        return
    x = int(round(x)); y = int(round(y)); h, w = im.shape[:2]
    x0, y0 = max(x, 0), max(y, 0); x1, y1 = min(x + w, W), min(y + h, H)
    if x1 <= x0 or y1 <= y0:
        return
    s = im[y0 - y:y1 - y, x0 - x:x1 - x]
    al = (s[..., 3:4].astype(np.float32) / 255) * a
    r = fr[y0:y1, x0:x1].astype(np.float32)
    fr[y0:y1, x0:x1] = (r * (1 - al) + s[..., :3] * al).astype(np.uint8)


# ----------------------------------------------------------------- pembatalan
class RenderCancelled(Exception):
    """Render dihentikan karena job dibatalkan pengguna."""


_cancel = threading.Event()


def set_cancel_event(event):
    """Pasang event pembatalan yang dipakai renderer saat ini (None = reset)."""
    global _cancel
    _cancel = event or threading.Event()


def check_cancel():
    if _cancel.is_set():
        raise RenderCancelled("Render dibatalkan")


# ----------------------------------------------------------------- ffmpeg
def run(cmd, what):
    """Jalankan ffmpeg sambil memantau pembatalan; proses dibunuh bila dibatalkan."""
    check_cancel()
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    while True:
        try:
            _, err = p.communicate(timeout=0.25)
            break
        except subprocess.TimeoutExpired:
            if _cancel.is_set():
                p.kill()
                p.communicate()
                raise RenderCancelled("Render dibatalkan")
    if p.returncode != 0:
        if _cancel.is_set():
            raise RenderCancelled("Render dibatalkan")
        die(f"{what} gagal.\n" + err.decode(errors="ignore")[-1500:])


def check_ffmpeg():
    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        die("ffmpeg belum terpasang atau tidak ada di PATH. Lihat README.md.")


def encode_scene(out_path, frame_fn, n_frames, fps):
    tmp = out_path[:-4] + ".tmp.mp4"
    check_cancel()
    p = subprocess.Popen(
        ["ffmpeg", "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{W}x{H}", "-r", str(fps), "-i", "-",
         "-c:v", "libx264", "-crf", "18", "-preset", "veryfast", "-pix_fmt", "yuv420p", "-r", str(fps), tmp],
        stdin=subprocess.PIPE)
    try:
        for n in range(n_frames):
            if n % 15 == 0:
                check_cancel()
            p.stdin.write(frame_fn(n / fps).tobytes())
        p.stdin.close()
    except BaseException:
        try:
            p.kill()
        except OSError:
            pass
        p.wait()
        try:
            os.remove(tmp)
        except OSError:
            pass
        if _cancel.is_set():
            raise RenderCancelled("Render dibatalkan")
        raise
    if p.wait() != 0:
        if _cancel.is_set():
            raise RenderCancelled("Render dibatalkan")
        die("ffmpeg gagal meng-encode adegan.")
    os.replace(tmp, out_path)


# ----------------------------------------------------------------- latar
def build_bg(C, cache):
    key = hashlib.md5(json.dumps(C, sort_keys=True).encode()).hexdigest()[:10]
    p = os.path.join(cache, f"bg_{key}.npy")
    if os.path.exists(p):
        return np.load(p)
    BH = H + 260
    y = np.linspace(0, 1, BH)[:, None, None]
    c0, c1, c2 = (np.array(hexc(C[k])) for k in ("latar1", "latar2", "latar3"))
    bg = np.where(y < .55, c0 + (c1 - c0) * (y / .55), c1 + (c2 - c1) * ((y - .55) / .45)) * np.ones((BH, W, 3))
    bg = Image.fromarray(bg.astype("uint8")).convert("RGBA")

    def glow(cx, cy, r, col, a):
        g = Image.new("RGBA", (W, BH), (0, 0, 0, 0))
        ImageDraw.Draw(g).ellipse((cx - r, cy - r, cx + r, cy + r), fill=col + (a,))
        return g.filter(ImageFilter.GaussianBlur(r * .55))

    for args in [(920, 300, 420, (0, 200, 200), 120), (120, 1250, 520, (255, 70, 150), 95),
                 (900, 1900, 380, (255, 170, 60), 60), (200, 200, 300, (90, 120, 255), 90)]:
        bg = Image.alpha_composite(bg, glow(*args))
    dots = Image.new("RGBA", (W, BH), (0, 0, 0, 0))
    dd = ImageDraw.Draw(dots)
    for yy in range(30, BH, 60):
        for xx in range(30, W, 60):
            dd.ellipse((xx - 2, yy - 2, xx + 2, yy + 2), fill=(255, 255, 255, 22))
    out = np.asarray(Image.alpha_composite(bg, dots).convert("RGB"))
    with _CACHE_LOCK:
        if not os.path.exists(p):
            np.save(p, out)
    return out


def build_bg_image(image_path, C, cache):
    """Latar dari foto stok: crop portrait, blur halus, overlay gelap + tint niche."""
    try:
        st = os.stat(image_path)
        ident = f"{os.path.abspath(image_path)}:{st.st_mtime_ns}"
    except OSError:
        return build_bg(C, cache)
    key = hashlib.md5(json.dumps([ident, C], sort_keys=True).encode()).hexdigest()[:10]
    p = os.path.join(cache, f"bgimg_{key}.npy")
    if os.path.exists(p):
        return np.load(p)
    BH = H + 260
    try:
        im = Image.open(image_path).convert("RGB")
    except Exception:
        return build_bg(C, cache)

    scale = max(W / im.width, BH / im.height)
    nw, nh = int(im.width * scale + 0.5), int(im.height * scale + 0.5)
    im = im.resize((nw, nh), Image.LANCZOS)
    left, top = (nw - W) // 2, (nh - BH) // 2
    im = im.crop((left, top, left + W, top + BH))
    im = im.filter(ImageFilter.GaussianBlur(1.4))

    a = np.asarray(im).astype(np.float32)
    tint = np.array(hexc(C.get("latar2") or "#221664"), dtype=np.float32)
    a = a * 0.82 + tint * 0.14
    y = np.linspace(0, 1, BH)[:, None, None]
    base = np.array([8, 11, 34], dtype=np.float32)
    alpha = 0.36 + 0.16 * np.abs(y - 0.5) * 2
    a = a * (1 - alpha) + base * alpha
    out = np.clip(a, 0, 255).astype(np.uint8)
    with _CACHE_LOCK:
        if not os.path.exists(p):
            np.save(p, out)
    return out


def bg_frame(bg, tabs):
    off = int(130 + 70 * math.sin(2 * math.pi * tabs / 24.0))
    return bg[off:off + H].copy()


# ----------------------------------------------------------------- logo & suara
def load_logo(path, size):
    im = Image.open(path).convert("RGBA")
    a = np.asarray(im)
    if a[..., 3].min() < 250:                     # sudah transparan
        ys, xs = np.where(a[..., 3] > 10)
        im = im.crop((xs.min(), ys.min(), xs.max() + 1, ys.max() + 1))
    else:                                          # latar putih -> potong lingkaran
        nonwhite = a[..., :3].astype(int).min(axis=2) < 235
        ys, xs = np.where(nonwhite)
        x0, x1, y0, y1 = xs.min(), xs.max(), ys.min(), ys.max()
        cx, cy, r = (x0 + x1) / 2, (y0 + y1) / 2, min(x1 - x0, y1 - y0) / 2 - 1
        im = im.crop((int(cx - r), int(cy - r), int(cx + r), int(cy + r)))
        d = im.size[0]
        m = Image.new("L", (d * 4, d * 4), 0)
        ImageDraw.Draw(m).ellipse((0, 0, d * 4 - 1, d * 4 - 1), fill=255)
        im.putalpha(m.resize((d, d), Image.LANCZOS))
    s = max(im.size)
    sq = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    sq.paste(im, ((s - im.size[0]) // 2, (s - im.size[1]) // 2))
    return sq.resize((size, size), Image.LANCZOS)


def prepare_voice(src, cache):
    """Bersihkan rekaman suara dan cari kapan frasa 1 dan 2 dimulai."""
    raw = os.path.join(cache, "voice_raw.wav")
    run(["ffmpeg", "-v", "error", "-y", "-i", src, "-vn", "-ac", "1", "-ar", str(SR), "-c:a", "pcm_s16le", raw], "membaca suara")
    w = wave.open(raw)
    x = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16).astype(float) / 32768
    hop = int(SR * .02)
    e = np.array([np.sqrt((x[i:i + hop] ** 2).mean()) for i in range(0, len(x) - hop, hop)])
    if len(e) == 0 or e.max() < 0.005:
        print("  ! suara intro terlalu pelan/kosong, dilewati")
        return None
    act = e > max(e.max() * .08, np.percentile(e, 10) * 3)
    segs, i = [], 0
    while i < len(act):
        if act[i]:
            j = i
            while j < len(act) and act[j:j + 6].any():
                j += 1
            segs.append((i * .02, j * .02))
            i = j
        else:
            i += 1
    onset, end = segs[0][0], segs[-1][1]
    p2 = onset + 1.2
    if len(segs) > 1:
        g, k = max((segs[k + 1][0] - segs[k][1], k) for k in range(len(segs) - 1))
        if g >= 0.12:
            p2 = segs[k + 1][0]
    ss = max(0.0, onset - 0.12)
    dur = (end - ss) + 0.3
    clean = os.path.join(cache, "voice_clean.wav")
    af = ("highpass=f=100,lowpass=f=12000,afftdn=nr=8:nf=-50,equalizer=f=3000:t=q:w=1.2:g=2,"
          "acompressor=threshold=-22dB:ratio=3:attack=5:release=80,loudnorm=I=-14:TP=-1.5:LRA=7,"
          f"afade=t=in:d=0.02,afade=t=out:st={max(dur - .2, 0):.2f}:d=0.2,aresample={SR}")
    run(["ffmpeg", "-v", "error", "-y", "-ss", f"{ss:.3f}", "-t", f"{dur:.3f}", "-i", raw, "-af", af, "-ac", "1",
         "-c:a", "pcm_s16le", clean], "membersihkan suara")
    return dict(wav=clean, onset=onset - ss, p2=p2 - ss, end=end - ss)


# ----------------------------------------------------------------- tata letak
class Lay:
    def __init__(s, preset):
        s.top, s.side = preset["top"], preset["side"]
        s.bottom = H - preset["bottom"]
        s.CW = W - 2 * s.side
        s.x = s.side


# ----------------------------------------------------------------- INTRO
def build_intro(cfg, lay, col, bg, cache, voice):
    M = cfg["merek"]
    LD = 600
    logo = load_logo(path_in(HERE, M["logo"]), LD)
    LCX, LCY = W // 2, lay.top + 400
    glowA = arr_glow(col["aksen"], 340, 170)
    glowB = arr_glow((80, 120, 255), 390, 150)

    def tag_line(num, txt):
        h = 112
        num = str(num or "").strip()
        txt = str(txt or "").strip()
        x0 = 118 if num else 8
        maxw = W - 2 * lay.side - x0 - 12
        size = 78
        f = F("Bold", size)
        while f.getlength(txt) > maxw and size > 40:
            size -= 2
            f = F("Bold", size)
        im = Image.new("RGBA", (W, h), (0, 0, 0, 0)); d = ImageDraw.Draw(im)
        if num:
            im.alpha_composite(shape(94, 94, 26, fill=col["aksen"]), (0, 9))
            d.text((47, 56), num, font=F("Bold", 66), fill=col["tua"], anchor="mm")
        tw = f.getlength(txt)
        d.text((x0, 60), txt, font=f, fill=(255, 255, 255), anchor="lm")
        return arr(im.crop((0, 0, int(x0 + tw + 8), h)))

    lines = [tag_line(n, t) for n, t in M["tagline"]]
    star = arr(_star())
    star_img = Image.fromarray(star)
    yy, xx = np.mgrid[0:LD, 0:LD]
    lalpha = np.asarray(logo)[..., 3].astype(np.float32) / 255
    SPK = [(-320, -250, 0.08), (340, -210, 0.13), (-360, 100, 0.17),
           (350, 170, 0.21), (-210, 350, 0.25), (250, 360, 0.29)]

    # Intro sengaja sangat pendek (~0,95 dtk) supaya soal segera muncul.
    # Suara intro lama tidak dipakai lagi untuk sinkronisasi.
    voice = None
    VO_AT, t1, t2, ex = None, 0.10, 0.28, 0.82
    dur = ex + 0.13
    tl_t = [t1, t2] + [t2 + 0.11 * k for k in range(1, 6)]

    def intro(t):
        fr = bg_frame(bg, t)
        ge = seg(t, 0.01, 0.25) * (.8 + .2 * math.sin(t * 18))
        blit(fr, glowB, LCX - glowB.shape[1] // 2, LCY - glowB.shape[0] // 2, ge * .8)
        blit(fr, glowA, LCX - glowA.shape[1] // 2, LCY - glowA.shape[0] // 2, ge * .9)
        for k, t0 in enumerate((0.05, 0.13)):
            u = (t - t0) / 0.34
            if 0 < u < 1:
                rr = int(300 + 430 * ease(u)); w = int(24 * (1 - u)) + 3; a = (1 - u) ** 1.5 * (.9 if k == 0 else .5)
                im = Image.new("RGBA", (rr * 2 + 10, rr * 2 + 10), (0, 0, 0, 0))
                ImageDraw.Draw(im).ellipse((5, 5, rr * 2 + 5, rr * 2 + 5), outline=col["aksen"] + (255,), width=w)
                blit(fr, np.asarray(im), LCX - rr - 5, LCY - rr - 5, a)
        out = seg(t, ex, 0.13)
        u = (t - 0.02) / 0.42
        if u > 0:
            sc = max(.02, back(min(u, 1))) if u < 1 else 1.0
            rot = (1 - ease(u)) * -14
            op = min(1, u * 3) * (1 - out)
            sc *= (1 - .18 * out)
            sz = max(8, int(LD * sc))
            L = logo.resize((sz, sz), Image.LANCZOS)
            if abs(rot) > .05:
                L = L.rotate(rot, resample=Image.BICUBIC)
            la = np.asarray(L).copy()
            sp = (t - 0.30) / 0.25
            if 0 < sp < 1 and sz == LD:
                pos = -200 + 1160 * sp
                band = np.exp(-(((xx + yy * .55) - pos) / 60) ** 2)
                add = (band * 190)[..., None] * lalpha[..., None]
                la[..., :3] = np.clip(la[..., :3].astype(np.float32) + add, 0, 255).astype(np.uint8)
            bob = 2 * math.sin(t * 12) if u >= 1 else 0
            blit(fr, la, LCX - sz // 2, LCY - sz // 2 - out * 25 + bob, op)
        for i, (dx, dy, t0) in enumerate(SPK):
            v = (t - t0) / 0.28
            if 0 < v < 1:
                s_ = math.sin(math.pi * v); sz = max(6, int(56 * s_ * (.8 + .5 * (i % 3) / 2)))
                st = np.asarray(star_img.resize((sz, sz), Image.LANCZOS))
                blit(fr, st, LCX + dx - sz // 2, LCY + dy - sz // 2, s_ * (1 - out))
        for i, im in enumerate(lines):
            e = seg(t, tl_t[i], 0.14)
            if e > 0:
                y = lay.top + 730 + i * 110
                blit(fr, im, (W - im.shape[1]) // 2, y + (1 - e) * 30 - out * 20, e * (1 - out))
        return fr

    return intro, dur, dict(VO_AT=VO_AT, t_tag=tl_t[:2], ex=ex)


def arr_glow(color, r, a):
    if isinstance(color, str):
        color = hexc(color)
    g = Image.new("RGBA", (r * 4, r * 4), (0, 0, 0, 0))
    ImageDraw.Draw(g).ellipse((r, r, r * 3, r * 3), fill=tuple(color) + (a,))
    return np.asarray(g.filter(ImageFilter.GaussianBlur(r * .55))).copy()


def _star(sz=64):
    im = Image.new("RGBA", (sz * 4, sz * 4), (0, 0, 0, 0)); d = ImageDraw.Draw(im)
    c = sz * 2; r = sz * 1.8; k = sz * .28
    d.polygon([(c, c - r), (c + k, c - k), (c + r, c), (c + k, c + k), (c, c + r), (c - k, c + k), (c - r, c), (c - k, c - k)],
              fill=(255, 236, 170, 255))
    return im.resize((sz, sz), Image.LANCZOS)


# ----------------------------------------------------------------- SOAL
ROW_H, ROW_GAP = 80, 10


def build_question_assets(q, cfg, lay, col):
    M = cfg["merek"]
    FMT = cfg.get("format") or {}
    MODE = str(FMT.get("mode_pembahasan") or "penuh").strip().lower()
    if MODE not in ("none", "fakta", "penuh"):
        MODE = "penuh"
    label = str(FMT.get("label_seri") or "").strip()
    nomor_seri = int(FMT.get("nomor_seri") or 0)
    badge_text = M.get("badge") or ""
    if label:
        badge_text = f"{label} • PART {nomor_seri}" if nomor_seri else label

    CW, X = lay.CW, lay.x
    AM, GR, NV, LV = col["aksen"], col["benar"], col["tua"], col["lembut"]
    WH = (255, 255, 255)
    # Tema terang: kartu krem + teks gelap supaya kontras tinggi di atas foto apa pun.
    LIGHT = bool(FMT.get("light_theme"))
    CARD_FILL = (247, 243, 232, 236) if LIGHT else (255, 255, 255, 30)
    CARD_LINE = (10, 14, 40, 55) if LIGHT else (255, 255, 255, 80)
    CARD_TEXT = NV if LIGHT else WH
    CARD_ACCENT = tuple(int(x * 0.72) for x in AM) if LIGHT else AM
    ROW_FILL = (255, 255, 255, 228) if LIGHT else (255, 255, 255, 26)
    ROW_LINE = (10, 14, 40, 45) if LIGHT else (255, 255, 255, 70)
    ROW_TEXT = NV if LIGHT else WH
    # Baris jawaban benar: pucat tapi hampir opak supaya background tidak tembus.
    CORRECT_FILL = ((tuple(int(255 * 0.80 + x * 0.20) for x in GR) + (252,))
                    if LIGHT else GR + (70,))
    CORRECT_LINE = ((tuple(int(x * 0.60) for x in GR) + (255,))
                    if LIGHT else GR + (255,))
    CORRECT_TEXT = NV if LIGHT else WH
    A = {}

    def header(title):
        im = Image.new("RGBA", (W, 160), (0, 0, 0, 0)); d = ImageDraw.Draw(im)
        size = 28
        pf = F("Bold", size)
        while badge_text and pf.getlength(badge_text) + 60 > CW and size > 18:
            size -= 2
            pf = F("Bold", size)
        tw = pf.getlength(badge_text) + 60
        im.alpha_composite(shape(int(tw), 48, 24, fill=AM + (40,), outline=AM + (200,)), (int((W - tw) / 2), 0))
        d.text((W / 2, 25), badge_text, font=pf, fill=AM, anchor="mm")
        f, ls, _ = fit(title, "Bold", CW, 80, 48, 1)
        d.text((W / 2, 99), ls[0], font=f, fill=WH, anchor="mm")
        return arr(im)

    judul_bahas = M["judul_bahas"] if MODE == "penuh" else (M.get("judul_jawab") or "Jawaban")
    A["h1"], A["h2"] = header(M["judul_soal"]), header(judul_bahas)

    # --- kartu soal
    parts = [p.strip() for p in q["soal"].replace("\\n", "\n").split("\n") if p.strip()]
    analog = False
    if len(parts) == 1 and " = " in parts[0] and len(parts[0]) < 90:
        a, b = parts[0].split(" = ", 1)
        parts, analog = [a.strip(), "= " + b.strip()], True
    inner_w = CW - 80
    if analog:
        for size in range(70, 36, -2):
            f = F("Bold", size)
            if all(f.getlength(p) <= inner_w for p in parts):
                break
        qlines = [(p, CARD_TEXT if i == 0 else CARD_ACCENT) for i, p in enumerate(parts)]
        lh = size * 1.3
    else:
        f, ls, size = fit(" ".join(parts), "Medium", inner_w, 58 if LIGHT else 54, 28,
                          8, gap=1.3, max_h=176 if LIGHT else 162)
        qlines = [(l, CARD_TEXT) for l in ls]
        lh = size * 1.3
    ch = int(min(262 if LIGHT else 250, max(200, 88 + len(qlines) * lh)))
    card = Image.new("RGBA", (CW, ch), (0, 0, 0, 0))
    card.alpha_composite(shape(CW, ch, 40, fill=CARD_FILL, outline=CARD_LINE), (0, 0))
    chip_t = f"SOAL {q['nomor']}"
    total_soal = int(q.get("total") or 0)
    if total_soal > 1:
        chip_t = f"SOAL {q['nomor']} / {total_soal}"
    cw_ = int(F("Bold", 26).getlength(chip_t) + 50)
    cd = ImageDraw.Draw(card)
    y0 = (ch - len(qlines) * lh) / 2 + lh / 2 + 4
    for i, (t_, c_) in enumerate(qlines):
        cd.text((CW / 2, y0 + i * lh), t_, font=f, fill=c_, anchor="mm")
    A["card"] = arr(card)
    chip = Image.new("RGBA", (cw_, 46), (0, 0, 0, 0)); chip.alpha_composite(shape(cw_, 46, 23, fill=AM), (0, 0))
    ImageDraw.Draw(chip).text((cw_ / 2, 23), chip_t, font=F("Bold", 26), fill=NV, anchor="mm")
    A["chip"] = arr(chip)
    flat = " ".join(parts).replace(" ... ", " … ")
    ff, fl, _ = fit(flat, "Bold", CW - 60, 36, 28, 1)
    strip = Image.new("RGBA", (CW, 60), (0, 0, 0, 0))
    strip.alpha_composite(shape(CW, 60, 24, fill=CARD_FILL, outline=CARD_LINE), (0, 0))
    ImageDraw.Draw(strip).text((CW / 2, 31), fl[0], font=ff, fill=CARD_TEXT, anchor="mm")
    A["strip"] = arr(strip)

    # --- opsi: 3 pilihan digambar lebih besar supaya terbaca di layar HP
    n = len(q["opts"])
    if n <= 3:
        row_h, row_gap = 112, 14
        letter_d, letter_size = 68, 42
        opt_max, opt_min = 56, 28
    else:
        row_h, row_gap = (92 if n == 4 else 80), 10
        letter_d, letter_size = 56, 32
        opt_max, opt_min = 44 if n == 4 else 40, 24
    benar_pill_w = int(F("Bold", 24).getlength("BENAR") + 36) if LIGHT else 0
    label_w = max(150 if n >= 5 else 100, benar_pill_w + 20)
    text_w = CW - 106 - label_w
    A["row_h"], A["row_gap"] = row_h, row_gap

    def row(i, green):
        im = Image.new("RGBA", (CW, row_h), (0, 0, 0, 0)); d = ImageDraw.Draw(im)
        if green:
            im.alpha_composite(shape(CW, row_h, 28, fill=CORRECT_FILL,
                                     outline=CORRECT_LINE, ow=4 if LIGHT else 3), (0, 0))
            badge = GR
        else:
            im.alpha_composite(shape(CW, row_h, 28, fill=ROW_FILL, outline=ROW_LINE), (0, 0)); badge = AM
        ly = (row_h - letter_d) // 2
        im.alpha_composite(circle(letter_d, badge), (16, ly))
        cx, cy = 16 + letter_d // 2, ly + letter_d // 2
        if green:
            d.line([(cx - 14, cy + 1), (cx - 4, cy + 13), (cx + 16, cy - 12)],
                   fill=NV, width=8, joint="curve")
        else:
            d.text((cx, cy + 2), q["opts"][i][0], font=F("Bold", letter_size), fill=NV, anchor="mm")
        f, ls, size = fit(q["opts"][i][1], "Medium", text_w, opt_max, opt_min, 2,
                          gap=1.15, max_h=row_h - 12)
        lh_ = size * 1.15
        y0_ = row_h / 2 - (len(ls) - 1) * lh_ / 2
        for k, l in enumerate(ls):
            d.text((16 + letter_d + 20, y0_ + k * lh_), l, font=f,
                   fill=ROW_TEXT if not green else CORRECT_TEXT, anchor="lm")
        if green:
            if LIGHT:
                # Pill solid supaya kata BENAR tetap terbaca di atas baris pucat.
                label = "BENAR"
                lf = F("Bold", 24)
                lw = int(lf.getlength(label) + 36)
                pill = Image.new("RGBA", (lw, 40), (0, 0, 0, 0))
                pill.alpha_composite(shape(lw, 40, 20, fill=GR), (0, 0))
                ImageDraw.Draw(pill).text((lw / 2, 21), label, font=lf,
                                          fill=NV, anchor="mm")
                im.alpha_composite(pill, (CW - lw - 18, (row_h - 40) // 2))
            else:
                d.text((CW - 28, row_h / 2), "BENAR", font=F("Bold", 28),
                       fill=GR, anchor="rm")
        return arr(im)

    A["rows"] = [row(i, False) for i in range(n)]
    A["row_g"] = row(q["ans"], True)
    g = Image.new("RGBA", (CW + 160, row_h + 160), (0, 0, 0, 0))
    ImageDraw.Draw(g).rounded_rectangle((80, 80, 80 + CW, 80 + row_h), 28, fill=GR + (200,))
    A["glow"] = arr(g.filter(ImageFilter.GaussianBlur(34)))

    # --- timer (digit disiapkan sampai 30, tidak terikat waktu_berpikir)
    A["track"] = arr(shape(CW, 14, 7, fill=(255, 255, 255, 40)))
    A["fill"] = arr(shape(CW, 14, 7, fill=AM))
    digs = []
    for k in range(1, 31):
        im = Image.new("RGBA", (64, 64), (0, 0, 0, 0)); im.alpha_composite(circle(64, AM), (0, 0))
        ImageDraw.Draw(im).text((32, 34), str(k), font=F("Bold", 38), fill=NV, anchor="mm"); digs.append(arr(im))
    A["digs"] = digs

    # --- pembahasan: satu paragraf saja (bisa dimatikan / dipangkas jadi satu fakta)
    A["excard"] = None
    A["eh"] = 0
    A["chip_pb"] = None
    if MODE != "none":
        steps_text = " ".join(str(s or "").strip().rstrip(". ") for s in (q["steps"] or []) if str(s).strip())
        if MODE == "fakta":
            steps_text = steps_text.split(". ")[0].strip().rstrip(".") + "."
        max_lines = 2 if MODE == "fakta" else 5
        max_h = 112 if MODE == "fakta" else 190
        f, ls, size = fit(steps_text, "Medium", CW - 80, 38, 24, max_lines, gap=1.25, max_h=max_h)
        lh_ = size * 1.25
        eh = int(74 + len(ls) * lh_ + 30)
        ex = Image.new("RGBA", (CW, eh), (0, 0, 0, 0))
        ex.alpha_composite(shape(CW, eh, 36, fill=CARD_FILL, outline=CARD_LINE), (0, 0))
        d = ImageDraw.Draw(ex)
        for k, line in enumerate(ls):
            warna_line = CARD_ACCENT if line.lower().startswith("jadi") else CARD_TEXT
            d.text((40, 60 + k * lh_), line, font=f, fill=warna_line, anchor="lm")
        A["excard"] = arr(ex); A["eh"] = eh
        chip_label = "FAKTA" if MODE == "fakta" else "PEMBAHASAN"
        chip_w = 280 if MODE == "penuh" else 200
        chip = Image.new("RGBA", (chip_w, 46), (0, 0, 0, 0)); chip.alpha_composite(shape(chip_w, 46, 23, fill=WH), (0, 0))
        ImageDraw.Draw(chip).text((chip_w / 2, 23), chip_label, font=F("Bold", 26), fill=NV, anchor="mm")
        A["chip_pb"] = arr(chip)
    A["steps"] = None
    A["tip"] = None  # kompatibilitas: tips sudah tidak dipakai
    A["th"] = 0

    cta_text = (FMT.get("cta_komentar") or "").strip() or M["cta"]
    f, ls, size = fit(cta_text, "Bold", CW - 80, 38, 22, 2, gap=1.2)
    cta_h = 85 if len(ls) <= 1 else 132
    cw2 = min(CW, int(max(f.getlength(l) for l in ls) + 90))
    cta = Image.new("RGBA", (cw2, cta_h), (0, 0, 0, 0))
    cta.alpha_composite(shape(cw2, cta_h, 42, fill=AM), (0, 0))
    lh2 = size * 1.2
    y0c = cta_h / 2 - (len(ls) - 1) * lh2 / 2
    for k, l in enumerate(ls):
        ImageDraw.Draw(cta).text((cw2 / 2, y0c + k * lh2), l, font=f, fill=NV, anchor="mm")
    A["cta"] = arr(cta)
    A["cta_h"] = cta_h

    # Pill ajakan komentar yang tampil sejak frame 0 di setiap scene soal.
    A["cta_hint"] = None
    A["cta_hint_h"] = 0
    if FMT.get("cta_hint"):
        if n <= 1:
            letters = "A"
        else:
            letters = "/".join("ABCDE"[:n])
        hint_text = f"JAWAB {letters} DI KOMENTAR"
        hf, hlines, hsize = fit(hint_text, "Bold", CW - 60, 28, 20, 1)
        hint_w = min(CW, int(hf.getlength(hlines[0]) + 70))
        A["cta_hint_h"] = 54
        hint = Image.new("RGBA", (hint_w, 54), (0, 0, 0, 0))
        hint.alpha_composite(shape(hint_w, 54, 27, fill=AM), (0, 0))
        ImageDraw.Draw(hint).text((hint_w / 2, 28), hlines[0], font=hf, fill=NV, anchor="mm")
        A["cta_hint"] = arr(hint)

    A["ch"] = ch
    return A


def build_question_scenes(q, cfg, lay, col, bg, IN, d1=None, d2=None,
                          voice_dur=None, think=None, show_cta=False, cta_at=None):
    """d1/d2 = durasi adegan. Timer mulai setelah VO soal selesai."""
    A = build_question_assets(q, cfg, lay, col)
    CW, X, y0 = lay.CW, lay.x, lay.top
    n = len(q["opts"])
    row_h, row_gap = A["row_h"], A["row_gap"]
    has_ex = A["excard"] is not None
    cta_h = A["cta_h"]

    STATIC = bool((cfg.get("format") or {}).get("static_scene1"))
    option_t = ([0.0 for _ in range(n)] if STATIC
                else [0.9 + 0.22 * i for i in range(n)])
    timer_start = 2.2
    timer_dur = int((cfg.get("format") or {}).get("detik_hitung")
                    or cfg["waktu_berpikir"] or 7)
    step_t = [2.2] if has_ex else []
    cta_t = (step_t[0] + 1.1) if step_t else 1.5
    S1 = 2.2 + timer_dur
    S2 = cta_t + 1.8

    if d1 is not None:
        S1 = max(4.0, float(d1))
        if voice_dur is not None and think is not None:
            timer_start = max(0.3, float(voice_dur) + 0.3)
            timer_dur = max(1, min(30, int(think)))
        else:
            timer_start = 0.3
            timer_dur = max(1, min(30, int(round(S1 - 1.1))))
    if d2 is not None:
        S2 = max(3.2, float(d2))
        step_t = [2.2] if has_ex else []
        if show_cta:
            if cta_at is not None:
                cta_t = max(1.4, min(S2 - 0.9, float(cta_at)))
            else:
                cta_t = min(S2 - 1.6, step_t[0] + 1.1) if step_t else max(1.9, S2 - 1.6)
        else:
            cta_t = None
    elif not show_cta:
        cta_t = None

    card_y = 180; opts_y = card_y + A["ch"] + 52; bar_y = card_y + A["ch"] + 18
    hint_y = opts_y + n * (row_h + row_gap) + 18
    c = q["ans"]

    def scene1(t):
        fr = bg_frame(bg, IN + t)
        if STATIC:
            # Frame 0 langsung lengkap: soal + semua opsi + ajakan komentar.
            blit(fr, A["h1"], 0, y0, 1)
            blit(fr, A["card"], X, y0 + card_y, 1)
            blit(fr, A["chip"], X + 36, y0 + card_y - 23, 1)
            for i in range(n):
                blit(fr, A["rows"][i], X, y0 + opts_y + i * (row_h + row_gap), 1)
            if A["cta_hint"] is not None:
                blit(fr, A["cta_hint"], (W - A["cta_hint"].shape[1]) // 2,
                     y0 + hint_y, 1)
        else:
            e = seg(t, 0, .5); blit(fr, A["h1"], 0, y0 + (1 - e) * -30, e)
            e = seg(t, .25, .6); blit(fr, A["card"], X, y0 + card_y + (1 - e) * 50, e)
            blit(fr, A["chip"], X + 36, y0 + card_y - 23 + (1 - e) * 50, e)
            for i, t0 in enumerate(option_t):
                e = seg(t, t0, .45)
                blit(fr, A["rows"][i], X + (1 - e) * 140, y0 + opts_y + i * (row_h + row_gap), e)
            if A["cta_hint"] is not None:
                ce = seg(t, 1.0, .5)
                blit(fr, A["cta_hint"], (W - A["cta_hint"].shape[1]) // 2,
                     y0 + hint_y + (1 - ce) * 30, ce)
        if t >= timer_start:
            e = seg(t, timer_start, .4)
            blit(fr, A["track"], X, y0 + bar_y, e)
            sisa = max(0.0, timer_start + timer_dur - t)
            frac = min(max(sisa / timer_dur, 0), 1)
            if frac > 0.02:
                blit(fr, A["fill"][:, :max(1, int(CW * frac))], X, y0 + bar_y, e)
            k = min(timer_dur, max(1, math.ceil(sisa)))
            blit(fr, A["digs"][k - 1], X + CW - 64 - 24, y0 + card_y - 32, e)
        return fr

    row_y = 254
    exp_y = 392
    if has_ex:
        cta_y = exp_y + A["eh"] + 24
    else:
        cta_y = row_y + row_h + 40

    def scene2(t):
        fr = bg_frame(bg, IN + S1 + t)
        e = seg(t, 0, .4); blit(fr, A["h2"], 0, y0 + (1 - e) * -30, e)
        hl = seg(t, .2, .5); out = seg(t, 1.8, .6); glide = seg(t, 1.8, .7)
        blit(fr, A["card"], X, y0 + card_y, 1 - out)
        blit(fr, A["chip"], X + 36, y0 + card_y - 23, 1 - out)
        blit(fr, A["strip"], X, y0 + card_y, out)
        cy0 = y0 + opts_y + c * (row_h + row_gap)
        for i in range(n):
            if i == c:
                continue
            blit(fr, A["rows"][i], X, y0 + opts_y + i * (row_h + row_gap), (1 - .7 * hl) * (1 - out))
        yy = cy0 + ((y0 + row_y) - cy0) * glide
        blit(fr, A["glow"], X - 80, yy - 80, hl * (.45 + .25 * math.sin(t * 5)))
        blit(fr, A["rows"][c], X, yy, 1 - hl); blit(fr, A["row_g"], X, yy, hl)
        if has_ex:
            ce = seg(t, 2.1, .6)
            if ce > 0:
                cy = y0 + exp_y + (1 - ce) * 70
                blit(fr, A["excard"], X, cy, ce); blit(fr, A["chip_pb"], X + 36, cy - 23, ce)
        if show_cta and cta_t is not None:
            cc = seg(t, cta_t, .5)
            if cc > 0:
                blit(fr, A["cta"], (W - A["cta"].shape[1]) // 2,
                     y0 + cta_y + (1 - cc) * 40 + 3 * math.sin(t * 4), cc)
        return fr

    timing = dict(S1=S1, S2=S2, step_t=step_t, option_t=option_t,
                  timer_start=timer_start, timer_dur=timer_dur,
                  cta_t=cta_t, n_opts=n, wt=timer_dur, has_ex=has_ex)
    if show_cta and cta_t is not None:
        bottom_extent = cta_y + cta_h
    elif has_ex:
        bottom_extent = exp_y + A["eh"] + 62
    else:
        bottom_extent = row_y + row_h + 62
    hint_extent = (hint_y + A["cta_hint_h"] + 24) if A["cta_hint"] is not None else 0
    extent = max(bottom_extent,
                 opts_y + n * (row_h + row_gap) + 62,
                 hint_extent)
    return scene1, scene2, timing, y0 + extent


def build_end_card(cfg, lay, col, bg, total_soal):
    """Kartu penutup: ajakan menulis skor di komentar (dipakai format pendek)."""
    M = cfg["merek"]
    FMT = cfg.get("format") or {}
    AM, NV = col["aksen"], col["tua"]
    WH = (255, 255, 255)
    CW, X, y0 = lay.CW, lay.x, lay.top
    DUR = 3.2

    img = Image.new("RGBA", (W, 780), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    label = (FMT.get("label_seri") or "").strip() or M.get("badge") or ""
    nomor = int(FMT.get("nomor_seri") or 0)
    if label:
        txt = f"{label} • PART {nomor}" if nomor else label
        f0 = F("Bold", 30)
        tw = f0.getlength(txt) + 64
        img.alpha_composite(shape(int(tw), 52, 26, fill=AM + (40,), outline=AM + (200,)), (int((W - tw) / 2), 0))
        d.text((W / 2, 26), txt, font=f0, fill=AM, anchor="mm")

    f, ls, size = fit("BERAPA SKOR KAMU?", "Bold", W - 120, 112, 64, 2, gap=1.08)
    lh = size * 1.08
    top = 132
    for k, line in enumerate(ls):
        d.text((W / 2, top + k * lh), line, font=f, fill=WH, anchor="mm")
    y_num = top + len(ls) * lh + 78
    d.text((W / 2, y_num), f"? / {total_soal}", font=F("Bold", 146), fill=AM, anchor="mm")
    cta_text = (FMT.get("cta_komentar") or "").strip() or "Tulis di komentar"
    sub_line = ("Jangan lupa ikuti halaman ini" if "ikuti" in cta_text.lower()
                else "Tulis jumlah jawaban benar kamu di komentar")
    d.text((W / 2, y_num + 128), sub_line,
           font=F("Medium", 34), fill=(222, 228, 250), anchor="mm")

    fc, lc, cta_size = fit(cta_text, "Bold", W - 260, 42, 26, 2, gap=1.2)
    lh_c = cta_size * 1.2
    cta_h = int(64 + len(lc) * lh_c)
    cw2 = int(max(fc.getlength(l) for l in lc) + 100)
    cy = int(y_num + 186)
    img.alpha_composite(shape(cw2, cta_h, 48, fill=AM), ((W - cw2) // 2, cy))
    y0c = cy + cta_h / 2 - (len(lc) - 1) * lh_c / 2
    for k, line in enumerate(lc):
        d.text((W / 2, y0c + k * lh_c), line, font=fc, fill=NV, anchor="mm")

    static = arr(img)

    def frame(t):
        fr = bg_frame(bg, 5 + t)
        e = seg(t, 0.05, 0.5)
        blit(fr, static, 0, y0 + 90 + (1 - e) * 60, e)
        return fr

    return frame, DUR


# ----------------------------------------------------------------- audio
def tone(f, d, dec, g=1, harm=0.3):
    tt = np.arange(int(d * SR)) / SR
    return g * (np.sin(2 * np.pi * f * tt) + harm * np.sin(2 * np.pi * 2 * f * tt)) * np.exp(-dec * tt)


def swoosh(rng, d, f0, f1, g):
    n_ = int(d * SR); nz = rng.standard_normal(n_); tt = np.arange(n_) / SR
    f = f0 + (f1 - f0) * (tt / d) ** 2; ph = 2 * np.pi * np.cumsum(f) / SR
    return g * (np.sin(ph) * .6 + nz * .15 * np.sin(np.pi * tt / d)) * np.sin(np.pi * tt / d) ** 1.5


def build_audio(path, T, IN, tm, voice, VO_AT, music, with_intro=True):
    n = int(SR * T); a = np.zeros(n); rng = np.random.default_rng(3)

    def add(t0, sig, g=1.0):
        i = int(t0 * SR)
        if i < 0 or i >= n:
            return
        a[i:i + len(sig)] += sig[:n - i] * g

    if music:
        chords = [(220, 261.6, 329.6), (174.6, 220, 261.6), (130.8, 164.8, 196), (196, 246.9, 293.7)]
        for k in range(int(T // 4.25) + 1):
            s = k * 4.25; d = 4.85; tt = np.arange(int(d * SR)) / SR
            env = np.minimum(tt / .8, 1) * np.minimum((d - tt) / .8, 1)
            sig = sum(np.sin(2 * np.pi * f * tt) + .4 * np.sin(2 * np.pi * f * 1.003 * tt) for f in chords[k % 4]) * env * (.035 + .01 * np.sin(2 * np.pi * .5 * tt))
            add(s, sig)
        for b in np.arange(IN, T, .5):
            add(b, tone(110 if int(b * 2) % 2 == 0 else 165, .4, 9, .05, .2))
    # sting intro hanya untuk adegan pembuka
    if with_intro:
        # sting mini-intro (~0,8 dtk)
        add(0.02, swoosh(rng, .22, 300, 1600, .18))
        add(0.05, tone(120, .42, 10, .30, .4))
        add(0.08, tone(1568, .32, 12, .10))
        for ts_, f in zip(tm.get("tag") or [], (988, 1175)):
            add(ts_, tone(f, .18, 14, .10))
        if tm.get("ex") is not None:
            add(tm["ex"], swoosh(rng, .18, 1600, 400, .10))
    # SFX opsi mengikuti timing visual opsi. Kalau semua opsi tampil di frame 0,
    # cukup satu bunyi reveal supaya tidak bertumpuk.
    option_t = tm.get("option_t") or [0.9 + 0.22 * i for i in range(tm["n_opts"])]
    if option_t and all(t0 <= 0.01 for t0 in option_t):
        add(IN + 0.05, tone(660, .20, 22, .12))
    else:
        for i, t0 in enumerate(option_t):
            add(IN + t0, tone(660 + 60 * i, .18, 25, .12))

    # SFX hitung mundur: satu bunyi per detik, tepat saat angka berubah
    ts0 = tm.get("timer_start", 2.2)
    tdur = max(1, int(tm.get("timer_dur", tm.get("wt", 7))))
    for k in range(tdur):
        last = (k == tdur - 1)
        add(IN + ts0 + k, tone(1400 if last else 1000, .12, 40, .22 if last else .16, 0))
    add(IN + ts0 + tdur, swoosh(rng, .35, 1200, 500, .10))

    s2 = IN + tm["S1"]
    add(s2 + .2, tone(784, 1.4, 3.2, .22)); add(s2 + .32, tone(1047, 1.4, 3.2, .22)); add(s2 + .46, tone(1319, 1.6, 3.0, .2))
    # SFX reveal pembahasan (hanya kalau ada kartu pembahasan)
    if tm.get("has_ex"):
        for ts in (tm.get("step_t") or [])[:1]:
            add(s2 + ts, tone(1175, .25, 14, .20))

    cta_t = tm.get("cta_t")
    if cta_t is not None:
        add(s2 + cta_t, tone(988, .4, 9, .18)); add(s2 + cta_t + .2, tone(1319, .5, 8, .15))
    if voice:
        w = wave.open(voice["wav"])
        v = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16).astype(float) / 32768
        duck = np.ones(n); i0 = int(VO_AT * SR)
        duck[max(0, i0 - int(.15 * SR)):i0 + len(v) + int(.2 * SR)] = .35
        a *= duck
        add(VO_AT, v / max(np.abs(v).max(), 1e-6) * .9)
    a *= min(1, .85 / max(np.abs(a).max(), 1e-6))
    a *= np.minimum(1, (T - np.arange(n) / SR) / 1.2)
    w = wave.open(path, "wb"); w.setnchannels(1); w.setsampwidth(2); w.setframerate(SR)
    w.writeframes((a * 32767).astype(np.int16).tobytes()); w.close()


def wav_duration(path):
    """Durasi file audio (detik), dibaca lewat wave standar."""
    try:
        w = wave.open(path, "rb")
        d = w.getnframes() / float(w.getframerate() or SR)
        w.close()
        return d
    except Exception:
        return 0.0


def _resample_wav(src, dst, sr=SR):
    run(["ffmpeg", "-v", "error", "-y", "-i", src, "-vn", "-ac", "1", "-ar", str(sr),
         "-c:a", "pcm_s16le", dst], "resample audio")


def _read_wav_mono(path):
    w = wave.open(path, "rb")
    x = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16).astype(np.float32) / 32768.0
    w.close()
    return x


def _write_wav_mono(path, arr, sr=SR):
    w = wave.open(path, "wb")
    w.setnchannels(1); w.setsampwidth(2); w.setframerate(sr)
    w.writeframes((np.clip(arr, -1, 1) * 32767).astype(np.int16).tobytes())
    w.close()


def _question_frame(question, niche_dict, cache_dir, background_image=None, t=None):
    """Render satu frame kartu soal tanpa encode video."""
    cfg = deep_merge(DEFAULT_CFG, {
        "platform": niche_dict.get("platform", "facebook_reels"),
        "merek": niche_dict.get("merek") or {},
        "warna": niche_dict.get("warna") or {},
        "waktu_berpikir": int(niche_dict.get("waktu_berpikir", 7)),
        "format": niche_dict.get("format") or {},
    })
    preset = PRESETS.get(cfg["platform"]) or PRESETS["facebook_reels"]
    lay = Lay(preset)
    col = {k: hexc(v) for k, v in cfg["warna"].items()}
    os.makedirs(cache_dir, exist_ok=True)
    bg = (build_bg_image(background_image, cfg["warna"], cache_dir)
          if background_image and os.path.exists(background_image)
          else build_bg(cfg["warna"], cache_dir))
    s1, _s2, tm, _bottom = build_question_scenes(question, cfg, lay, col, bg, 0.0)
    static = bool((cfg.get("format") or {}).get("static_scene1"))
    if t is None:
        t = 0.0 if static else 3.0
    return s1(min(max(float(t), 0.0), tm["S1"] - 0.2))


def render_question_frame(question, niche_dict, out_path, cache_dir,
                          background_image=None, t=None):
    """Simpan frame kartu soal ukuran penuh (dipakai sebagai thumbnail)."""
    fr = _question_frame(question, niche_dict, cache_dir, background_image, t)
    os.makedirs(os.path.dirname(str(out_path)) or ".", exist_ok=True)
    im = Image.fromarray(fr)
    ext = os.path.splitext(str(out_path))[1].lower()
    if ext in (".jpg", ".jpeg"):
        im.convert("RGB").save(out_path, "JPEG", quality=90, optimize=True)
    else:
        im.save(out_path)
    return out_path


def preview_question(question, niche_dict, out_path, cache_dir, t=None,
                     background_image=None):
    """Simpan pratinjau frame soal (tanpa render video) untuk halaman review."""
    fr = _question_frame(question, niche_dict, cache_dir, background_image, t)
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    Image.fromarray(fr).resize((540, 960), Image.LANCZOS).save(out_path)
    return out_path


def render_video(*, questions, audios, niche, out_path, work_dir, cache_dir,
                 music=True, with_intro=True, intro_audio=None, cover_image=None,
                 cover_sec=0.3, cta_audio=None, background_image=None, log=None):
    """Buat SATU video berisi banyak soal.

    with_intro=False: tanpa intro/cover, kartu soal pertama mulai di detik 0.
    """
    check_cancel()

    def say(msg):
        if log:
            log(msg)

    os.makedirs(work_dir, exist_ok=True)
    os.makedirs(cache_dir, exist_ok=True)
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    if not questions:
        raise ValueError("render_video butuh minimal satu soal")

    merek = dict(niche.get("merek") or {})
    warna = dict(niche.get("warna") or {})
    cfg = deep_merge(DEFAULT_CFG, {
        "platform": niche.get("platform", "facebook_reels"),
        "merek": merek, "warna": warna,
        "waktu_berpikir": int(niche.get("waktu_berpikir", 7)),
        "format": niche.get("format") or {},
    })
    fmt = cfg.get("format") or {}
    # Batch baru: frame 0 wajib sudah kartu soal, jadi intro logo dilewati.
    # (Niche tanpa_intro tetap berlaku untuk batch lama.)
    if fmt.get("cover_from_question"):
        with_intro = False
    preset = PRESETS.get(cfg["platform"]) or PRESETS["facebook_reels"]
    lay = Lay(preset)
    col = {k: hexc(v) for k, v in cfg["warna"].items()}
    bg = (build_bg_image(background_image, cfg["warna"], cache_dir)
          if background_image and os.path.exists(background_image)
          else build_bg(cfg["warna"], cache_dir))

    logo_p = path_in(HERE, merek.get("logo") or "assets/logo.png")
    if not os.path.exists(logo_p):
        die(f"Logo tidak ditemukan: {logo_p}")
    # intro sengaja固定 pendek; suara intro lama tidak dipakai lagi
    voice = None

    # Mode tanpa intro: lewati animasi intro dan frame cover, soal mulai di 0.
    # Batch baru: frame 0 sudah kartu soal, jadi tidak perlu segmen cover
    # terpisah. Thumbnail diambil dari frame 0 yang sama (cover_from_question).
    cover_from_question = bool((fmt or {}).get("cover_from_question"))
    use_cover = bool(with_intro and not cover_from_question
                     and cover_image and os.path.exists(cover_image))
    COVER = float(cover_sec) if use_cover else 0.0
    if with_intro:
        say("Membangun intro ...")
        check_cancel()
        intro_fn, intro_dur, itm = build_intro(cfg, lay, col, bg, cache_dir, voice)
    else:
        intro_fn, intro_dur = None, 0.0
        itm = dict(VO_AT=None, t_tag=[], ex=None)
    IN = COVER + intro_dur

    bg_ident = ""
    if background_image and os.path.exists(background_image):
        try:
            bg_ident = f"{os.path.abspath(background_image)}:{os.path.getmtime(background_image)}"
        except OSError:
            bg_ident = os.path.abspath(background_image)
    key = hashlib.md5(json.dumps([cfg["platform"], merek, warna, VERSION, INTRO_TIMING,
                                  os.path.getmtime(logo_p), bg_ident,
                                  voice and [voice["onset"], voice["p2"], voice["end"]]],
                                 sort_keys=True, default=str).encode()).hexdigest()[:10]
    intro_mp4 = None
    if with_intro:
        intro_mp4 = os.path.join(cache_dir, f"intro_{key}.mp4")
        with _CACHE_LOCK:
            if not os.path.exists(intro_mp4):
                say("Meng-encode animasi intro ...")
                encode_scene(intro_mp4, intro_fn, int(round(intro_dur * 30)), 30)

    cover_mp4 = None
    if use_cover:
        cover_mp4 = os.path.join(work_dir, "cover.mp4")
        run(["ffmpeg", "-v", "error", "-y", "-loop", "1", "-i", cover_image,
             "-t", f"{COVER:.3f}", "-r", "30", "-vf", "scale=1080:1920",
             "-c:v", "libx264", "-crf", "20", "-preset", "veryfast",
             "-pix_fmt", "yuv420p", cover_mp4], "encode cover frame")

    segments = []
    cursor = IN
    max_bottom = 0
    total_q = len(questions)
    for i, (q, a) in enumerate(zip(questions, audios), 1):
        check_cancel()
        q = dict(q, nomor=str(i), total=total_q)
        def clip(key):
            v = a.get(key) if isinstance(a, dict) else None
            return v["path"] if isinstance(v, dict) else v

        aud = {
            "soal": clip("soal"),
            "jawaban": clip("jawaban"),
            "bahas": clip("bahas"),
            "cta": cta_audio if i == len(questions) else None,
        }
        voice_dur = wav_duration(aud["soal"])
        think = max(2, min(30, int(fmt.get("detik_hitung") or cfg.get("waktu_berpikir") or 7)))
        d1 = max(3.6, voice_dur + think + 0.8)
        dur_jawab = wav_duration(aud["jawaban"]) if aud["jawaban"] else 0.0
        dur_bahas = wav_duration(aud["bahas"]) if aud["bahas"] else 0.0
        dur_cta = wav_duration(aud["cta"]) if aud["cta"] else 0.0
        cta_at = 0.30 + dur_jawab + JAWABAN_GAP + dur_bahas + CTA_GAP
        d2 = 0.30 + dur_jawab + (JAWABAN_GAP + dur_bahas if dur_bahas else 0.7) + 1.0
        if aud["cta"]:
            d2 = max(d2, cta_at + dur_cta + 0.8)
        d2 = max(5.0 if dur_bahas else 3.2, d2)
        s1, s2, tm, bottom = build_question_scenes(
            q, cfg, lay, col, bg, cursor, d1=d1, d2=d2,
            voice_dur=voice_dur, think=think, show_cta=(i == len(questions)),
            cta_at=cta_at)
        max_bottom = max(max_bottom, bottom)
        p1 = os.path.join(work_dir, f"s1_{i}.mp4")
        p2 = os.path.join(work_dir, f"s2_{i}.mp4")
        say(f"[{i}/{len(questions)}] encode soal {d1:.1f}s + jawab {d2:.1f}s")
        encode_scene(p1, s1, int(round(d1 * 30)), 30)
        encode_scene(p2, s2, int(round(d2 * 30)), 30)
        segments.append(dict(start=cursor, d1=d1, d2=d2, tm=tm, p1=p1, p2=p2, audio=aud, q=q))
        cursor += d1 + d2

    # Kartu skor penutup (hanya untuk format pendek yang diuji)
    if fmt.get("akhir_skor"):
        end_fn, end_dur = build_end_card(cfg, lay, col, bg, total_q)
        p_end = os.path.join(work_dir, "end.mp4")
        say(f"[akhir] encode kartu skor {end_dur:.1f}s")
        encode_scene(p_end, end_fn, int(round(end_dur * 30)), 30)
        segments.append(dict(start=cursor, d1=end_dur, d2=0, tm={}, p1=p_end, p2=None,
                             audio={}, q=None, end=True))
        cursor += end_dur
    T = cursor
    if max_bottom > H - preset["bottom"]:
        say(f"! konten melewati area aman (y={int(max_bottom)})")
    check_cancel()

    lst = os.path.join(work_dir, "list.txt")
    with open(lst, "w", encoding="utf-8") as f:
        files = ([cover_mp4] if cover_mp4 else []) + ([intro_mp4] if intro_mp4 else [])
        for s in segments:
            files.append(s["p1"])
            if s.get("p2"):
                files.append(s["p2"])
        for p in files:
            f.write("file '" + p.replace("\\", "/").replace("'", r"'\''") + "'\n")
    vid = os.path.join(work_dir, "vid.mp4")
    run(["ffmpeg", "-v", "error", "-y", "-f", "concat", "-safe", "0", "-i", lst,
         "-c", "copy", vid], "menyambung adegan")

    def overlay(dst, src, at):
        i = int(at * SR)
        if i < 0:
            src = src[-i:]
            i = 0
        if i >= len(dst) or src.size == 0:
            return
        n = min(len(src), len(dst) - i)
        dst[i:i + n] += src[:n]

    tm0 = dict(segments[0]["tm"], tag=itm["t_tag"], ex=itm["ex"])
    bed = os.path.join(work_dir, "bed.wav")
    # bed dibuat relatif terhadap awal mini-intro (0 saat tanpa intro), lalu
    # diberi silence sepanjang cover bila cover dipakai.
    build_audio(bed, T - COVER, intro_dur, tm0, None, itm["VO_AT"], music,
                with_intro=with_intro)
    arr = _read_wav_mono(bed)
    if COVER > 0:
        arr = np.concatenate([np.zeros(int(COVER * SR), dtype=np.float32), arr])

    for idx, s in enumerate(segments):
        if idx > 0 and not s.get("end"):
            sfx = os.path.join(work_dir, f"sfx_{idx}.wav")
            build_audio(sfx, s["d1"] + s["d2"], 0, s["tm"], None, None, False, with_intro=False)
            overlay(arr, _read_wav_mono(sfx), s["start"])
        if s.get("end"):
            continue
        aud = s["audio"]
        urut = [("soal", s["start"] + 0.30)]
        at0 = s["start"] + s["d1"] + 0.30
        if aud.get("jawaban"):
            urut.append(("jawaban", at0))
            urut.append(("bahas", at0 + wav_duration(aud["jawaban"]) + JAWABAN_GAP))
        else:
            urut.append(("bahas", at0))
        if aud.get("cta"):
            last_kind, last_at = urut[-1]
            urut.append(("cta", last_at + wav_duration(aud[last_kind]) + CTA_GAP))
        for kind, at in urut:
            src = aud.get(kind)
            if not src:
                continue
            rs = os.path.join(work_dir, f"tts_{idx}_{kind}.wav")
            _resample_wav(src, rs)
            overlay(arr, _read_wav_mono(rs), at)

    arr *= min(1.0, 0.92 / max(float(np.abs(arr).max()), 1e-6))
    arr *= np.minimum(1.0, (T - np.arange(len(arr)) / SR) / 1.0)
    check_cancel()
    final_wav = os.path.join(work_dir, "final.wav")
    _write_wav_mono(final_wav, arr)
    m4a = os.path.join(work_dir, "final.m4a")
    run(["ffmpeg", "-v", "error", "-y", "-i", final_wav, "-c:a", "aac", "-b:a", "160k", m4a],
        "encode audio")
    tmpf = out_path[:-4] + ".tmp.mp4"
    run(["ffmpeg", "-v", "error", "-y", "-i", vid, "-i", m4a, "-map", "0:v", "-map", "1:a",
         "-c:v", "copy", "-c:a", "copy", "-shortest", "-movflags", "+faststart", tmpf],
        "menggabung audio")
    os.replace(tmpf, out_path)
    return {"duration": round(T, 2), "size": os.path.getsize(out_path),
            "bottom": int(max_bottom), "soal": len(questions)}
