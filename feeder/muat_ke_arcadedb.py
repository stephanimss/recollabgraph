#!/usr/bin/env python3
"""muat_ke_arcadedb.py — Tambahkan publikasi baru (dan peneliti internal baru)
ke graf ArcadeDB dengan konvensi yang sama seperti data awal.

Yang dibuat untuk setiap publikasi baru:
    (:Publikasi {dedup_key, judul, abstrak, tahun, doi, tipe, ...})
    (:Peneliti)-[:MENULIS]->(:Publikasi)
    (:Publikasi)-[:TERBIT_DI]->(:Venue)                       bila venue diisi
    (:Peneliti)-[:BERAFILIASI {jumlah, sumber}]->(:Institusi)  penulis eksternal UB/BRIN
Dengan --peneliti-baru juga:
    (:Peneliti {is_internal:true}), (:UnitKerja)-[:MEMILIKI]->(:Peneliti),
    (:UnitKerja)-[:AFILIASI]->(:Institusi)

Topik, kategori ASJC, keahlian, kolaborasi, dan vektor TIDAK dibuat di sini;
jalankan feeder/tetapkan_topik.py lalu feeder/bangun_ulang.sh sesudahnya.

ATURAN YANG TIDAK BOLEH DILONGGARKAN
- Penulis TIDAK PERNAH dicocokkan ke peneliti internal berdasarkan nama.
  Pencocokan nama pernah memberi satu peneliti 957 publikasi palsu. Penulis
  internal ditandai eksplisit dengan "local_id" di berkas masukan; penulis
  tanpa local_id menjadi peneliti eksternal "ext:<slug nama>".
- Publikasi yang sudah ada (dedup_key sama, DOI sama, atau 90 huruf pertama
  judul ternormalisasi sama) dilewati, tidak ditimpa.

Bawaan skrip ini dry-run: hanya menampilkan rencana. Menulis butuh --tulis,
dan sebelum menulis skrip membuat cadangan basis data (BACKUP DATABASE).
Setiap penulisan dicatat di feeder/log/ sehingga bisa dibatalkan:

    .venv/bin/python feeder/muat_ke_arcadedb.py --masukan baru.json
    .venv/bin/python feeder/muat_ke_arcadedb.py --masukan baru.json --tulis
    .venv/bin/python feeder/muat_ke_arcadedb.py --masukan baru.json \\
        --peneliti-baru peneliti_baru.csv --tulis
    .venv/bin/python feeder/muat_ke_arcadedb.py --kembalikan feeder/log/muat_<waktu>.json

Koneksi diambil dari scripts/lib/arcadedb.py (.env); akun harus boleh menulis.
"""
import argparse
import csv
import json
import re
import sys
import time
import unicodedata
from collections import Counter
from pathlib import Path

import requests

AKAR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(AKAR / "scripts"))
from lib.arcadedb import ARCADEDB_AUTH, ARCADEDB_URL, jalankan  # noqa: E402

FOLDER_LOG = Path(__file__).resolve().parent / "log"
BATCH = 300
HALAMAN = 5000

# Afiliasi penulis eksternal yang dipetakan ke node Institusi yang sudah ada.
# Ruang lingkup graf hanya UB dan BRIN; institusi lain tidak dibuatkan node.
PETA_INSTITUSI = [
    (re.compile(r"brawijaya", re.I), "UB"),
    (re.compile(r"national research and innovation|indonesian institute of sciences|"
                r"national nuclear energy agency|national research, development and innovation|"
                r"agency for the assessment and application|national institute of aeronautics|"
                r"badan riset dan inovasi nasional|\bBRIN\b", re.I), "BRIN"),
]


# ---------------------------------------------------------------- kunci
def slug(s):
    """Sama dengan pembentuk local_id eksternal dan venue_id di data awal."""
    return re.sub(r"[^a-z0-9]+", "_", (s or "").strip().lower()).strip("_")[:80]


