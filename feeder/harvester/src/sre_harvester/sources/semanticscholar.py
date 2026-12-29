"""
Semantic Scholar - lapisan pengaya TERAKHIR.

Kenapa terakhir, bukan pertama (seperti percobaan sebelumnya):
kuota gratis tanpa API key sangat kecil (~1 request/detik untuk semua pengguna),
sehingga memanggilnya untuk setiap publikasi hampir pasti kena HTTP 429.

Dua penghematan penting di sini:
  1. Endpoint /paper/batch  -> 100 DOI dalam SATU request, bukan 100 request.
  2. Hanya dipanggil untuk publikasi yang abstraknya masih kosong
     setelah OpenAlex dan Crossref.

Nilai tambahnya yang tidak ada di OpenAlex: `tldr` (ringkasan satu kalimat),
berguna untuk RAG dan tampilan ringkas di platform Anda.
"""
from __future__ import annotations

import logging
from difflib import SequenceMatcher

from .base import Source

log = logging.getLogger("sre.s2")


class SemanticScholarSource(Source):
    name = "semanticscholar"

    def __init__(self, cfg, http, store):
        super().__init__(cfg, http, store)
        self.base = cfg.get(
            "sources.semanticscholar.base_url",
            "https://api.semanticscholar.org/graph/v1",
        )
        self.fields = cfg.get(
            "sources.semanticscholar.fields",
            "title,abstract,year,externalIds,venue,authors,tldr",
        )
        self.batch_size = int(cfg.get("sources.semanticscholar.batch_size", 100))
        self.min_similarity = float(cfg.get("sources.semanticscholar.min_similarity", 0.82))

    # ------------------------------------------------------------------
    def _headers(self) -> dict:
        h = {"Accept": "application/json"}
        if self.cfg.s2_key:
            h["x-api-key"] = self.cfg.s2_key
        return h

    def available(self) -> tuple[bool, str]:
        ok, why = super().available()
        if not ok:
            return ok, why
        if not self.cfg.s2_key:
            return True, "tanpa API key - kuota kecil, dipakai hemat"
        return True, ""

    # ------------------------------------------------------------------
    def fetch_batch_by_doi(self, dois: list[str]) -> dict[str, dict]:
        """Ambil banyak DOI sekaligus. Kembalikan peta doi(lowercase) -> data."""
        out: dict[str, dict] = {}
        clean = [d for d in dois if d]
        for i in range(0, len(clean), self.batch_size):
            chunk = clean[i:i + self.batch_size]
            try:
                data = self.http.post_json(
                    f"{self.base}/paper/batch",
                    json_body={"ids": [f"DOI:{d}" for d in chunk]},
                    params={"fields": self.fields},
                    headers=self._headers(),
                )
            except Exception as exc:
                log.warning(
                    "S2 batch gagal (%d DOI): %s - dilewati, publikasi tetap tersimpan",
                    len(chunk), exc,
                )
                continue

            # balasan berupa list sejajar dengan urutan input; item bisa None
            if not isinstance(data, list):
                continue
            for doi, item in zip(chunk, data):
                if item:
                    out[doi.lower()] = item
        return out

    # ------------------------------------------------------------------
    def search_by_title(self, title: str) -> dict | None:
        """Cari publikasi tanpa DOI lewat kecocokan judul (untuk jurnal nasional)."""
        if not title or len(title) < 10:
            return None
        try:
            data = self.http.get_json(
                f"{self.base}/paper/search",
                params={"query": title[:300], "fields": self.fields, "limit": 5},
                headers=self._headers(),
            )
        except Exception as exc:
            log.debug("S2 title-search gagal untuk '%s': %s", title[:50], exc)
            return None

        results = data.get("data") or []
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

    # ------------------------------------------------------------------
    @staticmethod
    def extract(item: dict) -> dict:
        tldr = item.get("tldr") or {}
        ext = item.get("externalIds") or {}
        return {
            "abstract": item.get("abstract"),
            "tldr": tldr.get("text"),
            "s2_paper_id": item.get("paperId"),
            "venue": item.get("venue"),
            "year": item.get("year"),
            "arxiv_id": ext.get("ArXiv"),
            "pmid": ext.get("PubMed"),
            "cited_by_count": item.get("citationCount"),
            "reference_count": item.get("referenceCount"),
        }

    def fetch_publications(self, r):  # bukan sumber utama
        return []
