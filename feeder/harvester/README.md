# SRE Harvester — pengumpul data awal

> Bagian dari `feeder/` (baca `feeder/BACA.md` dulu). Harvester inilah yang
> membangun dataset awal graf (`data/sre.sqlite`: 97 peneliti, 7.068
> publikasi, Juli 2026). Sejak Agustus 2026 publikasi tambahan ditarik dari
> MySQL tim (`feeder/tarik_mysql.py`).
>
> Pasang sekali: `cd feeder/harvester && pip install -r requirements.txt && pip install -e .`
> (lalu salin `.env.example` ke `.env` dan `data/researchers.example.csv`
> ke `data/researchers.csv`).
>
> Jalankan dari folder ini (`cd feeder/harvester`): `config.yaml`, `.env`, dan
> `data/` dibaca relatif terhadapnya. Hasilnya dibawa ke graf dengan
> `feeder/harvester_ke_masukan.py`, lalu `feeder/muat_ke_arcadedb.py`.
>
> Bagian "Ekspor ke Neo4j" di bawah sudah **tidak berlaku**; target sekarang
> ArcadeDB.

Pengumpul data peneliti untuk **Smart Research Environment (SRE)** —
versi gabungan (pipeline andal + pencarian semantik).

Mengumpulkan profil + publikasi dari **SINTA**, **Google Scholar**, dan **Scopus**,
memperkaya abstrak dari **OpenAlex**, **Crossref**, **Semantic Scholar**, dan
**CORE**, lalu membangun **pencarian semantik peneliti** (expertise matching).

Output: SQLite + JSON/CSV siap **Neo4j**, plus index **ChromaDB** untuk pencarian.

## Yang membedakan versi gabungan ini

Menyatukan kekuatan dua basis kode:

**Dari pipeline (keandalan & keamanan):**
- Satu alur CLI: import → validate → harvest → enrich → coverage → export
- Checkpoint + `--resume`, cache SQLite, circuit breaker, rate-limit per host
- API key di `.env` (tidak pernah di kode)
- Deteksi data terpotong (`coverage`) dan pelacakan perubahan antar-run (`changes`)
- Dedup lintas sumber, model data terstruktur (DOI, venue, volume terpisah)

**Dari pendekatan tim (kelengkapan & kecerdasan):**
- **CORE** (core.ac.uk) sebagai sumber abstrak jurnal nasional Indonesia
- **Pencarian semantik** multilingual (Indonesia+Inggris) via ChromaDB:
  `embed` membangun index, `find-expert "topik"` mencari ahlinya
- Co-author + afiliasi diekspor sebagai node graph (`nodes_person_external.csv`)

---


## Kenapa dibangun seperti ini

Tiga masalah yang paling sering terjadi pada scraper akademik, dan cara proyek ini menanganinya:

### 1. Abstrak terpotong / tidak terbaca

**Penyebab:** halaman daftar publikasi (SINTA, Scholar, preview Scopus) memang hanya
menampilkan potongan abstrak. Ini bukan bug scraper — memang begitu HTML-nya.

**Solusi di proyek ini:** abstrak **tidak pernah** diambil dari halaman daftar.
Alurnya bertingkat (`enrich.py`):

```
DOI  →  OpenAlex (abstract_inverted_index)   ← utama, gratis, tanpa API key
     →  Crossref (field abstract, JATS XML)  ← cadangan
     →  Semantic Scholar (field abstract)    ← cadangan
     →  halaman detail sumber asli           ← upaya terakhir
```

Setiap abstrak disimpan bersama `abstract_source` sehingga Anda tahu asalnya.
Kalau semua gagal, publikasi tetap disimpan dengan `abstract = NULL` dan
ditandai di laporan `missing_report.csv` — tidak diam-diam hilang.

### 2. Rate limit (HTTP 429)

- **Token bucket per host.** Tiap domain punya jatah request/detik sendiri
  (lihat `config.yaml`). Scholar sengaja dibuat sangat lambat.
- **Menghormati header `Retry-After`.** Kalau server menyuruh tunggu 60 detik,
  klien benar-benar menunggu, bukan langsung mencoba lagi.
- **Exponential backoff + jitter** untuk 429/5xx.
- **API key opsional menaikkan kuota:** Semantic Scholar dan OpenAlex
  (polite pool via email) jauh lebih longgar bila diisi di `.env`.

### 3. Timeout & proses mati di tengah jalan

- **Cache HTTP di SQLite.** Setiap response sukses disimpan. Menjalankan ulang
  script tidak mengulang request yang sudah berhasil — jadi kalau mati di
  peneliti ke-45, run berikutnya lanjut dari sana dalam hitungan detik.
- **Checkpoint per (peneliti, sumber).** Tabel `job_state` mencatat status
  `pending / done / failed`. Gunakan `--resume` untuk melanjutkan.
