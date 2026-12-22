#!/usr/bin/env python3
"""petakan_topik_ke_asjc4.py — Memetakan setiap topik ke subkategori ASJC 4-digit.

Langkah 4 pipeline. Daftar kode diambil dari Scopus Source List (.xlsx), yang
diunduh sendiri dari laman Scopus Elsevier karena tidak boleh disebarkan ulang.
Di tingkat 4-digit nama kategori sudah cukup jelas, jadi deskripsi hanya
ditulis untuk kategori yang bermasalah (DESKRIPSI_PENGECUALIAN). Kandidat
dibatasi pada turunan kategori induk topik itu (skema 'ASJC'), sehingga
langkah 3 harus dijalankan lebih dulu.

    (:Topik)-[:TERMASUK_DALAM {skor}]->(:Kategori {skema: 'ASJC-4', kode, nama})

Skrip selalu melaporkan sebaran per kategori dan menandai "penarik", yaitu
kategori yang menyerap >20% publikasi.

Jalankan:
    .venv/bin/python pipeline/petakan_topik_ke_asjc4.py --periksa SOURCE_LIST.xlsx
    .venv/bin/python pipeline/petakan_topik_ke_asjc4.py --sumber SOURCE_LIST.xlsx --dry-run
    .venv/bin/python pipeline/petakan_topik_ke_asjc4.py --sumber SOURCE_LIST.xlsx
"""
import argparse
import os
import re
from collections import defaultdict

import requests
from sentence_transformers import SentenceTransformer, util

from klasifikasi_asjc import ARCADEDB_AUTH, ARCADEDB_URL, EMBED_MODEL  # noqa: E402

SKEMA = "ASJC-4"
AMBANG_PENARIK = 0.20   # label yang menyedot >20% publikasi ditandai

# Deskripsi pengecualian
# Hanya untuk kategori yang bermasalah: "penarik" dipersempit (dengan daftar
# BUKAN), kategori yang tak pernah terjangkau diperlebar. Bahasa Indonesia +
# padanan Inggris karena korpus campur; hindari kata generik seperti
# "analisis data", yang membuat satu kategori menyerap sebagian besar korpus.
DESKRIPSI_PENGECUALIAN = {
    # Dipersempit: kata "kualitas" menarik topik mutu situs web ke sini.
    "2213": "keselamatan kerja, manajemen risiko teknis, keandalan sistem, "
            "reliability engineering, analisis kegagalan, umur pakai komponen, "
            "pemeliharaan mesin, kendali mutu manufaktur, quality control produk, "
            "keselamatan industri, mitigasi bahaya "
            "(BUKAN: kualitas website, usability aplikasi, kepuasan pengguna, "
            "e-commerce, evaluasi antarmuka)",

    # Dipersempit ke sisi organisasi/aplikasi; menarik topik NLP dan clustering.
    "1710": "sistem informasi organisasi, sistem informasi manajemen, "
            "sistem informasi akademik, e-government, e-commerce, "
            "aplikasi berbasis web, evaluasi kualitas sistem informasi, "
            "penerimaan pengguna sistem, tata kelola teknologi informasi "
            "(BUKAN: algoritma pembelajaran mesin, clustering, klasifikasi, "
            "pengolahan bahasa alami, jaringan saraf tiruan)",

    # Diperlebar: nama polos tidak memuat "clustering" maupun "bahasa".
    "1702": "kecerdasan buatan, artificial intelligence, machine learning, "
            "pembelajaran mesin, deep learning, jaringan saraf tiruan, "
            "neural network, klasifikasi, classification, clustering, "
            "k-means, data mining, penggalian data, prediksi, peramalan, "
            "pengolahan bahasa alami, natural language processing, "
            "analisis sentimen, text mining, sistem pakar, algoritma genetika",

    # Diperlebar ke kosakata pengambilan keputusan yang dipakai korpus.
    "1803": "riset operasi, management science, pengambilan keputusan "
            "multi-kriteria, pembobotan kriteria, AHP, TOPSIS, SAW, "
            "sistem pendukung keputusan, sistem rekomendasi, perankingan "
            "alternatif, optimasi, algoritma genetika, penjadwalan, "
            "pendistribusian, rantai pasok",

    # Diperlebar: nama polos tidak memuat "loyalitas" atau "kepuasan pelanggan".
    "1406": "pemasaran, marketing, perilaku konsumen, kepuasan pelanggan, "
            "loyalitas pelanggan, loyalitas pengguna, niat beli, "
            "keputusan pembelian, citra merek, promosi, pemasaran digital, "
            "pengalaman pelanggan, kualitas layanan",
}


