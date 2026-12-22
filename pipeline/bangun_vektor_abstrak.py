#!/usr/bin/env python3
"""bangun_vektor_abstrak.py — Vektor isi abstrak untuk kemiripan publikasi.

Langkah 7 pipeline. Vektor dihitung sekali dan disimpan sebagai
data/vektor_abstrak.npy (+ .json berisi urutan dedup_key), sehingga server
cukup membacanya dengan numpy tanpa memuat model.

Model membaca 128 token pertama (~90-100 kata), sedangkan abstrak median
sekitar 200 kata. Karena itu abstrak dipotong per 90 kata, tiap potongan
divektorkan, lalu dirata-rata; judul masuk potongan pertama. Model sama dengan
topik_bertopic.py: paraphrase-multilingual-MiniLM-L12-v2.

Ulangi bila publikasi berubah (ditambah, dilebur, abstrak diperbaiki), lalu
restart server. Memindah penulis tidak mengubah vektor.

Jalankan:
    .venv/bin/python pipeline/bangun_vektor_abstrak.py --uji 50   # cek cepat
    .venv/bin/python pipeline/bangun_vektor_abstrak.py            # seluruh data (~5 menit)
"""
import argparse
import json
import os
import sys
import time
from datetime import datetime
from pathlib import Path

import numpy as np
import requests

AKAR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(AKAR / "scripts"))

from lib.tanya_graf import AUTH, URL_BACA  # noqa: E402

MODEL = "paraphrase-multilingual-MiniLM-L12-v2"
KATA_PER_POTONG = 90          # di bawah batas 128 token model
HALAMAN = 1000                # publikasi per permintaan ke ArcadeDB


def _q(cypher, params=None):
    r = requests.post(URL_BACA, auth=AUTH, timeout=300,
                      json={"language": "opencypher", "command": cypher,
                            "params": params or {}})
    if r.status_code >= 400:
        raise RuntimeError(f"ArcadeDB {r.status_code}: {r.text[:200]}")
    return r.json().get("result", [])


def ambil_publikasi(batas=None):
    """Semua publikasi berabstrak, urut dedup_key, diambil per halaman."""
    total = _q("MATCH (k:Publikasi) WHERE k.abstrak IS NOT NULL "
               "RETURN count(k) AS n")[0]["n"]
    target = min(total, batas) if batas else total
    hasil = []
    while len(hasil) < target:
        ambil = min(HALAMAN, target - len(hasil))
        hasil += _q("""
MATCH (k:Publikasi) WHERE k.abstrak IS NOT NULL
RETURN k.dedup_key AS kunci, k.judul AS judul, k.abstrak AS abstrak
ORDER BY k.dedup_key SKIP $lewati LIMIT $ambil""",
                    {"lewati": len(hasil), "ambil": ambil})
        print(f"      diambil {len(hasil):,}/{target:,}", end="\r")
    print()
    return hasil, total


def potongan(judul, abstrak):
    kata = (abstrak or "").split()
    if not kata:
        return [judul or ""]
    bagian = [" ".join(kata[i:i + KATA_PER_POTONG])
              for i in range(0, len(kata), KATA_PER_POTONG)]
    bagian[0] = f"{judul or ''}. {bagian[0]}"
    return bagian


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--uji", type=int, metavar="N",
                    help="hanya N publikasi, ditulis ke berkas *_uji")
    ap.add_argument("--keluaran", default=str(AKAR / "data"),
                    help="folder keluaran (bawaan: data/)")
    a = ap.parse_args()

    folder = Path(a.keluaran)
    folder.mkdir(parents=True, exist_ok=True)
    nama = "vektor_abstrak_uji" if a.uji else "vektor_abstrak"
    t0 = time.time()

    print(f"[1/4] Mengambil publikasi berabstrak...")
    pubs, total_db = ambil_publikasi(a.uji)
    kunci = [p["kunci"] for p in pubs]
    if len(set(kunci)) != len(kunci):
        sys.exit("BERHENTI: ada dedup_key ganda -- periksa duplikat publikasi dulu.")

    print(f"[2/4] Memotong abstrak per {KATA_PER_POTONG} kata...")
    teks, pemilik = [], []
    for i, p in enumerate(pubs):
        for b in potongan(p["judul"], p["abstrak"]):
            teks.append(b)
            pemilik.append(i)
    print(f"      {len(pubs):,} publikasi -> {len(teks):,} potongan "
          f"(rata-rata {len(teks) / max(len(pubs), 1):.1f} per publikasi)")

    print(f"[3/4] Memuat model {MODEL} dan menghitung vektor...")
    from sentence_transformers import SentenceTransformer
    model = SentenceTransformer(MODEL)
    vp = model.encode(teks, batch_size=64, normalize_embeddings=True,
                      show_progress_bar=True, convert_to_numpy=True)
    jumlah = np.zeros((len(pubs), vp.shape[1]), dtype=np.float64)
    np.add.at(jumlah, np.array(pemilik), vp)
    vektor = jumlah / np.linalg.norm(jumlah, axis=1, keepdims=True)
    vektor = vektor.astype(np.float32)

    print("[4/4] Memeriksa dan menyimpan...")
    norma = np.linalg.norm(vektor, axis=1)
    masalah = []
    if np.isnan(vektor).any():
        masalah.append("ada NaN")
    if not np.allclose(norma, 1.0, atol=1e-3):
        masalah.append(f"panjang vektor tidak 1 (min {norma.min():.4f})")
    if not a.uji and len(pubs) != total_db:
        masalah.append(f"jumlah {len(pubs)} != basis data {total_db}")
    if masalah:
        sys.exit("BERHENTI, tidak disimpan: " + "; ".join(masalah))

    # Tulis ke nama sementara dulu: kalau mati di tengah, berkas lama utuh.
    npy, meta = folder / f"{nama}.npy", folder / f"{nama}.json"
    np.save(folder / f"{nama}.tmp.npy", vektor)
    (folder / f"{nama}.tmp.json").write_text(json.dumps({
        "model": MODEL, "dimensi": int(vektor.shape[1]),
        "kata_per_potong": KATA_PER_POTONG,
        "teks": "judul + abstrak, dipotong per kata lalu dirata-rata",
        "jumlah": len(kunci), "dibuat": datetime.now().isoformat(timespec="seconds"),
        "kunci": kunci}, ensure_ascii=False))
    os.replace(folder / f"{nama}.tmp.npy", npy)
    os.replace(folder / f"{nama}.tmp.json", meta)

    print("=" * 62)
    print(f"  publikasi   : {len(kunci):,}" + ("" if a.uji else f" (basis data {total_db:,})"))
    print(f"  matriks     : {vektor.shape[0]:,} x {vektor.shape[1]}")
    print(f"  berkas      : {npy} ({npy.stat().st_size / 1e6:.1f} MB)")
    print(f"  waktu       : {time.time() - t0:.0f} detik")
    print("  pemeriksaan : lolos (tanpa NaN, panjang 1, kunci unik)")
    print("=" * 62)


if __name__ == "__main__":
    main()
