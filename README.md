# VideoSoal Studio

Aplikasi web lokal untuk membuat video kuis vertikal (1080×1920) untuk Facebook Reels: multi-niche, database SQLite, CRUD API provider, AI penulis soal, TTS, render otomatis, dan paket publish lengkap.

## Pasang & jalankan

Prasyarat:

- Python 3.10+ (`python --version`)
- ffmpeg di PATH (`ffmpeg -version`) — wajib untuk render video

```bash
git clone <repo-url>
cd poin_cpns_generator
python -m venv .venv
```

Aktifkan venv lalu pasang dependensi:

```bash
# Windows
.venv\Scripts\activate
# macOS / Linux
source .venv/bin/activate

pip install -r requirements.txt
python run_web.py
```

Buka **http://127.0.0.1:8899**. Port bisa diubah lewat environment `VIDEOSOAL_PORT`.

Windows: setelah dependensi terpasang, cukup klik ganda **`jalankan_web.bat`** (tidak memasang ulang paket, hanya menjalankan).

First run otomatis membuat:

- `app/data/app.db` — database SQLite (schema dimigrasi otomatis)
- `storage/` — folder video, audio, thumbnail, background, cache
- `app/data/secret.key` — kunci enkripsi API key, dibuat saat API key pertama disimpan

Belum ada provider/niche default: tambah di menu **API Provider** dan **Niche**.

## API dikelola lewat web

Semua endpoint dan API key diatur di menu **API Provider** — tidak ada file `.env`.

- Tab **LLM** untuk 9Router, tab **TTS** untuk VoxCPM / Gemini / Google
- Form **modal** dengan tombol **Test koneksi** (hasilnya ditampilkan, penyimpanan tetap bisa dilakukan). Untuk LLM, **Test mengirim chat completion sungguhan** (bukan hanya daftar model) dan menampilkan model + latensinya.
- **API key terenkripsi** di database (Fernet); kunci enkripsi di `app/data/secret.key`
- Endpoint tanpa key: centang **"Tanpa API key (hanya pakai endpoint)"**

⚠️ **Backup `app/data/app.db` dan `app/data/secret.key` bersamaan.** Jika `secret.key` hilang, API key tidak bisa dibaca lagi.

### 9Router
```powershell
9router --host 127.0.0.1
```
Di menu API Provider → LLM, pastikan `9Router (Lokal)` aktif dengan base URL `http://localhost:20128/v1`, API key dari dashboard (atau centang "Tanpa API key" kalau auth dimatikan), dan **model/combo yang sehat** — saat ini `free`. Combo tertentu bisa tetap terdaftar di `/models` tetapi chat-nya menggantung; klik **Test** untuk memastikan chat benar-benar merespons. Permintaan soal dipotong maksimal 10 soal per panggilan dengan timeout baca 180 detik.

### VoxCPM2 (Colab)
Jalankan notebook `TTS_with_Tunelling.ipynb`, salin URL `*.trycloudflare.com`, lalu update **Base URL** di menu API Provider setiap sesi Colab dimulai. Tombol **Test** memanggil `GET /health`.

## Alur pakai

1. **Dashboard** → pilih niche secara manual (dropdown mulai dari `-- Pilih niche --`). Tombol AI/Import
   diblokir sampai niche dipilih; ada validasi di browser dan di server. Lalu pilih salah satu:
   - **Buat dengan AI**: isi **soal per video** (1–10), **jumlah video** (1–20), dan catatan AI
   - **Import soal**: isi **soal per video**, unduh template, lalu unggah file `.xlsx`/`.csv`
2. AI (9Router) menulis soal, **atau** soal dibaca dari file. Tiap video punya fokus/topik berbeda.
   Import langsung masuk ke review tanpa membuat job.
3. **Wizard** → review soal per video, lihat pratinjau, edit, lalu *Setujui*
4. **Generate video** → satu job background per batch: TTS → render → paket publish
5. **Hasil Video** → berisi **daftar batch**. Klik **Lihat video** untuk membuka video-video milik batch itu,
   lalu putar/download MP4, salin caption, unduh thumbnail