def normal_judul(judul):
    """Sama dengan scripts/periksa_duplikat_publikasi.py."""
    s = unicodedata.normalize("NFKD", judul or "").encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", "", s.lower())


def bersih_doi(doi):
    d = (doi or "").strip().lower()
    d = re.sub(r"^(https?://)?(dx\.)?doi\.org/", "", d)
    return d or None


def dedup_key(rek):
    doi = bersih_doi(rek.get("doi"))
    if doi:
        return "doi:" + doi
    return "ty:" + re.sub(r"[^a-z0-9]", "", (rek["judul"] or "").lower())[:80] + ":" + str(rek.get("tahun"))


def institusi_dari(afiliasi):
    a = (afiliasi or "").strip()
    if not a or a.isdigit():
        return None
    for pola, kode in PETA_INSTITUSI:
        if pola.search(a):
            return kode
    return None


# ---------------------------------------------------------------- baca graf
def semua(perintah, kolom):
    """Baca berhalaman (ArcadeDB memotong di 20.000 baris tanpa galat)."""
    hasil, lewat = [], 0
    while True:
        bagian = jalankan(f"{perintah} SKIP {lewat} LIMIT {HALAMAN}")
        hasil.extend(bagian)
        if len(bagian) < HALAMAN:
            break
        lewat += HALAMAN
    return [{k: r.get(k) for k in kolom} for r in hasil]


def keadaan_graf():
    pubs = semua("MATCH (p:Publikasi) RETURN p.dedup_key AS k, p.doi AS d, p.doi_lain AS dl, "
                 "p.judul AS j ORDER BY k", ["k", "d", "dl", "j"])
    n = jalankan("MATCH (p:Publikasi) RETURN count(p) AS n")[0]["n"]
    if len(pubs) != n:
        sys.exit(f"Bacaan publikasi tidak lengkap ({len(pubs)} dari {n}); berhenti.")
    kunci = {p["k"] for p in pubs}
    doi = set()
    for p in pubs:
        lain = p["dl"] if isinstance(p["dl"], list) else [p["dl"]]
        for d in [p["d"]] + lain:
            if bersih_doi(d):
                doi.add(bersih_doi(d))
    judul = {normal_judul(p["j"])[:90]: p["k"] for p in pubs if normal_judul(p["j"])}
    peneliti = semua("MATCH (p:Peneliti) RETURN p.local_id AS id, p.is_internal AS internal, "
                     "p.nama AS nama ORDER BY id", ["id", "internal", "nama"])
    venue = {r["id"] for r in semua("MATCH (v:Venue) RETURN v.venue_id AS id ORDER BY id", ["id"])}
    unit = {r["kode"] for r in jalankan("MATCH (u:UnitKerja) RETURN u.kode AS kode")}
    inst = {r["nama"] for r in jalankan("MATCH (i:Institusi) RETURN i.nama AS nama")}
    return kunci, doi, judul, peneliti, venue, unit, inst


# ---------------------------------------------------------------- rencana
def baca_peneliti_baru(berkas):
    if not berkas:
        return []
    with open(berkas, encoding="utf-8") as f:
        baris = [{k: (v or "").strip() for k, v in r.items()} for r in csv.DictReader(f)]
    for r in baris:
        for k in ("local_id", "nama", "unit", "institusi"):
            if not r.get(k):
                sys.exit(f"{berkas}: kolom {k} kosong pada baris {r}")
        if r["local_id"].startswith("ext:"):
            sys.exit(f"{berkas}: local_id internal tidak boleh berawalan ext: ({r['local_id']})")
    return baris


