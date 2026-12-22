#!/usr/bin/env python3
"""klasifikasi_asjc.py — Lapisan kasar: setiap publikasi ke kategori ASJC.

Langkah 2 pipeline. Vektor judul + abstrak dibandingkan dengan vektor nama dan
deskripsi 26 kategori induk ASJC (Multidisciplinary tidak dipakai sebagai
kandidat). Tiga kategori teratas dengan skor >= 0,25 disimpan.

    (:Kategori {skema: 'ASJC', kode, nama})
    (:Publikasi)-[:MASUK_KATEGORI {skor}]->(:Kategori)

Klasifikasi per abstrak lemah karena abstrak panjang dan bercampur bidang.
Pemetaan utama dilakukan per topik (petakan_topik_ke_asjc.py); daftar kategori
dan deskripsinya didefinisikan di sini dan dipakai juga oleh skrip itu.

Jalankan:
    .venv/bin/python pipeline/klasifikasi_asjc.py --dry-run    # 5 sampel
    .venv/bin/python pipeline/klasifikasi_asjc.py
"""
import argparse
import os
import sys
import time

import requests
from sentence_transformers import SentenceTransformer, util

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))
from lib.arcadedb import ARCADEDB_AUTH, ARCADEDB_URL  # noqa: E402,F401

EMBED_MODEL = "paraphrase-multilingual-MiniLM-L12-v2"
TOP_K = 3
BATCH_SIZE = 300

# Ambang skor minimum. Di bawah 0,20 kecocokan tampak acak, dan pada 0,20
# masih ada salah label yang jelas. Publikasi boleh mendapat kurang dari
# 3 kategori daripada dipaksa salah.
SKOR_MINIMUM = 0.25

# 27 kategori induk ASJC (kode x00). Awalan "General " dari nama Scopus dibuang.
ASJC_KATEGORI = [
    ("1000", "Multidisciplinary"),
    ("1100", "Agricultural and Biological Sciences"),
    ("1200", "Arts and Humanities"),
    ("1300", "Biochemistry, Genetics and Molecular Biology"),
    ("1400", "Business, Management and Accounting"),
    ("1500", "Chemical Engineering"),
    ("1600", "Chemistry"),
    ("1700", "Computer Science"),
    ("1800", "Decision Sciences"),
    ("1900", "Earth and Planetary Sciences"),
    ("2000", "Economics, Econometrics and Finance"),
    ("2100", "Energy"),
    ("2200", "Engineering"),
    ("2300", "Environmental Science"),
    ("2400", "Immunology and Microbiology"),
    ("2500", "Materials Science"),
    ("2600", "Mathematics"),
    ("2700", "Medicine"),
    ("2800", "Neuroscience"),
    ("2900", "Nursing"),
    ("3000", "Pharmacology, Toxicology and Pharmaceutics"),
    ("3100", "Physics and Astronomy"),
    ("3200", "Psychology"),
    ("3300", "Social Sciences"),
    ("3400", "Veterinary"),
    ("3500", "Dentistry"),
    ("3600", "Health Professions"),
]

