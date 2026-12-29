"""Crossref - pelengkap metadata & sebagian abstrak (format JATS XML)."""
from __future__ import annotations

import logging
import re

from .base import Source

log = logging.getLogger("sre.crossref")

_TAG = re.compile(r"<[^>]+>")


def strip_jats(text: str | None) -> str | None:
    """Crossref menyimpan abstrak sebagai JATS XML; buang tag-nya."""
    if not text:
        return None
    clean = _TAG.sub(" ", text)
    clean = re.sub(r"\s+", " ", clean).strip()
    # buang awalan "Abstract" yang sering ikut terbawa
    clean = re.sub(r"^abstract[:\s]*", "", clean, flags=re.I)
    return clean or None


class CrossrefSource(Source):
    name = "crossref"

    def __init__(self, cfg, http, store):
        super().__init__(cfg, http, store)
        self.base = cfg.get("sources.crossref.base_url", "https://api.crossref.org")

    def _params(self, extra: dict | None = None) -> dict:
        p = dict(extra or {})
        if self.cfg.crossref_mailto:
            p["mailto"] = self.cfg.crossref_mailto
        return p

    # ------------------------------------------------------------------
    def fetch_by_doi(self, doi: str) -> dict | None:
        try:
            data = self.http.get_json(
                f"{self.base}/works/{doi}", params=self._params()
            )
        except Exception as exc:
            log.debug("Crossref gagal untuk %s: %s", doi, exc)
            return None

        msg = data.get("message") or {}
        issued = (msg.get("issued") or {}).get("date-parts") or [[]]
        year = issued[0][0] if issued and issued[0] else None

        return {
            "abstract": strip_jats(msg.get("abstract")),
            "title": (msg.get("title") or [None])[0],
            "venue": (msg.get("container-title") or [None])[0],
            "publisher": msg.get("publisher"),
            "type": msg.get("type"),
            "year": year,
            "volume": msg.get("volume"),
            "issue": msg.get("issue"),
            "pages": msg.get("page"),
            "issn": (msg.get("ISSN") or [None])[0],
            "reference_count": msg.get("reference-count"),
            "cited_by_count": msg.get("is-referenced-by-count"),
            "authors": [
                {
                    "name": " ".join(filter(None, [a.get("given"), a.get("family")])) or a.get("name", "?"),
                    "orcid": (a.get("ORCID") or "").rsplit("/", 1)[-1] or None,
                    "affiliation": (a.get("affiliation") or [{}])[0].get("name"),
                    "position": i + 1,
                }
                for i, a in enumerate(msg.get("author") or [])
            ],
        }

    def fetch_publications(self, r):  # tidak dipakai sebagai sumber utama
        return []