def susun_rencana(rekaman, peneliti_baru, graf):
    kunci_ada, doi_ada, judul_ada, peneliti, venue_ada, unit_ada, inst_ada = graf
    id_ada = {p["id"] for p in peneliti}
    internal = {p["id"] for p in peneliti if p["internal"]}
    nama_internal = {normal_judul(p["nama"]): p["id"] for p in peneliti if p["internal"]}

    galat, peringatan = [], []
    for r in peneliti_baru:
        if r["local_id"] in id_ada:
            galat.append(f"peneliti baru {r['local_id']} sudah ada di graf")
        internal.add(r["local_id"])

    pub, lewati, ext_baru, venue_baru = [], Counter(), {}, {}
    menulis, terbit, afiliasi = [], [], Counter()
    kunci_dipakai, judul_dipakai = set(), set()

    for i, rek in enumerate(rekaman, 1):
        judul = (rek.get("judul") or "").strip()
        if not judul:
            galat.append(f"rekaman {i}: judul kosong")
            continue
        penulis = rek.get("penulis") or []
        if not penulis:
            galat.append(f"rekaman {i}: tidak ada penulis ({judul[:60]})")
            continue
        k = dedup_key(rek)
        nj = normal_judul(judul)[:90]
        doi = bersih_doi(rek.get("doi"))
        if k in kunci_ada or k in kunci_dipakai:
            lewati["dedup_key sudah ada"] += 1
            continue
        if doi and doi in doi_ada:
            lewati["DOI sudah ada"] += 1
            continue
        if nj in judul_ada or nj in judul_dipakai:
            lewati["judul sudah ada"] += 1
            continue
        kunci_dipakai.add(k)
        judul_dipakai.add(nj)

        abstrak = (rek.get("abstrak") or "").strip()
        pub.append({
            "dedup_key": k, "judul": judul, "abstrak": abstrak or None,
            "ada_abstrak": bool(abstrak), "tahun": rek.get("tahun"), "doi": doi,
            "tipe": rek.get("tipe"), "sitasi": rek.get("sitasi"),
            "mysql_ids": [rek["mysql_id"]] if rek.get("mysql_id") is not None else None,
            "abstract_source": "feeder" if abstrak else None,
        })

        dilihat = set()
        for a in penulis:
            nama = (a.get("nama") or "").strip()
            lid = (a.get("local_id") or "").strip()
            if lid:
                if lid not in internal:
                    galat.append(f"rekaman {i}: local_id {lid} bukan peneliti internal di graf "
                                 f"atau di --peneliti-baru")
                    continue
            else:
                if not nama:
                    continue
                lid = "ext:" + slug(nama)
                if normal_judul(nama) in nama_internal:
                    peringatan.append(f"'{nama}' sama dengan nama peneliti internal "
                                      f"{nama_internal[normal_judul(nama)]}, tetapi dimuat sebagai "
                                      f"{lid}. Beri local_id bila memang orang yang sama.")
                if lid not in id_ada and lid not in ext_baru:
                    ext_baru[lid] = {"local_id": lid, "nama": nama, "orcid": a.get("orcid"),
                                     "scopus_id": a.get("scopus_id"),
                                     "affiliation": a.get("affiliation")}
                kode = institusi_dari(a.get("affiliation"))
                if kode and kode in inst_ada:
                    afiliasi[(lid, kode)] += 1
            if lid in dilihat:
                continue
            dilihat.add(lid)
            menulis.append({"local_id": lid, "dedup_key": k})

        vnama = (rek.get("venue") or "").strip()
        if vnama:
            vid = slug(vnama)
            if vid not in venue_ada and vid not in venue_baru:
                venue_baru[vid] = {"venue_id": vid, "nama": vnama, "issn": rek.get("issn")}
            terbit.append({"dedup_key": k, "venue_id": vid})

    unit_baru = sorted({r["unit"] for r in peneliti_baru} - unit_ada)
    inst_baru = sorted({r["institusi"] for r in peneliti_baru} - inst_ada)
    return {
        "publikasi": pub, "lewati": dict(lewati), "peneliti_eksternal_baru": list(ext_baru.values()),
        "venue_baru": list(venue_baru.values()), "menulis": menulis, "terbit_di": terbit,
        "berafiliasi": [{"local_id": l, "institusi": i, "n": n} for (l, i), n in afiliasi.items()],
        "peneliti_baru": peneliti_baru, "unit_baru": unit_baru, "institusi_baru": inst_baru,
        "galat": galat, "peringatan": peringatan,
    }


