"""
Lapisan pelengkap (enrichment) - INI JAWABAN untuk masalah abstrak terpotong.

Prinsipnya: halaman daftar publikasi hampir selalu memotong abstrak.
Jadi abstrak tidak diambil dari sana, melainkan dicari ulang lewat DOI
ke sumber yang menyimpannya utuh, secara berjenjang:

    OpenAlex  ->  Crossref  ->  Semantic Scholar  ->  halaman detail sumber

Berhenti pada sumber pertama yang memberi abstrak cukup panjang
(ambang di config.yaml: enrich.min_abstract_chars).
"""
from __future__ import annotations

import logging

from bs4 import BeautifulSoup

from .models import Author, Publication
from .normalize import clean_doi
from .sources.crossref import CrossrefSource
from .sources.core import CoreSource
from .sources.doaj import DoajSource
from .sources.openalex import OpenAlexSource, reconstruct_abstract
from .sources.scopus import ScopusSource
from .sources.semanticscholar import SemanticScholarSource

log = logging.getLogger("sre.enrich")


class Enricher:
    def __init__(self, cfg, http, store):
        self.cfg = cfg
        self.http = http
        self.store = store
        self.min_chars = int(cfg.get("enrich.min_abstract_chars", 120))
        self.chain = cfg.get(
            "enrich.abstract_chain",
            ["openalex", "crossref", "semanticscholar", "source_page"],
        )
        self.openalex = OpenAlexSource(cfg, http, store)
        self.crossref = CrossrefSource(cfg, http, store)
        self.core = CoreSource(cfg, http, store)
        self.doaj = DoajSource(cfg, http, store)
        self.s2 = SemanticScholarSource(cfg, http, store)
        self.scopus = ScopusSource(cfg, http, store)

    # ------------------------------------------------------------------
    def _good(self, text: str | None) -> bool:
        return bool(text and len(text.strip()) >= self.min_chars)

    # ------------------------------------------------------------------
    def run(self, pubs: list[Publication]) -> list[Publication]:
        """Lengkapi daftar publikasi. Aman dipanggil berulang kali."""
        todo = [p for p in pubs if p.needs_abstract(self.min_chars)]
        log.info(
            "Enrich: %d dari %d publikasi masih kekurangan abstrak",
            len(todo), len(pubs),
        )
        if not todo:
            return pubs

        for step in self.chain:
            todo = [p for p in todo if p.needs_abstract(self.min_chars)]
            if not todo:
                break
            before = len(todo)
            if step == "openalex" and self.cfg.source_enabled("openalex"):
                self._from_openalex(todo)
            elif step == "crossref" and self.cfg.source_enabled("crossref"):
                self._from_crossref(todo)
            elif step == "semanticscholar" and self.cfg.source_enabled("semanticscholar"):
                self._from_s2(todo)
            elif step == "core" and self.cfg.source_enabled("core"):
                self._from_core(todo)
            elif step == "doaj" and self.cfg.source_enabled("doaj"):
                self._from_doaj(todo)
            elif step == "garuda":
                self._from_garuda(todo)
            elif step == "source_page":
                self._from_source_page(todo)
            filled = before - len([p for p in todo if p.needs_abstract(self.min_chars)])
            log.info("  %-16s -> %d abstrak terisi", step, filled)

        sisa = [p for p in pubs if p.needs_abstract(self.min_chars)]
        if sisa:
            log.warning(
                "%d publikasi tetap tanpa abstrak (umumnya jurnal nasional / prosiding "
                "yang memang tidak menerbitkan abstrak daring). Lihat report untuk daftarnya.",
                len(sisa),
            )
        return pubs

    # ------------------------------------------------------------------
    def _from_openalex(self, pubs: list[Publication]) -> None:
        base = self.cfg.get("sources.openalex.base_url", "https://api.openalex.org")
        mail = {"mailto": self.cfg.openalex_mailto} if self.cfg.openalex_mailto else {}

        # 1) yang punya DOI -> ambil berkelompok (25 DOI per request, lebih aman)
        with_doi = [p for p in pubs if p.doi]
        for i in range(0, len(with_doi), 25):
            chunk = with_doi[i:i + 25]
            filter_str = "doi:" + "|".join(f"https://doi.org/{p.doi}" for p in chunk)
            batch_ok = False
            try:
                data = self.http.get_json(
                    f"{base}/works",
                    params={**mail, "filter": filter_str, "per-page": 25},
                )
                batch_ok = True
            except Exception as exc:
                log.debug("OpenAlex batch gagal, beralih ke per-DOI: %s", exc)

            if batch_ok:
                by_doi = {}
                for w in data.get("results", []):
                    d = clean_doi(w.get("doi"))
                    if d:
                        by_doi[d] = w
                for p in chunk:
                    w = by_doi.get(p.doi)
                    if w:
                        self._apply_openalex(p, w)
            else:
                # Batch gagal (DOI aneh / URL kepanjangan) -> jangan lewati 25
                # publikasi diam-diam; coba satu per satu.
                for p in chunk:
                    try:
                        d = self.http.get_json(
                            f"{base}/works/https://doi.org/{p.doi}", params=mail
                        )
                        self._apply_openalex(p, d)
                    except Exception:
                        log.debug("OpenAlex per-DOI gagal: %s", p.doi)

        # 2) yang tanpa DOI -> cari berdasarkan judul.
        # Termasuk publikasi yang SUDAH punya abstrak tapi penulisnya hanya 1
        # (khas SINTA-only) - supaya co-author terisi untuk graph kolaborasi.
        from .normalize import similar
        need_title_search = [
            x for x in pubs
            if not x.doi and (x.needs_abstract(self.min_chars) or len(x.authors) <= 1)
        ]
        for p in need_title_search:
            try:
                data = self.http.get_json(
                    f"{base}/works",
                    params={**mail, "search": p.title[:250], "per-page": 3},
                )
            except Exception:
                continue
            for w in data.get("results", []):
                if similar(p.title, w.get("display_name") or "") >= 0.93:
                    self._apply_openalex(p, w)
                    break

    def _apply_openalex(self, p: Publication, w: dict) -> None:
        abstract = reconstruct_abstract(w.get("abstract_inverted_index"))
        if self._good(abstract):
            p.abstract = abstract
            p.abstract_source = "openalex"
            p.abstract_truncated = False
        p.openalex_id = p.openalex_id or (w.get("id") or "").rsplit("/", 1)[-1] or None
        p.doi = p.doi or clean_doi(w.get("doi"))
        p.year = p.year or w.get("publication_year")
        p.type = p.type or w.get("type")
        p.cited_by_count = p.cited_by_count or w.get("cited_by_count")
        if not p.topics and self.cfg.get("enrich.fetch_topics", True):
            p.topics = [
                {"name": c.get("display_name"), "score": c.get("score"), "source": "openalex"}
                for c in (w.get("concepts") or []) if c.get("score", 0) >= 0.3
            ]
        # Isi co-author dari OpenAlex bila publikasi (mis. dari SINTA) hanya punya
        # 1 penulis. Ini yang mengisi graph kolaborasi untuk publikasi non-Scopus.
        if len(p.authors) <= 1 and (w.get("authorships") or []):
            filled = []
            for i, a in enumerate(w.get("authorships") or []):
                au = a.get("author") or {}
                insts = a.get("institutions") or []
                filled.append(Author(
                    name=au.get("display_name") or "?",
                    orcid=(au.get("orcid") or "").rsplit("/", 1)[-1] or None,
                    openalex_id=(au.get("id") or "").rsplit("/", 1)[-1] or None,
                    affiliation=insts[0]["display_name"] if insts else None,
                    position=i + 1,
                    is_corresponding=bool(a.get("is_corresponding")),
                ))
            if len(filled) > len(p.authors):
                p.authors = filled
                p.author_count = len(filled)
        if "openalex" not in p.sources:
            p.sources.append("openalex")

    # ------------------------------------------------------------------
    def _from_crossref(self, pubs: list[Publication]) -> None:
        for p in pubs:
            if not p.doi or not p.needs_abstract(self.min_chars):
                continue
            data = self.crossref.fetch_by_doi(p.doi)
            if not data:
                continue
            if self._good(data.get("abstract")):
                p.abstract = data["abstract"]
                p.abstract_source = "crossref"
                p.abstract_truncated = False
            for fld in ("venue", "publisher", "type", "volume", "issue", "pages", "issn"):
                if not getattr(p, fld, None) and data.get(fld):
                    setattr(p, fld, data[fld])
            p.year = p.year or data.get("year")
            p.reference_count = p.reference_count or data.get("reference_count")
            if "crossref" not in p.sources:
                p.sources.append("crossref")

    # ------------------------------------------------------------------
    def _from_s2(self, pubs: list[Publication]) -> None:
        # 1) yang punya DOI -> batch (hemat, 100 DOI per request)
        with_doi = [p for p in pubs if p.doi and p.needs_abstract(self.min_chars)]
        if with_doi:
            found = self.s2.fetch_batch_by_doi([p.doi for p in with_doi])
            for p in with_doi:
                item = found.get((p.doi or "").lower())
                if not item:
                    continue
                self._apply_s2(p, self.s2.extract(item))

        # 2) tanpa DOI -> cari lewat judul (jurnal nasional biasa tidak punya
        # DOI, jadi tidak pernah kena tahap batch di atas).
        without_doi = [p for p in pubs if not p.doi and p.needs_abstract(self.min_chars)]
        for p in without_doi:
            item = self.s2.search_by_title(p.title)
            if not item:
                continue
            self._apply_s2(p, self.s2.extract(item))

    def _apply_s2(self, p: Publication, data: dict) -> None:
        if self._good(data.get("abstract")):
            p.abstract = data["abstract"]
            p.abstract_source = "semanticscholar"
            p.abstract_truncated = False
        p.tldr = p.tldr or data.get("tldr")
        p.s2_paper_id = p.s2_paper_id or data.get("s2_paper_id")
        p.arxiv_id = p.arxiv_id or data.get("arxiv_id")
        if "semanticscholar" not in p.sources:
            p.sources.append("semanticscholar")

    # ------------------------------------------------------------------
    def _from_core(self, pubs: list[Publication]) -> None:
        """Cari abstrak di CORE berdasarkan judul (bagus untuk jurnal nasional).

        Selain abstrak, CORE sering juga punya doi/documentType/yearPublished
        untuk publikasi yang sama - dilengkapi sekalian karena panggilannya
        sudah dilakukan.
        """
        for p in pubs:
            if not p.needs_abstract(self.min_chars):
                continue
            rec = self.core.search_by_title(p.title)
            if not rec:
                continue
            abstract = (rec.get("abstract") or "").strip()
            if self._good(abstract):
                p.abstract = abstract
                p.abstract_source = "core"
                p.abstract_truncated = False
            p.doi = p.doi or clean_doi(rec.get("doi"))
            p.type = p.type or rec.get("documentType")
            p.year = p.year or rec.get("yearPublished")
            if not p.is_open_access and rec.get("downloadUrl"):
                p.is_open_access = True
                p.pdf_url = p.pdf_url or rec.get("downloadUrl")
            if "core" not in p.sources:
                p.sources.append("core")

    # ------------------------------------------------------------------
    def _from_doaj(self, pubs: list[Publication]) -> None:
        """Cari abstrak di DOAJ berdasarkan judul - cakupan beda dari CORE,
        khusus jurnal open-access, jadi kadang menemukan yang CORE lewatkan."""
        for p in pubs:
            if not p.needs_abstract(self.min_chars):
                continue
            rec = self.doaj.search_by_title(p.title)
            if not rec:
                continue
            data = self.doaj.extract(rec)
            abstract = (data.get("abstract") or "").strip()
            if self._good(abstract):
                p.abstract = abstract
                p.abstract_source = "doaj"
                p.abstract_truncated = False
            p.doi = p.doi or clean_doi(data.get("doi"))
            p.year = p.year or data.get("year")
            p.venue = p.venue or data.get("venue")
            p.publisher = p.publisher or data.get("publisher")
            if "doaj" not in p.sources:
                p.sources.append("doaj")

    # ------------------------------------------------------------------
    def _from_garuda(self, pubs: list[Publication]) -> None:
        """Ambil abstrak langsung dari halaman detail Garuda (jurnal nasional).

        Publikasi dari tab 'garuda' di SINTA menyimpan source_url ke halaman
        detail Garuda, yang menampilkan abstrak penuh di `.abstract-article`
        (tidak seperti daftar publikasi SINTA yang terpotong).
        """
        for p in pubs:
            if not p.needs_abstract(self.min_chars):
                continue
            url = p.source_url or ""
            if "garuda.kemdiktisaintek.go.id" not in url:
                continue
            try:
                html = self.http.get_text(url)
            except Exception as exc:
                log.debug("Garuda gagal untuk %s: %s", url, exc)
                continue
            soup = BeautifulSoup(html, "lxml")
            node = soup.select_one(".abstract-article")
            text = node.get_text(strip=True) if node else None
            if self._good(text):
                p.abstract = text
                p.abstract_source = "garuda"
                p.abstract_truncated = False
                if "garuda" not in p.sources:
                    p.sources.append("garuda")

    # ------------------------------------------------------------------
    def _from_source_page(self, pubs: list[Publication]) -> None:
        """Upaya terakhir: endpoint abstrak penuh Scopus (butuh langganan)."""
        if not (self.cfg.source_enabled("scopus") and self.cfg.scopus_key):
            return
        for p in pubs:
            if not p.scopus_id or not p.needs_abstract(self.min_chars):
                continue
            text = self.scopus.fetch_abstract(p.scopus_id)
            if self._good(text):
                p.abstract = text
                p.abstract_source = "scopus:full"
                p.abstract_truncated = False
