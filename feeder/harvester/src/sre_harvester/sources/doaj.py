"""
DOAJ (Directory of Open Access Journals) - sumber abstrak tambahan.

Gratis, tanpa API key, tanpa pendaftaran (beda dengan CORE/BASE). Index-nya
fokus ke jurnal open-access - cakupannya beda dari CORE, jadi dipakai sebagai
lapisan pengaya lagi untuk publikasi yang masih kosong setelah CORE/Garuda.

Endpoint publik didokumentasikan resmi di doaj.org/api/docs - beda dari
halaman pencarian web (/search/, /query/) yang dilarang di robots.txt mereka.
"""
from __future__ import annotations

import logging
from difflib import SequenceMatcher
from urllib.parse import quote

from .base import Source

log = logging.getLogger("sre.doaj")


class DoajSource(Source):
    name = "doaj"

    def __init__(self, cfg, http, store):
        super().__init__(cfg, http, store)
        self.base = cfg.get("sources.doaj.base_url", "https://doaj.org/api")
        self.min_similarity = float(cfg.get("sources.doaj.min_similarity", 0.7))

    # ------------------------------------------------------------------
    def search_by_title(self, title: str) -> dict | None:
        """Cari publikasi berdasarkan kecocokan judul."""
        if not title or len(title) < 10:
            return None
        query = f'title:"{title[:250]}"'
        try:
            data = self.http.get_json(f"{self.base}/search/articles/{quote(query, safe='')}")
        except Exception as exc:
            log.debug("DOAJ gagal untuk '%s': %s", title[:50], exc)
            return None

        results = data.get("results") or []
        if not results:
            return None

        target = title.lower().strip()
        best, best_score = None, 0.0
        for res in results:
            bib = res.get("bibjson") or {}
            cand = (bib.get("title") or "").lower().strip()
            score = SequenceMatcher(None, target, cand).ratio()
            if score > best_score:
                best_score, best = score, res

        if best_score < self.min_similarity:
            return None
        return best

    @staticmethod
    def extract(item: dict) -> dict:
        bib = item.get("bibjson") or {}
        doi = next(
            (i["id"] for i in (bib.get("identifier") or []) if i.get("type") == "doi"),
            None,
        )
        journal = bib.get("journal") or {}
        try:
            year = int(bib.get("year"))
        except (TypeError, ValueError):
            year = None
        return {
            "abstract": bib.get("abstract"),
            "doi": doi,
            "year": year,
            "venue": journal.get("title"),
            "publisher": journal.get("publisher"),
        }

    def fetch_publications(self, r):  # bukan sumber daftar publikasi
        return []