def cetak_rencana(r):
    print("Rencana:")
    print(f"  publikasi baru              {len(r['publikasi'])}")
    for alasan, n in r["lewati"].items():
        print(f"  dilewati ({alasan:20}) {n}")
    print(f"  peneliti internal baru      {len(r['peneliti_baru'])}")
    print(f"  unit kerja baru             {len(r['unit_baru'])} {r['unit_baru'] or ''}")
    print(f"  institusi baru              {len(r['institusi_baru'])} {r['institusi_baru'] or ''}")
    print(f"  peneliti eksternal baru     {len(r['peneliti_eksternal_baru'])}")
    print(f"  venue baru                  {len(r['venue_baru'])}")
    print(f"  relasi MENULIS              {len(r['menulis'])}")
    print(f"    ke peneliti internal      "
          f"{sum(1 for m in r['menulis'] if not m['local_id'].startswith('ext:'))}")
    print(f"  relasi TERBIT_DI            {len(r['terbit_di'])}")
    print(f"  relasi BERAFILIASI (+n)     {len(r['berafiliasi'])}")
    for p in r["peringatan"][:20]:
        print("  PERINGATAN:", p)
    if len(r["peringatan"]) > 20:
        print(f"  ... dan {len(r['peringatan']) - 20} peringatan lain")
    for g in r["galat"][:20]:
        print("  GALAT:", g)


# ---------------------------------------------------------------- tulis
def per_batch(rows, perintah):
    for i in range(0, len(rows), BATCH):
        jalankan(perintah, {"rows": rows[i:i + BATCH]}, timeout=600)


def cadangan():
    r = requests.post(ARCADEDB_URL, auth=ARCADEDB_AUTH, timeout=900,
                      json={"language": "sql", "command": "BACKUP DATABASE"})
    if r.status_code >= 400:
        sys.exit(f"Cadangan gagal ({r.status_code}): {r.text[:300]}\nTidak ada yang ditulis.")
    hasil = r.json().get("result", [{}])[0]
    return hasil.get("backupFile") or str(hasil)


def tulis(r):
    for kode in r["institusi_baru"]:
        jalankan("MERGE (i:Institusi {nama: $n}) ON CREATE SET i.sumber = 'feeder'", {"n": kode})
    if r["peneliti_baru"]:
        per_batch(r["peneliti_baru"], """
UNWIND $rows AS row
MERGE (u:UnitKerja {kode: row.unit})
WITH u, row
MATCH (i:Institusi {nama: row.institusi})
MERGE (u)-[:AFILIASI]->(i)
MERGE (p:Peneliti {local_id: row.local_id})
  ON CREATE SET p.nama = row.nama, p.is_internal = true, p.institusi = row.institusi,
                p.prodi = row.prodi, p.scopus_id = row.scopus_id
MERGE (u)-[:MEMILIKI]->(p)""")
    per_batch(r["publikasi"], """
UNWIND $rows AS row
MERGE (p:Publikasi {dedup_key: row.dedup_key})
  ON CREATE SET p.judul = row.judul, p.abstrak = row.abstrak, p.ada_abstrak = row.ada_abstrak,
                p.tahun = row.tahun, p.doi = row.doi, p.tipe = row.tipe, p.sitasi = row.sitasi,
                p.mysql_ids = row.mysql_ids, p.abstract_source = row.abstract_source""")
    per_batch(r["peneliti_eksternal_baru"], """
UNWIND $rows AS row
MERGE (p:Peneliti {local_id: row.local_id})
  ON CREATE SET p.nama = row.nama, p.is_internal = false, p.orcid = row.orcid,
                p.scopus_id = row.scopus_id, p.affiliation = row.affiliation""")
    per_batch(r["menulis"], """
UNWIND $rows AS row
MATCH (a:Peneliti {local_id: row.local_id})
MATCH (b:Publikasi {dedup_key: row.dedup_key})
MERGE (a)-[:MENULIS]->(b)""")
    per_batch(r["venue_baru"], """
UNWIND $rows AS row
MERGE (v:Venue {venue_id: row.venue_id})
  ON CREATE SET v.nama = row.nama, v.issn = row.issn""")
    per_batch(r["terbit_di"], """
UNWIND $rows AS row
MATCH (b:Publikasi {dedup_key: row.dedup_key})
MATCH (v:Venue {venue_id: row.venue_id})
MERGE (b)-[:TERBIT_DI]->(v)""")
    per_batch(r["berafiliasi"], """
UNWIND $rows AS row
MATCH (p:Peneliti {local_id: row.local_id})
MATCH (i:Institusi {nama: row.institusi})
MERGE (p)-[a:BERAFILIASI]->(i)
  ON CREATE SET a.jumlah = 0, a.sumber = 'feeder'
SET a.jumlah = a.jumlah + row.n""")


