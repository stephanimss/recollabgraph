"""Researcher matching (Sections 2.3, 2.4 and 3.2).

    .venv/bin/python evaluation/similarity_eval.py   ->  results/similarity_eval.json

1. SIMILAR_FIELD threshold scan on TF-IDF topic profiles (Equation 1).
2. Threshold calibration on 200,000 random publication pairs (mean-centered
   vectors, same procedure and seed as scripts/banding.py --kalibrasi).
3. AUC of abstract similarity, raw vs mean-centered (Equation 2): positives are
   internal pairs that have co-authored, negatives all other internal pairs;
   each pair is scored by the highest similarity between their publications,
   joint publications excluded. 95% CIs from 2,000 stratified bootstrap resamples.
"""
import collections
import itertools
import json
import math
import os

import numpy as np
from sklearn.metrics import roc_auc_score

from _common import ROOT, q, save

R = {}
rng = np.random.default_rng(42)

ids = sorted(r["id"] for r in q("MATCH (p:Peneliti {is_internal:true}) RETURN p.local_id AS id"))
assert len(ids) == 96
pairs = list(itertools.combinations(range(len(ids)), 2))
R["internal_pairs"] = len(pairs)

wrote = collections.defaultdict(set)
for r in q("MATCH (p:Peneliti {is_internal:true})-[:MENULIS]->(b:Publikasi) RETURN p.local_id AS id, b.dedup_key AS k"):
    wrote[r["id"]].add(r["k"])
coauthors = {frozenset((r["a"], r["b"])) for r in q(
    "MATCH (a:Peneliti {is_internal:true})-[:KOLABORASI]-(b:Peneliti {is_internal:true}) RETURN a.local_id AS a, b.local_id AS b")}
label = np.array([frozenset((ids[a], ids[b])) in coauthors for a, b in pairs])
R["coauthor_pairs"] = int(label.sum())

# 1. TF-IDF topic profiles
prof = collections.defaultdict(dict)
for r in q("MATCH (p:Peneliti {is_internal:true})-[r:BIDANG_KEAHLIAN]->(t:Topik) RETURN p.local_id AS id, t.topik_id AS t, r.jumlah AS n"):
    prof[r["id"]][r["t"]] = r["n"]
topics = sorted({t for d in prof.values() for t in d})
col = {t: j for j, t in enumerate(topics)}
df = collections.Counter(t for d in prof.values() for t in d)
V = np.zeros((len(ids), len(topics)))
for i, pid in enumerate(ids):
    for t, n in prof[pid].items():
        V[i, col[t]] = math.log1p(n) * math.log(len(prof) / df[t])
V /= np.linalg.norm(V, axis=1, keepdims=True)
S = V @ V.T
profile_sim = np.array([S[a, b] for a, b in pairs])
R["similar_field_threshold_scan"] = {f"{t:.2f}": int((profile_sim >= t).sum()) for t in (0.10, 0.20, 0.30, 0.40, 0.50)}
R["threshold_030_percentile"] = round(float((profile_sim < 0.30).mean() * 100), 1)
R["similar_colleagues_per_researcher_at_030"] = round(2 * R["similar_field_threshold_scan"]["0.30"] / len(ids), 1)

# 2. Calibration on random publication pairs
meta = json.load(open(os.path.join(ROOT, "data", "vektor_abstrak.json")))
E = np.load(os.path.join(ROOT, "data", "vektor_abstrak.npy")).astype(np.float64)
key = {k: i for i, k in enumerate(meta["kunci"])}
C = E - E.mean(axis=0)
Cn = C / np.linalg.norm(C, axis=1, keepdims=True)
r17 = np.random.default_rng(17)
a, b = r17.integers(0, len(Cn), 200_000), r17.integers(0, len(Cn), 200_000)
keep = a != b
s = np.sum(Cn[a[keep]] * Cn[b[keep]], axis=1)
R["calibration_random_publication_pairs"] = dict(
    pairs=int(keep.sum()), median=round(float(np.median(s)), 3),
    p99_moderate=round(float(np.percentile(s, 99)), 3), p999_strong=round(float(np.percentile(s, 99.9)), 3),
    random_matches_per_search_at_p99=round(0.01 * (len(Cn) - 1)))


# 3. AUC raw vs centered
def pair_scores(M):
    Mn = M / np.linalg.norm(M, axis=1, keepdims=True)
    out = []
    for x, y in pairs:
        A = [key[k] for k in wrote[ids[x]] - wrote[ids[y]] if k in key]
        B = [key[k] for k in wrote[ids[y]] - wrote[ids[x]] if k in key]
        out.append(float((Mn[A] @ Mn[B].T).max()) if A and B else np.nan)
    return np.array(out)


raw, cen = pair_scores(E), pair_scores(C)
ok = ~np.isnan(raw)
R["raw_max_similarity_internal_pairs"] = dict(median=round(float(np.nanmedian(raw)), 3),
                                              share_above_060=round(float((raw[ok] > 0.60).mean()), 3))
R["auc"] = dict(raw=round(roc_auc_score(label[ok], raw[ok]), 3), centered=round(roc_auc_score(label[ok], cen[ok]), 3),
                positives=int(label[ok].sum()), negatives=int((~label[ok]).sum()))
pos, neg = np.where(ok & label)[0], np.where(ok & ~label)[0]
boot = {"raw": [], "centered": [], "difference": []}
for _ in range(2000):
    ix = np.concatenate([rng.choice(pos, len(pos)), rng.choice(neg, len(neg))])
    a1, a2 = roc_auc_score(label[ix], raw[ix]), roc_auc_score(label[ix], cen[ix])
    boot["raw"].append(a1)
    boot["centered"].append(a2)
    boot["difference"].append(a2 - a1)
R["auc_ci95"] = {k: [round(float(np.percentile(v, 2.5)), 3), round(float(np.percentile(v, 97.5)), 3)] for k, v in boot.items()}
# Topic-profile AUC is circular (joint publications count in both profiles); reported only for transparency.
R["auc_topic_profile_circular_not_reported"] = round(roc_auc_score(label, profile_sim), 3)
save("similarity_eval.json", R)
