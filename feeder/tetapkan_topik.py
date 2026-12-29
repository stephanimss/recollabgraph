#!/usr/bin/env python3
"""tetapkan_topik.py — Masukkan publikasi baru ke topik yang SUDAH ADA,
tanpa fit ulang BERTopic.

Model BERTopic dari fit awal tidak disimpan, dan fit ulang pada korpus
sekarang memberi jumlah topik lain (86, bukan 81). Supaya topik tetap sama,
publikasi baru ditempatkan ke topik terdekat:

  1. Embedding judul + abstrak dengan model yang sama dengan fit awal
     (paraphrase-multilingual-MiniLM-L12-v2, teks "judul. abstrak").
  2. Pusat (centroid) setiap topik = rata-rata embedding anggotanya sekarang.
  3. Publikasi baru masuk ke topik dengan kosinus tertinggi, BILA skornya
     tidak lebih rendah dari ambang. Ambang bawaan = persentil ke-5 kemiripan
     anggota lama ke pusat topiknya sendiri, jadi publikasi baru harus sedekat
     95% anggota lama. Yang di bawah ambang dilaporkan, tidak dipaksakan.

Relasi yang ditulis:
    (:Publikasi)-[:MEMBAHAS {sumber:'bertopic', metode:'centroid', skor}]->(:Topik)
    (:Publikasi)-[:MASUK_KATEGORI {skor}]->(:Kategori)   aturan klasifikasi_asjc.py
dan Topik.jumlah_dok dihitung ulang. sumber tetap 'bertopic' karena lapisan
keahlian dan tampilan menyaring MEMBAHAS dengan sumber itu; metode:'centroid'
membedakannya dari hasil fit.

Publikasi tanpa abstrak tidak ditempatkan, sama seperti fit awal.

    .venv/bin/python feeder/tetapkan_topik.py                 # dry-run
    .venv/bin/python feeder/tetapkan_topik.py --tulis
    .venv/bin/python feeder/tetapkan_topik.py --kembalikan feeder/log/topik_<waktu>.json
"""
import argparse
import json
import sys
import time
from pathlib import Path

import numpy as np

AKAR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(AKAR / "scripts"))
sys.path.insert(0, str(AKAR / "pipeline"))
from lib.arcadedb import ARCADEDB_URL, jalankan  # noqa: E402

EMBED_MODEL = "paraphrase-multilingual-MiniLM-L12-v2"
CACHE_EMB = AKAR / "cache_embedding_abstrak.npy"
CACHE_KEY = AKAR / "cache_embedding_abstrak_keys.txt"
FOLDER_LOG = Path(__file__).resolve().parent / "log"
PERSENTIL = 5
HALAMAN = 5000
BATCH = 300


def semua(perintah):
    hasil, lewat = [], 0
    while True:
        bagian = jalankan(f"{perintah} SKIP {lewat} LIMIT {HALAMAN}")
        hasil.extend(bagian)
        if len(bagian) < HALAMAN:
            return hasil
        lewat += HALAMAN


def teks(p):
    return (p["judul"] or "") + ". " + (p["abstrak"] or "")


def embedding(model, pubs):
    """Dari cache topik_bertopic.py bila ada; sisanya dihitung."""
    simpan = {}
    if CACHE_EMB.exists() and CACHE_KEY.exists():
        kunci = CACHE_KEY.read_text(encoding="utf-8").splitlines()
        emb = np.load(CACHE_EMB)
        if len(kunci) == len(emb):
            simpan = dict(zip(kunci, emb))
    kurang = [p for p in pubs if p["k"] not in simpan]
    if kurang:
        print(f"      menghitung embedding {len(kurang)} publikasi...")
        baru = model.encode([teks(p) for p in kurang], batch_size=64, show_progress_bar=len(kurang) > 200)
        simpan.update(zip([p["k"] for p in kurang], baru))
    m = np.array([simpan[p["k"]] for p in pubs], dtype=np.float32)
    return m / np.linalg.norm(m, axis=1, keepdims=True)


