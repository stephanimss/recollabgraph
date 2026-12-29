"""
Parser link mentah -> daftar peneliti, tanpa lewat Excel.

Tujuan: Anda cukup menempel link (satu peneliti per baris), sistem yang
memilah mana Scopus / Scholar / SINTA / ORCID. Ini pintu masuk untuk
crawling otomatis nanti - sumbernya bisa apa saja asal menghasilkan teks link.

Format yang diterima (semua bisa dicampur):

  1) Satu peneliti per baris, link dipisah spasi/koma/tab, boleh diawali nama:
       Budi Santoso | https://scopus.com/authid/detail.uri?authorId=123  https://scholar.google.com/citations?user=AbCdEfGhIjKl
       https://sinta.kemdiktisaintek.go.id/authors/profile/6000001  https://orcid.org/0000-0002-1825-0097

  2) Blok multi-baris dipisah baris kosong (semua link dalam satu blok
     dianggap milik satu peneliti):
       Siti Contoh
       https://www.scopus.com/authid/detail.uri?authorId=57000000001
       https://scholar.google.com/citations?user=XyZaBcDeFgHi

Nama bersifat opsional. Bila tidak ada nama, sistem memakai ID sebagai label
sementara dan menandainya agar Anda tahu nama perlu dilengkapi.
"""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field

from .importer import clean_name, extract_ids

log = logging.getLogger("sre.linkinput")

URL_RE = re.compile(r"https?://[^\s,;|]+", re.I)
# nama = teks sebelum link pertama, dibersihkan dari pemisah
NAME_SEP = re.compile(r"^\s*(.*?)\s*[|:\t]", re.S)


@dataclass
class ParsedResearcher:
    full_name: str
    display_name: str
    ids: dict[str, str | None]
    raw: str
    notes: list[str] = field(default_factory=list)

    def has_any_id(self) -> bool:
        return any(self.ids.get(k) for k in
                   ("scopus_author_id", "scholar_id", "sinta_id", "orcid"))


# ----------------------------------------------------------------------
def _split_blocks(text: str) -> list[str]:
    """Pisahkan input jadi blok per peneliti.

    Aturan: baris yang memuat >=1 URL adalah bagian data. Blok berakhir saat
    ketemu baris kosong ATAU saat sebuah baris baru dimulai dengan nama
    (tanpa URL) padahal blok sebelumnya sudah berisi URL.
    """
    blocks: list[list[str]] = []
    current: list[str] = []
    current_has_url = False

    for line in text.splitlines():
        stripped = line.strip()
        if not stripped:
            if current:
                blocks.append(current)
                current, current_has_url = [], False
            continue

        line_has_url = bool(URL_RE.search(stripped))

        # baris nama-saja setelah blok yang sudah punya URL -> mulai peneliti baru
        if current_has_url and not line_has_url:
            blocks.append(current)
            current, current_has_url = [stripped], False
            continue

        current.append(stripped)
        current_has_url = current_has_url or line_has_url

    if current:
        blocks.append(current)
    return blocks


def _extract_name(block_text: str, first_url_pos: int) -> str:
    """Ambil nama dari teks sebelum URL pertama, bila ada."""
    prefix = block_text[:first_url_pos].strip()
    prefix = re.sub(r"[|:\t]+$", "", prefix).strip()
    # buang penomoran seperti "1." atau "12)"
    prefix = re.sub(r"^\s*\d+[.)]\s*", "", prefix)
    return prefix.strip()


def parse_links(text: str, prefix: str = "R") -> list[ParsedResearcher]:
    """Ubah teks berisi link menjadi daftar peneliti terstruktur."""
    out: list[ParsedResearcher] = []
    seen_ids: dict[str, str] = {}
    counter = 0

    for block in _split_blocks(text):
        block_text = " ".join(block)
        urls = URL_RE.findall(block_text)
        if not urls:
            # blok tanpa URL sama sekali - mungkin hanya nama; lewati dg catatan
            log.debug("blok tanpa link dilewati: %s", block_text[:60])
            continue

        first_pos = block_text.find(urls[0])
        raw_name = _extract_name(block_text, first_pos)

        ids, notes = extract_ids(*urls)

        counter += 1
        local_id = f"{prefix}{counter:03d}"

        if raw_name:
            cleaned = clean_name(raw_name)
            display = raw_name
            if cleaned != raw_name:
                notes.append(f"nama untuk pencocokan: '{cleaned}'")
        else:
            # tanpa nama: pakai ID sebagai label sementara
            label = (ids.get("scopus_author_id") or ids.get("sinta_id")
                     or ids.get("scholar_id") or "tanpa-id")
            cleaned = display = f"[{prefix} {label}]"
            notes.append("nama tidak ada di input - perlu dilengkapi")

        # deteksi ID kembar (link salah tempel dua kali)
        for f_ in ("scopus_author_id", "scholar_id", "sinta_id"):
            v = ids.get(f_)
            if not v:
                continue
            key = f"{f_}:{v}"
            if key in seen_ids:
                notes.append(f"{f_} sama dengan {seen_ids[key]} - kemungkinan duplikat")
            else:
                seen_ids[key] = local_id

        if not any(ids.values()):
            notes.append("TIDAK ada ID yang bisa diekstrak dari link")

        out.append(ParsedResearcher(
            full_name=cleaned, display_name=display, ids=ids,
            raw=block_text, notes=notes,
        ))

    return out
