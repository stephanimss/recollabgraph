"""
Pemeriksa kelengkapan (coverage).

Menjawab pertanyaan: "apakah semua dataset benar-benar terambil, tidak ada
yang terpotong?" Caranya: bandingkan JUMLAH YANG SEHARUSNYA (dari metrik profil
tiap sumber, mis. works_count di OpenAlex / document-count di Scopus) dengan
JUMLAH YANG BENAR-BENAR TERAMBIL.

Selisih besar = ada yang terpotong/terlewat, dan laporan menandainya per peneliti
per sumber, bukan diam-diam.
"""
from __future__ import annotations

import logging

from .store import Store

log = logging.getLogger("sre.coverage")


def _expected_from_metrics(researcher: dict) -> dict[str, int | None]:
    """Perkiraan jumlah karya menurut tiap sumber (dari metrik profil)."""
    m = researcher.get("metrics", {}) or {}
    out: dict[str, int | None] = {}
    if "openalex" in m:
        out["openalex"] = m["openalex"].get("works_count")
    if "scopus" in m:
        out["scopus"] = m["scopus"].get("document_count")
    if "scholar" in m:
        # Scholar tidak melaporkan jumlah dokumen; hanya sitasi. Dilewati.
        out["scholar"] = None
    return out


def check_coverage(store: Store, tolerance: float = 0.15) -> list[dict]:
    """
    Kembalikan daftar temuan kelengkapan per peneliti.

    tolerance: selisih relatif yang masih dianggap wajar (mis. 0.15 = 15%),
    karena sumber memang tidak pernah sama persis. Di atas itu ditandai.
    """
    findings: list[dict] = []

    for r in store.all_researchers():
        local_id = r["local_id"]
        pubs = store.all_publications(local_id)
        collected_total = len(pubs)

        # berapa yang mengandung tiap sumber di jejak asalnya
        by_source: dict[str, int] = {}
        for p in pubs:
            for s in p.get("sources", []):
                root = s.split(":")[0]
                by_source[root] = by_source.get(root, 0) + 1

        expected = _expected_from_metrics(r)

        source_notes = []
        status = "ok"
        for src, exp in expected.items():
            got = by_source.get(src, 0)
            if exp is None:
                continue
            if exp > 0 and got < exp * (1 - tolerance):
                gap = exp - got
                source_notes.append(
                    f"{src}: server {exp}, terambil {got} (kurang {gap})"
                )
                status = "kurang"

        # publikasi yang datanya tidak lengkap
        no_abstract = sum(1 for p in pubs if not (p.get("abstract") or "").strip())
        no_doi = sum(1 for p in pubs if not p.get("doi"))
        no_year = sum(1 for p in pubs if not p.get("year"))

        findings.append({
            "local_id": local_id,
            "name": r.get("full_name"),
            "collected": collected_total,
            "by_source": by_source,
            "expected": {k: v for k, v in expected.items() if v is not None},
            "status": status,
            "notes": "; ".join(source_notes),
            "tanpa_abstrak": no_abstract,
            "tanpa_doi": no_doi,
            "tanpa_tahun": no_year,
        })

    return findings


def coverage_summary(findings: list[dict]) -> dict:
    total = len(findings)
    kurang = [f for f in findings if f["status"] == "kurang"]
    total_pubs = sum(f["collected"] for f in findings)
    total_no_abs = sum(f["tanpa_abstrak"] for f in findings)
    return {
        "peneliti": total,
        "peneliti_kurang": len(kurang),
        "total_publikasi": total_pubs,
        "tanpa_abstrak": total_no_abs,
        "persen_abstrak": (
            (total_pubs - total_no_abs) / total_pubs * 100 if total_pubs else 0
        ),
        "detail_kurang": kurang,
    }
