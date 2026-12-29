"""Penyimpanan SQLite: cache HTTP, data hasil, dan checkpoint pekerjaan."""
from __future__ import annotations

import json
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any, Iterable

SCHEMA = """
CREATE TABLE IF NOT EXISTS http_cache (
    key         TEXT PRIMARY KEY,
    url         TEXT,
    body        TEXT,
    fetched_at  REAL
);

CREATE TABLE IF NOT EXISTS researchers (
    local_id    TEXT PRIMARY KEY,
    payload     TEXT,
    updated_at  REAL
);

-- Satu baris per publikasi UNIK (global, tidak per peneliti)
CREATE TABLE IF NOT EXISTS publications (
    dedup_key   TEXT PRIMARY KEY,
    doi         TEXT,
    title       TEXT,
    year        INTEGER,
    payload     TEXT,
    updated_at  REAL
);
CREATE INDEX IF NOT EXISTS idx_pub_doi ON publications(doi);

-- Relasi banyak-ke-banyak. WAJIB terpisah: satu publikasi bisa ditulis
-- oleh beberapa peneliti internal sekaligus (inilah sumber relasi CO_AUTHOR).
CREATE TABLE IF NOT EXISTS authorship (
    dedup_key   TEXT,
    local_id    TEXT,
    PRIMARY KEY (dedup_key, local_id)
);
CREATE INDEX IF NOT EXISTS idx_auth_local ON authorship(local_id);

-- checkpoint: satu baris per (peneliti, sumber)
CREATE TABLE IF NOT EXISTS job_state (
    local_id    TEXT,
    source      TEXT,
    status      TEXT,          -- pending | done | failed | skipped
    message     TEXT,
    n_items     INTEGER DEFAULT 0,
    updated_at  REAL,
    PRIMARY KEY (local_id, source)
);

-- simpan mentahan untuk audit / parsing ulang tanpa request baru
CREATE TABLE IF NOT EXISTS raw_payload (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    local_id    TEXT,
    source      TEXT,
    ref         TEXT,
    body        TEXT,
    fetched_at  REAL
);
CREATE INDEX IF NOT EXISTS idx_raw ON raw_payload(local_id, source);

-- Riwayat nilai metrik antar-run, untuk mendeteksi perubahan mingguan
-- dan mengevaluasi sinkronisasi dengan sumber asli.
CREATE TABLE IF NOT EXISTS metric_history (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    local_id    TEXT,
    source      TEXT,
    metric      TEXT,          -- h_index, cited_by_count, works_count, ...
    value       REAL,
    captured_at REAL
);
CREATE INDEX IF NOT EXISTS idx_mhist ON metric_history(local_id, source, metric);

-- Ringkasan tiap run: kapan dijalankan, berapa yang berubah
CREATE TABLE IF NOT EXISTS run_log (
    run_id      TEXT PRIMARY KEY,
    started_at  REAL,
    finished_at REAL,
    n_researchers INTEGER,
    n_publications INTEGER,
    n_changed   INTEGER,
    note        TEXT
);
"""