# Koreksi manual untuk kasus tunggal yang tidak bisa ditolong deskripsi.
# Setiap entri membawa potongan kata kunci yang diharapkan; bila topik sudah
# berubah, koreksi dilewati dengan peringatan.
KOREKSI_MANUAL = {
    # topik_id: (kode ASJC-4, potongan kata kunci)
    "bt_58": ("1702", "k-means clustering"),   # kata "data" menariknya ke 1710
}

Q_TOPIK = """
MATCH (t:Topik {sumber:'bertopic'})
OPTIONAL MATCH (t)-[:TERMASUK_DALAM]->(induk:Kategori {skema:'ASJC'})
RETURN t.topik_id AS topik_id, t.nama AS nama, t.kata_kunci AS kata_kunci,
       t.jumlah_dok AS jumlah_dok, induk.nama AS induk
ORDER BY t.jumlah_dok DESC
"""

Q_BUAT = """
UNWIND $rows AS row
MERGE (k:Kategori {skema: $skema, kode: row.kode})
  SET k.nama = row.nama
"""

# MERGE saja meninggalkan relasi lama bila pemetaan berubah, jadi hapus dulu.
Q_HAPUS_LAMA = """
MATCH (:Topik {sumber:'bertopic'})-[r:TERMASUK_DALAM]->(:Kategori {skema: $skema})
DELETE r
"""

Q_TULIS = """
UNWIND $rows AS row
MATCH (t:Topik {topik_id: row.topik_id})
MATCH (k:Kategori {skema: $skema, kode: row.kode})
MERGE (t)-[r:TERMASUK_DALAM]->(k)
  SET r.skor = row.skor
"""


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
        raise RuntimeError(f"Hasil TERPOTONG di {batas} baris -- perlu paginasi.")
    return hasil


def periksa_berkas(path, sheet=None):
    """Tampilkan sheet dan kolom berkas. Struktur Source List bisa berubah
    antarrilis. Dengan --sheet, tampilkan baris contoh dan uji pembacaannya."""
    import openpyxl
    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    print(f"Berkas : {path}")

    if sheet:
        if sheet not in wb.sheetnames:
            raise SystemExit(f"Sheet '{sheet}' tidak ada. Yang tersedia: "
                             + ", ".join(wb.sheetnames))
        ws = wb[sheet]
        print(f"Sheet  : '{sheet}' (~{ws.max_row} baris)\n")
        print("12 baris pertama:")
        for i, baris in enumerate(ws.iter_rows(min_row=1, max_row=12, values_only=True), 1):
            sel = [str(c)[:38] if c is not None else "" for c in baris]
            while sel and not sel[-1]:
                sel.pop()
            print(f"  {i:3d} | " + " || ".join(sel))
        print("\nUji pembacaan:")
        hasil = baca_subkategori(path, sheet)
        print(f"      {len(hasil)} kode 4-digit terbaca. Contoh:")
        for k, n in hasil[:5]:
            print(f"        {k}  {n}")
        return

    print(f"Sheet  : {len(wb.sheetnames)}\n")
    for nama in wb.sheetnames:
        ws = wb[nama]
        baris = next(ws.iter_rows(min_row=1, max_row=1, values_only=True), ())
        kolom = [str(c)[:34] for c in baris if c is not None]
        print(f"  [{nama}]  ~{ws.max_row} baris")
        print(f"     kolom: {', '.join(kolom[:8])}"
              + (f" ... (+{len(kolom)-8})" if len(kolom) > 8 else ""))
    print("\nCari sheet yang memuat DAFTAR KODE ASJC (kode 4-digit + namanya).")
    print("Lalu periksa isinya: --periksa BERKAS.xlsx --sheet \"NAMA SHEET\"")


