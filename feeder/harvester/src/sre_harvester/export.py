"""Ekspor hasil: JSON, CSV, dan CSV siap LOAD CSV untuk Neo4j."""
from __future__ import annotations

import csv
import json
from collections import defaultdict
from itertools import combinations
from pathlib import Path

from .store import Store


def export_json(store: Store, out_dir: Path) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / "sre_dataset.json"
    data = {
        "researchers": store.all_researchers(),
        "publications": store.all_publications(),
    }
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False, indent=2)
    return path


def export_csv(store: Store, out_dir: Path) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / "publications.csv"
    pubs = store.all_publications()
    cols = ["doi", "title", "year", "type", "venue", "quartile", "cited_by_count",
            "abstract_source", "is_open_access", "sources", "abstract"]
    with open(path, "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(cols)
        for p in pubs:
            w.writerow([
                p.get(c) if not isinstance(p.get(c), list) else "|".join(map(str, p.get(c)))
                for c in cols
            ])
    return path


def export_neo4j(store: Store, out_dir: Path) -> Path:
    """
    DEPRECATED — skema graf kanon sekarang ada di load_to_neo4j.py (root repo),
    bukan di sini. Fungsi ini pernah berjalan paralel dengan load_to_neo4j.py
    dan menghasilkan graf yang tidak sinkron (label/relasi Inggris vs Indonesia,
    Institution hilang jadi properti string, Topic tanpa dedup semantik, dan
    PUBLISHED_IN yang cuma disebut di docstring lama tanpa pernah ditulis).

    Dipertahankan untuk kompatibilitas mundur bagi siapa pun yang masih
    memakai CSV format ini secara eksplisit (`export --format neo4j`), tapi
    TIDAK lagi dijalankan otomatis lewat `export --format all` — lihat cli.py.
    Jangan kembangkan skema ini lebih jauh; tambahkan node/relasi baru di
    load_to_neo4j.py.

    Model graph (lama, deprecated):
        (Researcher)-[:AUTHORED]->(Publication)
        (Researcher)-[:CO_AUTHOR {weight}]->(Researcher)
        (Publication)-[:HAS_TOPIC {score}]->(Topic)
        (Publication)-[:PUBLISHED_IN]->(Venue)
    """
    import warnings
    warnings.warn(
        "export_neo4j() deprecated: skema graf kanon ada di load_to_neo4j.py. "
        "Fungsi ini menghasilkan skema Neo4j yang berbeda dan tidak sinkron "
        "dengan load_to_neo4j.py — jangan pakai keduanya berdampingan.",
        DeprecationWarning,
        stacklevel=2,
    )
    base = out_dir / "neo4j"
    base.mkdir(parents=True, exist_ok=True)

    researchers = store.all_researchers()
    pubs = store.all_publications()

    # ---------- nodes: Researcher ----------
    with open(base / "nodes_researcher.csv", "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["local_id:ID(Researcher)", "name", "department", "institution",
                    "orcid", "scopus_author_id", "sinta_id", "scholar_id",
                    "h_index:int", "cited_by:int", ":LABEL"])
        for r in researchers:
            m = r.get("metrics", {}) or {}
            best = m.get("scopus") or m.get("openalex") or m.get("scholar") or {}
            w.writerow([
                r["local_id"], r.get("full_name"), r.get("department"),
                r.get("institution"), r.get("orcid"), r.get("scopus_author_id"),
                r.get("sinta_id"), r.get("scholar_id"),
                best.get("h_index") or "", best.get("cited_by_count") or "",
                "Researcher",
            ])

    # ---------- nodes: Publication ----------
    with open(base / "nodes_publication.csv", "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["pub_id:ID(Publication)", "doi", "title", "abstract",
                    "year:int", "type", "venue", "quartile",
                    "cited_by:int", "is_open_access:boolean",
                    "abstract_source", ":LABEL"])
        for p in pubs:
            w.writerow([
                p["dedup_key"], p.get("doi"), p.get("title"), p.get("abstract"),
                p.get("year") or "", p.get("type"), p.get("venue"), p.get("quartile"),
                p.get("cited_by_count") or "",
                str(bool(p.get("is_open_access"))).lower(),
                p.get("abstract_source"), "Publication",
            ])

    # ---------- rel: AUTHORED ----------
    authored = store.authorships()

    with open(base / "rel_authored.csv", "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow([":START_ID(Researcher)", ":END_ID(Publication)", ":TYPE"])
        for local, pub in authored:
            w.writerow([local, pub, "AUTHORED"])

    # ---------- rel: CO_AUTHOR (internal, berbobot) ----------
    pub_to_locals: dict[str, list[str]] = defaultdict(list)
    for local, pub in authored:
        pub_to_locals[pub].append(local)

    weights: dict[tuple[str, str], int] = defaultdict(int)
    for pub, locals_ in pub_to_locals.items():
        for a, b in combinations(sorted(set(locals_)), 2):
            weights[(a, b)] += 1

    with open(base / "rel_coauthor.csv", "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow([":START_ID(Researcher)", ":END_ID(Researcher)",
                    "weight:int", ":TYPE"])
        for (a, b), n in sorted(weights.items(), key=lambda x: -x[1]):
            w.writerow([a, b, n, "CO_AUTHOR"])

    # ---------- nodes + rel: Co-author EKSTERNAL (dari daftar authors tiap publikasi)
    # Ini memperkaya graph dengan rekan tulis di luar institusi - bahan penting
    # untuk analisis jejaring kolaborasi SRE. Tiap penulis yang bukan salah satu
    # peneliti internal menjadi node PersonExternal.
    import re as _re

    def _slug(name: str) -> str:
        return _re.sub(r"[^a-z0-9]+", "_", (name or "").lower()).strip("_")[:80]

    internal_names = { _slug(r.get("full_name", "")) for r in researchers }
    ext_people: dict[str, dict] = {}
    ext_edges: list[tuple[str, str, str]] = []   # (person_id, pub_id, affiliation)

    for p in pubs:
        for a in p.get("authors") or []:
            nm = a.get("name") or ""
            sid = _slug(nm)
            if not sid or sid in internal_names:
                continue   # penulis internal sudah ditangani lewat CO_AUTHOR
            if sid not in ext_people:
                ext_people[sid] = {
                    "name": nm,
                    "orcid": a.get("orcid") or "",
                    "affiliation": a.get("affiliation") or "",
                }
            ext_edges.append((sid, p["dedup_key"], a.get("affiliation") or ""))

    with open(base / "nodes_person_external.csv", "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["person_id:ID(Person)", "name", "orcid", "affiliation", ":LABEL"])
        for sid, info in sorted(ext_people.items()):
            w.writerow([sid, info["name"], info["orcid"], info["affiliation"],
                        "PersonExternal"])

    with open(base / "rel_wrote_with.csv", "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow([":START_ID(Person)", ":END_ID(Publication)", "affiliation", ":TYPE"])
        for sid, pub, affil in ext_edges:
            w.writerow([sid, pub, affil, "CO_AUTHORED"])

    # ---------- nodes + rel: Topic ----------
    topics: dict[str, str] = {}
    rel_topic: list[tuple[str, str, float]] = []
    for p in pubs:
        for t in p.get("topics") or []:
            name = (t.get("name") or "").strip()
            if not name:
                continue
            tid = name.lower().replace(" ", "_")
            topics[tid] = name
            rel_topic.append((p["dedup_key"], tid, float(t.get("score") or 0)))

    with open(base / "nodes_topic.csv", "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["topic_id:ID(Topic)", "name", ":LABEL"])
        for tid, name in sorted(topics.items()):
            w.writerow([tid, name, "Topic"])

    with open(base / "rel_has_topic.csv", "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow([":START_ID(Publication)", ":END_ID(Topic)", "score:float", ":TYPE"])
        for pub, tid, score in rel_topic:
            w.writerow([pub, tid, round(score, 4), "HAS_TOPIC"])

    # ---------- contoh perintah Cypher ----------
    (base / "LOAD.cypher").write_text(
        """// Jalankan di Neo4j Browser setelah menyalin CSV ke folder import/
CREATE CONSTRAINT researcher_id IF NOT EXISTS
  FOR (r:Researcher) REQUIRE r.local_id IS UNIQUE;
CREATE CONSTRAINT publication_id IF NOT EXISTS
  FOR (p:Publication) REQUIRE p.pub_id IS UNIQUE;
CREATE CONSTRAINT topic_id IF NOT EXISTS
  FOR (t:Topic) REQUIRE t.topic_id IS UNIQUE;

LOAD CSV WITH HEADERS FROM 'file:///nodes_researcher.csv' AS row
CREATE (:Researcher {local_id: row.`local_id:ID(Researcher)`, name: row.name,
        department: row.department, orcid: row.orcid,
        h_index: toInteger(row.`h_index:int`)});

LOAD CSV WITH HEADERS FROM 'file:///nodes_publication.csv' AS row
CREATE (:Publication {pub_id: row.`pub_id:ID(Publication)`, doi: row.doi,
        title: row.title, abstract: row.abstract,
        year: toInteger(row.`year:int`), venue: row.venue});

LOAD CSV WITH HEADERS FROM 'file:///nodes_topic.csv' AS row
CREATE (:Topic {topic_id: row.`topic_id:ID(Topic)`, name: row.name});

LOAD CSV WITH HEADERS FROM 'file:///rel_authored.csv' AS row
MATCH (r:Researcher {local_id: row.`:START_ID(Researcher)`})
MATCH (p:Publication {pub_id: row.`:END_ID(Publication)`})
CREATE (r)-[:AUTHORED]->(p);

LOAD CSV WITH HEADERS FROM 'file:///rel_coauthor.csv' AS row
MATCH (a:Researcher {local_id: row.`:START_ID(Researcher)`})
MATCH (b:Researcher {local_id: row.`:END_ID(Researcher)`})
CREATE (a)-[:CO_AUTHOR {weight: toInteger(row.`weight:int`)}]->(b);

LOAD CSV WITH HEADERS FROM 'file:///rel_has_topic.csv' AS row
MATCH (p:Publication {pub_id: row.`:START_ID(Publication)`})
MATCH (t:Topic {topic_id: row.`:END_ID(Topic)`})
CREATE (p)-[:HAS_TOPIC {score: toFloat(row.`score:float`)}]->(t);

// Contoh: cari jalur perkenalan antar dua peneliti
// MATCH p = shortestPath((a:Researcher {local_id:'UB001'})-[:CO_AUTHOR*..5]-(b:Researcher {local_id:'UB042'}))
// RETURN p;
""",
        encoding="utf-8",
    )
    return base


def export_missing_report(store: Store, out_dir: Path, min_chars: int = 120) -> Path:
    """Daftar publikasi yang datanya belum lengkap - untuk ditindaklanjuti manual."""
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / "missing_report.csv"
    with open(path, "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["dedup_key", "title", "year", "doi", "sources",
                    "abstract_len", "masalah"])
        for p in store.all_publications():
            problems = []
            abs_len = len((p.get("abstract") or "").strip())
            if abs_len < min_chars:
                problems.append("abstrak kosong/pendek")
            if not p.get("doi"):
                problems.append("tanpa DOI")
            if not p.get("year"):
                problems.append("tanpa tahun")
            if not p.get("authors"):
                problems.append("tanpa penulis")
            if problems:
                w.writerow([
                    p.get("dedup_key"), p.get("title"), p.get("year"), p.get("doi"),
                    "|".join(p.get("sources") or []), abs_len, "; ".join(problems),
                ])
    return path
