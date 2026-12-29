# feeder/ — Memasukkan data ke graf

Alur dari pengumpulan data sampai graf siap dipakai:

    harvester/ (sre.sqlite) -> harvester_ke_masukan.py --+
                                                         +-> berkas JSON
    MySQL tim               -> tarik_mysql.py -----------+
        -> muat_ke_arcadedb.py -> tetapkan_topik.py -> bangun_ulang.sh

Graf awal dibangun dari dua sumber ini: harvester (Juli 2026, 97 peneliti)
lalu MySQL tim (sejak Agustus 2026), disusul pembersihan identitas dan
duplikat. Pemuat dan kunci di folder ini mengikuti konvensi graf itu: saat
diuji, 5.665 dari 5.817 publikasi harvester langsung dikenali sebagai
publikasi yang sudah ada.

| Langkah | Berkas | Hasil |
|---|---|---|
| 1a. Harvest | `harvester/` | profil dan publikasi dari SINTA, Scopus, Google Scholar, OpenAlex; abstrak dari OpenAlex, Crossref, Semantic Scholar, CORE, DOAJ, Garuda (`sre.sqlite`) |
| 1b. Ke format masukan | `harvester_ke_masukan.py` | berkas JSON format masukan |
| 2. Tarik dari MySQL tim | `tarik_mysql.py` | berkas JSON format masukan |
| 3. Muat ke ArcadeDB | `muat_ke_arcadedb.py` | Publikasi, Peneliti, Venue, MENULIS, TERBIT_DI, BERAFILIASI; peneliti internal baru beserta unit kerjanya |
| 4. Tempatkan ke topik | `tetapkan_topik.py` | MEMBAHAS ke 81 topik yang ada, MASUK_KATEGORI (ASJC) |
| 5. Lapisan turunan | `bangun_ulang.sh` | BIDANG_KEAHLIAN, SEBIDANG, KOLABORASI, vektor abstrak, pemeriksa view |

Langkah 3 dan 4 bawaannya dry-run: menampilkan rencana tanpa menulis.
Tambahkan `--tulis` untuk benar-benar menulis. Setiap penulisan dicatat di
`feeder/log/` (tidak ikut repo) dan bisa dibatalkan dengan `--kembalikan`.

## Persiapan

```bash
.venv/bin/pip install -r requirements_pipeline.txt
cp .env.example .env      # isi ARCADEDB_* (akun yang boleh menulis) dan MYSQL_*
```

Harvester punya lingkungan, `.env` (kunci API), dan daftar peneliti sendiri;
lihat `harvester/README.md`. Daftar peneliti diisi di
`harvester/data/researchers.csv` dengan format `researchers.example.csv`, atau
dibuat dari tautan profil dengan `add-links`.

## Menambah data

```bash
# 1. harvest peneliti baru (dari folder harvester), lalu ubah ke format masukan
cd feeder/harvester && python -m sre_harvester.cli harvest --only PTIUB099 && cd ../..
.venv/bin/python feeder/harvester_ke_masukan.py --sqlite feeder/harvester/data/sre.sqlite \
    --keluaran data/baru.json --hanya PTIUB099

# 2. atau tarik data MySQL (semua, atau hanya id di atas angka tertentu)
.venv/bin/python feeder/tarik_mysql.py --keluaran data/baru.json --sejak-id 9000

# beri local_id pada penulis internal di data/baru.json (lihat "Identitas peneliti")

# 3. muat: lihat rencana, lalu tulis
.venv/bin/python feeder/muat_ke_arcadedb.py --masukan data/baru.json
.venv/bin/python feeder/muat_ke_arcadedb.py --masukan data/baru.json --tulis

# 4. tempatkan ke topik: lihat rencana, lalu tulis
.venv/bin/python feeder/tetapkan_topik.py
.venv/bin/python feeder/tetapkan_topik.py --tulis

# 5. lapisan turunan, lalu restart server visual
bash feeder/bangun_ulang.sh
```

Dosen baru: siapkan CSV seperti `contoh_peneliti_baru.csv` lalu tambahkan
`--peneliti-baru dosen_baru.csv` pada langkah 3. Unit kerja dan institusi yang
belum ada ikut dibuat.

Data dari sumber lain (bukan MySQL) cukup disusun dalam format masukan di
bawah, lalu mulai dari langkah 3.

## Format masukan

Daftar JSON; satu rekaman per publikasi. Contoh lengkap: `contoh_masukan.json`.

