#!/usr/bin/env python3
"""petakan_topik_ke_asjc.py — Memetakan setiap topik ke satu kategori induk ASJC.

Langkah 3 pipeline. Kata kunci topik (10 kata c-TF-IDF) dibandingkan dengan
nama + deskripsi 26 kategori induk; kategori terdekat dipilih. Sinyal topik
lebih bersih daripada satu abstrak, dan 81 pemetaan masih bisa ditinjau.

    (:Topik)-[:TERMASUK_DALAM {skor}]->(:Kategori {skema: 'ASJC'})

Pemetaan yang jelas keliru diperbaiki lewat KOREKSI_MANUAL; skor aslinya tetap
disimpan sebagai jejak keyakinan model.

Jalankan:
    .venv/bin/python pipeline/petakan_topik_ke_asjc.py --dry-run   # lihat pemetaan
    .venv/bin/python pipeline/petakan_topik_ke_asjc.py             # tulis ke ArcadeDB
"""
import argparse

import requests
from sentence_transformers import SentenceTransformer, util

from klasifikasi_asjc import (ARCADEDB_AUTH, ARCADEDB_URL, ASJC_DESKRIPSI,
                              ASJC_KATEGORI, EMBED_MODEL)

# Koreksi manual
# Kemiripan vektor meleset pada topik yang kosakatanya tumpang tindih antar
# bidang (mis. "covid, virus corona" jatuh ke Physics and Astronomy).
# topik_id "bt_<n>" hanya berlaku untuk satu kali fit BERTopic, jadi setiap
# entri membawa potongan kata kunci yang diharapkan. Bila tidak cocok, koreksi
# dilewati dengan peringatan. Topik yang ambigu sengaja tidak dikoreksi.
KOREKSI_MANUAL = {
    # topik_id: (kode ASJC benar, potongan kata kunci utk verifikasi)
    "bt_8":  ("3300", "penerapan pembelajaran"),   # pendidikan, bukan Decision Sciences
    "bt_37": ("1700", "evaluasi usability"),       # usability aplikasi = ilmu komputer
    "bt_25": ("3300", "kota semarang"),            # pembangunan wilayah, bukan pertanian
    "bt_12": ("1400", "pariwisata"),               # manajemen pariwisata, bukan psikologi
    "bt_19": ("1700", "aplikasi e-commerce"),      # evaluasi kualitas situs
    "bt_80": ("1700", "pengalaman pengguna"),      # UX, bukan psikologi
    "bt_24": ("1700", "evaluasi website"),
    "bt_2":  ("1700", "pengembangan game"),        # game dev = ilmu komputer
    "bt_7":  ("2200", "transportasi"),             # teknik transportasi, bukan ekonomi
    "bt_5":  ("3300", "normative legal"),          # hukum ada di Social Sciences (3308)
    "bt_9":  ("1700", "language processing"),      # NLP, bukan humaniora
    "bt_11": ("2700", "covid- pandemic"),          # kedokteran, BUKAN fisika
    "bt_55": ("3300", "prestasi belajar"),         # pendidikan
    "bt_58": ("1700", "k-means clustering"),       # data mining, bukan matematika
    "bt_32": ("1900", "rainfall"),                 # meteorologi
    "bt_44": ("1700", "neural network"),           # machine learning
    "bt_43": ("1400", "customer reviews"),         # perilaku pelanggan
    "bt_73": ("3300", "vocational education"),     # pendidikan vokasi
    "bt_70": ("2700", "perkembangan anak"),        # kesehatan anak, BUKAN pertanian
    "bt_75": ("1700", "user interface"),
    # Tiga berikut berskor tinggi (0,52-0,54) tetapi tetap salah, jadi
    # peninjauan tidak cukup pada skor rendah saja.
    "bt_40": ("3100", "detector"),             # fisika partikel, bukan Engineering
    "bt_29": ("1700", "convolutional"),        # CNN, bukan Neuroscience
    "bt_45": ("3300", "scientific journals"),  # bibliometrika, bukan pertanian
}

Q_TOPIK = """
MATCH (t:Topik {sumber: 'bertopic'})
RETURN t.topik_id AS topik_id, t.nama AS nama,
       t.kata_kunci AS kata_kunci, t.jumlah_dok AS jumlah_dok
"""

Q_TULIS = """
UNWIND $rows AS row
MATCH (t:Topik {topik_id: row.topik_id})
MATCH (k:Kategori {skema: 'ASJC', kode: row.kode})
MERGE (t)-[r:TERMASUK_DALAM]->(k)
  SET r.skor = row.skor
"""


