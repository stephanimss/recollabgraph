"""Antarmuka bersama untuk semua sumber data."""
from __future__ import annotations

import logging

from ..models import Publication, Researcher

log = logging.getLogger("sre.source")


class Source:
    name: str = "base"

    def __init__(self, cfg, http, store):
        self.cfg = cfg
        self.http = http
        self.store = store

    # ------------------------------------------------------------------
    def available(self) -> tuple[bool, str]:
        """(bisa dipakai?, alasan bila tidak). Dicek sebelum harvest."""
        if not self.cfg.source_enabled(self.name):
            return False, "dimatikan di config.yaml"
        return True, ""

    def can_handle(self, r: Researcher) -> bool:
        """Apakah peneliti ini punya ID yang dibutuhkan sumber ini?"""
        return True

    # ------------------------------------------------------------------
    def fetch_profile(self, r: Researcher) -> dict:
        """Metrik & identitas tambahan. Kembalikan dict kosong bila tidak ada."""
        return {}

    def fetch_publications(self, r: Researcher) -> list[Publication]:
        raise NotImplementedError

    # ------------------------------------------------------------------
    @staticmethod
    def _int(value) -> int | None:
        try:
            return int(str(value).strip().replace(",", ""))
        except (TypeError, ValueError):
            return None