- **Isolasi kegagalan.** Satu sumber gagal tidak menggagalkan yang lain.
  Scopus error → SINTA & Scholar tetap jalan.

---

## Catatan penting soal legalitas & keandalan sumber

| Sumber | Cara akses di proyek ini | Catatan |
|---|---|---|
| **Scopus** | **API resmi Elsevier** (`X-ELS-APIKey`) | Scraping HTML Scopus melanggar ToS. API key gratis untuk keperluan akademik, aktif bila diakses dari jaringan kampus yang berlangganan. |
| **Google Scholar** | `scholarly` (tidak resmi) | Tidak ada API resmi dan pemblokiran agresif. **Bukan sumber utama** di proyek ini — dipakai hanya untuk melengkapi sitasi/h-index. Aktifkan proxy bila perlu. |
| **SINTA** | Scraping HTML halaman publik | Tidak ada API publik. Selektor CSS ditaruh di `config.yaml` karena tampilan situs bisa berubah. |
| **OpenAlex** | API terbuka | Gratis, tanpa key, kuota besar. **Sumber cadangan utama** — bisa menggantikan Scholar. |
| **Crossref** | API terbuka | Untuk metadata DOI & sebagian abstrak. |
| **Semantic Scholar** | API resmi | **Ya, tetap berguna** — lihat bagian di bawah. |

### Apakah Semantic Scholar masih diperlukan?

**Ya, tapi posisinya diubah.** Kesalahan umum adalah menjadikannya sumber utama —
padahal kuota gratisnya kecil, sehingga sering kena 429. Di proyek ini ia jadi
**lapisan pengaya ketiga**, dipanggil hanya untuk publikasi yang abstraknya masih
kosong setelah OpenAlex dan Crossref. Hasilnya jumlah panggilan turun drastis.

Kelebihannya yang tidak dimiliki OpenAlex: `tldr` (ringkasan satu kalimat) dan
daftar referensi/sitasi yang rapi — keduanya berguna untuk RAG dan graph Anda nanti.

Kalau tetap sering kena limit: daftar API key gratis di
`https://www.semanticscholar.org/product/api`, lalu isi `S2_API_KEY` di `.env`.
Atau matikan saja lewat `config.yaml` (`sources.semanticscholar.enabled: false`) —
OpenAlex sendiri sudah menutup sebagian besar kebutuhan.

---

## Alur kerja (langkah demi langkah)

### Langkah 1 — Masukkan peneliti (pilih SATU cara)

**Cara A — Tempel link mentah, tanpa Excel.** Satu peneliti per baris atau blok;
sistem yang memilah mana Scopus/Scholar/SINTA/ORCID:

```bash
python -m sre_harvester.cli add-links -f links.txt --prefix PRSDI
# atau tempel langsung (akhiri Ctrl+D / Windows: Ctrl+Z lalu Enter):
python -m sre_harvester.cli add-links --prefix PRSDI
```

Isi `links.txt` boleh dicampur:

```
Budi Santoso | https://www.scopus.com/authid/detail.uri?authorId=123  https://scholar.google.com/citations?user=AbCdEfGhIjKl

Siti Contoh
https://www.scopus.com/authid/detail.uri?authorId=57000000001
https://scholar.google.com/citations?user=XyZaBcDeFgHi

https://sinta.kemdiktisaintek.go.id/authors/profile/6000001
```

Nama opsional. `add-links` menambah ke daftar yang ada dan melewati peneliti yang
ID-nya sudah masuk — aman dijalankan berulang, cocok untuk crawling otomatis.

**Cara B — Impor dari Excel** (bila datanya sudah berbentuk spreadsheet): lihat
"Impor Excel" di bawah. Keduanya memakai ekstraktor ID yang sama.

### Langkah 2 — Validasi & harvest

```bash
python -m sre_harvester.cli validate
python -m sre_harvester.cli harvest --only PRSDI001 -v   # uji 1 dulu
python -m sre_harvester.cli harvest --resume             # semua
```

---

## Sinkronisasi berkala & pelacakan perubahan

Setiap `harvest` dicatat sebagai satu **run**. Metrik (h-index, sitasi, jumlah
karya) tiap sumber disimpan bertanggal, jadi sistem tahu **apa yang berubah sejak
run sebelumnya** — inti "sinkronisasi mingguan". Di akhir harvest muncul tabel
"Perubahan Metrik"; riwayatnya dilihat dengan:

```bash
python -m sre_harvester.cli changes
```

Jadwalkan otomatis (Linux/Mac, `crontab -e`, tiap Senin 02:00):

```
0 2 * * 1  cd /path/sre-harvester && .venv/bin/python -m sre_harvester.cli harvest --resume >> data/cron.log 2>&1
```

