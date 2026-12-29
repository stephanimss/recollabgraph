"""Skema data. Semua sumber dinormalisasi ke bentuk ini."""
from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field


class Researcher(BaseModel):
    local_id: str
    full_name: str
    department: str | None = None
    faculty: str | None = None
    institution: str | None = None
    email: str | None = None

    # Identitas antar-platform
    sinta_id: str | None = None
    scholar_id: str | None = None
    scopus_author_id: str | None = None
    openalex_id: str | None = None
    orcid: str | None = None

    # Metrik (per sumber, sengaja tidak digabung jadi satu angka)
    metrics: dict[str, dict[str, Any]] = Field(default_factory=dict)

    def has_any_id(self) -> bool:
        return any(
            [self.sinta_id, self.scholar_id, self.scopus_author_id, self.orcid]
        )


class Author(BaseModel):
    name: str
    orcid: str | None = None
    scopus_id: str | None = None
    openalex_id: str | None = None
    affiliation: str | None = None
    position: int | None = None
    is_corresponding: bool = False


class Publication(BaseModel):
    # --- kunci identitas ---
    doi: str | None = None
    scopus_eid: str | None = None
    scopus_id: str | None = None
    openalex_id: str | None = None
    s2_paper_id: str | None = None
    pmid: str | None = None
    arxiv_id: str | None = None

    # --- metadata inti ---
    title: str
    abstract: str | None = None
    abstract_source: str | None = None   # dari mana abstrak akhirnya didapat
    abstract_truncated: bool = False

    year: int | None = None
    publication_date: str | None = None
    type: str | None = None              # journal-article, proceedings, book-chapter
    language: str | None = None

    # --- tempat terbit ---
    venue: str | None = None
    venue_type: str | None = None
    issn: str | None = None
    volume: str | None = None
    issue: str | None = None
    pages: str | None = None
    publisher: str | None = None

    # --- penulis ---
    authors: list[Author] = Field(default_factory=list)
    author_count: int | None = None

    # --- dampak ---
    cited_by_count: int | None = None
    cited_by_scopus: int | None = None
    cited_by_scholar: int | None = None
    reference_count: int | None = None
    scholar_citation_id: str | None = None   # ID sitasi Scholar (spt data pembanding)

    # --- untuk Fingerprint / knowledge graph ---
    topics: list[dict[str, Any]] = Field(default_factory=list)  # {name, score, source}
    keywords: list[str] = Field(default_factory=list)

    # --- akses & tautan ---
    is_open_access: bool | None = None
    pdf_url: str | None = None
    source_url: str | None = None
    tldr: str | None = None

    # --- jejak asal data ---
    sources: list[str] = Field(default_factory=list)
    quartile: str | None = None          # khas SINTA/Scopus (Q1-Q4)
    sinta_score: float | None = None

    def dedup_key(self) -> str:
        if self.doi:
            return f"doi:{self.doi}"
        if self.scopus_eid:
            return f"eid:{self.scopus_eid}"
        if self.openalex_id:
            return f"oa:{self.openalex_id}"
        norm = "".join(ch for ch in self.title.lower() if ch.isalnum())[:80]
        return f"ty:{norm}:{self.year or ''}"

    def needs_abstract(self, min_chars: int = 120) -> bool:
        if not self.abstract:
            return True
        return len(self.abstract.strip()) < min_chars