def periksa(r):
    kunci = [p["dedup_key"] for p in r["publikasi"]]
    n = 0
    for i in range(0, len(kunci), BATCH):
        n += jalankan("MATCH (p:Publikasi) WHERE p.dedup_key IN $k RETURN count(p) AS n",
                      {"k": kunci[i:i + BATCH]})[0]["n"]
    m = jalankan("MATCH ()-[r:MENULIS]->(p:Publikasi) WHERE p.dedup_key IN $k RETURN count(r) AS n",
                 {"k": kunci[:5000]})[0]["n"] if len(kunci) <= 5000 else None
    print(f"Periksa: {n}/{len(kunci)} publikasi baru ada di graf"
          + (f", {m}/{len(r['menulis'])} relasi MENULIS" if m is not None else ""))
    return n == len(kunci) and (m is None or m == len(r["menulis"]))


# ---------------------------------------------------------------- kembalikan
def kembalikan(berkas):
    log = json.loads(Path(berkas).read_text(encoding="utf-8"))
    kunci = [p["dedup_key"] for p in log["publikasi"]]
    print(f"Membatalkan {berkas}: {len(kunci)} publikasi")
    print("Cadangan sebelum pemuatan itu:", log.get("cadangan"))
    for b in log["berafiliasi"]:
        jalankan("""
MATCH (p:Peneliti {local_id: $l})-[a:BERAFILIASI]->(i:Institusi {nama: $i})
SET a.jumlah = a.jumlah - $n
WITH a WHERE a.jumlah <= 0 DELETE a""", {"l": b["local_id"], "i": b["institusi"], "n": b["n"]})
    for i in range(0, len(kunci), BATCH):
        jalankan("MATCH (p:Publikasi) WHERE p.dedup_key IN $k DETACH DELETE p", {"k": kunci[i:i + BATCH]})
    # Node yang DIBUAT oleh pemuatan itu dihapus bila tidak lagi menulis atau
    # memuat publikasi apa pun. Relasi turunan (KOLABORASI, BIDANG_KEAHLIAN)
    # ikut terhapus dan dibangun ulang oleh bangun_ulang.sh.
    ext = [p["local_id"] for p in log["peneliti_eksternal_baru"]]
    for i in range(0, len(ext), BATCH):
        jalankan("MATCH (p:Peneliti) WHERE p.local_id IN $k AND NOT (p)-[:MENULIS]->() DETACH DELETE p",
                 {"k": ext[i:i + BATCH]})
    ven = [v["venue_id"] for v in log["venue_baru"]]
    for i in range(0, len(ven), BATCH):
        jalankan("MATCH (v:Venue) WHERE v.venue_id IN $k AND NOT ()-[:TERBIT_DI]->(v) DETACH DELETE v",
                 {"k": ven[i:i + BATCH]})
    internal = [p["local_id"] for p in log["peneliti_baru"]]
    if internal:
        jalankan("MATCH (p:Peneliti) WHERE p.local_id IN $k DETACH DELETE p", {"k": internal})
    for kode in log["unit_baru"]:
        jalankan("MATCH (u:UnitKerja {kode: $k}) WHERE NOT (u)-[:MEMILIKI]->() DETACH DELETE u", {"k": kode})
    for kode in log["institusi_baru"]:
        jalankan("MATCH (i:Institusi {nama: $k}) WHERE NOT (i)--() DELETE i", {"k": kode})
    sisa = jalankan("MATCH (p:Publikasi) WHERE p.dedup_key IN $k RETURN count(p) AS n", {"k": kunci[:5000]})
    print(f"Selesai. Sisa publikasi dari pemuatan itu: {sisa[0]['n']}")
    print("Lapisan turunan perlu dibangun ulang: feeder/bangun_ulang.sh")


