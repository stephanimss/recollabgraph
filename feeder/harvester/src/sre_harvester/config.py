"""Pembacaan konfigurasi: config.yaml + variabel .env."""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import yaml
from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parents[2]


class Config:
    """Wadah konfigurasi dengan akses bertitik: cfg.get('http.timeout_read', 30)."""

    def __init__(self, data: dict[str, Any], root: Path):
        self._data = data
        self.root = root
        load_dotenv(root / ".env")

    # ------------------------------------------------------------------
    @classmethod
    def load(cls, path: str | Path | None = None) -> "Config":
        root = PROJECT_ROOT
        cfg_path = Path(path) if path else root / "config.yaml"
        if not cfg_path.exists():
            raise FileNotFoundError(
                f"config.yaml tidak ditemukan di {cfg_path}. "
                "Jalankan dari direktori proyek."
            )
        with open(cfg_path, "r", encoding="utf-8") as fh:
            data = yaml.safe_load(fh) or {}
        return cls(data, root)

    # ------------------------------------------------------------------
    def get(self, dotted: str, default: Any = None) -> Any:
        node: Any = self._data
        for part in dotted.split("."):
            if not isinstance(node, dict) or part not in node:
                return default
            node = node[part]
        return node

    def path(self, dotted: str, default: str = "") -> Path:
        raw = self.get(dotted, default)
        p = Path(raw)
        return p if p.is_absolute() else self.root / p

    # ------------------------------------------------------------------
    # Rahasia dari .env
    @property
    def scopus_key(self) -> str | None:
        return os.getenv("SCOPUS_API_KEY") or None

    @property
    def scopus_token(self) -> str | None:
        return os.getenv("SCOPUS_INST_TOKEN") or None

    @property
    def s2_key(self) -> str | None:
        return os.getenv("S2_API_KEY") or None

    @property
    def core_key(self) -> str | None:
        return os.getenv("CORE_API_KEY") or None

    @property
    def openalex_mailto(self) -> str | None:
        return os.getenv("OPENALEX_MAILTO") or None

    @property
    def crossref_mailto(self) -> str | None:
        return os.getenv("CROSSREF_MAILTO") or None

    @property
    def scholar_proxy(self) -> str | None:
        return os.getenv("SCHOLAR_PROXY") or None

    @property
    def user_agent(self) -> str:
        tpl = self.get("http.user_agent", "SRE-Harvester/1.0")
        return tpl.replace("{mailto}", self.openalex_mailto or "unknown")

    def source_enabled(self, name: str) -> bool:
        return bool(self.get(f"sources.{name}.enabled", False))
