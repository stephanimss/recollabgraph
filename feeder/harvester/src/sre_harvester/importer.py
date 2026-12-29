"""
Importer: ubah file Excel daftar peneliti menjadi data/researchers.csv.

Dibuat berdasarkan data nyata Data_Peneliti_PRSDI.xlsx, yang memuat
beberapa keadaan yang harus ditangani (bukan diasumsikan bersih):

  * URL SINTA punya banyak bentuk:
        /authors/profile/6000001
        /authors/profile/6000001/?view=goog
        /authors/scopusanalysis/6018051
    -> ID tetap diambil dari semua bentuk tersebut.

  * Kolom kadang TERTUKAR: ada baris yang kolom "Link Scopus" justru berisi
    URL Google Scholar. -> dideteksi dan dipindahkan ke kolom yang benar.

  * URL Scopus kadang bukan halaman penulis melainkan hasil pencarian nama
    (authorNamesList.uri) yang tidak memuat authorId.
    -> ditandai "perlu diperbaiki manual", tidak dibuang diam-diam.

  * Domain Scholar berbeda-beda: scholar.google.com, .co.id, .com.vn
    -> semuanya diterima, yang diambil hanya parameter user=.

  * Nama mengandung gelar ("Ir. Budi Santoso, S.ST., M.TI.")
    -> disimpan dua versi: nama asli (untuk tampilan) dan nama bersih
       (untuk pencocokan ke OpenAlex/Crossref).
"""
from __future__ import annotations

import csv
import logging
import re
import unicodedata
from pathlib import Path
from typing import Any

log = logging.getLogger("sre.importer")

# ---------------------------------------------------------------- pola URL
RE_SCOPUS_ID = re.compile(r"authorId=(\d{6,})", re.I)
RE_SCHOLAR_ID = re.compile(r"[?&]user=([A-Za-z0-9_-]{10,14})")
# menangkap /profile/, /scopusanalysis/, /googlescholaranalysis/, /wosanalysis/, dst.
RE_SINTA_ID = re.compile(r"/authors/[a-z]+/(\d{4,})", re.I)
RE_ORCID = re.compile(r"(\d{4}-\d{4}-\d{4}-\d{3}[\dX])", re.I)

IS_SCOPUS_URL = re.compile(r"scopus\.com", re.I)
IS_SCHOLAR_URL = re.compile(r"scholar\.google\.", re.I)
IS_SINTA_URL = re.compile(r"sinta\.", re.I)

# ------------------------------------------------------------------ gelar
# Gelar depan dan belakang yang lazim di Indonesia.
FRONT_TITLES = r"(?:Prof|Dr|Drs|Dra|Ir|H|Hj|dr)\.?"
DEGREE_TOKEN = re.compile(
    r"\b(?:S|M|A)\.\s?[A-Za-z]{1,4}\.?"      # S.Kom., M.T., S.ST., A.Md.
    r"|\bPh\.?\s?D\.?"                        # Ph.D
    r"|\bM\.?Sc\.?|\bB\.?Sc\.?|\bM\.?Eng\.?|\bM\.?Ed\.?"
    r"|\bS\.?T\.?\b|\bM\.?M\.?\b|\bM\.?T\.?\b",
    re.I,
)


def clean_name(raw: str) -> str:
    """
    Buang gelar depan & belakang agar nama bisa dicocokkan ke sumber luar.

    Hati-hati: inisial seperti "M. Teduh Uliniansyah" BUKAN gelar.
    Karena itu gelar hanya dibuang dari (a) awalan yang memang daftar gelar,
    dan (b) potongan setelah koma, dan (c) ujung nama - tidak pernah dari
    tengah bagian utama nama.
    """
    if not raw:
        return ""
    name = unicodedata.normalize("NFKC", str(raw)).strip()
    name = re.sub(r"\s+", " ", name)

    parts = [p.strip() for p in name.split(",") if p.strip()]
    if not parts:
        return ""

    head = parts[0]
    # potongan setelah koma: buang bila berupa gelar, pertahankan bila nama
    for p in parts[1:]:
        if not DEGREE_TOKEN.fullmatch(p.replace(" ", "")) and not _looks_like_degrees(p):
            head += " " + p

    # buang gelar depan (Prof. Dr. Ir. ...), boleh berlapis
    head = re.sub(rf"^(?:{FRONT_TITLES}\s+)+", "", head, flags=re.I)

    # buang gelar yang menempel di UJUNG saja, berulang
    prev = None
    while prev != head:
        prev = head
        head = re.sub(rf"[\s,]*(?:{DEGREE_TOKEN.pattern})\s*$", "", head, flags=re.I)

    head = re.sub(r"[.,]+\s*$", "", head)
    return re.sub(r"\s+", " ", head).strip()