### Satu batch = satu job
- Setiap batch hanya punya **satu job**. Menekan **Generate** lagi tidak membuat job baru — job yang sama
  di-reset dan dijalankan ulang (tombol berubah jadi **"Ulangi produksi"** saat job `done`/`error`/`cancelled`)
- Job yang masih `queued`/`running` tidak bisa diulang atau dihapus sampai selesai
- **Batalkan produksi** menghentikan job yang sedang berjalan: ffmpeg dimatikan, status job menjadi
  `cancelled`, batch kembali ke `review`, dan data soal tetap utuh. Video yang sudah selesai dirender
  tetap disimpan; video yang belum selesai dibuang. Setelah itu batch bisa dijalankan ulang lewat
  **Ulangi produksi** (render ulang membersihkan hasil lama job tersebut)
- **Hapus batch** menghapus batch beserta job, soal, video, paket publish, audio TTS, thumbnail, dan file temp
  yang terkait. Video lama tanpa batch tetap bisa dikelola lewat kartu **"Arsip tanpa batch"**

Produksi yang belum selesai tidak hilang: kartu **"Produksi belum selesai"** di dashboard muncul untuk
batch berstatus `draft/review/approved/processing/error`. Klik **Lanjut review** atau **Lanjut produksi**
untuk melanjutkan. Job yang tertinggal saat aplikasi ditutup otomatis di-antrekan ulang saat startup.

### Format video & snapshot per batch
Di menu **Niche** tersedia pengaturan format yang dipakai saat batch dibuat:

| Pengaturan | Pilihan | Efek |
|---|---|---|
| Jumlah opsi | 3 / 4 / 5 | 3 opsi → baris jawaban lebih besar, soal maks 90 karakter |
| Pembahasan | `none` / `fakta` / `penuh` | `none`: kartu & audio pembahasan dilewati; `fakta`: satu kalimat; `penuh`: paragraf + `Jadi,` |
| Detik hitung | 1–30 | lama timer mundur (format pendek: 4 detik; format lama mengikuti `waktu_berpikir` niche) |
| Label seri + nomor awal | teks + angka | badge `LABEL • PART n`; `n` naik tiap video dalam batch |
| Skor akhir | on/off | kartu penutup "BERAPA SKOR KAMU?" selama 3,2 detik |
| CTA komentar | teks | dipakai di caption, komentar pin, dan kartu akhir |
| Awal video | `Dengan intro + cover` / `Tanpa intro & cover` | **batch baru format pendek** selalu mulai dari kartu soal di detik 0 (intro logo & cover terpisah dilewati); pengaturan ini hanya berlaku untuk batch lama / format panjang |

Tiap batch menyimpan **snapshot format** (`format_meta`) saat dibuat. Batch lama yang dibuat sebelum
fitur ini sengaja tetap dirender **5 opsi + pembahasan penuh**, meskipun pengaturan niche sudah diubah.
Hal yang sama berlaku untuk awal video: batch lama tanpa kunci `tanpa_intro` tetap memakai intro + cover.
Jadi video dan soal lama tidak berubah; perbandingan performa tetap valid.

### Label & tema per video (batch baru format pendek)

Batch baru format pendek memakai **satu tema per video**, dan label di dalam video mengikuti isinya:

- Tema dideteksi deterministik dari `topik` (bobot 3), `judul`/`soal` (bobot 2), dan opsi (bobot 1).
  Tema yang dikenali: **KUIS KULINER, KUIS MUSIK, KUIS TEMPAT, KUIS TOKOH, KUIS PERISTIWA,
  KUIS BUDAYA, KUIS SEJARAH**.
- Saat generate, soal yang temasnya berbeda dari mayoritas video otomatis diganti, supaya tidak ada
  video `KUIS SEJARAH` yang isinya rendang atau suling. Kalau soal benar-benar ambigu, label niche
  dipakai apa adanya (untuk niche non-tema) atau tema cadangan niche (mis. Dapur → kuliner).
