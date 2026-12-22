#!/usr/bin/env python3
"""bangun_keahlian_arcadedb.py — BIDANG_KEAHLIAN dan SEBIDANG dari topik.

Langkah 5 pipeline (ulangi setelah node peneliti dilebur atau dipindah).

    (:Peneliti)-[:BIDANG_KEAHLIAN {jumlah, skor, sumber}]->(:Topik)
      jumlah = publikasi peneliti pada topik itu
      skor   = rata-rata kedekatan publikasinya ke centroid topik
    (:Peneliti)-[:SEBIDANG {skor, jumlah_topik_sama, sumber}]->(:Peneliti)
      skor   = kosinus profil topik TF-IDF dua peneliti internal, >= 0,30

Jalankan:
    .venv/bin/python pipeline/bangun_keahlian_arcadedb.py --hanya-bidang   # BIDANG_KEAHLIAN saja
    .venv/bin/python pipeline/bangun_keahlian_arcadedb.py                  # + SEBIDANG
"""
import argparse
import os
import sys
from collections import defaultdict

import numpy as np
import requests

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))
from lib.arcadedb import ARCADEDB_AUTH, ARCADEDB_URL  # noqa: E402

BATCH = 500
# Ambang dipilih dari sebaran skor yang dicetak setiap kali jalan: 0,30
# berada di persentil ke-75 dari semua pasangan internal.
AMBANG_SEBIDANG = 0.30

# Agregasi di sisi server: jalur mentah melebihi batas 20.000 baris ArcadeDB,
# yang memotong hasil tanpa galat. periksa_terpotong() tetap menjaganya.
Q_SUMBER = """
MATCH (p:Peneliti)-[:MENULIS]->(pub:Publikasi)-[m:MEMBAHAS {sumber:'bertopic'}]->(t:Topik)
WITH p.local_id AS local_id, p.is_internal AS is_internal,
     t.topik_id AS topik_id, count(DISTINCT pub) AS jumlah, avg(m.skor) AS skor
RETURN local_id, is_internal, topik_id, jumlah, skor
"""

Q_TULIS_BIDANG = """
UNWIND $rows AS row
MATCH (p:Peneliti {local_id: row.local_id})
MATCH (t:Topik {topik_id: row.topik_id})
MERGE (p)-[r:BIDANG_KEAHLIAN]->(t)
  SET r.jumlah = row.jumlah, r.skor = row.skor, r.sumber = 'bertopic'
"""

Q_TULIS_SEBIDANG = """
UNWIND $rows AS row
MATCH (a:Peneliti {local_id: row.a})
MATCH (b:Peneliti {local_id: row.b})
MERGE (a)-[r:SEBIDANG]->(b)
  SET r.skor = row.skor, r.jumlah_topik_sama = row.jumlah_topik_sama,
      r.sumber = 'bertopic'
"""


def jalankan(command, params=None, timeout=300):
    body = {"language": "opencypher", "command": command}
    if params:
        body["params"] = params
    r = requests.post(ARCADEDB_URL, json=body, auth=ARCADEDB_AUTH, timeout=timeout)
    if r.status_code >= 400:
        raise RuntimeError(f"ArcadeDB error {r.status_code}: {r.text[:400]}")
    return periksa_terpotong(r.json(), command)


def periksa_terpotong(hasil, command):
    """ArcadeDB memotong hasil di 'limit' tanpa galat; hentikan bila terjadi."""
    batas = hasil.get("limit")
    n = len(hasil.get("result") or [])
    if batas and n >= batas:
        raise RuntimeError(
            f"Hasil query kemungkinan TERPOTONG di {batas} baris (dapat {n}). "
            f"Agregasikan di sisi server atau paginasi.\nQuery: {command[:200]}")
    return hasil