def _looks_like_degrees(chunk: str) -> bool:
    """True bila potongan hanya berisi gelar, mis. 'S.ST.' atau 'M.Sc., Ph.D.'."""
    tokens = [t for t in re.split(r"[\s.]+", chunk) if t]
    if not tokens:
        return False
    stripped = DEGREE_TOKEN.sub("", chunk).strip(" .,")
    return stripped == ""


# ---------------------------------------------------------------- ekstraksi
def extract_ids(*cells: str) -> tuple[dict[str, str | None], list[str]]:
    """
    Ambil ID dari sekumpulan sel APA PUN urutannya.

    Kolom yang tertukar jadi tidak masalah: yang menentukan adalah isi URL,
    bukan posisi kolomnya.
    """
    ids: dict[str, str | None] = {
        "scopus_author_id": None, "scholar_id": None,
        "sinta_id": None, "orcid": None,
    }
    notes: list[str] = []

    for idx, raw in enumerate(cells):
        val = (str(raw) if raw is not None else "").strip()
        if not val or val.lower() in ("-", "none", "nan", "n/a"):
            continue

        matched = False

        if IS_SCOPUS_URL.search(val):
            m = RE_SCOPUS_ID.search(val)
            if m:
                ids["scopus_author_id"] = m.group(1)
                matched = True
            else:
                notes.append(
                    "URL Scopus berupa hasil pencarian nama, bukan halaman penulis "
                    "- authorId tidak ada, perlu diperbaiki manual"
                )
                matched = True

        if IS_SCHOLAR_URL.search(val):
            m = RE_SCHOLAR_ID.search(val)
            if m:
                if ids["scholar_id"] and ids["scholar_id"] != m.group(1):
                    notes.append("dua ID Scholar berbeda ditemukan")
                ids["scholar_id"] = m.group(1)
                if idx == 0:   # seharusnya kolom Scopus
                    notes.append("kolom Scopus berisi URL Scholar - dipindahkan otomatis")
                matched = True

        if IS_SINTA_URL.search(val):
            m = RE_SINTA_ID.search(val)
            if m:
                ids["sinta_id"] = m.group(1)
                matched = True
            else:
                notes.append("URL SINTA tidak memuat ID profil")
                matched = True

        m = RE_ORCID.search(val)
        if m and not ids["orcid"]:
            ids["orcid"] = m.group(1).upper()
            matched = True

        if not matched and val.startswith("http"):
            notes.append(f"URL tidak dikenali: {val[:60]}")

    return ids, notes


# ------------------------------------------------------------------ import
def _is_data_row(first_cell: Any) -> bool:
    if first_cell is None:
        return False
    txt = str(first_cell).strip().replace(".0", "")
    return txt.isdigit()


