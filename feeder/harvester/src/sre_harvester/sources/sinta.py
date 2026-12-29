"""
SINTA - scraping HTML halaman profil publik.

SINTA tidak menyediakan API publik, jadi terpaksa parsing HTML. Konsekuensinya:
tampilan situs bisa berubah sewaktu-waktu dan selektor menjadi salah.

Mitigasi di proyek ini:
  * Semua selektor CSS ada di config.yaml, bukan di kode.
  * Parser memakai beberapa selektor cadangan (dipisah koma) untuk tiap field.
  * Bila satu halaman menghasilkan 0 baris, dicatat sebagai peringatan jelas
    beserta saran menjalankan `debug-fetch`, bukan diam-diam mengembalikan kosong.
  * HTML mentah disimpan di tabel raw_payload agar bisa di-parsing ulang
    tanpa perlu request baru.

Yang diambil dari SINTA (nilainya justru pada data yang TIDAK ada di Scopus):
  - metrik SINTA Score
  - publikasi Garuda (jurnal nasional berbahasa Indonesia)
  - quartile jurnal
"""
from __future__ import annotations

import logging
import re

from bs4 import BeautifulSoup

from ..models import Author, Publication, Researcher
from ..http import PermanentError
from .base import Source

log = logging.getLogger("sre.sinta")


def _select_first(node, selector_group: str):
    """Coba beberapa selektor yang dipisah koma, kembalikan elemen pertama yang cocok."""
    for sel in [s.strip() for s in selector_group.split(",") if s.strip()]:
        found = node.select_one(sel)
        if found is not None:
            return found
    return None


def _select_all(node, selector_group: str) -> list:
    for sel in [s.strip() for s in selector_group.split(",") if s.strip()]:
        found = node.select(sel)
        if found:
            return found
    return []


def _text(node) -> str:
    return re.sub(r"\s+", " ", node.get_text(" ", strip=True)) if node else ""