def masuk_akal(ditemukan, nama_sheet):
    """Tolak sheet yang lolos hitungan tetapi isinya bukan nama subjek
    (mis. kolom bahasa jurnal "ENG; ITA" di sheet daftar jurnal)."""
    nama = list(ditemukan.values())
    # 1) Kode bahasa ISO: pendek, huruf besar semua, sering dipisah titik koma
    mirip_bahasa = sum(1 for n in nama
                       if re.fullmatch(r"[A-Z]{2,3}(\s*;\s*[A-Z]{2,3})*", n.strip()))
    if mirip_bahasa > len(nama) * 0.1:
        print(f"      (lewati '{nama_sheet}': {mirip_bahasa} nilai mirip kode bahasa)")
        return False
    # 2) Nama subjek seharusnya beragam. Kalau sedikit nama dipakai berulang
    #    untuk banyak kode, kemungkinan yang terbaca kolom pengelompokan.
    if len(set(nama)) < len(nama) * 0.5:
        print(f"      (lewati '{nama_sheet}': hanya {len(set(nama))} nama unik "
              f"untuk {len(nama)} kode -- kemungkinan kolom yang salah)")
        return False
    # 3) Nama subjek umumnya beberapa kata
    rerata_kata = sum(len(n.split()) for n in nama) / len(nama)
    if rerata_kata < 1.5:
        print(f"      (lewati '{nama_sheet}': rata-rata {rerata_kata:.1f} kata per nama)")
        return False
    return True