- Tema yang sama dipakai untuk **badge/label di video, judul, caption, hashtag, teks thumbnail,
  dan query background** — jadi tidak ada lagi label yang menempel dari niche saat isinya beda tema.
- Background mengikuti tema (kuliner = makanan/pasar, musik = alat musik/pentas, tempat = lokasi,
  tokoh = arsip/suasana, peristiwa = arsip/sejarah, budaya = kain/tari/tradisi). Query yang tidak
  nyambung ditolak dan diganti query tema.
- **Frame 0 = kartu soal lengkap** (label + soal + 3 opsi + ajakan `JAWAB A/B/C DI KOMENTAR`).
  Tidak ada intro logo dan tidak ada segmen cover terpisah; thumbnail diambil dari frame 0 yang sama.
- Kartu soal memakai **kartu terang + teks besar** agar kontras di atas foto apa pun.

**Eksperimen Reels Langsung Ngerti (Sejarah Indonesia):** Minggu 1 = 5 soal, 3 opsi, tanpa pembahasan,
timer 4 detik, label `KUIS SEJARAH`, CTA `Tulis skormu di komentar & ikuti halaman ini untuk kuis berikutnya`
(juga dipakai voice, caption, komentar pin, dan kartu akhir; kartu akhir mendukung 2 baris). Prompt niche sudah
diubah ke **semua soal mudah** (3 pertama sangat mudah, dua terakhir paling tinggi sedang ringan,
dilarang hafalan sempit) tapi **tetap memuat konteks** (waktu/tempat/kategori) dalam satu kalimat
**40–90 karakter** untuk format 3 opsi — soal yang terlalu pendek ditolak otomatis dan AI diminta
menulis ulang, supaya penonton paham tanpa mikir panjang dan tidak scroll. Minggu 2 menguji
A = 5 soal tanpa pembahasan, B = 10 soal tanpa pembahasan, C = 5 soal + satu fakta. Ambil keputusan
dari **median 4–5 video per varian**, bukan dari views: hold 3 detik ≥30%, retensi rata-rata ≥15%,
komentar ≥5 per 1.000 tayangan. Video lama tidak dihapus supaya bisa jadi pembanding.

**Format pendek juga aktif untuk Dapur & Rumah Tangga (`KUIS DAPUR`) dan Keuangan & Hemat (`KUIS HEMAT`):**
3 opsi, tanpa pembahasan, timer 4 detik, skor akhir, dan CTA yang sama. Prompt keduanya dipangkas jadi
skenario/hitungan konkret satu kalimat 40–90 karakter dengan konteks sehari-hari, tetap mudah, tanpa
bergantung pada pembahasan. Batch lama (sebelum perubahan ini) tetap 5 opsi + pembahasan penuh lewat
snapshot `format_meta`.

### Soal & pembahasan: singkat tapi jelas
- **Soal:** 1 kalimat, maks **120 karakter** (**40–90** untuk soal 3 opsi yang dibuat AI), sebut
  subjek/entitas eksplisit **dan satu konteks singkat** (waktu/tempat/kategori/peristiwa), diakhiri `?`
- **Pembahasan:** wajib hanya untuk mode `penuh`; **satu paragraf tunggal**, maks **140 karakter** —
  fakta kunci (sebut subjek + nama/angka) diikuti kesimpulan diawali `Jadi, ...` yang menyebut jawaban benar
- Sistem otomatis menolak pembahasan yang kepanjangan, tidak memuat `Jadi,`, atau jawabannya tidak muncul
  pada mode `penuh`. Mode `fakta` cukup satu kalimat; mode `none` tidak memerlukan pembahasan.
- Pembahasan tampil sebagai **satu blok paragraf** (tanpa langkah bernomor)
- Mode `penuh`/`fakta`: **4 clip audio** — **pertanyaan → jawaban → pembahasan → CTA**.
  Mode `none`: **3 clip** — **pertanyaan → jawaban → CTA**. Jeda dijamin oleh timeline
  (**0,7 dtk** setelah jawaban, **0,5 dtk** sebelum CTA), bukan bergantung pada word-timing provider
