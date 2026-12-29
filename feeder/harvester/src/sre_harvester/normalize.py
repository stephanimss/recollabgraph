"""Pembersihan, dedup, dan penggabungan publikasi dari banyak sumber."""
from __future__ import annotations

import logging
import re
from difflib import SequenceMatcher

from .models import Publication

log = logging.getLogger("sre.normalize")

_DOI_RE = re.compile(r"10\.\d{4,9}/[-._;()/:a-z0-9]+", re.I)


def clean_doi(raw: str | None) -> str | None:
    """Seragamkan DOI: buang prefiks URL, huruf kecil, buang tanda baca di ujung."""
    if not raw:
        return None
    m = _DOI_RE.search(str(raw))
    if not m:
        return None
    return m.group(0).rstrip(".,;)").lower()


def clean_title(raw: str | None) -> str:
    if not raw:
        return ""
    t = re.sub(r"<[^>]+>", " ", raw)          # tag HTML
    t = re.sub(r"\s+", " ", t).strip()
    return t


def title_key(title: str) -> str:
    return "".join(ch for ch in title.lower() if ch.isalnum())


def similar(a: str, b: str) -> float:
    return SequenceMatcher(None, title_key(a), title_key(b)).ratio()


# ----------------------------------------------------------------------
def normalize(pub: Publication) -> Publication:
    pub.doi = clean_doi(pub.doi)
    pub.title = clean_title(pub.title) or "(tanpa judul)"
    if pub.abstract:
        pub.abstract = re.sub(r"\s+", " ", pub.abstract).strip()
        if len(pub.abstract) < 40:            # terlalu pendek = kemungkinan potongan
            pub.abstract_truncated = True
            pub.abstract = None
            pub.abstract_source = None
    if pub.year and not (1900 <= pub.year <= 2100):
        pub.year = None
    return pub


# ----------------------------------------------------------------------
def merge_two(base: Publication, other: Publication) -> Publication:
    """
    Gabungkan dua rekaman publikasi yang sama dari sumber berbeda.
    Aturan: field kosong diisi, field terisi TIDAK ditimpa,
    kecuali abstrak - yang lebih panjang menang.
    """
    data = base.model_dump()
    other_data = other.model_dump()

    for key, val in other_data.items():
        if key in ("sources", "topics", "keywords", "authors", "abstract",
                   "abstract_source", "abstract_truncated"):
            continue
        if data.get(key) in (None, "", []) and val not in (None, "", []):
            data[key] = val

    # abstrak: pilih yang lebih panjang (lebih mungkin utuh)
    a1 = (base.abstract or "").strip()
    a2 = (other.abstract or "").strip()
    if len(a2) > len(a1):
        data["abstract"] = other.abstract
        data["abstract_source"] = other.abstract_source
        data["abstract_truncated"] = other.abstract_truncated

    # penulis: ambil daftar terpanjang (paling lengkap)
    if len(other.authors) > len(base.authors):
        data["authors"] = other_data["authors"]

    # sitasi per sumber disimpan terpisah, jangan saling menimpa
    for fld in ("cited_by_scopus", "cited_by_scholar"):
        if data.get(fld) is None and other_data.get(fld) is not None:
            data[fld] = other_data[fld]
    counts = [c for c in (base.cited_by_count, other.cited_by_count) if c is not None]
    if counts:
        data["cited_by_count"] = max(counts)

    # gabungkan daftar
    data["sources"] = sorted(set(base.sources) | set(other.sources))
    data["keywords"] = sorted(set(base.keywords) | set(other.keywords))

    seen = {t.get("name") for t in base.topics}
    data["topics"] = base.topics + [t for t in other.topics if t.get("name") not in seen]

    return Publication(**data)


# ----------------------------------------------------------------------
def dedup(pubs: list[Publication], threshold: float = 0.92) -> list[Publication]:
    """
    Gabungkan duplikat lintas sumber.
    Tahap 1: cocokkan berdasarkan identitas pasti (DOI/EID/OpenAlex ID).
    Tahap 2: sisanya dicocokkan berdasarkan kemiripan judul + tahun.
    """
    by_id: dict[str, Publication] = {}
    leftovers: list[Publication] = []

    for pub in pubs:
        pub = normalize(pub)
        hard_key = None
        if pub.doi:
            hard_key = f"doi:{pub.doi}"
        elif pub.scopus_eid:
            hard_key = f"eid:{pub.scopus_eid}"
        elif pub.openalex_id:
            hard_key = f"oa:{pub.openalex_id}"

        if hard_key:
            if hard_key in by_id:
                by_id[hard_key] = merge_two(by_id[hard_key], pub)
            else:
                by_id[hard_key] = pub
        else:
            leftovers.append(pub)

    merged = list(by_id.values())

    # Tahap 2 - pencocokan judul untuk yang tidak punya identitas pasti
    for pub in leftovers:
        match = None
        for i, existing in enumerate(merged):
            if pub.year and existing.year and abs(pub.year - existing.year) > 1:
                continue
            if similar(pub.title, existing.title) >= threshold:
                match = i
                break
        if match is not None:
            merged[match] = merge_two(merged[match], pub)
        else:
            merged.append(pub)

    log.info("Dedup: %d rekaman -> %d publikasi unik", len(pubs), len(merged))
    return merged
