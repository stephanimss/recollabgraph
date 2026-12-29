"""
CORE (core.ac.uk) - sumber abstrak tambahan untuk jurnal yang tidak terindeks
Scopus/OpenAlex, terutama jurnal nasional Indonesia.

Diadopsi dari pendekatan tim (Scholar Lengkap.py) yang memakai CORE untuk
melengkapi abstrak lewat pencarian judul. Perbedaan di sini:
  * API key dari .env (CORE_API_KEY), TIDAK ditulis di kode.
  * Memakai klien HTTP bersama: rate-limit, retry, dan cache otomatis.
  * Dipakai sebagai lapisan enrich (bukan sumber utama), dan hanya untuk
    publikasi yang abstraknya masih kosong setelah OpenAlex/Crossref.
"""
from __future__ import annotations

import logging
from difflib import SequenceMatcher

from .base import Source

log = logging.getLogger("sre.core")


class CoreSource(Source):
    name = "core"

    def __init__(self, cfg, http, store):
        super().__init__(cfg, http, store)
        self.base = cfg.get("sources.core.base_url", "https://api.core.ac.uk/v3")
        self.min_similarity = float(cfg.get("sources.core.min_similarity", 0.7))

    # ------------------------------------------------------------------
    def available(self) -> tuple[bool, str]:
        ok, why = super().available()
        if not ok:
            return ok, why
        if not self.cfg.core_key:
            return False, "CORE_API_KEY kosong di .env - sumber dilewati"
        return True, ""

    def _headers(self) -> dict:
        return {"Authorization": f"Bearer {self.cfg.core_key}"}

    # ------------------------------------------------------------------
    def search_by_title(self, title: str) -> dict | None:
        """Cari publikasi berdasarkan kecocokan judul (seperti pendekatan tim).

        Mengembalikan record CORE mentah (berisi abstract, doi, documentType,
        yearPublished, dst.) agar pemanggil bisa melengkapi lebih dari abstrak.
        """
        if not title or len(title) < 10:
            return None
        try:
            data = self.http.get_json(
                f"{self.base}/search/works",
                params={"q": f'title:"{title}"', "limit": 5},
                headers=self._headers(),
            )
        except Exception as exc:
            log.debug("CORE gagal untuk '%s': %s", title[:50], exc)
            return None

        results = data.get("results") or []
        if not results:
            return None

        target = title.lower().strip()
        best, best_score = None, 0.0
        for res in results:
            cand = (res.get("title") or "").lower().strip()
            score = SequenceMatcher(None, target, cand).ratio()
            if score > best_score:
                best_score, best = score, res

        if best_score < self.min_similarity:
            return None
        return best

    def search_abstract_by_title(self, title: str) -> str | None:
        """Kompat lama: hanya abstrak."""
        best = self.search_by_title(title)
        abstract = (best or {}).get("abstract")
        return abstract.strip() if abstract and abstract.strip() else None

    def fetch_publications(self, r):   # bukan sumber daftar publikasi
        return []