- **Voice CTA adalah aset per niche**: dibuat otomatis sekali dari teks CTA, disimpan sebagai
  `<slug>_cta.wav`, lalu dipakai ulang di semua video. Bisa di-upload atau dibuat ulang di menu **Niche**
- Di wizard, pembahasan diedit lewat **satu textarea** (bukan lagi Langkah 1–4)

### Import soal dari Excel/CSV
Di dashboard, tab **Import soal** menerima file `.xlsx` atau `.csv` (maks **2 MB**, **200 soal**).
Tombol **Template Excel** mengunduh file dengan dua sheet: **Soal** (header siap isi) dan **Petunjuk**
(aturan + contoh baris).

| Kolom | Wajib | Aturan |
|---|---|---|
| `topik` | tidak | 3–6 kata entitas; dipakai mendeteksi soal mirip |
| `judul` | tidak | nama pendek kartu soal |
| `soal` | ya | 12–120 karakter (**90** untuk 3 opsi), memuat subjek + konteks singkat, diakhiri `?` (ditambahkan otomatis bila lupa) |
| `opsi_a` … `opsi_d` | ya untuk 5 opsi | 3 opsi cukup `A`–`C`; template menyembunyikan kolom `D`/`E` |
| `opsi_e` | tidak | kosongkan bila 4 opsi atau lebih kecil |
| `jawaban` | ya | huruf sesuai opsi yang diisi (angka juga diterima), harus ada di opsi |
| `pembahasan` | hanya untuk `penuh` | paragraf ≤140 karakter, wajib memuat `Jadi,` dan kata kunci jawaban; opsional untuk `none`/`fakta` |

- **Jumlah video otomatis**: `ceil(jumlah soal / soal per video)`. Video terakhir boleh berisi lebih sedikit
  soal. Batas tetap **20 video** dan **soal per video 1–10**.
- Semua baris divalidasi lebih dulu. Jika ada error, **tidak ada batch yang dibuat**; halaman error
  menampilkan nomor baris dan masalahnya.
- **Topik mirip ≥0,72 tetap diizinkan** untuk import, tetapi dihitung sebagai peringatan di `catatan` batch
  dan pada pesan sukses.
- Header alternatif tetap dikenali: `pertanyaan`, `kunci`/`kunci_jawaban`, `penjelasan`, `pilihan_a`/`a`,
  dan seterusnya. Nama kolom tidak peka huruf besar/kecil.
- CSV mendukung pemisah `,` atau `;` dan UTF-8 BOM.

### Anti-soal-berulang
Tiap soal punya field `topik`. Sebelum generate, sistem mengirim semua topik lama di niche yang sama sebagai larangan. Topik dengan kemiripan ≥0,72 dibuang otomatis dan AI diminta generate ulang. Khusus **import**, topik mirip tetap masuk tetapi diberi peringatan (tidak membatalkan import). Field **Topik** bisa dikoreksi manual di wizard.

### Urutan video
Untuk **batch baru format pendek**: frame 0 langsung kartu soal (label tema, soal, 3 opsi, dan
`JAWAB A/B/C DI KOMENTAR`) → VO baca soal → timer 4 detik → jawaban benar → soal berikutnya →
CTA di akhir → kartu skor (bila diaktifkan). Tidak ada pembahasan, intro logo, atau cover terpisah.
Untuk **batch lama**: default cover 0,3 detik → mini-intro ±1 detik → soal muncul (~1,25 detik);
dengan **Awal video = Tanpa intro & cover**, kedua bagian itu dilewati dan soal pertama muncul di detik 0.
Badge seri dan chip `SOAL n / total` mengikuti snapshot format batch.

## Paket publish otomatis