def batched(seq, n):
    for i in range(0, len(seq), n):
        yield seq[i:i + n]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--hanya-bidang", action="store_true",
                    help="bangun BIDANG_KEAHLIAN saja, jangan sentuh SEBIDANG")
    args = ap.parse_args()

    print("[1/4] Ambil jalur Peneliti -> Publikasi -> Topik(bertopic)...")
    rows = jalankan(Q_SUMBER)["result"]
    print(f"      {len(rows)} jalur.")

    internal = {r["local_id"]: bool(r["is_internal"]) for r in rows}
    tulis = [{"local_id": r["local_id"], "topik_id": r["topik_id"],
              "jumlah": r["jumlah"], "skor": round(r["skor"] or 0.0, 4)}
             for r in rows]
    print(f"      {len(tulis)} pasangan (peneliti, topik) unik.")

    print("[2/4] Hapus BIDANG_KEAHLIAN lama...")
    jalankan("MATCH ()-[r:BIDANG_KEAHLIAN]->() DELETE r", timeout=600)

    print("[3/4] Tulis BIDANG_KEAHLIAN baru...")
    n = 0
    for chunk in batched(tulis, BATCH):
        jalankan(Q_TULIS_BIDANG, params={"rows": chunk})
        n += len(chunk)
        print(f"      ...{n}/{len(tulis)}", end="\r")

    total = jalankan("MATCH ()-[r:BIDANG_KEAHLIAN]->() RETURN count(r) AS n")["result"][0]["n"]
    print(f"\n      BIDANG_KEAHLIAN: {total}")

    # --- diagnosa sebelum menyentuh SEBIDANG ---
    topik_peneliti = defaultdict(set)
    for r in tulis:
        if internal.get(r["local_id"]):
            topik_peneliti[r["local_id"]].add(r["topik_id"])
    n_topik_intern = sorted(len(v) for v in topik_peneliti.values())
    print(f"\n[4/4] Diagnosa: {len(topik_peneliti)} peneliti internal, "
          f"topik/peneliti median={n_topik_intern[len(n_topik_intern)//2]}, "
          f"maks={n_topik_intern[-1]}")
    pasangan_overlap = defaultdict(int)
    lids = sorted(topik_peneliti)
    for i, a in enumerate(lids):
        for b in lids[i + 1:]:
            ov = len(topik_peneliti[a] & topik_peneliti[b])
            if ov:
                pasangan_overlap[(a, b)] = ov
    maks = len(lids) * (len(lids) - 1) // 2
    for amb in (2, 3, 5, 8, 12):
        c = sum(1 for v in pasangan_overlap.values() if v >= amb)
        print(f"      overlap >= {amb:2d}: {c:5d} pasangan "
              f"({100*c/maks:5.1f}% dari {maks} kemungkinan)")

    if args.hanya_bidang:
        print("\n(--hanya-bidang) SEBIDANG tidak disentuh.")
        return

    bangun_sebidang(topik_peneliti, tulis, internal)


def bangun_sebidang(topik_peneliti, tulis, internal):
    """SEBIDANG dari kosinus profil topik berbobot TF-IDF.

    Bobot = log(1 + publikasi pada topik) x log(N / peneliti pada topik),
    dinormalisasi L2. Menghitung topik yang sama saja menandai hampir semua
    pasangan, karena topik besar dan peneliti produktif mendominasi; IDF
    menurunkan bobot topik yang dimiliki banyak orang.
    """
    import math

    lids = sorted(topik_peneliti)
    topik_idx = {t: i for i, t in enumerate(sorted({r["topik_id"] for r in tulis}))}
    n_pen = len(lids)

    df = defaultdict(int)
    for lid in lids:
        for t in topik_peneliti[lid]:
            df[t] += 1
    idf = {t: math.log(n_pen / df[t]) for t in df}

    jumlah = {(r["local_id"], r["topik_id"]): r["jumlah"] for r in tulis}
    vek = np.zeros((n_pen, len(topik_idx)), dtype=np.float32)
    for i, lid in enumerate(lids):
        for t in topik_peneliti[lid]:
            # log(1+n) meredam dominasi peneliti sangat produktif
            vek[i, topik_idx[t]] = math.log1p(jumlah[(lid, t)]) * idf.get(t, 0.0)
    norm = np.linalg.norm(vek, axis=1, keepdims=True)
    norm[norm == 0] = 1.0
    vek /= norm

    sim = vek @ vek.T
    np.fill_diagonal(sim, 0.0)

    atas = sorted((sim[i, j] for i in range(n_pen) for j in range(i + 1, n_pen)),
                  reverse=True)
    maks = n_pen * (n_pen - 1) // 2
    print("\n[SEBIDANG] sebaran kemiripan kosinus:")
    for amb in (0.10, 0.20, 0.30, 0.40, 0.50):
        c = sum(1 for v in atas if v >= amb)
        print(f"      skor >= {amb:.2f}: {c:5d} pasangan ({100*c/maks:5.1f}%)")

    rows = []
    for i in range(n_pen):
        for j in range(i + 1, n_pen):
            s = float(sim[i, j])
            if s >= AMBANG_SEBIDANG:
                rows.append({
                    "a": lids[i], "b": lids[j], "skor": round(s, 4),
                    "jumlah_topik_sama": len(topik_peneliti[lids[i]]
                                             & topik_peneliti[lids[j]]),
                })
    print(f"\n      ambang dipakai {AMBANG_SEBIDANG} -> {len(rows)} pasangan "
          f"({100*len(rows)/maks:.1f}% dari {maks})")

    print("      Hapus SEBIDANG lama...")
    jalankan("MATCH ()-[r:SEBIDANG]->() DELETE r", timeout=600)
    n = 0
    for chunk in batched(rows, BATCH):
        jalankan(Q_TULIS_SEBIDANG, params={"rows": chunk})
        n += len(chunk)
        print(f"      ...{n}/{len(rows)}", end="\r")
    total = jalankan("MATCH ()-[r:SEBIDANG]->() RETURN count(r) AS n")["result"][0]["n"]
    print(f"\n      SEBIDANG: {total}")


if __name__ == "__main__":
    main()
