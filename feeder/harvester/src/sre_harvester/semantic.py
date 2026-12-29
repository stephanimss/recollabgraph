"""
Pencarian semantik peneliti (expertise matching).

Menggabungkan kelebihan tim teman (Embedding.py + Query Peneliti.py) ke dalam
pipeline: membangun index embedding dari publikasi yang SUDAH terkumpul di
database, lalu memungkinkan pencarian "siapa ahli topik X".

Perbedaan dari versi tim:
  * Sumber data = database pipeline (store), bukan file JSON manual.
    Jadi selalu memakai data terbaru hasil harvest + enrich.
  * Model multilingual (Indonesia-Inggris) sama seperti versi tim, sehingga
    abstrak berbahasa Indonesia ikut tercocokkan dengan query Inggris.
  * Menyimpan skor kemiripan dan agregasi per peneliti.

Dependensi (opsional, hanya untuk fitur ini):
    pip install sentence-transformers chromadb
Kalau belum terpasang, perintah lain tetap jalan; hanya `embed`/`find-expert`
yang menuntut dependensi ini.
"""
from __future__ import annotations

import logging
from collections import defaultdict
from pathlib import Path
from typing import Any

log = logging.getLogger("sre.semantic")

MODEL_NAME = "paraphrase-multilingual-MiniLM-L12-v2"  # sama seperti tim: ID+EN


def _require_libs():
    try:
        from sentence_transformers import SentenceTransformer  # noqa: F401
        import chromadb  # noqa: F401
    except ImportError as exc:
        raise RuntimeError(
            "Fitur pencarian semantik butuh paket tambahan. Jalankan:\n"
            "    pip install sentence-transformers chromadb\n"
            f"(detail: {exc})"
        ) from exc


def _chunk_text(pub: dict) -> str:
    """Susun teks yang di-embed dari satu publikasi (judul + abstrak + keyword)."""
    parts = [f"Judul: {pub.get('title', '-')}"]
    abstract = (pub.get("abstract") or "").strip()
    if abstract and len(abstract) > 20:
        parts.append(f"Abstrak: {abstract}")
    kws = pub.get("keywords") or []
    if kws:
        parts.append("Keywords: " + ", ".join(kws))
    topics = [t.get("name") for t in (pub.get("topics") or []) if t.get("name")]
    if topics:
        parts.append("Topik: " + ", ".join(topics))
    return "\n".join(parts)


class SemanticIndex:
    def __init__(self, cfg, store):
        self.cfg = cfg
        self.store = store
        self.chroma_dir = str(cfg.path("paths.chroma_dir", "data/chroma_db"))
        self.model_name = cfg.get("semantic.model", MODEL_NAME)
        self.collection = cfg.get("semantic.collection", "papers")
        self._model = None

    # ------------------------------------------------------------------
    def _load_model(self):
        if self._model is None:
            from sentence_transformers import SentenceTransformer
            log.info("Memuat model embedding '%s' (unduhan pertama agak lama)...",
                     self.model_name)
            self._model = SentenceTransformer(self.model_name)
        return self._model

    # ------------------------------------------------------------------
    def build(self, batch: int = 500) -> dict[str, Any]:
        """Bangun ulang index embedding dari seluruh publikasi di database."""
        _require_libs()
        import chromadb

        model = self._load_model()

        documents, metadatas, ids = [], [], []
        researchers = {r["local_id"]: r for r in self.store.all_researchers()}

        for local_id, r in researchers.items():
            for i, pub in enumerate(self.store.all_publications(local_id)):
                text = _chunk_text(pub)
                if len(text.strip()) < 15:
                    continue
                documents.append(text)
                metadatas.append({
                    "researcher_id": local_id,
                    "nama": r.get("full_name", "-"),
                    "afiliasi": r.get("institution") or r.get("department") or "-",
                    "judul": pub.get("title", "-"),
                    "tahun": str(pub.get("year") or "-"),
                    "doi": pub.get("doi") or "-",
                    "sumber": "|".join(pub.get("sources") or []),
                })
                ids.append(f"{local_id}_paper_{i}")

        if not documents:
            return {"chunks": 0, "note": "tidak ada publikasi untuk di-embed"}

        log.info("Meng-embed %d publikasi...", len(documents))
        embeddings = model.encode(
            documents, show_progress_bar=True, batch_size=32
        ).tolist()

        Path(self.chroma_dir).mkdir(parents=True, exist_ok=True)
        client = chromadb.PersistentClient(path=self.chroma_dir)
        try:
            client.delete_collection(self.collection)
        except Exception:
            pass
        coll = client.create_collection(self.collection)

        for start in range(0, len(documents), batch):
            end = start + batch
            coll.add(
                documents=documents[start:end],
                embeddings=embeddings[start:end],
                metadatas=metadatas[start:end],
                ids=ids[start:end],
            )
        return {"chunks": coll.count(), "researchers": len(researchers)}

    # ------------------------------------------------------------------
    def search(self, query: str, top_k: int = 20, per_researcher: int = 3
               ) -> list[dict]:
        """Cari peneliti paling relevan dengan sebuah topik."""
        _require_libs()
        import chromadb

        model = self._load_model()
        client = chromadb.PersistentClient(path=self.chroma_dir)
        try:
            coll = client.get_collection(self.collection)
        except Exception as exc:
            raise RuntimeError(
                "Index belum dibuat. Jalankan dulu: cli.py embed"
            ) from exc

        q_emb = model.encode([query]).tolist()
        res = coll.query(query_embeddings=q_emb, n_results=top_k)

        by_researcher: dict[str, list[dict]] = defaultdict(list)
        for i in range(len(res["ids"][0])):
            meta = res["metadatas"][0][i]
            dist = res["distances"][0][i]
            by_researcher[meta["researcher_id"]].append({
                "nama": meta["nama"],
                "afiliasi": meta["afiliasi"],
                "judul": meta["judul"],
                "similarity": round(1 - dist, 4),
            })

        out = []
        for rid, papers in by_researcher.items():
            papers.sort(key=lambda x: -x["similarity"])
            out.append({
                "researcher_id": rid,
                "nama": papers[0]["nama"],
                "afiliasi": papers[0]["afiliasi"],
                "best_similarity": papers[0]["similarity"],
                "papers": papers[:per_researcher],
            })
        out.sort(key=lambda x: -x["best_similarity"])
        return out
