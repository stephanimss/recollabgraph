#!/usr/bin/env python3
"""simpan_topik.py — Menyimpan dan memulihkan lapisan topik yang dipakai makalah.

Fit ulang BERTopic pada korpus yang sudah berubah tidak menghasilkan topik
yang sama (81 topik di graf berasal dari korpus sebelum peleburan duplikat).
Skrip ini menyimpan hasil yang dipakai ke dua berkas CSV, dan dapat
menuliskannya kembali ke ArcadeDB sebagai pengganti langkah 1, 3, dan 4.

    data/topik.csv             topik_id, nama, kata_kunci, jumlah_dok_fit,
                               jumlah_publikasi, asjc_kode, asjc_nama, asjc_skor,
                               asjc4_kode, asjc4_nama, asjc4_skor
    data/topik_publikasi.csv   dedup_key, topik_id, skor

Kunci publikasi tanpa DOI dibentuk dari judul, dan judul hasil Scholar kadang
memuat nama penulis. Di berkas, kunci semacam itu disimpan sebagai hash
("ty#" + 16 heksa SHA-1); --pulihkan mencocokkannya lewat hash yang sama.
jumlah_dok_fit = ukuran topik saat fit; jumlah_publikasi = ukuran sekarang.

Jalankan:
    .venv/bin/python pipeline/simpan_topik.py --ekspor
    .venv/bin/python pipeline/simpan_topik.py --pulihkan --dry-run
    .venv/bin/python pipeline/simpan_topik.py --pulihkan     # butuh hak tulis
"""
import argparse
import csv
import hashlib
import os
import sys

import requests

AKAR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(AKAR, "scripts"))
from lib.arcadedb import ARCADEDB_AUTH, ARCADEDB_URL  # noqa: E402

BERKAS_TOPIK = os.path.join(AKAR, "data", "topik.csv")
BERKAS_PUB = os.path.join(AKAR, "data", "topik_publikasi.csv")
HALAMAN = 5000
KOLOM_TOPIK = ["topik_id", "nama", "kata_kunci", "jumlah_dok_fit", "jumlah_publikasi",
               "asjc_kode", "asjc_nama", "asjc_skor", "asjc4_kode", "asjc4_nama", "asjc4_skor"]


def kunci_berkas(k):
    if k.startswith("ty:"):
        return "ty#" + hashlib.sha1(k.encode("utf-8")).hexdigest()[:16]
    return k


def jalankan(command, params=None, timeout=300):
    body = {"language": "opencypher", "command": command}
    if params:
        body["params"] = params
    r = requests.post(ARCADEDB_URL, json=body, auth=ARCADEDB_AUTH, timeout=timeout)
    if r.status_code >= 400:
        raise RuntimeError(f"ArcadeDB error {r.status_code}: {r.text[:400]}")
    hasil = r.json()
    batas, n = hasil.get("limit"), len(hasil.get("result") or [])
    if batas and n >= batas:
        raise RuntimeError(f"Hasil terpotong di {batas} baris.")
    return hasil["result"]


def ekspor():
    topik = jalankan("""
MATCH (t:Topik {sumber:'bertopic'})
OPTIONAL MATCH (t)<-[:MEMBAHAS]-(p:Publikasi)
WITH t, count(p) AS n
OPTIONAL MATCH (t)-[a:TERMASUK_DALAM]->(ka:Kategori {skema:'ASJC'})
OPTIONAL MATCH (t)-[b:TERMASUK_DALAM]->(kb:Kategori {skema:'ASJC-4'})
RETURN t.topik_id AS topik_id, t.nama AS nama, t.kata_kunci AS kata_kunci,
       t.jumlah_dok AS jumlah_dok_fit, n AS jumlah_publikasi,
       ka.kode AS asjc_kode, ka.nama AS asjc_nama, a.skor AS asjc_skor,
       kb.kode AS asjc4_kode, kb.nama AS asjc4_nama, b.skor AS asjc4_skor""")
    topik.sort(key=lambda r: int(r["topik_id"].split("_")[1]))

    total = jalankan("MATCH ()-[m:MEMBAHAS {sumber:'bertopic'}]->() RETURN count(m) AS n")[0]["n"]
    pub = []
    while len(pub) < total:
        pub += jalankan(
            "MATCH (p:Publikasi)-[m:MEMBAHAS {sumber:'bertopic'}]->(t:Topik) "
            "RETURN p.dedup_key AS dedup_key, t.topik_id AS topik_id, m.skor AS skor "
            f"ORDER BY dedup_key SKIP {len(pub)} LIMIT {HALAMAN}")
    for r in pub:
        r["dedup_key"] = kunci_berkas(r["dedup_key"])
    kunci = [r["dedup_key"] for r in pub]
    if len(pub) != total or len(set(kunci)) != len(kunci):
        sys.exit(f"BERHENTI: {len(pub)} baris, {len(set(kunci))} unik, basis data {total}.")

    with open(BERKAS_TOPIK, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=KOLOM_TOPIK)
        w.writeheader()
        w.writerows({k: r.get(k) for k in KOLOM_TOPIK} for r in topik)
    with open(BERKAS_PUB, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=["dedup_key", "topik_id", "skor"])
        w.writeheader()
        w.writerows(pub)
    print(f"{len(topik)} topik -> {os.path.relpath(BERKAS_TOPIK, AKAR)}")
    print(f"{len(pub)} publikasi -> {os.path.relpath(BERKAS_PUB, AKAR)}")


