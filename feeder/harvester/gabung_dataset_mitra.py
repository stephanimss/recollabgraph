"""
Gabungkan dataset mitra (master_scholar.json, master_scopus.json,
master_sinta_lengkap.json) dengan data kita di sre.sqlite.

Mode default: DRY RUN - cuma menghasilkan laporan CSV, TIDAK menulis apa pun
ke database. Jalankan dengan --apply untuk benar-benar menyimpan hasilnya.

Aturan gabung:
  - Kalau kita SUDAH punya abstrak untuk suatu publikasi, abstrak kita dipertahankan.
  - Kalau kita BELUM punya, isi dari mitra (urutan: scopus > sinta > scholar,
    karena scopus/sinta 100% terverifikasi py DOI, scholar dipakai kalau
    yang lain tidak ada).
  - Field lain (doi, venue, keywords, issn, cited_by) diisi kalau kosong di kita.
  - Publikasi yang ada di mitra tapi TIDAK ketemu padanannya di kita -> dicatat
    sebagai "BARU", ditambahkan sebagai publikasi baru (hanya saat --apply).
  - Pencocokan: DOI persis dulu, baru judul+tahun mirip (ambang 0.85).
"""
from __future__ import annotations

import csv
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "src"))

from difflib import SequenceMatcher

from sre_harvester.normalize import title_key, clean_doi
from sre_harvester.store import Store

ROOT = Path(__file__).resolve().parent
MITRA_DIR = ROOT / "data/mitra"
TITLE_SIM_THRESHOLD = 0.85

KATEGORI_NORMALIZE = {
    "PRSDI": "PRSDI", "PTI UB": "PTIUB", "SI UB": "SIUB", "TI UB": "TIUB",
}


def load_crosswalk():
    """researchers.csv -> {scholar_id: local_id}, {scopus_id: local_id}, {sinta_id: local_id}"""
    cw = {"scholar": {}, "scopus": {}, "sinta": {}}
    with open(ROOT / "data/researchers.csv") as f:
        for row in csv.DictReader(f):
            lid = row["local_id"]
            if row.get("scholar_id"):
                cw["scholar"][row["scholar_id"]] = lid
            if row.get("scopus_author_id"):
                cw["scopus"][row["scopus_author_id"]] = lid
            if row.get("sinta_id"):
                cw["sinta"][row["sinta_id"]] = lid
    return cw


def parse_int(v):
    if v is None:
        return None
    m = re.search(r"-?\d+", str(v))
    return int(m.group()) if m else None


def clean_text(v):
    v = (v or "").strip()
    return None if v in ("-", "", "N/A", "n/a") else v


def normalize_papers(path: Path, id_map: dict, source_tag: str) -> list[dict]:
    """Ubah papers dari 1 file mitra jadi list record ternormalisasi."""
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    out = []
    for rid, item in data.items():
        local_id = id_map.get(rid)
        if not local_id:
            continue  # tidak ketemu crosswalk-nya (mis. ID lama yg sudah kita buang)
        for p in item.get("papers", []):
            out.append({
                "local_id": local_id,
                "title": clean_text(p.get("judul")),
                "year": parse_int(p.get("tahun")),
                "doi": clean_doi(p.get("doi")),
                "abstract": clean_text(p.get("abstrak")),
                "venue": clean_text(p.get("jurnal")),
                "cited_by": parse_int(p.get("sitasi")),
                "keywords": p.get("keywords") or [],
                "issn": clean_text(p.get("issn")),
                "authors_raw": p.get("author_utama"),
                "co_authors": p.get("co_authors") or [],
                # Dulu diberi prefiks "teman:" (mis. "teman:scholar"). Sejak
                # penyeragaman penamaan sumber, tag ditulis polos ("scholar",
                # "sinta", "scopus") supaya konsisten dgn nilai abstract_source
                # lain di graf -- lihat scripts/migrasi_penamaan_sumber.py.
                "source_tag": source_tag,
            })
    return out


def load_our_publications(store: Store):
    """local_id -> list of (dedup_key, payload dict, title_key precomputed).

    title_key di-cache sekali di sini supaya tidak dihitung ulang tiap kali
    dibandingkan dengan publikasi mitra (dulu ini yang bikin lambat: title_key
    dihitung ulang untuk kandidat yang SAMA berkali-kali).
    """
    from collections import defaultdict
    by_researcher = defaultdict(list)
    pub_by_key = store.publications_by_key()
    for local_id, dedup_key in store.authorships():
        pub = pub_by_key.get(dedup_key)
        if pub is not None:
            tk = title_key(pub.get("title") or "")
            by_researcher[local_id].append((dedup_key, pub, tk))
    return by_researcher


def find_match(pub_mitra: dict, our_pubs: list[tuple[str, dict, str]]) -> tuple[str, dict, str] | None:
    """Cari padanan di our_pubs. Kembalikan (dedup_key, payload, cara_cocok) atau None."""
    # 1) DOI persis
    if pub_mitra["doi"]:
        for key, pub, _tk in our_pubs:
            if pub.get("doi") and pub["doi"].lower() == pub_mitra["doi"].lower():
                return key, pub, "doi"
    # 2) judul+tahun mirip
    if pub_mitra["title"]:
        tk_mitra = title_key(pub_mitra["title"])
        matcher = SequenceMatcher(None, tk_mitra, "")
        best, best_score = None, 0.0
        for key, pub, tk in our_pubs:
            if not tk:
                continue
            matcher.set_seq2(tk)
            score = matcher.ratio()
            if pub_mitra["year"] and pub.get("year") and pub_mitra["year"] != pub["year"]:
                score -= 0.15  # tahun beda -> turunkan skor, bukan diskualifikasi total
            if score > best_score:
                best_score, best = score, (key, pub)
        if best and best_score >= TITLE_SIM_THRESHOLD:
            return best[0], best[1], f"judul({best_score:.2f})"
    return None