# Nama kategori (1-4 kata) terlalu pendek sebagai acuan, jadi yang divektorkan
# adalah deskripsinya. Yang disimpan ke basis data tetap "nama".
ASJC_DESKRIPSI = {
    "1000": "penelitian lintas disiplin ilmu yang tidak spesifik ke satu bidang tunggal",
    "1100": "pertanian, ilmu tanaman, peternakan, ekologi, biologi, ilmu hayati, perikanan, kehutanan",
    "1200": "seni, sastra, sejarah, filsafat, bahasa, linguistik, budaya, humaniora, agama",
    "1300": "biokimia, genetika, biologi molekuler, sel, protein, DNA, enzim, mikrobiologi molekuler",
    "1400": "manajemen bisnis, akuntansi, strategi perusahaan, organisasi, kewirausahaan, pemasaran, sumber daya manusia",
    "1500": "teknik kimia, proses industri kimia, reaktor, katalis, produksi bahan kimia",
    "1600": "kimia, reaksi kimia, senyawa, sintesis, analisis kimia, spektroskopi",
    # Diperluas dengan informatika terapan (mobile, game, UX, e-learning,
    # sentimen); sebelumnya topik seperti ini lari ke Decision Sciences.
    "1700": "ilmu komputer, informatika, perangkat lunak, rekayasa perangkat lunak, algoritma, pemrograman, jaringan komputer, kecerdasan buatan, machine learning, sistem informasi, aplikasi mobile, aplikasi web, website, antarmuka pengguna, user experience, game, multimedia, basis data, keamanan siber, analisis sentimen, pengolahan bahasa alami, pengolahan citra, pengenalan pola, e-learning",
    "1800": "riset operasi, pengambilan keputusan multi-kriteria, AHP, TOPSIS, SAW, sistem pendukung keputusan, optimasi kombinatorial, teori permainan, manajemen rantai pasok",
    "1900": "geologi, geografi, ilmu kebumian, atmosfer, kelautan, tanah, mineral",
    "2000": "ekonomi, ekonometrika, keuangan, moneter, pasar, investasi, perbankan",
    "2100": "energi, listrik, energi terbarukan, konservasi energi, pembangkit listrik, bahan bakar",
    "2200": "teknik, rekayasa, konstruksi, mesin, sipil, elektro, robotika, manufaktur",
    "2300": "lingkungan hidup, konservasi, ekologi, keberlanjutan, polusi, perubahan iklim",
    "2400": "imunologi, mikrobiologi, bakteri, virus, vaksin, infeksi, sistem kekebalan",
    "2500": "ilmu material, bahan, komposit, nanoteknologi, polimer, logam, keramik",
    "2600": "matematika, aljabar, kalkulus, statistika matematis, model matematika, geometri",
    "2700": "kedokteran, kesehatan, penyakit, diagnosis, terapi, klinis, pasien, rumah sakit, bedah",
    "2800": "neurosains, otak, saraf, kognisi, neurologi, sistem saraf pusat",
    "2900": "keperawatan, perawatan pasien, praktik klinis keperawatan, asuhan keperawatan",
    "3000": "farmakologi, toksikologi, obat, farmasi, efek samping obat, formulasi obat",
    "3100": "fisika, astronomi, partikel, gelombang, mekanika, astrofisika, kosmologi",
    "3200": "psikologi, perilaku, mental, kognitif, emosi, kepribadian",
    # Pendidikan (3304) dan hukum (3308) berada di bawah Social Sciences.
    # Tanpa keduanya, topik pembelajaran lari ke Decision Sciences dan hukum
    # ke Economics.
    "3300": "ilmu sosial, sosiologi, pendidikan, pembelajaran, siswa, guru, sekolah, kurikulum, mahasiswa, prestasi belajar, media pembelajaran, hukum, peraturan, perundang-undangan, politik, pemerintahan, masyarakat, komunikasi, media sosial, budaya, kebijakan publik, pelayanan publik, antropologi, perpustakaan",
    "3400": "kedokteran hewan, kesehatan hewan, ternak, penyakit hewan",
    "3500": "kedokteran gigi, gigi, mulut, ortodonti, perawatan gigi",
    "3600": "profesi kesehatan, tenaga medis, layanan kesehatan, terapi fisik, gizi",
}

Q_AMBIL_PUBLIKASI = """
MATCH (pub:Publikasi)
WHERE pub.abstrak IS NOT NULL AND pub.abstrak <> ''
RETURN pub.dedup_key AS dedup_key, pub.judul AS judul, pub.abstrak AS abstrak
"""

Q_BUAT_KATEGORI = """
UNWIND $rows AS row
MERGE (k:Kategori {skema: 'ASJC', kode: row.kode})
  SET k.nama = row.nama
"""

Q_TULIS_KLASIFIKASI = """
UNWIND $rows AS row
MATCH (pub:Publikasi {dedup_key: row.dedup_key})
MATCH (k:Kategori {skema: 'ASJC', kode: row.kode})
MERGE (pub)-[m:MASUK_KATEGORI]->(k)
  SET m.skor = row.skor
"""


def jalankan_opencypher(command, params=None, timeout=120):
    body = {"language": "opencypher", "command": command}
    if params:
        body["params"] = params
    r = requests.post(ARCADEDB_URL, json=body, auth=ARCADEDB_AUTH, timeout=timeout)
    if r.status_code >= 400:
        raise RuntimeError(f"ArcadeDB error {r.status_code}: {r.text[:500]}")
    return r.json()


