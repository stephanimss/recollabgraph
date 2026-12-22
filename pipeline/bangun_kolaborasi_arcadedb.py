#!/usr/bin/env python3
"""bangun_kolaborasi_arcadedb.py — KOLABORASI dari kepenulisan bersama.

Langkah 6 pipeline (ulangi setelah node peneliti dilebur atau dipindah).

    (Peneliti)-[:KOLABORASI {jumlah}]-(Peneliti)
      jumlah = publikasi bersama

Publikasi dengan lebih dari 20 penulis dilewati (hyperauthorship): berbagi
daftar penulis ratusan orang tidak berarti dua orang bekerja bersama. Relasi
ditulis satu arah dengan local_id lebih kecil sebagai sumber; kueri memakai
pola tanpa arah.

Jalankan:
    .venv/bin/python pipeline/bangun_kolaborasi_arcadedb.py --dry-run
    .venv/bin/python pipeline/bangun_kolaborasi_arcadedb.py
"""
import argparse
import os
import sys
from collections import defaultdict
from itertools import combinations

import requests

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))
from lib.arcadedb import ARCADEDB_AUTH, ARCADEDB_URL  # noqa: E402

BATCH = 500
MAKS_PENULIS = 20

Q_TULIS = """
UNWIND $rows AS row
MATCH (a:Peneliti {local_id: row.a})
MATCH (b:Peneliti {local_id: row.b})
MERGE (a)-[r:KOLABORASI]->(b)
  SET r.jumlah = row.jumlah
"""


def jalankan(command, params=None, timeout=900):
    body = {"language": "opencypher", "command": command}
    if params:
        body["params"] = params
    r = requests.post(ARCADEDB_URL, json=body, auth=ARCADEDB_AUTH, timeout=timeout)
    if r.status_code >= 400:
        raise RuntimeError(f"ArcadeDB error {r.status_code}: {r.text[:400]}")
    hasil = r.json()
    batas, n = hasil.get("limit"), len(hasil.get("result") or [])
    if batas and n >= batas:
        raise RuntimeError(f"Hasil TERPOTONG di {batas} baris -- perlu paginasi.")
    return hasil


def batched(seq, n):
    for i in range(0, len(seq), n):
        yield seq[i:i + n]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--maks-penulis", type=int, default=MAKS_PENULIS,
                    help="publikasi dgn penulis lebih dari ini dilewati")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    print("[1/4] Mengambil kepenulisan (per halaman; batas 20.000 baris)...")
    total = jalankan("MATCH ()-[r:MENULIS]->() RETURN count(r) AS n")["result"][0]["n"]
    baris, HAL = [], 10000
    for off in range(0, total, HAL):
        r = jalankan(f"MATCH (p:Peneliti)-[:MENULIS]->(pub:Publikasi) "
                     f"RETURN p.local_id AS pid, pub.dedup_key AS kunci "
                     f"ORDER BY pid, kunci SKIP {off} LIMIT {HAL}")["result"]
        baris += r
        print(f"      {len(baris)}/{total}", end="\r")
    print(f"\n      {len(baris)} relasi MENULIS.")

    per_pub = defaultdict(list)
    for x in baris:
        per_pub[x["kunci"]].append(x["pid"])

    print(f"[2/4] Menyusun pasangan (batas {args.maks_penulis} penulis)...")
    pasangan = defaultdict(int)
    dilewati, pasangan_dibuang = 0, 0
    for pub, penulis in per_pub.items():
        u = sorted(set(penulis))
        if len(u) < 2:
            continue
        if len(u) > args.maks_penulis:
            dilewati += 1
            pasangan_dibuang += len(u) * (len(u) - 1) // 2
            continue
        for a, b in combinations(u, 2):
            pasangan[(a, b)] += 1

    print(f"      publikasi diproses     : {len(per_pub)}")
    print(f"      dilewati (hyperauthor) : {dilewati} publikasi "
          f"-> {pasangan_dibuang} pasangan TIDAK dibuat")
    print(f"      pasangan KOLABORASI    : {len(pasangan)}")

    rows = [{"a": a, "b": b, "jumlah": n} for (a, b), n in pasangan.items()]
    if args.dry_run:
        print("\n[DRY-RUN] Tidak menulis ke ArcadeDB.")
        return

    print("[3/4] Menghapus KOLABORASI lama...")
    jalankan("MATCH ()-[r:KOLABORASI]->() DELETE r", timeout=1800)

    print("[4/4] Menulis KOLABORASI baru...")
    n = 0
    for chunk in batched(rows, BATCH):
        jalankan(Q_TULIS, params={"rows": chunk})
        n += len(chunk)
        print(f"      ...{n}/{len(rows)}", end="\r")

    akhir = jalankan("MATCH ()-[r:KOLABORASI]->() RETURN count(r) AS n")["result"][0]["n"]
    print(f"\n\nSelesai. KOLABORASI: {akhir}")

    print("\n  Kolaborasi peneliti internal:")
    r = jalankan("MATCH (a:Peneliti {is_internal:true})-[r:KOLABORASI]-(b:Peneliti) "
                 "RETURN b.is_internal AS pasangan_internal, count(DISTINCT r) AS n")["result"]
    for x in r:
        label = "internal" if x["pasangan_internal"] else "eksternal"
        print(f"    dgn {label:9}: {x['n']}")


if __name__ == "__main__":
    main()