# ---------------------------------------------------------------- utama
def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--masukan", help="berkas JSON format masukan feeder")
    ap.add_argument("--peneliti-baru", help="CSV peneliti internal baru (lihat contoh_peneliti_baru.csv)")
    ap.add_argument("--tulis", action="store_true", help="benar-benar menulis (bawaan: dry-run)")
    ap.add_argument("--tanpa-cadangan", action="store_true",
                    help="lewati BACKUP DATABASE (hanya untuk basis data uji)")
    ap.add_argument("--kembalikan", metavar="LOG", help="batalkan pemuatan dari berkas log")
    args = ap.parse_args()

    print(f"Basis data: {ARCADEDB_URL.rsplit('/', 1)[-1]} di {ARCADEDB_URL.split('/api/')[0]}")
    if args.kembalikan:
        return kembalikan(args.kembalikan)
    if not args.masukan:
        ap.error("--masukan wajib (atau --kembalikan)")

    rekaman = json.loads(Path(args.masukan).read_text(encoding="utf-8"))
    if not isinstance(rekaman, list):
        sys.exit("Berkas masukan harus berupa daftar (list) rekaman.")
    print(f"{len(rekaman)} rekaman dibaca dari {args.masukan}")
    rencana = susun_rencana(rekaman, baca_peneliti_baru(args.peneliti_baru), keadaan_graf())
    cetak_rencana(rencana)

    if rencana["galat"]:
        sys.exit(f"\n{len(rencana['galat'])} galat; perbaiki berkas masukan dulu. Tidak ada yang ditulis.")
    if not args.tulis:
        print("\nDry-run: tidak ada yang ditulis. Tambahkan --tulis untuk memuat.")
        return
    if not rencana["publikasi"] and not rencana["peneliti_baru"]:
        print("\nTidak ada yang baru; tidak ada yang ditulis.")
        return

    rencana["cadangan"] = None if args.tanpa_cadangan else cadangan()
    if rencana["cadangan"]:
        print("Cadangan dibuat:", rencana["cadangan"])
    FOLDER_LOG.mkdir(exist_ok=True)
    log = FOLDER_LOG / f"muat_{time.strftime('%Y%m%d-%H%M%S')}.json"
    rencana["masukan"] = str(args.masukan)
    rencana["basis_data"] = ARCADEDB_URL.split("/api/")[0] + " / " + ARCADEDB_URL.rsplit("/", 1)[-1]
    log.write_text(json.dumps(rencana, ensure_ascii=False, indent=1), encoding="utf-8")
    print("Log pembatalan:", log)

    t0 = time.time()
    tulis(rencana)
    ok = periksa(rencana)
    print(f"Selesai dalam {time.time() - t0:.1f} detik.")
    if not ok:
        sys.exit("Jumlah tidak cocok. Periksa graf, atau batalkan dengan --kembalikan.")
    print("Berikutnya: feeder/tetapkan_topik.py (dry-run dulu), lalu feeder/bangun_ulang.sh")


if __name__ == "__main__":
    main()