def batched(seq, n):
    for i in range(0, len(seq), n):
        yield seq[i:i + n]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true", help="cek similarity 5 sampel saja")
    args = ap.parse_args()

    print(f"[1/5] Memuat model embedding ({EMBED_MODEL})...")
    model = SentenceTransformer(EMBED_MODEL)

    # "Multidisciplinary" (1000) bukan kandidat: vektornya sedikit mirip ke
    # segalanya sehingga selalu menang tipis. Tetap ada di ASJC_KATEGORI.
    kandidat = [(kode, nama) for kode, nama in ASJC_KATEGORI if kode != "1000"]

    print(f"[2/5] Embed {len(kandidat)} kategori ASJC (nama + deskripsi kata kunci)...")
    teks_kategori = [f"{nama}: {ASJC_DESKRIPSI[kode]}" for kode, nama in kandidat]
    emb_kategori = model.encode(teks_kategori, convert_to_tensor=True, show_progress_bar=False)

    print("[3/5] Ambil Publikasi berabstrak dari ArcadeDB...")
    hasil = jalankan_opencypher(Q_AMBIL_PUBLIKASI, timeout=60)
    pubs = hasil["result"]
    print(f"      {len(pubs)} publikasi berabstrak ditemukan.")

    if args.dry_run:
        pubs = pubs[:5]
        print(f"[DRY-RUN] Cuma proses {len(pubs)} sampel, tidak menulis ke ArcadeDB.\n")

    print(f"[4/5] Embed abstrak + cocokkan ke kategori (batch {BATCH_SIZE})...")
    t0 = time.time()
    teks = [(p["judul"] or "") + ". " + (p["abstrak"] or "") for p in pubs]
    emb_pubs = model.encode(teks, convert_to_tensor=True, show_progress_bar=True, batch_size=64)

    sims = util.cos_sim(emb_pubs, emb_kategori)  # (n_pub, 26)

    rows = []
    for i, p in enumerate(pubs):
        skor_semua = sims[i]
        top_idx = skor_semua.argsort(descending=True)[:TOP_K]
        for idx in top_idx:
            idx = int(idx)
            kode, nama = kandidat[idx]
            skor = float(skor_semua[idx])
            if skor < SKOR_MINIMUM:
                if args.dry_run:
                    print(f"    {p['judul'][:55]:55} -> {nama:42} ({skor:.3f}) [buang, < {SKOR_MINIMUM}]")
                continue
            rows.append({"dedup_key": p["dedup_key"], "kode": kode, "skor": round(skor, 4)})
            if args.dry_run:
                print(f"    {p['judul'][:55]:55} -> {nama:42} ({skor:.3f})")

    print(f"\n[4/5] Selesai hitung {len(pubs)} publikasi ({time.time()-t0:.1f}s).")

    if args.dry_run:
        print("\n[DRY-RUN] Tidak menulis ke ArcadeDB.")
        return

    print("[5/5] Menulis Kategori + relasi MASUK_KATEGORI ke ArcadeDB...")
    kategori_rows = [{"kode": k, "nama": n} for k, n in ASJC_KATEGORI]
    jalankan_opencypher(Q_BUAT_KATEGORI, params={"rows": kategori_rows})

    total = 0
    for chunk in batched(rows, BATCH_SIZE):
        jalankan_opencypher(Q_TULIS_KLASIFIKASI, params={"rows": chunk}, timeout=180)
        total += len(chunk)
        print(f"    ...{total}/{len(rows)} relasi MASUK_KATEGORI", end="\r")

    n_kategori = jalankan_opencypher("MATCH (k:Kategori {skema:'ASJC'}) RETURN count(k) AS n")["result"][0]["n"]
    n_relasi = jalankan_opencypher("MATCH ()-[r:MASUK_KATEGORI]->() RETURN count(r) AS n")["result"][0]["n"]
    print(f"\n\nSelesai. Kategori ASJC: {n_kategori}, relasi MASUK_KATEGORI: {n_relasi}")


if __name__ == "__main__":
    main()
