"""Smaller numbers quoted in the paper text: shares, view sizes, chunks, prompt size.

Output: evaluation/results/detail_stats.json
"""
import ast
import json
import os
import re
import statistics

from _common import ROOT, RESULTS, q, q_all, save

R = {}

# Data
n_pub = q("MATCH (p:Publikasi) RETURN count(p) AS n")[0]["n"]
pubs = q_all("MATCH (p:Publikasi) RETURN p.dedup_key AS k, p.judul AS j, p.abstrak AS a, "
             "p.doi AS d, p.tahun AS y ORDER BY p.dedup_key", expected=n_pub)
with_doi = sum(1 for p in pubs if p["d"])
in_range = sum(1 for p in pubs if p["y"] is not None and 2010 <= int(p["y"]) <= 2026)
R["publications"] = n_pub
R["doi_share"] = {"with_doi": with_doi, "pct": round(100 * with_doi / n_pub, 1)}
R["years_2010_2026_share"] = {"publications": in_range, "pct": round(100 * in_range / n_pub, 1)}
R["external_researchers"] = q("MATCH (p:Peneliti) WHERE p.is_internal = false OR p.is_internal IS NULL "
                              "RETURN count(p) AS n")[0]["n"]

# Venue names that are citation strings: they carry a year, a volume (issue), or a page range.
CITATION = re.compile(r"\b(19|20)\d\d\b|\d+\s*\(\d+|\d+\s*-\s*\d+")
venues = q_all("MATCH (v:Venue) RETURN v.nama AS n ORDER BY v.nama")
cit = sum(1 for v in venues if CITATION.search(v["n"] or ""))
R["venue_citation_strings"] = {"venues": len(venues), "citation_strings": cit,
                               "pct": round(100 * cit / len(venues), 1),
                               "rule": "name contains a year, a volume (issue), or a page range"}

# Co-authorship: the largest author list, excluded by the 20-author rule
sizes = [r["n"] for r in q_all("MATCH (p:Publikasi)<-[:MENULIS]-(a:Peneliti) "
                               "RETURN p.dedup_key AS k, count(a) AS n ORDER BY k")]
big = max(sizes)
R["largest_author_list"] = {"authors": big, "pairs_if_counted": big * (big - 1) // 2,
                            "publications_over_20_authors": sum(1 for s in sizes if s > 20)}

# Topics
topics = q("MATCH (t:Topik {sumber:'bertopic'})<-[:MEMBAHAS]-(p:Publikasi) "
           "WITH t, count(p) AS n "
           "OPTIONAL MATCH (t)-[r:TERMASUK_DALAM]->(k:Kategori {skema:'ASJC'}) "
           "RETURN t.topik_id AS id, t.nama AS nama, n, k.nama AS asjc, r.skor AS skor ORDER BY n DESC")
R["largest_topics_asjc"] = [{"keywords": t["nama"], "publications": t["n"], "asjc": t["asjc"],
                             "score": round(t["skor"], 2)} for t in topics[:4]]
src = open(os.path.join(ROOT, "pipeline", "petakan_topik_ke_asjc.py"), encoding="utf-8").read()
koreksi = next(ast.literal_eval(n.value) for n in ast.parse(src).body
               if isinstance(n, ast.Assign) and getattr(n.targets[0], "id", "") == "KOREKSI_MANUAL")
scores = [t["skor"] for t in topics if t["skor"] is not None]
R["asjc_manual_corrections"] = {"corrected": len(koreksi), "topics": len(topics),
                                "pct": round(100 * len(koreksi) / len(topics), 1),
                                "below_030": sum(1 for s in scores if s < 0.30)}

# Abstract chunks (same splitter as pipeline/bangun_vektor_abstrak.py)
from bangun_vektor_abstrak import KATA_PER_POTONG, potongan  # noqa: E402
words = [len((p["a"] or "").split()) for p in pubs]
R["abstract_chunks"] = {"words_per_chunk": KATA_PER_POTONG,
                        "chunks": sum(len(potongan(p["j"], p["a"])) for p in pubs),
                        "median_abstract_words": statistics.median(words)}

# SIMILAR_FIELD share of internal pairs, AUC difference
sim = json.load(open(os.path.join(RESULTS, "similarity_eval.json"), encoding="utf-8"))
n_sf = q("MATCH (:Peneliti)-[s:SEBIDANG]->(:Peneliti) RETURN count(s) AS n")[0]["n"]
R["similar_field_share"] = {"links": n_sf, "internal_pairs": sim["internal_pairs"],
                            "pct": round(100 * n_sf / sim["internal_pairs"], 1)}
R["auc_difference"] = round(sim["auc"]["centered"] - sim["auc"]["raw"], 3)

# Initial view (Figure 3): view `semua_internal` of the interface
from ekspor_visual import VIEW  # noqa: E402
rows = q(VIEW["semua_internal"]["cypher"])
nodes = {"researchers": {r["pid"] for r in rows}, "topics": {r["tid"] for r in rows},
         "subject_areas": {r["kategori"] for r in rows}, "work_units": {r["unit"] for r in rows if r["unit"]},
         "institutions": {r["inst"] for r in rows if r["inst"]}}
edges = (len({(r["pid"], r["tid"]) for r in rows}) + len({(r["tid"], r["kategori"]) for r in rows})
         + len({(r["unit"], r["pid"]) for r in rows if r["unit"]})
         + len({(r["unit"], r["inst"]) for r in rows if r["inst"]}))
R["initial_view"] = {k: len(v) for k, v in nodes.items()}
R["initial_view"].update(nodes=sum(len(v) for v in nodes.values()), relationships=edges)

# Query prompt size (o200k tokenizer, the vocabulary of gpt-oss)
try:
    import tiktoken
    from prompt_graf import bangun_prompt
    R["query_prompt_tokens"] = len(tiktoken.get_encoding("o200k_base").encode(bangun_prompt()))
except ImportError:
    R["query_prompt_tokens"] = None

save("detail_stats.json", R)
print(json.dumps(R, indent=1, ensure_ascii=False))