Tiap video otomatis mendapat:
- **Judul hook** Facebook (≤60 karakter) yang menyebut topik konkret video
- **Caption 2 baris** untuk batch baru format pendek: baris 1 berisi jumlah soal + tema + 3 topik
  konkret, baris 2 `Jawab A/B/C di komentar, kunci jawaban ada di komentar pin.`
  (batch lama tetap caption 3 baris dengan CTA niche)
- **Komentar pin** berisi kunci jawaban (`Kunci jawaban: 1A 2A ...`) dan CTA yang sama
- **Keywords** 5–8 frasa untuk arsip/internal
- **Thumbnail 1080×1920 JPG** di `storage/thumbnails/`. Batch baru format pendek memakai **frame kartu
  soal pertama (detik 0)** sebagai thumbnail, jadi thumbnail sama persis dengan frame 0 video. Batch lama
  tetap memakai desain hook text + badge seri/part.

Judul, baris caption, dan teks thumbnail memakai **rotasi deterministik per video** (stabil kalau paket
di-regenerate), sehingga tidak ada pengulangan kalimat generik atau angka slash seperti `5/5`.
Hashtag selalu 3: **`#LangsungNgerti`** + tag seri tema (`#KulinerNusantara`, `#AlatMusikNusantara`,
`#WisataNusantara`, dst.) + tag topik. Perubahan ini hanya berlaku untuk **paket baru / Buat ulang paket**;
paket lama tidak ditulis ulang.

Thumbnail batch baru adalah frame 0 kartu soal, jadi tidak ada cover branding terpisah di awal video.
Di halaman Hasil Video Anda bisa menyalin judul/caption/komentar pin, mengunduh thumbnail, atau
**Buat ulang paket**. Preview thumbnail memakai cache-buster berdasarkan mtime file, jadi langsung
diperbarui setelah regenerate tanpa hard refresh. Untuk batch lama, tombol **Perbarui cover video**
mengganti hanya 0,3 detik pertama MP4 dengan thumbnail terbaru (sisa video tidak dirender ulang, audio
asli tetap dipertahankan); MP4 lama dibackup ke `storage/tmp/backup/` lebih dulu. Untuk batch baru,
tombol itu menampilkan pesan bahwa cover sudah memakai frame soal. Tombol
**↓ Export CSV performa** mengunduh `performa_reels.csv`: berisi data tiap video (batch, part, durasi,
jumlah soal/opsi, mode pembahasan, judul, caption) plus kolom metrik Meta yang masih kosong
(`views`, `tayangan_3_detik`, `hold_3s_persen`, `rata_rata_tonton_detik`, `retensi_persen`, reaksi,
komentar, bagikan, pengikut baru, catatan) untuk diisi manual dari Meta Business Suite.

Contoh: niche Trivia, 5 soal/video × 10 video = 50 soal → 10 file MP4.

## Background foto stok

Default baru memakai foto stok, bukan gradien yang sama untuk semua video:

1. Isi **API Provider → Gambar — background**: tambah provider `pexels` dan/atau `pixabay`,
   tempel API key gratis, lalu centang **Aktif**. Tanpa key, produksi tetap jalan dengan gradien.
2. Di menu **Niche**, isi **Arahan tema background (opsional)**, misal
   `sejarah Indonesia, arsip lama, bangunan kolonial, suasana hangat`. Ini hanya arahan, bukan satu
   kata kunci tetap. Pilih mode **Otomatis** atau **Warna saja**.
3. Saat produksi batch, LLM menyusun 2–3 query pencarian berbeda per video. Pada batch baru format
   pendek, query wajib mengikuti tema video (kuliner/musik/tempat/tokoh/peristiwa/budaya/sejarah);
   query yang tidak nyambung ditolak dan diganti query tema. Rencana disimpan di
   `batch.background_plan`, jadi stabil kalau batch diproduksi ulang.
4. Foto dicari ke Pexels lalu Pixabay, difilter (portrait, tanpa teks/poster/logo/screenshot),
   diunduh ke `storage/backgrounds/<provider>/`, dan dicatat author/URL sumbernya.