def pulihkan(dry_run):
    with open(BERKAS_TOPIK, encoding="utf-8") as f:
        topik = list(csv.DictReader(f))
    with open(BERKAS_PUB, encoding="utf-8") as f:
        pub = [{"dedup_key": r["dedup_key"], "topik_id": r["topik_id"], "skor": float(r["skor"])}
               for r in csv.DictReader(f)]
    asli = {kunci_berkas(r["k"]): r["k"]
            for r in jalankan("MATCH (p:Publikasi) RETURN p.dedup_key AS k")}
    hilang = [r["dedup_key"] for r in pub if r["dedup_key"] not in asli]
    for r in pub:
        r["dedup_key"] = asli.get(r["dedup_key"], r["dedup_key"])
    print(f"{len(topik)} topik, {len(pub)} publikasi di berkas; "
          f"{len(hilang)} publikasi tidak ada di basis data.")
    if dry_run:
        print("[DRY-RUN] Tidak menulis ke ArcadeDB.")
        return

    jalankan("""
UNWIND $rows AS row
MERGE (t:Topik {topik_id: row.topik_id})
  SET t.nama = row.nama, t.sumber = 'bertopic', t.kata_kunci = row.kata_kunci,
      t.jumlah_dok = toInteger(row.jumlah_dok_fit)""", {"rows": topik})
    jalankan("MATCH ()-[m:MEMBAHAS {sumber:'bertopic'}]->() DELETE m", timeout=900)
    for i in range(0, len(pub), 500):
        jalankan("""
UNWIND $rows AS row
MATCH (p:Publikasi {dedup_key: row.dedup_key})
MATCH (t:Topik {topik_id: row.topik_id})
MERGE (p)-[m:MEMBAHAS {sumber: 'bertopic'}]->(t)
  SET m.skor = row.skor""", {"rows": pub[i:i + 500]})

    for skema, awal in (("ASJC", "asjc"), ("ASJC-4", "asjc4")):
        rows = [{"topik_id": t["topik_id"], "kode": t[f"{awal}_kode"], "nama": t[f"{awal}_nama"],
                 "skor": float(t[f"{awal}_skor"])} for t in topik if t[f"{awal}_kode"]]
        jalankan("MATCH (:Topik {sumber:'bertopic'})-[r:TERMASUK_DALAM]->(:Kategori {skema:$s}) DELETE r",
                 {"s": skema})
        jalankan("""
UNWIND $rows AS row
MERGE (k:Kategori {skema: $s, kode: row.kode})
  ON CREATE SET k.nama = row.nama
WITH row, k
MATCH (t:Topik {topik_id: row.topik_id})
MERGE (t)-[r:TERMASUK_DALAM]->(k)
  SET r.skor = row.skor""", {"s": skema, "rows": rows})

    n = jalankan("MATCH ()-[m:MEMBAHAS {sumber:'bertopic'}]->() RETURN count(m) AS n")[0]["n"]
    print(f"Selesai. MEMBAHAS: {n}. Lanjutkan dengan langkah 5-7.")


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--ekspor", action="store_true", help="tulis CSV dari basis data")
    ap.add_argument("--pulihkan", action="store_true", help="tulis CSV ke basis data")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()
    if a.ekspor:
        ekspor()
    elif a.pulihkan:
        pulihkan(a.dry_run)
    else:
        ap.print_help()


if __name__ == "__main__":
    main()