def import_excel(
    xlsx_path: Path,
    out_csv: Path,
    report_csv: Path,
    sheet_prefix: dict[str, str] | None = None,
    institution_map: dict[str, str] | None = None,
) -> dict[str, Any]:
    """
    Baca Excel -> tulis researchers.csv + import_report.csv.

    sheet_prefix   : nama sheet -> awalan local_id, mis. {"Sheet1": "PRSDI"}
    institution_map: nama sheet -> nama institusi
    """
    try:
        import openpyxl
    except ImportError as exc:  # pragma: no cover
        raise RuntimeError("Butuh openpyxl: pip install openpyxl") from exc

    wb = openpyxl.load_workbook(xlsx_path, data_only=True)
    sheet_prefix = sheet_prefix or {}
    institution_map = institution_map or {}

    rows_out: list[dict] = []
    problems: list[dict] = []
    seen_ids: dict[str, str] = {}     # id -> local_id pertama yang memakainya
    counter: dict[str, int] = {}

    for sheet_name in wb.sheetnames:
        ws = wb[sheet_name]
        prefix = sheet_prefix.get(sheet_name) or re.sub(
            r"[^A-Za-z0-9]", "", sheet_name
        ).upper()[:6] or "ORG"
        institution = institution_map.get(sheet_name, "")

        # tebak indeks kolom nama dari baris header bila ada
        for row in ws.iter_rows(min_row=1, values_only=True):
            if not _is_data_row(row[0]):
                continue

            raw_name = ""
            for cell in row[1:3]:
                if cell and not str(cell).startswith("http"):
                    raw_name = str(cell).strip()
                    break
            if not raw_name:
                continue

            position = ""
            for cell in row[2:4]:
                txt = str(cell or "").strip()
                if txt and not txt.startswith("http") and txt != raw_name:
                    position = txt
                    break

            link_cells = [c for c in row[3:] if c]
            ids, notes = extract_ids(*link_cells)

            counter[prefix] = counter.get(prefix, 0) + 1
            local_id = f"{prefix}{counter[prefix]:03d}"

            cleaned = clean_name(raw_name)
            if cleaned != raw_name.strip():
                notes.append(f"gelar dibuang untuk pencocokan: '{cleaned}'")

            # deteksi ID kembar antar peneliti (tanda salah salin)
            for field in ("scopus_author_id", "scholar_id", "sinta_id"):
                val = ids.get(field)
                if not val:
                    continue
                key = f"{field}:{val}"
                if key in seen_ids:
                    notes.append(
                        f"{field} sama dengan {seen_ids[key]} - kemungkinan salah salin"
                    )
                else:
                    seen_ids[key] = local_id

            n_ids = sum(1 for f in ("scopus_author_id", "scholar_id", "sinta_id", "orcid")
                        if ids.get(f))
            if n_ids == 0:
                notes.append("TIDAK ADA satu pun ID - hanya bisa dicari lewat nama")

            rows_out.append({
                "local_id": local_id,
                "full_name": cleaned or raw_name,
                "display_name": raw_name,
                "department": position,
                "faculty": "",
                "institution": institution,
                "email": "",
                "sinta_id": ids["sinta_id"] or "",
                "scholar_id": ids["scholar_id"] or "",
                "scopus_author_id": ids["scopus_author_id"] or "",
                "orcid": ids["orcid"] or "",
            })

            if notes:
                problems.append({
                    "local_id": local_id,
                    "nama": raw_name,
                    "sheet": sheet_name,
                    "jumlah_id": n_ids,
                    "catatan": "; ".join(notes),
                })

    # ------------------------------------------------------------------
    out_csv.parent.mkdir(parents=True, exist_ok=True)
    fields = ["local_id", "full_name", "display_name", "department", "faculty",
              "institution", "email", "sinta_id", "scholar_id",
              "scopus_author_id", "orcid"]
    with open(out_csv, "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=fields)
        w.writeheader()
        w.writerows(rows_out)

    report_csv.parent.mkdir(parents=True, exist_ok=True)
    with open(report_csv, "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(
            fh, fieldnames=["local_id", "nama", "sheet", "jumlah_id", "catatan"]
        )
        w.writeheader()
        w.writerows(problems)

    stats = {
        "total": len(rows_out),
        "scopus": sum(1 for r in rows_out if r["scopus_author_id"]),
        "scholar": sum(1 for r in rows_out if r["scholar_id"]),
        "sinta": sum(1 for r in rows_out if r["sinta_id"]),
        "orcid": sum(1 for r in rows_out if r["orcid"]),
        "tanpa_id": sum(
            1 for r in rows_out
            if not any([r["scopus_author_id"], r["scholar_id"],
                        r["sinta_id"], r["orcid"]])
        ),
        "bermasalah": len(problems),
        "out_csv": str(out_csv),
        "report_csv": str(report_csv),
    }
    return stats