def jalankan(command, params=None, timeout=180):
    body = {"language": "opencypher", "command": command}
    if params:
        body["params"] = params
    r = requests.post(ARCADEDB_URL, json=body, auth=ARCADEDB_AUTH, timeout=timeout)
    if r.status_code >= 400:
        raise RuntimeError(f"ArcadeDB error {r.status_code}: {r.text[:400]}")
    return r.json()


def petakan(model, topik):
    """Kata kunci topik -> 26 kategori induk. Multidisciplinary tidak ikut:
    vektornya sedikit mirip ke segalanya sehingga selalu menang tipis."""
    kandidat = [(k, n) for k, n in ASJC_KATEGORI if k != "1000"]
    emb_kat = model.encode([f"{n}: {ASJC_DESKRIPSI[k]}" for k, n in kandidat],
                           convert_to_tensor=True, show_progress_bar=False)
    emb_top = model.encode([t["kata_kunci"] or t["nama"] for t in topik],
                           convert_to_tensor=True, show_progress_bar=False)
    sims = util.cos_sim(emb_top, emb_kat)

    nama_kode = dict(ASJC_KATEGORI)
    hasil, n_koreksi, n_lewat = [], 0, 0
    for i, t in enumerate(topik):
        urut = sims[i].argsort(descending=True)[:3]
        pilih = [(kandidat[int(j)][0], kandidat[int(j)][1], float(sims[i][int(j)]))
                 for j in urut]

        koreksi = KOREKSI_MANUAL.get(t["topik_id"])
        if koreksi:
            kode_benar, penanda = koreksi
            kk = (t.get("kata_kunci") or t.get("nama") or "").lower()
            if penanda.lower() in kk:
                # skor asli disimpan sebagai jejak keyakinan model
                skor_asli = next((s for k, _n, s in pilih if k == kode_benar), 0.0)
                pilih = [(kode_benar, nama_kode[kode_benar], skor_asli)] + \
                        [p for p in pilih if p[0] != kode_benar]
                n_koreksi += 1
            else:
                n_lewat += 1
                print(f"      LEWAT koreksi {t['topik_id']}: penanda '{penanda}' "
                      f"tidak ada di kata kuncinya.")
        hasil.append((t, pilih))

    if n_koreksi or n_lewat:
        print(f"      koreksi manual diterapkan: {n_koreksi}/{len(KOREKSI_MANUAL)}"
              + (f", DILEWATI: {n_lewat}" if n_lewat else ""))
    return hasil


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true", help="tampilkan pemetaan, tidak menulis")
    args = ap.parse_args()

    print("[1/3] Ambil Topik BERTopic dari ArcadeDB...")
    topik = jalankan(Q_TOPIK)["result"]
    topik.sort(key=lambda t: -(t["jumlah_dok"] or 0))
    print(f"      {len(topik)} topik.")

    print(f"[2/3] Cocokkan kata kunci topik -> 26 kategori ASJC ({EMBED_MODEL})...")
    model = SentenceTransformer(EMBED_MODEL)
    pemetaan = petakan(model, topik)

    print(f"\n{'topik':>7} {'dok':>5}  {'kategori ASJC':32} {'skor':>6}  kata kunci topik")
    print("-" * 118)
    for t, pilih in pemetaan:
        kode, nama, skor = pilih[0]
        print(f"{t['topik_id']:>7} {t['jumlah_dok']:5d}  {nama[:32]:32} {skor:6.3f}  "
              f"{(t['nama'] or '')[:44]}")

    if args.dry_run:
        print("\n[DRY-RUN] Tidak menulis ke ArcadeDB.")
        return

    print("\n[3/3] Menulis relasi TERMASUK_DALAM...")
    # Hapus pemetaan lama dulu: MERGE saja meninggalkan relasi lama bila
    # kategorinya berubah. Hanya skema ASJC; lapisan ASJC-4 tidak disentuh.
    jalankan("MATCH (:Topik {sumber:'bertopic'})-[r:TERMASUK_DALAM]->(:Kategori {skema:'ASJC'}) DELETE r")
    rows = [{"topik_id": t["topik_id"], "kode": pilih[0][0],
             "skor": round(pilih[0][2], 4)} for t, pilih in pemetaan]
    jalankan(Q_TULIS, params={"rows": rows})
    n = jalankan("MATCH ()-[r:TERMASUK_DALAM]->(:Kategori {skema:'ASJC'}) RETURN count(r) AS n")["result"][0]["n"]
    print(f"Selesai. Relasi TERMASUK_DALAM: {n}")


if __name__ == "__main__":
    main()
