"""
OpenAlex - sumber gratis paling lengkap, tanpa API key.

Penting: OpenAlex menyimpan abstrak dalam bentuk `abstract_inverted_index`
(peta kata -> daftar posisi). Fungsi `reconstruct_abstract` mengembalikannya
menjadi teks utuh. Inilah sumber abstrak UTAMA proyek ini.
"""
from __future__ import annotations

import logging

from ..models import Author, Publication, Researcher
from .base import Source

log = logging.getLogger("sre.openalex")


def reconstruct_abstract(inverted: dict | None) -> str | None:
    """Ubah abstract_inverted_index OpenAlex menjadi teks biasa."""
    if not inverted:
        return None
    positions: list[tuple[int, str]] = []
    for word, idxs in inverted.items():
        for i in idxs:
            positions.append((i, word))
    if not positions:
        return None
    positions.sort(key=lambda x: x[0])
    text = " ".join(word for _, word in positions)
    return text.strip() or None


class OpenAlexSource(Source):
    name = "openalex"

    def __init__(self, cfg, http, store):
        super().__init__(cfg, http, store)
        self.base = cfg.get("sources.openalex.base_url", "https://api.openalex.org")
        self.page_size = int(cfg.get("sources.openalex.page_size", 200))

    # ------------------------------------------------------------------
    def _params(self, extra: dict) -> dict:
        p = dict(extra)
        if self.cfg.openalex_mailto:
            p["mailto"] = self.cfg.openalex_mailto   # polite pool = kuota lebih besar
        return p

    # ------------------------------------------------------------------
    def resolve_author_id(self, r: Researcher) -> str | None:
        """Cari OpenAlex Author ID dari ORCID, Scopus ID, DOI publikasi, atau nama."""
        # sudah pernah di-resolve sebelumnya (mis. saat fetch_profile) -> pakai lagi
        if r.openalex_id:
            return r.openalex_id

        if r.orcid:
            try:
                data = self.http.get_json(
                    f"{self.base}/authors/https://orcid.org/{r.orcid}",
                    params=self._params({}),
                )
                return data.get("id", "").rsplit("/", 1)[-1] or None
            except Exception as exc:
                log.debug("ORCID lookup gagal untuk %s: %s", r.local_id, exc)

        if r.scopus_author_id:
            try:
                data = self.http.get_json(
                    f"{self.base}/authors",
                    params=self._params({"filter": f"scopus:{r.scopus_author_id}"}),
                )
                results = data.get("results") or []
                if results:
                    return results[0]["id"].rsplit("/", 1)[-1]
            except Exception as exc:
                log.debug("Scopus->OpenAlex gagal untuk %s: %s", r.local_id, exc)

        # Resolusi via DOI publikasi yang sudah terkumpul (mis. dari SINTA).
        # DOI itu unik, jadi penulisnya pasti benar - jauh lebih andal daripada
        # mencocokkan nama, dan tidak butuh API key apa pun.
        oa_id = self._resolve_via_publications(r)
        if oa_id:
            return oa_id

        # Terakhir: cari berdasarkan nama. Rawan salah orang, jadi hanya
        # diterima bila hasilnya tunggal dan jelas.
        try:
            data = self.http.get_json(
                f"{self.base}/authors",
                params=self._params({"search": r.full_name, "per-page": 5}),
            )
            results = data.get("results") or []
            if len(results) == 1:
                return results[0]["id"].rsplit("/", 1)[-1]
            if results and r.institution:
                for item in results:
                    inst = (item.get("last_known_institution") or {}).get("display_name", "")
                    if r.institution.lower() in inst.lower():
                        return item["id"].rsplit("/", 1)[-1]
            if results:
                log.warning(
                    "OpenAlex: %d kandidat untuk '%s' - dilewati agar tidak salah orang. "
                    "Isi ORCID untuk kepastian.", len(results), r.full_name,
                )
        except Exception as exc:
            log.debug("pencarian nama gagal: %s", exc)
        return None

    # ------------------------------------------------------------------
    def _resolve_via_publications(self, r: Researcher) -> str | None:
        """
        Temukan OpenAlex Author ID lewat DOI publikasi yang SUDAH tersimpan
        untuk peneliti ini (biasanya dari SINTA/Scopus).

        Cara kerja: ambil beberapa DOI milik peneliti -> untuk tiap DOI, lihat
        daftar penulisnya di OpenAlex -> cari penulis yang namanya cocok dengan
        peneliti kita. Karena DOI unik, kandidat penulisnya pasti dari karya yang
        benar, jadi jauh lebih aman daripada pencarian nama global.
        Author ID yang paling sering muncul di seluruh DOI = orang yang benar.
        """
        from ..normalize import similar

        try:
            pubs = self.store.all_publications(r.local_id)
        except Exception:
            return None
        dois = [p.get("doi") for p in pubs if p.get("doi")][:8]  # cukup 8 DOI
        if not dois:
            return None

        target = r.full_name.lower()
        votes: dict[str, int] = {}
        for doi in dois:
            try:
                w = self.http.get_json(
                    f"{self.base}/works/https://doi.org/{doi}", params=self._params({})
                )
            except Exception:
                continue
            for a in w.get("authorships") or []:
                au = a.get("author") or {}
                name = (au.get("display_name") or "").lower()
                aid = (au.get("id") or "").rsplit("/", 1)[-1]
                if not aid or not name:
                    continue
                # cocokkan nama peneliti dengan penulis di karya ini
                if similar(target, name) >= 0.82 or target.split()[-1] in name:
                    votes[aid] = votes.get(aid, 0) + 1

        if votes:
            best = max(votes, key=votes.get)
            log.info(
                "OpenAlex: %s ditemukan lewat DOI publikasi (author %s, %d kecocokan)",
                r.local_id, best, votes[best],
            )
            return best
        return None

    # ------------------------------------------------------------------
    def can_handle(self, r: Researcher) -> bool:
        return bool(r.orcid or r.scopus_author_id or r.openalex_id or r.full_name)

    def fetch_profile(self, r: Researcher) -> dict:
        aid = self.resolve_author_id(r)
        if not aid:
            return {}
        r.openalex_id = aid   # simpan agar fetch_publications tidak resolve ulang
        data = self.http.get_json(f"{self.base}/authors/{aid}", params=self._params({}))
        summary = data.get("summary_stats") or {}
        return {
            "openalex_id": aid,
            "metrics": {
                "works_count": data.get("works_count"),
                "cited_by_count": data.get("cited_by_count"),
                "h_index": summary.get("h_index"),
                "i10_index": summary.get("i10_index"),
                "two_year_mean_citedness": summary.get("2yr_mean_citedness"),
            },
            "institution": (data.get("last_known_institution") or {}).get("display_name"),
        }

    # ------------------------------------------------------------------
    def fetch_publications(self, r: Researcher) -> list[Publication]:
        aid = r.openalex_id or self.resolve_author_id(r)
        if not aid:
            log.info("OpenAlex: tidak menemukan author id untuk %s", r.local_id)
            return []

        pubs: list[Publication] = []
        cursor = "*"
        while cursor:
            data = self.http.get_json(
                f"{self.base}/works",
                params=self._params({
                    "filter": f"author.id:{aid}",
                    "per-page": self.page_size,
                    "cursor": cursor,
                }),
            )
            for w in data.get("results", []):
                pubs.append(self._to_publication(w))
            cursor = (data.get("meta") or {}).get("next_cursor")
            if not data.get("results"):
                break
        log.info("OpenAlex: %d publikasi untuk %s", len(pubs), r.local_id)
        return pubs

    # ------------------------------------------------------------------
    def _to_publication(self, w: dict) -> Publication:
        loc = w.get("primary_location") or {}
        src = loc.get("source") or {}
        biblio = w.get("biblio") or {}

        authors = []
        for i, a in enumerate(w.get("authorships") or []):
            au = a.get("author") or {}
            insts = a.get("institutions") or []
            authors.append(Author(
                name=au.get("display_name") or "?",
                orcid=(au.get("orcid") or "").rsplit("/", 1)[-1] or None,
                openalex_id=(au.get("id") or "").rsplit("/", 1)[-1] or None,
                affiliation=insts[0]["display_name"] if insts else None,
                position=i + 1,
                is_corresponding=bool(a.get("is_corresponding")),
            ))

        topics = [
            {"name": c.get("display_name"), "score": c.get("score"), "source": "openalex"}
            for c in (w.get("concepts") or [])
            if c.get("score", 0) >= 0.3
        ]

        doi = (w.get("doi") or "").replace("https://doi.org/", "") or None
        abstract = reconstruct_abstract(w.get("abstract_inverted_index"))
        oa = w.get("open_access") or {}

        return Publication(
            doi=doi,
            openalex_id=(w.get("id") or "").rsplit("/", 1)[-1] or None,
            pmid=(w.get("ids") or {}).get("pmid"),
            title=w.get("display_name") or w.get("title") or "(tanpa judul)",
            abstract=abstract,
            abstract_source="openalex" if abstract else None,
            year=w.get("publication_year"),
            publication_date=w.get("publication_date"),
            type=w.get("type"),
            language=w.get("language"),
            venue=src.get("display_name"),
            venue_type=src.get("type"),
            issn=(src.get("issn_l") or None),
            volume=biblio.get("volume"),
            issue=biblio.get("issue"),
            pages=(f"{biblio.get('first_page')}-{biblio.get('last_page')}"
                   if biblio.get("first_page") else None),
            publisher=src.get("host_organization_name"),
            authors=authors,
            author_count=len(authors),
            cited_by_count=w.get("cited_by_count"),
            reference_count=len(w.get("referenced_works") or []),
            topics=topics,
            keywords=[k.get("display_name") for k in (w.get("keywords") or []) if k.get("display_name")],
            is_open_access=oa.get("is_oa"),
            pdf_url=(loc.get("pdf_url") or oa.get("oa_url")),
            source_url=w.get("id"),
            sources=["openalex"],
        )