class Store:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._local = threading.local()
        with self._conn() as conn:
            conn.executescript(SCHEMA)
            conn.execute("PRAGMA journal_mode=WAL")

    # ------------------------------------------------------------------
    def _conn(self) -> sqlite3.Connection:
        conn = getattr(self._local, "conn", None)
        if conn is None:
            conn = sqlite3.connect(self.path, timeout=30, check_same_thread=False)
            conn.row_factory = sqlite3.Row
            self._local.conn = conn
        return conn

    def close(self) -> None:
        conn = getattr(self._local, "conn", None)
        if conn is not None:
            conn.commit()
            conn.close()
            self._local.conn = None

    # ------------------------------------------------------------- cache
    def cache_get(self, key: str, ttl_days: int) -> str | None:
        cutoff = time.time() - ttl_days * 86400
        cur = self._conn().execute(
            "SELECT body, fetched_at FROM http_cache WHERE key = ?", (key,)
        )
        row = cur.fetchone()
        if row and row["fetched_at"] >= cutoff:
            return row["body"]
        return None

    def cache_put(self, key: str, url: str, body: str) -> None:
        conn = self._conn()
        conn.execute(
            "INSERT OR REPLACE INTO http_cache (key, url, body, fetched_at) "
            "VALUES (?, ?, ?, ?)",
            (key, url, body, time.time()),
        )
        conn.commit()

    def cache_clear(self) -> int:
        conn = self._conn()
        n = conn.execute("SELECT COUNT(*) c FROM http_cache").fetchone()["c"]
        conn.execute("DELETE FROM http_cache")
        conn.commit()
        return n

    # -------------------------------------------------------- checkpoint
    def set_state(
        self, local_id: str, source: str, status: str,
        message: str = "", n_items: int = 0,
    ) -> None:
        conn = self._conn()
        conn.execute(
            "INSERT OR REPLACE INTO job_state "
            "(local_id, source, status, message, n_items, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (local_id, source, status, message[:500], n_items, time.time()),
        )
        conn.commit()

    def get_state(self, local_id: str, source: str) -> str | None:
        row = self._conn().execute(
            "SELECT status FROM job_state WHERE local_id = ? AND source = ?",
            (local_id, source),
        ).fetchone()
        return row["status"] if row else None

    def is_done(self, local_id: str, source: str) -> bool:
        return self.get_state(local_id, source) == "done"

    def states(self) -> list[dict[str, Any]]:
        rows = self._conn().execute(
            "SELECT * FROM job_state ORDER BY local_id, source"
        ).fetchall()
        return [dict(r) for r in rows]

    # ------------------------------------------------------------- data
    def save_researcher(self, local_id: str, payload: dict) -> None:
        conn = self._conn()
        conn.execute(
            "INSERT OR REPLACE INTO researchers (local_id, payload, updated_at) "
            "VALUES (?, ?, ?)",
            (local_id, json.dumps(payload, ensure_ascii=False), time.time()),
        )
        conn.commit()

    def get_researcher(self, local_id: str) -> dict | None:
        row = self._conn().execute(
            "SELECT payload FROM researchers WHERE local_id = ?", (local_id,)
        ).fetchone()
        return json.loads(row["payload"]) if row else None

    def save_publication(self, local_id: str, pub: dict) -> None:
        self.save_publications(local_id, [pub])

    def save_publications(self, local_id: str, pubs: Iterable[dict]) -> int:
        """
        Simpan publikasi + kaitkan ke peneliti.

        Bila publikasi yang sama sudah ada (ditulis rekan internal lain),
        payload-nya DIGABUNG - bukan ditimpa - supaya data dari sumber
        peneliti pertama tidak hilang.
        """
        conn = self._conn()
        n = 0
        for pub in pubs:
            key = pub["dedup_key"]
            row = conn.execute(
                "SELECT payload FROM publications WHERE dedup_key = ?", (key,)
            ).fetchone()

            if row:
                pub = self._merge_payload(json.loads(row["payload"]), pub)

            conn.execute(
                "INSERT OR REPLACE INTO publications "
                "(dedup_key, doi, title, year, payload, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (
                    key, pub.get("doi"), pub.get("title"), pub.get("year"),
                    json.dumps(pub, ensure_ascii=False), time.time(),
                ),
            )
            conn.execute(
                "INSERT OR IGNORE INTO authorship (dedup_key, local_id) VALUES (?, ?)",
                (key, local_id),
            )
            n += 1
        conn.commit()
        return n

    @staticmethod
    def _merge_payload(old: dict, new: dict) -> dict:
        """Gabung dua payload publikasi yang sama: isi yang kosong, jangan timpa yang terisi."""
        out = dict(old)
        for k, v in new.items():
            if v in (None, "", []):
                continue
            cur = out.get(k)
            if k == "abstract":
                if len(str(v)) > len(str(cur or "")):
                    out[k] = v
                    out["abstract_source"] = new.get("abstract_source")
            elif k in ("sources", "keywords"):
                out[k] = sorted(set(cur or []) | set(v))
            elif k == "topics":
                seen = {t.get("name") for t in (cur or [])}
                out[k] = (cur or []) + [t for t in v if t.get("name") not in seen]
            elif k == "authors":
                if len(v) > len(cur or []):
                    out[k] = v
            elif cur in (None, "", []):
                out[k] = v
        return out

    def all_publications(self, local_id: str | None = None) -> list[dict]:
        if local_id:
            rows = self._conn().execute(
                "SELECT p.payload FROM publications p "
                "JOIN authorship a ON a.dedup_key = p.dedup_key "
                "WHERE a.local_id = ?",
                (local_id,),
            ).fetchall()
        else:
            rows = self._conn().execute("SELECT payload FROM publications").fetchall()
        return [json.loads(r["payload"]) for r in rows]

    def authorships(self) -> list[tuple[str, str]]:
        """Semua pasangan (local_id, dedup_key) - dasar relasi AUTHORED & CO_AUTHOR."""
        rows = self._conn().execute(
            "SELECT local_id, dedup_key FROM authorship"
        ).fetchall()
        return [(r["local_id"], r["dedup_key"]) for r in rows]

    def publications_by_key(self) -> dict[str, dict]:
        """dedup_key -> payload, untuk digabung dengan authorships() tanpa join per-peneliti."""
        rows = self._conn().execute("SELECT dedup_key, payload FROM publications").fetchall()
        return {r["dedup_key"]: json.loads(r["payload"]) for r in rows}

    # -------------------------------------------------- pelacakan perubahan
    def last_metric(self, local_id: str, source: str, metric: str) -> float | None:
        row = self._conn().execute(
            "SELECT value FROM metric_history "
            "WHERE local_id=? AND source=? AND metric=? "
            "ORDER BY captured_at DESC LIMIT 1",
            (local_id, source, metric),
        ).fetchone()
        return row["value"] if row else None

    def record_metrics(
        self, local_id: str, source: str, metrics: dict
    ) -> list[dict]:
        """
        Simpan metrik saat ini dan kembalikan daftar yang BERUBAH sejak run lalu.
        Tiap perubahan: {metric, old, new, delta}.
        """
        conn = self._conn()
        now = time.time()
        changes: list[dict] = []
        for metric, value in (metrics or {}).items():
            if not isinstance(value, (int, float)):
                continue
            prev = self.last_metric(local_id, source, metric)
            if prev is not None and prev != value:
                changes.append({
                    "local_id": local_id, "source": source, "metric": metric,
                    "old": prev, "new": value, "delta": value - prev,
                })
            # hanya simpan bila baru atau berubah (hemat ruang)
            if prev is None or prev != value:
                conn.execute(
                    "INSERT INTO metric_history "
                    "(local_id, source, metric, value, captured_at) "
                    "VALUES (?, ?, ?, ?, ?)",
                    (local_id, source, metric, float(value), now),
                )
        conn.commit()
        return changes

    def start_run(self, run_id: str) -> None:
        self._conn().execute(
            "INSERT OR REPLACE INTO run_log (run_id, started_at) VALUES (?, ?)",
            (run_id, time.time()),
        )
        self._conn().commit()

    def finish_run(self, run_id: str, n_researchers: int,
                   n_publications: int, n_changed: int, note: str = "") -> None:
        self._conn().execute(
            "UPDATE run_log SET finished_at=?, n_researchers=?, "
            "n_publications=?, n_changed=?, note=? WHERE run_id=?",
            (time.time(), n_researchers, n_publications, n_changed, note, run_id),
        )
        self._conn().commit()

    def recent_runs(self, limit: int = 10) -> list[dict]:
        rows = self._conn().execute(
            "SELECT * FROM run_log ORDER BY started_at DESC LIMIT ?", (limit,)
        ).fetchall()
        return [dict(r) for r in rows]

    def all_researchers(self) -> list[dict]:
        rows = self._conn().execute("SELECT payload FROM researchers").fetchall()
        return [json.loads(r["payload"]) for r in rows]

    def publications_missing_abstract(self, min_chars: int = 120) -> list[dict]:
        out = []
        for pub in self.all_publications():
            abs_ = (pub.get("abstract") or "").strip()
            if len(abs_) < min_chars:
                out.append(pub)
        return out

    # -------------------------------------------------------------- raw
    def save_raw(self, local_id: str, source: str, ref: str, body: str) -> None:
        conn = self._conn()
        conn.execute(
            "INSERT INTO raw_payload (local_id, source, ref, body, fetched_at) "
            "VALUES (?, ?, ?, ?, ?)",
            (local_id, source, ref, body, time.time()),
        )
        conn.commit()

    # ------------------------------------------------------------ stats
    def stats(self) -> dict[str, Any]:
        conn = self._conn()
        q = lambda sql: conn.execute(sql).fetchone()[0]  # noqa: E731
        total = q("SELECT COUNT(*) FROM publications")
        with_doi = q("SELECT COUNT(*) FROM publications WHERE doi IS NOT NULL AND doi != ''")
        with_abs = sum(
            1 for p in self.all_publications() if (p.get("abstract") or "").strip()
        )
        return {
            "researchers": q("SELECT COUNT(*) FROM researchers"),
            "publications": total,
            "with_doi": with_doi,
            "with_abstract": with_abs,
            "cache_entries": q("SELECT COUNT(*) FROM http_cache"),
        }
