"""
Scopus via API RESMI Elsevier.

CATATAN PENTING
---------------
Scraping HTML scopus.com melanggar Terms of Use Elsevier dan akan diblokir.
Proyek ini memakai API resmi. Cara mendapatkan akses:

  1. Daftar gratis di https://dev.elsevier.com/ -> buat API key
  2. Jalankan dari jaringan kampus yang BERLANGGANAN Scopus
     (atau minta Institutional Token ke Elsevier untuk akses dari luar kampus)

Tanpa langganan, API tetap bisa dipanggil tetapi:
  - view=COMPLETE ditolak (403) -> otomatis turun ke view=STANDARD
  - abstrak sering tidak tersedia -> ditutup oleh lapisan enrich (OpenAlex/Crossref)
"""
from __future__ import annotations

import logging

from ..models import Author, Publication, Researcher
from ..http import PermanentError
from .base import Source

log = logging.getLogger("sre.scopus")


class ScopusSource(Source):
    name = "scopus"

    def __init__(self, cfg, http, store):
        super().__init__(cfg, http, store)
        self.base = cfg.get("sources.scopus.base_url", "https://api.elsevier.com/content")
        self.page_size = int(cfg.get("sources.scopus.page_size", 25))
        self.max_results = int(cfg.get("sources.scopus.max_results", 2000))
        self.view = cfg.get("sources.scopus.view", "COMPLETE")

    # ------------------------------------------------------------------
    def available(self) -> tuple[bool, str]:
        ok, why = super().available()
        if not ok:
            return ok, why
        if not self.cfg.scopus_key:
            return False, "SCOPUS_API_KEY kosong di .env - sumber dilewati"
        return True, ""

    def can_handle(self, r: Researcher) -> bool:
        return bool(r.scopus_author_id)

    def _headers(self) -> dict:
        h = {"X-ELS-APIKey": self.cfg.scopus_key, "Accept": "application/json"}
        if self.cfg.scopus_token:
            h["X-ELS-Insttoken"] = self.cfg.scopus_token
        return h

    # ------------------------------------------------------------------
    def fetch_profile(self, r: Researcher) -> dict:
        if not r.scopus_author_id:
            return {}
        try:
            data = self.http.get_json(
                f"{self.base}/author/author_id/{r.scopus_author_id}",
                params={"view": "METRICS"},
                headers=self._headers(),
            )
        except PermanentError as exc:
            log.warning("Scopus profil %s: %s", r.local_id, exc)
            return {}

        resp = (data.get("author-retrieval-response") or [{}])[0]
        coredata = resp.get("coredata") or {}
        h_index = resp.get("h-index")
        return {
            "metrics": {
                "h_index": self._int(h_index),
                "cited_by_count": self._int(coredata.get("citation-count")),
                "document_count": self._int(coredata.get("document-count")),
            }
        }

    # ------------------------------------------------------------------
    def fetch_publications(self, r: Researcher) -> list[Publication]:
        if not r.scopus_author_id:
            return []

        view = self.view
        pubs: list[Publication] = []
        start = 0

        while start < self.max_results:
            try:
                data = self.http.get_json(
                    f"{self.base}/search/scopus",
                    params={
                        "query": f"AU-ID({r.scopus_author_id})",
                        "count": self.page_size,
                        "start": start,
                        "view": view,
                    },
                    headers=self._headers(),
                )
            except PermanentError as exc:
                # COMPLETE butuh langganan; turunkan ke STANDARD lalu ulangi
                if view == "COMPLETE" and "403" in str(exc):
                    log.warning(
                        "Scopus view=COMPLETE ditolak (langganan?). "
                        "Beralih ke view=STANDARD - abstrak akan diambil dari OpenAlex."
                    )
                    view = "STANDARD"
                    continue
                log.error("Scopus gagal untuk %s: %s", r.local_id, exc)
                break

            results = (data.get("search-results") or {}).get("entry") or []
            if not results or "error" in results[0]:
                break

            for e in results:
                pubs.append(self._to_publication(e))

            total = self._int((data.get("search-results") or {}).get("opensearch:totalResults")) or 0
            start += self.page_size
            if start >= total:
                break

        # Peringatkan bila server punya lebih banyak daripada yang kita ambil
        if (self.cfg.get("sources.scopus.warn_if_truncated", True)
                and total and len(pubs) < total):
            log.warning(
                "Scopus: %s punya %d dokumen di server tapi hanya %d terambil "
                "(batas max_results=%d). Naikkan sources.scopus.max_results di config.yaml.",
                r.local_id, total, len(pubs), self.max_results,
            )

        log.info("Scopus: %d publikasi untuk %s", len(pubs), r.local_id)
        return pubs

    # ------------------------------------------------------------------
    def fetch_abstract(self, scopus_id: str) -> str | None:
        """Ambil abstrak penuh dari endpoint abstract retrieval (butuh langganan)."""
        try:
            data = self.http.get_json(
                f"{self.base}/abstract/scopus_id/{scopus_id}",
                params={"view": "FULL"},
                headers=self._headers(),
            )
        except Exception as exc:
            log.debug("abstract retrieval gagal %s: %s", scopus_id, exc)
            return None

        resp = (data.get("abstracts-retrieval-response") or {})
        core = resp.get("coredata") or {}
        text = core.get("dc:description")
        if isinstance(text, dict):
            text = text.get("abstract", {}).get("ce:para")
        if isinstance(text, list):
            text = " ".join(str(t) for t in text)
        return (text or "").strip() or None

    # ------------------------------------------------------------------
    def _to_publication(self, e: dict) -> Publication:
        authors = []
        for i, a in enumerate(e.get("author") or []):
            authors.append(Author(
                name=a.get("authname") or a.get("given-name", "") or "?",
                scopus_id=a.get("authid"),
                orcid=a.get("orcid"),
                affiliation=(a.get("afid") or [{}])[0].get("$") if a.get("afid") else None,
                position=i + 1,
            ))
        if not authors and e.get("dc:creator"):
            authors = [Author(name=e["dc:creator"], position=1)]

        cover = e.get("prism:coverDate") or ""
        year = self._int(cover[:4]) if cover else None

        # Abstrak di hasil pencarian Scopus sering terpotong -> ditandai
        abstract = e.get("dc:description")
        truncated = bool(abstract and len(abstract.strip()) < 150)

        return Publication(
            doi=(e.get("prism:doi") or None),
            scopus_eid=e.get("eid"),
            scopus_id=(e.get("dc:identifier") or "").replace("SCOPUS_ID:", "") or None,
            title=e.get("dc:title") or "(tanpa judul)",
            abstract=abstract if abstract and not truncated else None,
            abstract_source="scopus" if (abstract and not truncated) else None,
            abstract_truncated=truncated,
            year=year,
            publication_date=cover or None,
            type=e.get("subtypeDescription"),
            venue=e.get("prism:publicationName"),
            issn=e.get("prism:issn") or e.get("prism:eIssn"),
            volume=e.get("prism:volume"),
            issue=e.get("prism:issueIdentifier"),
            pages=e.get("prism:pageRange"),
            authors=authors,
            author_count=self._int(e.get("author-count", {}).get("$")) if isinstance(e.get("author-count"), dict) else None,
            cited_by_scopus=self._int(e.get("citedby-count")),
            cited_by_count=self._int(e.get("citedby-count")),
            keywords=[k.strip() for k in (e.get("authkeywords") or "").split("|") if k.strip()],
            is_open_access=(str(e.get("openaccess")) == "1"),
            source_url=next(
                (l.get("@href") for l in (e.get("link") or []) if l.get("@ref") == "scopus"),
                None,
            ),
            sources=["scopus"],
        )