| Medan | Wajib | Keterangan |
|---|---|---|
| `judul` | ya | |
| `penulis` | ya | daftar `{nama, local_id?, affiliation?, orcid?, scopus_id?}` |
| `abstrak` | tidak | tanpa abstrak, publikasi dimuat tetapi tidak diberi topik |
| `tahun`, `doi`, `venue`, `issn`, `tipe`, `sitasi` | tidak | |

Kunci publikasi (`dedup_key`) mengikuti data awal: `doi:<doi>` bila ada DOI,
selain itu `ty:<judul tanpa tanda baca, 80 huruf>:<tahun>`. Publikasi dilewati
bila kuncinya, DOI-nya, atau 90 huruf pertama judulnya sudah ada di graf.

## Data harvester lama

`sre.sqlite` dari Juli 2026 jangan dimuat ulang seluruhnya. Dry-run terhadap
graf sekarang menyisakan 152 publikasi "baru". Kemungkinan besar itu publikasi
yang dulu sengaja dibuang saat pembersihan (tanpa topik, salah atribusi,
duplikat); belum diperiksa satu per satu. Pakai `--hanya`
untuk peneliti yang memang baru di-harvest.

`harvester_ke_masukan.py` juga melewati publikasi yang hanya ditemukan lewat
Google Scholar (1.251 di data lama), karena Scholar mencocokkan karya ke profil
berdasarkan nama.

## Identitas peneliti

Penulis **tidak pernah** dicocokkan ke peneliti internal berdasarkan nama.
Pencocokan nama pernah memberi satu peneliti 957 publikasi palsu, dan dua
peneliti bernama umum pernah tercampur karya orang lain. Karena itu:

- Penulis internal ditandai dengan `local_id`. Dari harvester, `local_id`
  berasal dari profil tempat publikasi ditemukan; dari MySQL harus diisi manual (mis. `PTIUB001`) di berkas
  masukan. `local_id` yang tidak ada di graf membuat skrip berhenti.
- Penulis tanpa `local_id` dimuat sebagai peneliti eksternal `ext:<slug nama>`.
- Bila nama penulis eksternal sama dengan nama peneliti internal, skrip
  memberi PERINGATAN. Periksa dulu di laman institusi atau profil Scopus,
  bukan dari kecocokan nama atau profil Google Scholar, lalu beri `local_id`
  bila memang orang yang sama.

Afiliasi penulis eksternal yang menyebut Universitas Brawijaya atau BRIN
(termasuk nama lama LIPI, BATAN, BPPT, LAPAN) dicatat sebagai BERAFILIASI ke
node UB atau BRIN. Institusi lain tidak dibuatkan node.

## Topik

Model BERTopic dari fit awal tidak disimpan, dan fit ulang memberi jumlah
topik yang berbeda. `tetapkan_topik.py` karena itu tidak fit ulang: publikasi
baru masuk ke topik dengan pusat (rata-rata embedding anggota) terdekat, bila
kemiripannya setidaknya sama dengan persentil ke-5 anggota lama (sekitar 0,51).
Publikasi di bawah ambang dilaporkan dan dibiarkan tanpa topik.

Relasinya ditulis sebagai `MEMBAHAS {sumber:'bertopic', metode:'centroid'}`
agar terbaca oleh lapisan keahlian dan tampilan, dan tetap bisa dibedakan dari
hasil fit. `pipeline/simpan_topik.py --pulihkan` mengembalikan topik ke fit awal
dan ikut menghapus hasil penempatan ini.

## Membatalkan

```bash
.venv/bin/python feeder/tetapkan_topik.py --kembalikan feeder/log/topik_<waktu>.json
.venv/bin/python feeder/muat_ke_arcadedb.py --kembalikan feeder/log/muat_<waktu>.json
bash feeder/bangun_ulang.sh
```

Batalkan dengan urutan terbalik dari pemuatan. Sebelum menulis,
`muat_ke_arcadedb.py` juga membuat cadangan basis data (`BACKUP DATABASE`);
nama berkasnya tercatat di log.

## Yang sudah diuji

Seluruh alur diuji pada salinan basis data yang dipulihkan dari cadangan:
publikasi baru dimuat, duplikat dilewati, dosen baru tersambung ke unitnya,
afiliasi BRIN tercatat, publikasi masuk ke topik yang sesuai, lapisan turunan
dibangun ulang (26 view sehat), lalu semuanya dibatalkan. Sesudah pembatalan
graf kembali ke 14.852 node dan 65.913 relasi, dan `evaluation/corpus_stats.py`
memberi hasil yang identik.