class SintaSource(Source):
    name = "sinta"

    def __init__(self, cfg, http, store):
        super().__init__(cfg, http, store)
        self.base = cfg.get("sources.sinta.base_url", "").rstrip("/")
        self.profile_path = cfg.get("sources.sinta.profile_path", "/authors/profile/{sinta_id}")
        self.views = cfg.get("sources.sinta.views", ["scopus", "googlescholar", "garuda"])
        self.max_pages = int(cfg.get("sources.sinta.max_pages", 20))
        self.sel = cfg.get("sources.sinta.selectors", {}) or {}

    def can_handle(self, r: Researcher) -> bool:
        return bool(r.sinta_id)

    def _profile_url(self, sinta_id: str, view: str | None = None, page: int = 1) -> str:
        url = self.base + self.profile_path.format(sinta_id=sinta_id)
        parts = []
        if view:
            parts.append(f"view={view}")
        if page > 1:
            parts.append(f"page={page}")
        return url + ("?" + "&".join(parts) if parts else "")

    # ------------------------------------------------------------------
    def fetch_profile(self, r: Researcher) -> dict:
        if not r.sinta_id:
            return {}
        url = self._profile_url(r.sinta_id)
        try:
            html = self.http.get_text(url)
        except PermanentError as exc:
            log.warning("SINTA profil %s tidak terbaca: %s", r.local_id, exc)
            return {}

        self.store.save_raw(r.local_id, "sinta", "profile", html)
        soup = BeautifulSoup(html, "lxml")

        name = _text(_select_first(soup, self.sel.get("profile_name", "h3")))
        affil = _text(_select_first(soup, self.sel.get("profile_affiliation", ".meta-profile a")))

        # Blok statistik SINTA: urutan angka bisa berubah, jadi dipetakan
        # berdasarkan label di sekitarnya bila memungkinkan.
        metrics: dict = {}
        for block in _select_all(soup, self.sel.get("stat_blocks", ".stat-profile .pr-num")):
            label = _text(block.find_next_sibling()) or _text(block.parent)
            value = self._int(re.sub(r"[^\d.]", "", _text(block)) or "")
            if value is None:
                continue
            key = re.sub(r"[^a-z0-9]+", "_", label.lower()).strip("_") or f"stat_{len(metrics)}"
            metrics[key] = value

        if not name:
            log.warning(
                "SINTA: nama tidak terbaca untuk %s. Selektor mungkin berubah - "
                "jalankan: cli.py debug-fetch --url %s --save",
                r.local_id, url,
            )

        return {
            "full_name_sinta": name or None,
            "institution": affil or None,
            "metrics": metrics,
        }

    # ------------------------------------------------------------------
    def fetch_publications(self, r: Researcher) -> list[Publication]:
        if not r.sinta_id:
            return []

        all_pubs: list[Publication] = []
        for view in self.views:
            page = 1
            consecutive_empty = 0
            seen_signatures: set[str] = set()   # tanda-pengenal isi tiap halaman
            for _ in range(self.max_pages):
                url = self._profile_url(r.sinta_id, view=view, page=page)
                try:
                    html = self.http.get_text(url)
                except PermanentError as exc:
                    log.warning("SINTA %s hal.%d gagal dimuat: %s", view, page, exc)
                    consecutive_empty += 1
                    if consecutive_empty >= 2:
                        break
                    page += 1
                    continue

                rows = self._parse_rows(html, view, r)
                if not rows:
                    consecutive_empty += 1
                    if consecutive_empty >= 2:
                        break
                    page += 1
                    continue

                consecutive_empty = 0
                # SINTA sering TIDAK punya pagination di HTML: halaman berikutnya
                # mengembalikan isi yang sama. Deteksi lewat tanda-pengenal
                # (judul-judul di halaman ini). Kalau sudah pernah terlihat,
                # berarti kita mengulang -> berhenti, jangan buang waktu.
                signature = "|".join(sorted(p.title[:60] for p in rows))
                if signature in seen_signatures:
                    log.debug("SINTA %s: halaman %d mengulang isi -> berhenti", view, page)
                    break
                seen_signatures.add(signature)

                all_pubs.extend(rows)
                self.store.save_raw(r.local_id, "sinta", f"{view}-p{page}", html)
                page += 1

        if not all_pubs:
            log.warning(
                "SINTA: 0 publikasi untuk %s. Bila profilnya memang berisi, "
                "perbarui selektor di config.yaml (sources.sinta.selectors).",
                r.local_id,
            )
        else:
            log.info("SINTA: %d publikasi untuk %s", len(all_pubs), r.local_id)
        return all_pubs

    # ------------------------------------------------------------------
    def _parse_rows(self, html: str, view: str, r: Researcher) -> list[Publication]:
        soup = BeautifulSoup(html, "lxml")
        items = _select_all(soup, self.sel.get("publication_row", ".ar-list-item"))
        pubs: list[Publication] = []

        for it in items:
            title_el = _select_first(it, self.sel.get("pub_title", ".ar-title a"))
            title = _text(title_el)
            if not title:
                continue

            link_el = _select_first(it, self.sel.get("pub_link", ".ar-title a"))
            link = link_el.get("href") if link_el and link_el.has_attr("href") else None

            year_text = _text(_select_first(it, self.sel.get("pub_year", ".ar-year")))
            ym = re.search(r"(19|20)\d{2}", year_text or _text(it))
            year = int(ym.group(0)) if ym else None

            meta = _text(_select_first(it, self.sel.get("pub_meta", ".ar-meta")))
            quartile_text = _text(_select_first(it, self.sel.get("pub_quartile", ".ar-quartile")))
            qm = re.search(r"Q[1-4]", quartile_text or meta or "")

            doi = None
            dm = re.search(r"10\.\d{4,9}/[-._;()/:a-z0-9]+", (link or "") + " " + meta, re.I)
            if dm:
                doi = dm.group(0).rstrip(".,;")

            # Sitasi kadang tertulis "Cited 12"
            cm = re.search(r"cited\s*[:\s]*(\d+)", _text(it), re.I)

            pubs.append(Publication(
                doi=doi,
                title=title,
                # abstrak SENGAJA tidak diambil dari sini: SINTA memotongnya.
                # Diisi belakangan oleh enrich.py lewat DOI.
                abstract=None,
                year=year,
                venue=meta or None,
                quartile=qm.group(0) if qm else None,
                cited_by_count=int(cm.group(1)) if cm else None,
                authors=[Author(name=r.full_name, position=1)],
                source_url=link,
                sources=[f"sinta:{view}"],
                type={"garuda": "national-journal"}.get(view),
                language="id" if view == "garuda" else None,
            ))
        return pubs