**Soal "sinkron dengan data asli":** angka sitasi di Scopus, Scholar, dan SINTA
untuk orang yang sama memang berbeda karena sumber indeksnya beda — ini bukan
error. Tiap nilai disimpan beserta sumbernya (tabel `metric_history`), jadi Anda
bisa membandingkan lintas sumber dan memilih acuan, bukan memaksakan satu angka.

---

## Impor Excel (alternatif Cara B)

### Langkah 1 — Impor Excel jadi researchers.csv

**Link Scopus/Scholar/SINTA TIDAK diletakkan di dalam kode.** Semuanya masuk ke
`data/researchers.csv`, dan file itu dibuat otomatis dari Excel Anda:

```bash
python -m sre_harvester.cli import-excel \
  -f "Data_Peneliti_PRSDI.xlsx" \
  --prefix "Sheet1=PRSDI,PTI UB=UB" \
  --institution "Sheet1=BRIN - Pusat Riset Sains Data dan Informasi,PTI UB=Universitas Brawijaya"
```

Importer mengambil **ID** dari URL, bukan menyimpan URL mentah — karena ID itulah
yang dipakai API. Yang ditangani otomatis:

| Keadaan di Excel | Penanganan |
|---|---|
| `/authors/profile/6000001/?view=goog` | ID `6000001` diambil |
| `/authors/scopusanalysis/6018051` | ID `6018051` diambil (varian path) |
| Kolom Scopus berisi URL **Scholar** | dideteksi, dipindah ke kolom benar, dicatat |
| URL Scopus `authorNamesList.uri` (tanpa authorId) | ditandai "perlu diperbaiki manual" |
| `scholar.google.co.id` / `.com.vn` | diterima, hanya `user=` yang diambil |
| Nama bergelar `Ir. ... , S.ST., M.TI.` | disimpan 2 versi: asli + bersih untuk pencocokan |
| Inisial `M. Teduh Uliniansyah` | **tidak** dikira gelar (sudah diuji) |
| ID kembar antar peneliti | ditandai "kemungkinan salah salin" |

Hasil: `data/researchers.csv` + `data/import_report.csv` (daftar baris bermasalah).

### Langkah 2 — Validasi sebelum menarik data

```bash
python -m sre_harvester.cli validate
python -m sre_harvester.cli validate --online --sample 5   # uji 5 ID ke server
```

### Langkah 3 — Perbaiki baris bermasalah

Buka `data/import_report.csv`. Untuk URL Scopus yang bukan halaman penulis,
cari authorId yang benar lalu perbaiki di Excel, kemudian impor ulang.
Peneliti tanpa SINTA tetap bisa diproses lewat Scopus/OpenAlex.

### Langkah 4 — Uji satu peneliti dulu

```bash
python -m sre_harvester.cli harvest --only PRSDI001 -v
```

Ini penting untuk memverifikasi selektor SINTA masih cocok. Kalau SINTA
mengembalikan 0 publikasi padahal profilnya berisi, lihat bagian
"Kalau selektor SINTA berubah" di bawah.

### Langkah 5 — Jalankan penuh

```bash
python -m sre_harvester.cli harvest --resume
python -m sre_harvester.cli report
python -m sre_harvester.cli export --format neo4j
```

---

## Pengaman terhadap kendala saat scraping

| Kendala | Penanganan |
|---|---|
| **Abstrak terpotong** | Tidak pernah diambil dari halaman daftar; dicari ulang lewat DOI (lihat bagian di atas) |
| **HTTP 429 / rate limit** | Token bucket per host, patuh `Retry-After`, backoff + jitter |
| **Timeout** | Timeout terpisah connect/read, retry berjenjang |
| **Proses mati di tengah** | Cache SQLite + checkpoint; lanjut dengan `--resume` |
| **IP diblokir / API key salah** | **Circuit breaker**: setelah 5 kegagalan beruntun, sumber itu dimatikan untuk sisa run, sumber lain tetap jalan |
| **Ctrl+C** | Menyelesaikan peneliti yang sedang diproses lalu berhenti rapi; data tersimpan |
| **Satu sumber error** | Diisolasi — Scopus gagal tidak menggagalkan SINTA/OpenAlex |
| **Enrich gagal** | Publikasi yang sudah didapat tetap disimpan |
| **Data tidak lengkap** | `missing_report.csv` mendaftar publikasi tanpa abstrak/DOI/tahun/penulis |
| **Selektor SINTA berubah** | Selektor ada di `config.yaml`, plus perintah `debug-fetch` |
| **Publikasi ditulis 2 peneliti internal** | Tabel `authorship` terpisah — inilah sumber relasi CO_AUTHOR |

Ambang circuit breaker diatur di `config.yaml` → `http.circuit_breaker_threshold`.

