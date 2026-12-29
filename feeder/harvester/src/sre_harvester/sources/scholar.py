"""
Google Scholar - OPSIONAL, dimatikan secara default.

Kenapa dimatikan
----------------
Google Scholar tidak punya API resmi dan memblokir scraper secara agresif
(CAPTCHA, blokir IP). Ini penyebab paling umum error "limit" dan "timeout"
yang dialami sebelumnya.

Strategi proyek ini:
  * Scholar BUKAN sumber publikasi utama. OpenAlex menyediakan data yang
    sebanding (judul, DOI, abstrak, sitasi) tanpa risiko blokir.
  * Scholar hanya dipakai untuk mengambil metrik yang khas Scholar:
    total sitasi, h-index, i10-index. Itu pun 1 request per peneliti.
  * Bila tetap ingin menarik publikasi, set
    `sources.scholar.fill_publications: true` - risiko blokir tinggi,
    dan sebaiknya pakai proxy.

Untuk skala 60 peneliti, ambil metrik saja sudah memadai dan relatif aman
dengan rate limit 1 request per 10 detik (lihat config.yaml).
"""
from __future__ import annotations

import logging
import time

from ..models import Author, Publication, Researcher
from .base import Source

log = logging.getLogger("sre.scholar")


class ScholarSource(Source):
    name = "scholar"

    def __init__(self, cfg, http, store):
        super().__init__(cfg, http, store)
        self.fill_publications = bool(cfg.get("sources.scholar.fill_publications", False))
        self.fetch_citations = bool(cfg.get("sources.scholar.fetch_citations", True))
        self.use_proxy = bool(cfg.get("sources.scholar.use_proxy", False))
        self._ready = False
        # `scholarly` melakukan request-nya sendiri, TIDAK lewat HttpClient
        # (self.http) - jadi token-bucket rate limiter di http.py tidak
        # berlaku untuknya. Jeda manual di sini adalah satu-satunya kendali
        # nyata yang kita punya atas kecepatan request ke Scholar.
        rate = (cfg.get("rate_limits", {}) or {}).get("scholar.google.com", 0.1)
        self._delay_seconds = 1.0 / rate if rate else 0.0
        self._last_call = 0.0

    def _pace(self) -> None:
        if self._delay_seconds <= 0:
            return
        elapsed = time.monotonic() - self._last_call
        remaining = self._delay_seconds - elapsed
        if remaining > 0:
            time.sleep(remaining)
        self._last_call = time.monotonic()

    # ------------------------------------------------------------------
    def available(self) -> tuple[bool, str]:
        ok, why = super().available()
        if not ok:
            return ok, why
        try:
            import scholarly  # noqa: F401
        except ImportError:
            return False, "paket 'scholarly' belum terpasang (pip install scholarly)"
        return True, "sumber tidak resmi - berisiko diblokir"

    def can_handle(self, r: Researcher) -> bool:
        return bool(r.scholar_id)

    # ------------------------------------------------------------------
    def _setup(self) -> None:
        if self._ready:
            return
        from scholarly import scholarly, ProxyGenerator

        if self.use_proxy and self.cfg.scholar_proxy:
            pg = ProxyGenerator()
            ok = pg.SingleProxy(http=self.cfg.scholar_proxy, https=self.cfg.scholar_proxy)
            if ok:
                scholarly.use_proxy(pg)
                log.info("Scholar: proxy tetap (SCHOLAR_PROXY) aktif")
            else:
                log.warning("Scholar: proxy tetap gagal dipasang, lanjut tanpa proxy")
        elif self.use_proxy:
            # Tidak ada proxy tetap di .env -> pakai proxy publik gratis yang
            # dirotasi otomatis oleh scholarly. Gratis tapi tidak sekuat proxy
            # berbayar - anggap "usaha terbaik", bukan jaminan tidak diblokir.
            pg = ProxyGenerator()
            ok = pg.FreeProxies()
            if ok:
                scholarly.use_proxy(pg)
                log.info("Scholar: proxy gratis (FreeProxies) aktif")
            else:
                log.warning("Scholar: gagal dapat proxy gratis, lanjut tanpa proxy")
        self._ready = True

    # ------------------------------------------------------------------
    def fetch_profile(self, r: Researcher) -> dict:
        if not (r.scholar_id and self.fetch_citations):
            return {}
        try:
            self._setup()
            self._pace()
            from scholarly import scholarly

            author = scholarly.search_author_id(r.scholar_id)
            author = scholarly.fill(author, sections=["basics", "indices"])
        except Exception as exc:
            log.warning(
                "Scholar profil %s gagal: %s. Ini normal bila IP diblokir - "
                "metrik akan diambil dari OpenAlex sebagai gantinya.",
                r.local_id, exc,
            )
            return {}

        return {
            "email": author.get("email_domain"),
            "metrics": {
                "cited_by_count": author.get("citedby"),
                "cited_by_5y": author.get("citedby5y"),
                "h_index": author.get("hindex"),
                "h_index_5y": author.get("hindex5y"),
                "i10_index": author.get("i10index"),
                "i10_index_5y": author.get("i10index5y"),
            },
            "interests": author.get("interests", []),
        }

    # ------------------------------------------------------------------
    def fetch_publications(self, r: Researcher) -> list[Publication]:
        if not (r.scholar_id and self.fill_publications):
            return []
        try:
            self._setup()
            self._pace()
            from scholarly import scholarly

            author = scholarly.search_author_id(r.scholar_id)
            # publication_limit=0 = tanpa batas (default library memang begitu,
            # tapi beberapa versi scholarly diam-diam berhenti lebih awal kalau
            # parameter ini tidak disebut eksplisit - lihat GitHub issue #297).
            author = scholarly.fill(author, sections=["publications"], publication_limit=0)
        except Exception as exc:
            log.warning("Scholar publikasi %s gagal: %s", r.local_id, exc)
            return []

        raw_pubs = author.get("publications", [])
        # Peringatan penting: scholarly kadang membatasi ~20/100 publikasi per
        # profil meski publication_limit=0 sudah diminta. Ini yang membuat data
        # berbasis Scholar sering terpotong diam-diam.
        if len(raw_pubs) in (20, 100) and (author.get("citedby") or 0) > 200:
            log.warning(
                "Scholar %s: tepat %d publikasi - kemungkinan tetap terpotong oleh "
                "batas library meski publication_limit=0. Publikasi lengkap "
                "sebaiknya dari SINTA/OpenAlex/Scopus.",
                r.local_id, len(raw_pubs),
            )

        pubs: list[Publication] = []
        for p in raw_pubs:
            bib = p.get("bib", {}) or {}
            year = bib.get("pub_year")
            try:
                year = int(year)
            except (TypeError, ValueError):
                year = None
            pubs.append(Publication(
                title=bib.get("title") or "(tanpa judul)",
                # Scholar hanya menampilkan cuplikan abstrak -> jangan dipakai
                # (abstrak penuh diambil enrich lewat DOI/OpenAlex).
                abstract=None,
                abstract_truncated=True,
                year=year,
                venue=bib.get("venue") or bib.get("citation"),
                cited_by_scholar=p.get("num_citations"),
                cited_by_count=p.get("num_citations"),
                scholar_citation_id=p.get("author_pub_id"),
                authors=[Author(name=r.full_name, position=1)],
                sources=["scholar"],
            ))
        log.info("Scholar: %d publikasi untuk %s", len(pubs), r.local_id)
        return pubs
