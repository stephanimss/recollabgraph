"""Corpus and graph statistics reported in Sections 2.1 and 3.1.

    .venv/bin/python evaluation/corpus_stats.py   ->  results/corpus_stats.json
"""
import collections
import re

import numpy as np

from _common import pseudonym, q, q_all, save

R = {}
R["nodes"] = q("MATCH (n) RETURN count(n) AS n")[0]["n"]
R["relationships"] = q("MATCH ()-[r]->() RETURN count(r) AS n")[0]["n"]
R["nodes_by_label"] = {r["l"]: r["n"] for r in q("MATCH (n) RETURN labels(n)[0] AS l, count(n) AS n")}
R["relationships_by_type"] = {r["t"]: r["n"] for r in q("MATCH ()-[r]->() RETURN type(r) AS t, count(r) AS n")}
R["researchers_per_unit"] = {r["u"]: r["n"] for r in
                             q("MATCH (u:UnitKerja)-[:MEMILIKI]->(p:Peneliti) RETURN u.kode AS u, count(p) AS n")}

pubs = q_all("MATCH (p:Publikasi) RETURN p.dedup_key AS k, p.abstrak AS a, p.tahun AS y, p.doi AS d "
             "ORDER BY p.dedup_key", expected=R["nodes_by_label"]["Publikasi"])
years = [p["y"] for p in pubs if p["y"] is not None]
R["publications"] = len(pubs)
R["with_abstract"] = sum(bool((p["a"] or "").strip()) for p in pubs)
R["with_doi"] = sum(bool((p["d"] or "").strip()) for p in pubs)
R["years"] = dict(min=min(years), max=max(years), missing=sum(p["y"] is None for p in pubs),
                  from_2010_to_2026=sum(2010 <= y <= 2026 for y in years),
                  before_2010=sum(y < 2010 for y in years), after_2026=sum(y > 2026 for y in years))

# Abstract language: majority of Indonesian vs English function words
ID = set("yang dan di dengan untuk pada ini dari dalam adalah tersebut dapat akan oleh juga sebagai karena bahwa telah".split())
EN = set("the and of to in is for with this that are was by on as be from an which were".split())
lang = collections.Counter()
for p in pubs:
    w = re.findall(r"[a-z]+", (p["a"] or "").lower())
    i, e = sum(x in ID for x in w), sum(x in EN for x in w)
    lang["indonesian" if i > e else "english" if e > i else "other"] += 1
R["abstract_language"] = dict(lang)


def spread(values):
    v = sorted(values)
    return dict(n=len(v), min=v[0], max=v[-1], median=float(np.median(v)))


R["publications_per_internal_researcher"] = spread(
    [r["n"] for r in q("MATCH (p:Peneliti {is_internal:true})-[:MENULIS]->(x:Publikasi) "
                       "RETURN p.local_id AS id, count(DISTINCT x) AS n")])
R["topics_per_internal_researcher"] = spread(
    [r["n"] for r in q("MATCH (p:Peneliti {is_internal:true})-[:BIDANG_KEAHLIAN]->(t:Topik) "
                       "RETURN p.local_id AS id, count(t) AS n")])
sizes = q("MATCH (t:Topik)<-[:MEMBAHAS]-(p:Publikasi) RETURN t.kata_kunci AS kw, count(p) AS n ORDER BY n DESC")
R["topic_size"] = spread([r["n"] for r in sizes])
R["largest_topics"] = [dict(keywords=", ".join(r["kw"].split(", ")[:4]), publications=r["n"]) for r in sizes[:4]]
R["topic_mean_similarity"] = q("MATCH (p:Publikasi)-[r:MEMBAHAS]->(:Topik) RETURN avg(r.skor) AS s")[0]["s"]

m = q("MATCH (:Topik)-[r:TERMASUK_DALAM]->(k:Kategori) RETURN k.skema AS s, avg(r.skor) AS mean, "
      "count(DISTINCT k) AS used, sum(CASE WHEN r.skor < 0.30 THEN 1 ELSE 0 END) AS below_030")
R["asjc_mapping"] = {r["s"]: dict(mean_score=r["mean"], categories_used=r["used"], topics_below_030=r["below_030"]) for r in m}
R["asjc_largest_topics"] = q(
    "MATCH (t:Topik)<-[:MEMBAHAS]-(p:Publikasi) WITH t, count(p) AS n ORDER BY n DESC LIMIT 4 "
    "MATCH (t)-[r:TERMASUK_DALAM]->(k:Kategori {skema:'ASJC'}) RETURN n AS publications, k.nama AS subject_area, r.skor AS score")

pairs = 96 * 95 // 2
R["internal_pairs"] = pairs
R["similar_field_pairs"] = q("MATCH (:Peneliti)-[r:SEBIDANG]->(:Peneliti) RETURN count(r) AS n")[0]["n"]
R["coauthor_internal_pairs"] = q(
    "MATCH (a:Peneliti {is_internal:true})-[r:KOLABORASI]->(b:Peneliti {is_internal:true}) RETURN count(r) AS n")[0]["n"]
R["ub_brin_coauthor_pairs_by_brin_researcher"] = {pseudonym(r["a"]): r["n"] for r in q(
    "MATCH (a:Peneliti {is_internal:true})-[r:KOLABORASI]-(b:Peneliti {is_internal:true}) "
    "WHERE a.institusi = 'BRIN' AND b.institusi <> 'BRIN' RETURN a.local_id AS a, count(r) AS n")}
R["venues"] = R["nodes_by_label"].get("Venue")
save("corpus_stats.json", R)