5. Dalam satu batch tidak boleh ada background yang sama. Aset yang belum pernah dipakai
   diprioritaskan; reuse hanya lintas batch kalau stok habis.
6. Background dipakai di intro, semua frame soal, kartu skor, dan thumbnail. Video lama tanpa
   `background_id` tetap memakai gradien dan **tidak** dirender ulang otomatis.

Tombol **Ganti background** di paket publish membuka 3 kandidat baru khusus video itu (query dibuat
LLM). Setelah dipilih, video dirender ulang memakai audio TTS lama, MP4 lama dibackup ke
`storage/tmp/backup/`, dan thumbnail ikut diperbarui. Batch/video lain tidak disentuh.

Pin komentar memakai format `Kunci jawaban: ...` untuk paket baru. Paket batch **#19 dan #20**
dimigrasikan sekali ke format ini; paket lain tidak diubah.

## Menu

| Menu | Fungsi |
|---|---|
| Dashboard | Statistik + mulai produksi (AI atau import soal) |
| Niche | CRUD niche: tagline bebas, badge, warna, logo, prompt AI, pengaturan format video |
| API Provider | Tab LLM/TTS/Gambar, CRUD modal, test koneksi, key terenkripsi, prioritas & cooldown |
| Hasil Video | Daftar batch → video per batch, pratinjau, download, hapus batch, paket publish, export CSV performa |

## Fallback provider

Provider diurutkan dari prioritas terkecil. Yang gagal/limit diberi cooldown 15 detik untuk gangguan jaringan/timeout, 30 detik untuk error umum, dan 120 detik untuk rate-limit, lalu sistem lanjut ke provider berikutnya. Jika semua provider sedang cooldown, provider pertama tetap dicoba (tidak gagal instan).

```text
LLM   : 9Router
TTS   : VoxCPM2 Colab → Gemini TTS → Google Cloud TTS
Gambar: Pexels → Pixabay
```

## Struktur

```text
app/
  main.py              aplikasi FastAPI + halaman
  models.py            tabel SQLite (SQLAlchemy)
  core/render.py       renderer Pillow+ffmpeg
  providers/           adapter LLM, TTS, gambar + fallback chain
  services/            generator soal, import Excel/CSV, TTS, background, worker, paket publish
  routers/             endpoint CRUD & wizard
  templates/           Jinja2 + UI
  static/              CSS design system + JS
storage/               logo, audio, video, thumbnail, background, cache, tmp
app/data/app.db        database SQLite
app/data/secret.key    kunci enkripsi API key
```

### Penyimpanan video

Video disimpan per niche, lalu per batch:

```text
storage/video/<niche>/batch_<id>/batch_<nomor video>.mp4
```

Contoh: `storage/video/sejarah_indonesia/batch_7/batch_1.mp4`, `batch_2.mp4`, dst.
Saat aplikasi dijalankan, video lama yang tercatat di database otomatis dipindahkan ke struktur ini.
File lama yang tidak tercatat di database dibiarkan apa adanya.

### Render paralel
Dalam satu batch, **maksimal 2 video dirender bersamaan** (`ThreadPoolExecutor`). Tiap video punya session
database, folder kerja, dan nama file sendiri; panggilan TTS diserialkan agar tidak memicu 429.
GPU tidak dipakai: di mesin ini Intel Iris Xe + `h264_qsv` justru lebih lambat dari `libx264`,
dan beban utama ada di pembuatan frame (Pillow/NumPy) yang tetap CPU-bound.

## Troubleshooting

- **Halaman kosong / 500** → lihat terminal tempat `run_web.py` berjalan
- **Job error "Semua provider gagal"** → cek `last_error` di menu API Provider, lalu tombol **Test**
- **Video tidak berubah setelah ganti logo/warna** → hapus `storage/tmp/cache/`
- **Soal lama muncul lagi** → pastikan field **Topik** di wizard sudah spesifik; sistem otomatis membuang kemiripan ≥0,72
- **Port 8899 dipakai** → set `VIDEOSOAL_PORT=9000`
