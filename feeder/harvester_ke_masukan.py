#!/usr/bin/env python3
"""harvester_ke_masukan.py — Ubah hasil harvester (sre.sqlite) menjadi berkas
JSON format masukan feeder, siap untuk muat_ke_arcadedb.py.

Penulis internal diambil dari tabel `authorship` harvester: publikasi itu
ditemukan di profil peneliti tersebut (SINTA/Scopus/Scholar/OpenAlex), jadi
local_id-nya ditetapkan oleh harvester, bukan ditebak dari nama. Penulis lain
dari daftar `authors` publikasi menjadi penulis eksternal. Nama di daftar itu
yang sama dengan peneliti internal YANG SUDAH TERKAIT ke publikasi tersebut
dibuang supaya orang yang sama tidak muncul dua kali.

PERHATIAN: Google Scholar mencocokkan publikasi ke profil berdasarkan nama,
sehingga profil peneliti bernama umum bisa memuat karya orang lain. Publikasi
yang HANYA ditemukan lewat Scholar karena itu dilewati secara bawaan
(--dengan-scholar-saja untuk menyertakannya, lalu verifikasi manual).

    .venv/bin/python feeder/harvester_ke_masukan.py \\
        --sqlite feeder/harvester/data/sre.sqlite --keluaran data/dari_harvester.json
    .venv/bin/python feeder/harvester_ke_masukan.py --sqlite ... --keluaran ... --hanya PTIUB001,PTIUB002

Berkas SQLite dibuka baca-saja.
"""
import argparse
import json
import re
import sqlite3
import unicodedata
from collections import Counter, defaultdict
from pathlib import Path


def normal(nama):
    s = unicodedata.normalize("NFKD", nama or "").encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z ]+", " ", s).split()


def orang_sama(nama_penulis, nama_peneliti):
    """Hanya untuk membuang duplikat peneliti yang SUDAH terkait ke publikasi ini."""
    a, b = normal(nama_penulis), normal(nama_peneliti)
    if not a or not b:
        return False
    if a == b:
        return True
    # "A. Budi Santoso" vs "Ahmad Budi Santoso": nama belakang sama, inisial depan sama
    return a[-1] == b[-1] and a[0][0] == b[0][0] and len(a[-1]) > 2


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--sqlite", required=True, help="basis data harvester (sre.sqlite)")
    ap.add_argument("--keluaran", required=True)
    ap.add_argument("--hanya", help="local_id dipisah koma; bawaan semua peneliti")
    ap.add_argument("--dengan-scholar-saja", action="store_true",
                    help="sertakan publikasi yang hanya ditemukan lewat Google Scholar")
    args = ap.parse_args()

    db = sqlite3.connect(f"file:{Path(args.sqlite).resolve()}?mode=ro", uri=True)
    peneliti = {}
    for lid, payload in db.execute("SELECT local_id, payload FROM researchers"):
        peneliti[lid] = json.loads(payload).get("full_name") or ""
    hanya = set(args.hanya.split(",")) if args.hanya else None

    terkait = defaultdict(list)
    for k, lid in db.execute("SELECT dedup_key, local_id FROM authorship"):
        if hanya is None or lid in hanya:
            terkait[k].append(lid)

    hasil, lewat = [], Counter()
    for k, payload in db.execute("SELECT dedup_key, payload FROM publications ORDER BY dedup_key"):
        if k not in terkait:
            continue
        p = json.loads(payload)
        if not (p.get("title") or "").strip():
            lewat["tanpa judul"] += 1
            continue
        if not args.dengan_scholar_saja and set(p.get("sources") or []) <= {"scholar", "sinta:googlescholar"}:
            lewat["hanya dari Google Scholar"] += 1
            continue
        lids = sorted(set(terkait[k]))
        penulis = [{"nama": peneliti.get(l) or l, "local_id": l} for l in lids]
        for a in p.get("authors") or []:
            nama = (a.get("name") or "").strip()
            if not nama or any(orang_sama(nama, peneliti.get(l, "")) for l in lids):
                continue
            penulis.append({"nama": nama, "orcid": a.get("orcid"), "scopus_id": a.get("scopus_id"),
                            "affiliation": a.get("affiliation")})
        abstrak = p.get("abstract") if not p.get("abstract_truncated") else None
        hasil.append({
            "judul": p["title"].strip(), "abstrak": abstrak, "tahun": p.get("year"),
            "doi": p.get("doi"), "venue": p.get("venue"), "issn": p.get("issn"),
            "tipe": p.get("type"), "sitasi": p.get("cited_by_count"), "penulis": penulis,
        })

    Path(args.keluaran).write_text(json.dumps(hasil, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"{len(hasil)} publikasi ditulis ke {args.keluaran}")
    for alasan, n in lewat.items():
        print(f"  dilewati ({alasan}): {n}")
    dipakai = sorted({l for ls in terkait.values() for l in ls})
    print(f"  peneliti internal yang terkait: {len(dipakai)}")
    print("Berikutnya: feeder/muat_ke_arcadedb.py --masukan", args.keluaran,
          "(dry-run; peneliti yang belum ada di graf perlu --peneliti-baru)")


if __name__ == "__main__":
    main()