def baca_subkategori(path, sheet=None):
    """Ambil (kode, nama) subkategori 4-digit dari Source List.

    Nama diambil dari sel tepat setelah kode, karena sheet 'ASJC
    Classification Codes' memuat dua tabel bersebelahan (4-digit di kiri,
    27 induk di kanan). Kode berakhiran 00 adalah tingkat induk dan dilewati.
    """
    import openpyxl
    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)

    if sheet:
        kandidat_sheet = [sheet]
    else:
        # Sheet yang namanya menyebut ASJC didahulukan; sheet daftar jurnal
        # juga memuat kode ASJC dan bisa terbaca keliru.
        def prioritas(n):
            l = n.lower()
            return (0 if ("asjc" in l and ("class" in l or "code" in l))
                    else 1 if "asjc" in l else 2)
        kandidat_sheet = sorted(wb.sheetnames, key=prioritas)

    for nama_sheet in kandidat_sheet:
        if nama_sheet not in wb.sheetnames:
            raise SystemExit(f"Sheet '{nama_sheet}' tidak ada. Pakai --periksa dulu.")
        ws = wb[nama_sheet]
        ditemukan = {}
        for baris in ws.iter_rows(values_only=True):
            sel = list(baris)
            for i, c in enumerate(sel):
                if c is None:
                    continue
                teks = str(c).strip()
                if not (re.fullmatch(r"\d{4}", teks) and not teks.endswith("00")):
                    continue
                # nama = sel BERIKUTNYA yang berisi huruf
                for j in range(i + 1, min(i + 3, len(sel))):
                    if sel[j] is None:
                        continue
                    kandidat_nama = str(sel[j]).strip()
                    if re.search(r"[A-Za-z]{3}", kandidat_nama):
                        ditemukan.setdefault(teks, kandidat_nama)
                        break
                break        # satu kode per baris sudah cukup
        if len(ditemukan) >= 50 and masuk_akal(ditemukan, nama_sheet):
            print(f"      sheet terpakai: '{nama_sheet}'")
            return sorted(ditemukan.items())

    raise SystemExit(
        "Tidak menemukan daftar kode ASJC 4-digit di berkas ini.\n"
        "Jalankan --periksa untuk melihat isinya, lalu sebutkan sheet-nya\n"
        "secara manual dgn --sheet \"NAMA SHEET\".")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--periksa", metavar="XLSX", help="tampilkan sheet & kolom berkas")
    ap.add_argument("--sumber", metavar="XLSX", help="Scopus Source List (.xlsx)")
    ap.add_argument("--sheet", help="paksa pakai sheet tertentu")
    ap.add_argument("--induk", help="batasi ke satu kategori induk, mis. 'Computer Science'")
    ap.add_argument("--bebas-induk", action="store_true",
                    help="jangan batasi kandidat ke turunan kategori induk topik")
    ap.add_argument("--dry-run", action="store_true", help="jangan tulis ke ArcadeDB")
    args = ap.parse_args()

    berkas = args.periksa or args.sumber
    if berkas and not os.path.exists(berkas):
        raise SystemExit(
            f"Berkas tidak ditemukan: {berkas}\n"
            f"Unduh Scopus Source List (.xlsx) dari laman konten Scopus Elsevier,\n"
            f"lalu sebutkan path-nya, mis. --periksa ~/Downloads/source_list.xlsx")
    if args.periksa:
        periksa_berkas(args.periksa, args.sheet)
        return
    if not args.sumber:
        raise SystemExit("Sebutkan --sumber BERKAS.xlsx (atau --periksa dulu).")

    print("[1/5] Baca daftar subkategori dari Source List...")
    semua = baca_subkategori(args.sumber, args.sheet)
    print(f"      {len(semua)} kode 4-digit ditemukan.")

    # Kategori "Miscellaneous"/"General" dibuang: maknanya luas sehingga
    # selalu menang tipis.
    kandidat = [(k, n) for k, n in semua
                if "miscellaneous" not in n.lower() and "general" not in n.lower()]
    dibuang = len(semua) - len(kandidat)
    print(f"      {dibuang} kategori 'miscellaneous/general' dibuang dari kandidat.")
    print(f"      {len(kandidat)} kandidat dipakai.")

    print("[2/5] Ambil topik dari ArcadeDB...")
    topik = jalankan(Q_TOPIK)["result"]
    if args.induk:
        topik = [t for t in topik if t.get("induk") == args.induk]
    if not topik:
        raise SystemExit("Tidak ada topik. Pastikan layer BERTopic sudah terisi.")
    print(f"      {len(topik)} topik, {sum(t['jumlah_dok'] or 0 for t in topik)} publikasi.")

    print(f"[3/5] Cocokkan ({EMBED_MODEL})...")
    n_pengecualian = sum(1 for k, _n in kandidat if DESKRIPSI_PENGECUALIAN.get(k))
    print(f"      nama polos utk {len(kandidat)-n_pengecualian} kandidat, "
          f"deskripsi khusus utk {n_pengecualian}.")
    teks_kandidat = [f"{n}: {DESKRIPSI_PENGECUALIAN[k]}" if DESKRIPSI_PENGECUALIAN.get(k)
                     else n for k, n in kandidat]
    model = SentenceTransformer(EMBED_MODEL)
    emb_kat = model.encode(teks_kandidat, convert_to_tensor=True, show_progress_bar=False)
    emb_top = model.encode([t["kata_kunci"] or t["nama"] for t in topik],
                           convert_to_tensor=True, show_progress_bar=False)
    sims = util.cos_sim(emb_top, emb_kat)

    # Kandidat dibatasi pada turunan kategori induk topik (mis. induk 2700
    # hanya ke 27xx). Ini mencegah salah lintas cabang yang tidak bisa
    # diperbaiki deskripsi. Topik tanpa induk memakai seluruh kandidat.
    prefiks_induk = {}
    if not args.bebas_induk:
        peta_induk = {n: k for k, n in
                      [(x["kode"], x["nama"]) for x in jalankan(
                          "MATCH (k:Kategori {skema:'ASJC'}) RETURN k.kode AS kode, "
                          "k.nama AS nama")["result"]]}
        for t in topik:
            kode_induk = peta_induk.get(t.get("induk"))
            if kode_induk:
                prefiks_induk[t["topik_id"]] = kode_induk[:2]
        print(f"      dibatasi ke induk: {len(prefiks_induk)}/{len(topik)} topik "
              f"dibatasi ke turunan induknya.")

    rows, per_label = [], defaultdict(lambda: {"dok": 0, "topik": 0, "skor": []})
    n_koreksi = n_koreksi_lewat = 0
    total_dok = sum(t["jumlah_dok"] or 0 for t in topik)
    print(f"\n{'topik':>7} {'dok':>5} {'skor':>6}  {'subkategori':36} kata kunci")
    print("-" * 120)
    for i, t in enumerate(topik):
        pref = prefiks_induk.get(t["topik_id"])
        if pref:
            boleh = [j for j, (k, _n) in enumerate(kandidat) if k.startswith(pref)]
            if boleh:
                j = max(boleh, key=lambda x: float(sims[i][x]))
            else:
                j = int(sims[i].argmax())
        else:
            j = int(sims[i].argmax())
        kode, nama = kandidat[j]
        skor = float(sims[i][j])

        koreksi = KOREKSI_MANUAL.get(t["topik_id"])
        if koreksi:
            kode_benar, penanda = koreksi
            kk = (t.get("kata_kunci") or t.get("nama") or "").lower()
            if penanda.lower() not in kk:
                n_koreksi_lewat += 1
                print(f"      LEWAT koreksi {t['topik_id']}: penanda '{penanda}' "
                      f"tidak ada di kata kuncinya.")
            else:
                cocok = [(k, n) for k, n in semua if k == kode_benar]
                if not cocok:
                    print(f"      LEWAT koreksi {t['topik_id']}: kode "
                          f"{kode_benar} tidak ada di Source List.")
                else:
                    # skor asli disimpan sebagai jejak keyakinan model
                    idx = next((x for x, (k, _n) in enumerate(kandidat)
                                if k == kode_benar), None)
                    skor = float(sims[i][idx]) if idx is not None else skor
                    kode, nama = cocok[0]
                    n_koreksi += 1
        rows.append({"topik_id": t["topik_id"], "kode": kode, "skor": round(skor, 4)})
        e = per_label[(kode, nama)]
        e["dok"] += t["jumlah_dok"] or 0
        e["topik"] += 1
        e["skor"].append(skor)
        print(f"{t['topik_id']:>7} {t['jumlah_dok']:5d} {skor:6.3f}  {nama[:36]:36} "
              f"{(t['nama'] or '')[:40]}")

    if n_koreksi or n_koreksi_lewat:
        print(f"\n      koreksi manual diterapkan: {n_koreksi}/{len(KOREKSI_MANUAL)}"
              + (f", DILEWATI: {n_koreksi_lewat}" if n_koreksi_lewat else ""))
    print(f"\n[4/5] Sebaran ({len(per_label)} subkategori terpakai dari {len(kandidat)}):")
    penarik = []
    for (kode, nama), e in sorted(per_label.items(), key=lambda x: -x[1]["dok"]):
        porsi = e["dok"] / total_dok
        tanda = ""
        if porsi > AMBANG_PENARIK:
            tanda = "  <-- PENARIK, perlu deskripsi pempersempit"
            penarik.append((kode, nama, porsi))
        print(f"      {e['dok']:5d} ({porsi*100:4.1f}%) {e['topik']:3d} topik  "
              f"{kode} {nama[:40]:40}{tanda}")

    rendah = sorted([(r["skor"], r["topik_id"]) for r in rows])[:8]
    print(f"\n      8 pemetaan berskor TERENDAH (paling perlu ditinjau):")
    for s, tid in rendah:
        nama_t = next(t["nama"] for t in topik if t["topik_id"] == tid)
        print(f"        {s:.3f}  {tid:>7}  {nama_t[:64]}")

    if penarik:
        print(f"\n      LANGKAH BERIKUTNYA: {len(penarik)} label jadi penarik.")
        print("      Tambahkan deskripsi pempersempit di DESKRIPSI_PENGECUALIAN:")
        for kode, nama, porsi in penarik:
            print(f'        "{kode}": "...",   # {nama} ({porsi*100:.0f}% publikasi)')
    else:
        print("\n      Tidak ada penarik. Sebaran sudah wajar.")

    if args.dry_run:
        print("\n[DRY-RUN] Tidak ada yang ditulis ke ArcadeDB.")
        return

    print(f"\n[5/5] Tulis ke ArcadeDB (skema '{SKEMA}')...")
    dipakai = [{"kode": k, "nama": n} for (k, n) in per_label]
    jalankan(Q_BUAT, {"skema": SKEMA, "rows": dipakai})
    jalankan(Q_HAPUS_LAMA, {"skema": SKEMA})
    jalankan(Q_TULIS, {"skema": SKEMA, "rows": rows})

    n_rel = jalankan("MATCH (:Topik {sumber:'bertopic'})-[r:TERMASUK_DALAM]->"
                     "(:Kategori {skema:$skema}) RETURN count(r) AS n",
                     {"skema": SKEMA})["result"][0]["n"]
    print(f"      node subkategori : {len(dipakai)}")
    print(f"      relasi tertulis  : {n_rel}  (harus = {len(topik)} topik)")
    print("      OK" if n_rel == len(topik) else "      MASALAH: ada relasi lama tersisa.")


if __name__ == "__main__":
    main()
