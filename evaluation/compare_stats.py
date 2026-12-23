"""ReCollabGraph-Compare numbers: evidence levels across UB x BRIN pairs, the
Figure 4 pair, the "machine learning" title search, and small shares.

Uses scripts/banding.py, the same code as the interface, and data/vektor_abstrak.npy.
Output: evaluation/results/compare_stats.json (researchers as pseudonyms only)
"""
from itertools import product

from _common import pseudonym, q, save

from banding import banding  # noqa: E402  (scripts/, added to sys.path by _common)
from ekspor_visual import VIEW  # noqa: E402

R = {}
pseudonym(None)
rows = q("MATCH (p:Peneliti {is_internal:true}) OPTIONAL MATCH (p)-[:BIDANG_KEAHLIAN]->(t:Topik) "
         "RETURN p.local_id AS id, p.institusi AS inst, collect(t.topik_id) AS topik")
topics = {r["id"]: set(r["topik"]) for r in rows}
ub = sorted(r["id"] for r in rows if r["inst"] == "UB")
brin = sorted(r["id"] for r in rows if r["inst"] == "BRIN")

# UB x BRIN pairs that share no topic at all: which evidence level does Compare give?
no_shared = [(a, b) for a, b in product(ub, brin) if not topics[a] & topics[b]]
levels, only_bridge = {}, 0
for a, b in no_shared:
    s = banding([a, b])["pasangan"][0]
    levels[s["tingkat"]] = levels.get(s["tingkat"], 0) + 1
    if s["tingkat"] == "bridge" and s["perantara"] and not s["rekan_bersama"] and not s["jalur"] \
            and not (s["publikasi_mirip_terbaik"] or 0) >= 0.39:
        only_bridge += 1
R["ub_brin_pairs"] = {"pairs": len(ub) * len(brin), "without_shared_topic": len(no_shared),
                      "levels_without_shared_topic": levels,
                      "bridge_only_through_bridging_researcher": only_bridge}

# Figure 4: the cross-institution pair shown in the paper
lookup = {pseudonym(i): i for i in topics}
fig = banding([lookup["UB-10"], lookup["BRIN-39"]])
pair = fig["pasangan"][0]
R["figure_4_pair"] = {"researchers": ["UB-10", "BRIN-39"], "level": pair["tingkat"],
                      "joint_publications": pair["publikasi_bersama"],
                      "shared_topics": len(fig["topik_bersama"]),
                      "similar_publication_pairs": len(fig["publikasi_mirip"]),
                      "shared_categories": len(fig["kategori_bersama"]),
                      "best_similarity": pair["publikasi_mirip_terbaik"]}

# "machine learning": not a topic label, but present in publication titles
R["machine_learning_search"] = {
    "topic_labels": q("MATCH (t:Topik) WHERE toLower(t.nama) CONTAINS 'machine learning' "
                      "RETURN count(t) AS n")[0]["n"],
    "titles": q("MATCH (p:Publikasi) WHERE toLower(p.judul) CONTAINS 'machine learning' "
                "RETURN count(p) AS n")[0]["n"],
    "internal_researchers_by_title": q(
        "MATCH (r:Peneliti {is_internal:true})-[:MENULIS]->(p:Publikasi) "
        "WHERE toLower(p.judul) CONTAINS 'machine learning' RETURN count(DISTINCT r) AS n")[0]["n"]}

# Shares quoted in the text
n_int = len(topics)
coauth = q("MATCH (a:Peneliti {is_internal:true})-[k:KOLABORASI]-(b:Peneliti {is_internal:true}) "
           "WHERE a.local_id < b.local_id RETURN count(k) AS n")[0]["n"]
R["internal_coauthor_pairs"] = {"pairs": coauth, "internal_pairs": n_int * (n_int - 1) // 2,
                                "pct": round(100 * coauth / (n_int * (n_int - 1) // 2), 1)}
R["saved_queries"] = len(VIEW)

save("compare_stats.json", R)
for k, v in R.items():
    print(k, v)