def kembalikan(berkas):
    log = json.loads(Path(berkas).read_text(encoding="utf-8"))
    kunci = [r["dedup_key"] for r in log["membahas"]]
    for i in range(0, len(kunci), BATCH):
        jalankan("MATCH (p:Publikasi)-[m:MEMBAHAS {metode:'centroid'}]->() WHERE p.dedup_key IN $k DELETE m",
                 {"k": kunci[i:i + BATCH]})
    kk = sorted({r["dedup_key"] for r in log["masuk_kategori"]})
    for i in range(0, len(kk), BATCH):
        jalankan("MATCH (p:Publikasi)-[m:MASUK_KATEGORI]->() WHERE p.dedup_key IN $k DELETE m",
                 {"k": kk[i:i + BATCH]})
    hitung_ulang_jumlah_dok()
    print(f"Dibatalkan: {len(kunci)} relasi MEMBAHAS, kategori {len(kk)} publikasi.")


def hitung_ulang_jumlah_dok():
    jalankan("MATCH (t:Topik {sumber:'bertopic'}) OPTIONAL MATCH (p:Publikasi)-[:MEMBAHAS {sumber:'bertopic'}]->(t) "
             "WITH t, count(p) AS n SET t.jumlah_dok = n", timeout=600)


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--tulis", action="store_true", help="benar-benar menulis (bawaan: dry-run)")
    ap.add_argument("--ambang", type=float, default=None,
                    help=f"ambang kosinus manual (bawaan: persentil ke-{PERSENTIL} anggota lama)")
    ap.add_argument("--kembalikan", metavar="LOG", help="batalkan penempatan dari berkas log")
    args = ap.parse_args()

    print(f"Basis data: {ARCADEDB_URL.rsplit('/', 1)[-1]} di {ARCADEDB_URL.split('/api/')[0]}")
    if args.kembalikan:
        return kembalikan(args.kembalikan)

    print("[1/4] Membaca topik dan publikasi...")
    anggota = semua("MATCH (p:Publikasi)-[:MEMBAHAS {sumber:'bertopic'}]->(t:Topik) "
                    "RETURN p.dedup_key AS k, t.topik_id AS t, p.judul AS judul, p.abstrak AS abstrak "
                    "ORDER BY k")
    calon = semua("MATCH (p:Publikasi) WHERE NOT (p)-[:MEMBAHAS]->(:Topik) "
                  "RETURN p.dedup_key AS k, p.judul AS judul, p.abstrak AS abstrak ORDER BY k")
    tanpa_abstrak = [p for p in calon if not (p["abstrak"] or "").strip()]
    calon = [p for p in calon if (p["abstrak"] or "").strip()]
    nama_topik = {r["t"]: r["n"] for r in jalankan("MATCH (t:Topik {sumber:'bertopic'}) "
                                                     "RETURN t.topik_id AS t, t.nama AS n")}
    print(f"      {len(anggota)} anggota di {len(nama_topik)} topik; "
          f"{len(calon)} publikasi belum bertopik ({len(tanpa_abstrak)} lain tanpa abstrak, dilewati)")
    if not calon:
        print("Tidak ada publikasi untuk ditempatkan.")
        return

    print(f"[2/4] Embedding ({EMBED_MODEL})...")
    from sentence_transformers import SentenceTransformer
    model = SentenceTransformer(EMBED_MODEL)
    e_lama = embedding(model, anggota)
    e_baru = embedding(model, calon)

    print("[3/4] Pusat topik dan ambang...")
    topik = sorted(nama_topik)
    indeks = {t: i for i, t in enumerate(topik)}
    label = np.array([indeks[a["t"]] for a in anggota])
    pusat = np.stack([e_lama[label == i].mean(axis=0) for i in range(len(topik))])
    pusat /= np.linalg.norm(pusat, axis=1, keepdims=True)
    ke_sendiri = (e_lama * pusat[label]).sum(axis=1)
    ambang = args.ambang if args.ambang is not None else float(np.percentile(ke_sendiri, PERSENTIL))
    print(f"      kemiripan anggota lama ke pusatnya: median {np.median(ke_sendiri):.3f}, "
          f"persentil ke-{PERSENTIL} {np.percentile(ke_sendiri, PERSENTIL):.3f}")
    print(f"      ambang dipakai: {ambang:.3f}")

    skor = e_baru @ pusat.T
    terbaik = skor.argmax(axis=1)
    membahas, ditolak = [], []
    for p, i, s in zip(calon, terbaik, skor[np.arange(len(calon)), terbaik]):
        baris = {"dedup_key": p["k"], "topik_id": topik[i], "skor": round(float(s), 4)}
        (membahas if s >= ambang else ditolak).append(baris)

    from klasifikasi_asjc import ASJC_DESKRIPSI, ASJC_KATEGORI, SKOR_MINIMUM, TOP_K
    sudah = {r["k"] for r in semua("MATCH (p:Publikasi)-[:MASUK_KATEGORI]->(:Kategori {skema:'ASJC'}) "
                                    "RETURN DISTINCT p.dedup_key AS k ORDER BY k")}
    butuh = [p for p in calon if p["k"] not in sudah]
    kandidat = [(k, n) for k, n in ASJC_KATEGORI if k != "1000"]
    e_kat = model.encode([f"{n}: {ASJC_DESKRIPSI[k]}" for k, n in kandidat], normalize_embeddings=True)
    kategori = []
    if butuh:
        s_kat = embedding(model, butuh) @ e_kat.T
        for p, baris in zip(butuh, s_kat):
            for j in np.argsort(-baris)[:TOP_K]:
                if baris[j] >= SKOR_MINIMUM:
                    kategori.append({"dedup_key": p["k"], "kode": kandidat[j][0], "skor": round(float(baris[j]), 4)})

    print(f"[4/4] Rencana: {len(membahas)} ditempatkan, {len(ditolak)} di bawah ambang, "
          f"{len(kategori)} relasi MASUK_KATEGORI untuk {len(butuh)} publikasi")
    for b in membahas[:15]:
        print(f"      {b['skor']:.3f}  {b['topik_id']:8} {nama_topik[b['topik_id']][:40]:40} <- {b['dedup_key'][:50]}")
    for b in ditolak[:10]:
        print(f"      TOLAK {b['skor']:.3f} (terdekat {b['topik_id']}) {b['dedup_key'][:60]}")

    if not args.tulis:
        print("\nDry-run: tidak ada yang ditulis. Tambahkan --tulis untuk menulis.")
        return

    FOLDER_LOG.mkdir(exist_ok=True)
    log = FOLDER_LOG / f"topik_{time.strftime('%Y%m%d-%H%M%S')}.json"
    log.write_text(json.dumps({"ambang": ambang, "membahas": membahas, "ditolak": ditolak,
                               "masuk_kategori": kategori}, ensure_ascii=False, indent=1), encoding="utf-8")
    print("Log pembatalan:", log)
    for i in range(0, len(membahas), BATCH):
        jalankan("""
UNWIND $rows AS row
MATCH (p:Publikasi {dedup_key: row.dedup_key})
MATCH (t:Topik {topik_id: row.topik_id})
MERGE (p)-[m:MEMBAHAS {sumber: 'bertopic'}]->(t)
SET m.skor = row.skor, m.metode = 'centroid'""", {"rows": membahas[i:i + BATCH]})
    for i in range(0, len(kategori), BATCH):
        jalankan("""
UNWIND $rows AS row
MATCH (p:Publikasi {dedup_key: row.dedup_key})
MATCH (k:Kategori {skema: 'ASJC', kode: row.kode})
MERGE (p)-[m:MASUK_KATEGORI]->(k)
SET m.skor = row.skor""", {"rows": kategori[i:i + BATCH]})
    hitung_ulang_jumlah_dok()
    n = jalankan("MATCH ()-[m:MEMBAHAS {metode:'centroid'}]->() RETURN count(m) AS n")[0]["n"]
    print(f"Selesai. Relasi MEMBAHAS hasil penempatan di graf: {n}")
    print("Berikutnya: feeder/bangun_ulang.sh")


if __name__ == "__main__":
    main()