---

## Memastikan tidak ada data yang terpotong

Setelah harvest, cek apakah ada peneliti yang datanya terpotong:

```bash
python -m sre_harvester.cli coverage
```

Ini membandingkan jumlah karya menurut metrik profil (`works_count` OpenAlex,
`document-count` Scopus) dengan jumlah yang benar-benar terambil. Kalau server
punya jauh lebih banyak daripada yang terambil, peneliti itu ditandai — biasanya
karena batas `max_results` (Scopus) atau `max_pages` (SINTA) di `config.yaml`
perlu dinaikkan. Hasil lengkap tersimpan di `data/output/coverage_report.csv`.

Batas bawaan sudah dinaikkan agar aman untuk peneliti senior: Scopus 5000 karya,
SINTA 50 halaman (~500 publikasi), OpenAlex 20.000 karya. Sumber juga otomatis
memberi peringatan di log bila totalnya melebihi batas.

---

## Pencarian semantik peneliti (expertise matching)

Setelah data terkumpul, bangun index lalu cari ahli berdasarkan topik —
bekerja lintas bahasa (query Inggris menemukan abstrak Indonesia, dan sebaliknya):

```bash
# sekali pasang dependensi tambahan
pip install sentence-transformers chromadb

# bangun index dari publikasi yang sudah terkumpul
python -m sre_harvester.cli embed

# cari peneliti paling relevan dengan sebuah topik
python -m sre_harvester.cli find-expert "deep learning untuk citra satelit"
python -m sre_harvester.cli find-expert "analisis sentimen bahasa Indonesia"
```

Hasilnya peneliti terurut berdasarkan kemiripan, lengkap dengan publikasi
pendukungnya. Ini fondasi fitur *Expertise Matching* di platform SRE.

Jalankan `embed` ulang setiap selesai harvest baru agar index ikut terbarui.

---

## Instalasi

```bash
python -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env             # isi OPENALEX_MAILTO minimal
python -m sre_harvester.cli doctor
```

## Menjalankan perintah lain

```bash
# cek konfigurasi & koneksi, tanpa mengambil data
python -m sre_harvester.cli doctor

# ambil semua peneliti dari semua sumber
python -m sre_harvester.cli harvest

# satu peneliti saja (untuk uji coba)
python -m sre_harvester.cli harvest --only UB001

# lanjutkan run yang terputus
python -m sre_harvester.cli harvest --resume

# hanya sumber tertentu
python -m sre_harvester.cli harvest --sources sinta,openalex

# lengkapi abstrak yang masih kosong saja
python -m sre_harvester.cli enrich

# ekspor untuk Neo4j
python -m sre_harvester.cli export --format neo4j

# laporan kelengkapan data
python -m sre_harvester.cli report
```

## Struktur proyek

```
src/sre_harvester/
├── cli.py            # perintah CLI (typer)
├── config.py         # baca config.yaml + .env
├── models.py         # skema data (pydantic)
├── http.py           # klien HTTP: rate limit, retry, cache
├── store.py          # SQLite: cache, publikasi, checkpoint
├── normalize.py      # bersihkan DOI, dedup, gabung antar sumber
├── enrich.py         # rantai pelengkap abstrak & metadata
├── pipeline.py       # orkestrasi keseluruhan
└── sources/
    ├── base.py       # antarmuka Source
    ├── sinta.py
    ├── scholar.py
    ├── scopus.py
    ├── openalex.py
    ├── crossref.py
    └── semanticscholar.py
```

## Kalau selektor SINTA berubah

Situs SINTA sesekali berubah tampilan. Jangan ubah kode — ubah `config.yaml`
bagian `sources.sinta.selectors`. Untuk memeriksa HTML aslinya:

```bash
python -m sre_harvester.cli debug-fetch --url "https://sinta.kemdiktisaintek.go.id/authors/profile/6012345" --save
# HTML tersimpan di data/debug/ untuk diperiksa
```

## Ekspor ke Neo4j

Skema graf kanon dimuat langsung lewat `load_to_neo4j.py` di root repo
(baca docstring-nya untuk daftar node/relasi lengkap: `Institusi`,
`Peneliti`, `Publikasi`, `Venue`, `Topik`):

```bash
python load_to_neo4j.py --dry-run     # cek data tanpa konek Neo4j
python load_to_neo4j.py               # muat semua peneliti
python load_to_neo4j.py --local-id PRSDI001 -v   # pilot 1 peneliti
```

`export --format neo4j` (CSV `nodes_researcher.csv`/`nodes_publication.csv`/dst.)
masih ada tapi **deprecated** — skema lama itu tidak sinkron dengan
`load_to_neo4j.py` dan tidak lagi termasuk di `export --format all`.
Jangan pakai keduanya berdampingan.