def main(apply: bool = False):
    import time
    t0 = time.monotonic()

    def log(msg):
        print(f"[{time.monotonic()-t0:6.1f}s] {msg}", flush=True)

    log("membuka database...")
    store = Store(ROOT / "data/sre.sqlite")
    log("memuat crosswalk researchers.csv...")
    crosswalk = load_crosswalk()
    log("memuat publikasi kita dari sre.sqlite (+ precompute title_key)...")
    our_pubs = load_our_publications(store)
    log(f"selesai: {sum(len(v) for v in our_pubs.values())} publikasi kita dimuat, "
        f"{len(our_pubs)} peneliti")

    sumber_mitra = [
        (MITRA_DIR / "master_scopus.json", crosswalk["scopus"], "scopus"),
        (MITRA_DIR / "master_sinta_lengkap.json", crosswalk["sinta"], "sinta"),
        (MITRA_DIR / "master_scholar.json", crosswalk["scholar"], "scholar"),
    ]

    report_rows = []
    n_enriched = 0
    n_new = 0
    n_skip_no_crosswalk = 0

    for path, id_map, tag in sumber_mitra:
        if not path.exists():
            log(f"[lewat] {path} tidak ditemukan")
            continue
        log(f"memuat & menormalisasi {path.name}...")
        publikasi_mitra = normalize_papers(path, id_map, tag)
        log(f"{path.name}: {len(publikasi_mitra)} publikasi (dari peneliti yg cocok crosswalk) - mulai mencocokkan...")

        for i, fp in enumerate(publikasi_mitra):
            if i and i % 500 == 0:
                log(f"  ... {i}/{len(publikasi_mitra)} publikasi {tag} diproses "
                    f"(diperkaya={n_enriched}, baru={n_new})")
            local_id = fp["local_id"]
            candidates = our_pubs.get(local_id, [])
            match = find_match(fp, candidates)

            if match:
                key, pub, how = match
                filled = []
                if not (pub.get("abstract") or "").strip() and fp["abstract"]:
                    filled.append("abstract")
                if not pub.get("doi") and fp["doi"]:
                    filled.append("doi")
                if not pub.get("venue") and fp["venue"]:
                    filled.append("venue")
                if not pub.get("issn") and fp["issn"]:
                    filled.append("issn")
                if not pub.get("keywords") and fp["keywords"]:
                    filled.append("keywords")

                if filled:
                    n_enriched += 1
                report_rows.append({
                    "local_id": local_id, "judul": fp["title"][:80] if fp["title"] else "",
                    "status": "DIPERKAYA" if filled else "COCOK_TANPA_TAMBAHAN",
                    "cara_cocok": how, "field_terisi": ";".join(filled),
                    "sumber_mitra": fp["source_tag"],
                })

                if apply and filled:
                    if "abstract" in filled:
                        pub["abstract"] = fp["abstract"]
                        pub["abstract_source"] = fp["source_tag"]
                        pub["abstract_truncated"] = False
                    if "doi" in filled:
                        pub["doi"] = fp["doi"]
                    if "venue" in filled:
                        pub["venue"] = fp["venue"]
                    if "issn" in filled:
                        pub["issn"] = fp["issn"]
                    if "keywords" in filled:
                        pub["keywords"] = fp["keywords"]
                    if fp["source_tag"] not in (pub.get("sources") or []):
                        pub.setdefault("sources", []).append(fp["source_tag"])
                    store.save_publication(local_id, pub)
            else:
                n_new += 1
                report_rows.append({
                    "local_id": local_id, "judul": (fp["title"] or "")[:80],
                    "status": "BARU_DARI_TEMAN", "cara_cocok": "-",
                    "field_terisi": "(publikasi baru)", "sumber_mitra": fp["source_tag"],
                })
                if apply:
                    new_pub = {
                        "doi": fp["doi"], "title": fp["title"], "abstract": fp["abstract"],
                        "abstract_source": fp["source_tag"] if fp["abstract"] else None,
                        "abstract_truncated": False, "year": fp["year"], "venue": fp["venue"],
                        "issn": fp["issn"], "keywords": fp["keywords"],
                        "cited_by_count": fp["cited_by"], "authors": [], "sources": [fp["source_tag"]],
                        "topics": [],
                    }
                    dedup_key = (f"doi:{fp['doi']}" if fp["doi"] else
                                 "ty:" + re.sub(r"[^a-z0-9]", "", (fp["title"] or "").lower())[:80]
                                 + f":{fp['year'] or ''}")
                    new_pub["dedup_key"] = dedup_key
                    store.save_publication(local_id, new_pub)
                    our_pubs.setdefault(local_id, []).append(
                        (dedup_key, new_pub, title_key(new_pub.get("title") or ""))
                    )

    out_csv = ROOT / "data/output/merge_report.csv"
    with open(out_csv, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=["local_id", "judul", "status", "cara_cocok",
                                           "field_terisi", "sumber_mitra"])
        w.writeheader()
        w.writerows(report_rows)

    log(f"\n=== Ringkasan ({'DITERAPKAN ke database' if apply else 'DRY RUN - belum ditulis'}) ===")
    log(f"Publikasi cocok & diperkaya field baru: {n_enriched}")
    log(f"Publikasi baru dari mitra (tidak ada di kita): {n_new}")
    log(f"Laporan lengkap: {out_csv}")
    store.close()


if __name__ == "__main__":
    main(apply="--apply" in sys.argv)
