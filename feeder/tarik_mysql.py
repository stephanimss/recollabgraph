#!/usr/bin/env python3
"""tarik_mysql.py — Tarik tabel `documents` dari MySQL tim ke berkas JSON
dalam format masukan feeder (lihat feeder/BACA.md, "Format masukan").

Koneksi dibaca dari .env di akar proyek:
    MYSQL_HOST=...
    MYSQL_USER=...
    MYSQL_DB=...
Sandi diketik saat diminta (getpass) dan tidak disimpan.

Tabel `documents` berisi kolom `id`, `content` (abstrak), dan `metadata`
(JSON: title, year, authors[name, orcid, scopus_id, affiliation], dan bila ada
doi, venue/journal, type). Kunci metadata yang tidak ada dibiarkan kosong.

Semua penulis keluar sebagai penulis tanpa `local_id`, artinya akan dimuat
sebagai peneliti EKSTERNAL. Penulis yang merupakan peneliti internal harus
diberi `local_id` secara manual sebelum dimuat; feeder tidak pernah
mencocokkan nama secara otomatis (lihat BACA.md, "Identitas peneliti").

Jalankan:
    .venv/bin/python feeder/tarik_mysql.py --keluaran data/mysql_documents.json
    .venv/bin/python feeder/tarik_mysql.py --keluaran data/baru.json --sejak-id 9000
"""
import argparse
import getpass
import json
import os
import sys
from pathlib import Path

AKAR = Path(__file__).resolve().parent.parent

try:
    from dotenv import load_dotenv
    load_dotenv(AKAR / ".env")
except ImportError:
    pass


def env_wajib(nama):
    nilai = (os.getenv(nama) or "").strip()
    if not nilai:
        sys.exit(f"{nama} belum diisi di .env (lihat .env.example).")
    return nilai


def ubah(row):
    """Satu baris `documents` -> satu rekaman format masukan feeder."""
    try:
        meta = json.loads(row["metadata"]) if row["metadata"] else {}
    except json.JSONDecodeError:
        meta = {}
    penulis = []
    for a in meta.get("authors") or []:
        nama = (a.get("name") or "").strip()
        if nama:
            penulis.append({
                "nama": nama,
                "orcid": a.get("orcid"),
                "scopus_id": a.get("scopus_id"),
                "affiliation": a.get("affiliation"),
            })
    return {
        "judul": (meta.get("title") or "").strip(),
        "abstrak": (row["content"] or "").strip(),
        "tahun": meta.get("year"),
        "doi": meta.get("doi"),
        "venue": meta.get("venue") or meta.get("journal"),
        "tipe": meta.get("type"),
        "penulis": penulis,
        "mysql_id": row["id"],
    }


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--keluaran", required=True, help="berkas JSON hasil")
    ap.add_argument("--sejak-id", type=int, default=None,
                    help="hanya baris dengan id lebih besar dari ini (tarik data baru saja)")
    args = ap.parse_args()

    import pymysql   # hanya dibutuhkan di sini

    host, user, db = env_wajib("MYSQL_HOST"), env_wajib("MYSQL_USER"), env_wajib("MYSQL_DB")
    sandi = getpass.getpass(f"Sandi MySQL untuk {user}: ")
    conn = pymysql.connect(host=host, user=user, password=sandi, database=db,
                           connect_timeout=10, cursorclass=pymysql.cursors.DictCursor)
    with conn.cursor() as cur:
        if args.sejak_id is None:
            cur.execute("SELECT id, content, metadata FROM `documents` ORDER BY id")
        else:
            cur.execute("SELECT id, content, metadata FROM `documents` WHERE id > %s ORDER BY id",
                        (args.sejak_id,))
        rows = cur.fetchall()
    conn.close()

    hasil = [ubah(r) for r in rows]
    tanpa_judul = sum(1 for h in hasil if not h["judul"])
    hasil = [h for h in hasil if h["judul"]]
    Path(args.keluaran).write_text(json.dumps(hasil, ensure_ascii=False, indent=1), encoding="utf-8")

    print(f"{len(rows)} baris ditarik, {len(hasil)} rekaman ditulis ke {args.keluaran}")
    if tanpa_judul:
        print(f"{tanpa_judul} baris tanpa judul dilewati.")
    print("Berikutnya: beri local_id pada penulis internal, lalu "
          "feeder/muat_ke_arcadedb.py --masukan <berkas> (dry-run dulu).")


if __name__ == "__main__":
    main()
