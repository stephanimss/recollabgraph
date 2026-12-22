"""Topic quality (Section 3.1): diversity and NPMI coherence, BERTopic vs LDA.

    .venv/bin/python evaluation/topic_eval.py   ->  results/topic_eval.json

Diversity = unique words / all words over the top-10 keywords of every topic.
NPMI = mean pairwise normalized PMI of the top-10 keywords of each topic,
computed from document co-occurrence (title + abstract) in this corpus.
The LDA baseline uses the same number of topics (81), the same vocabulary
settings as BERTopic (stop words, 1-2 grams, min_df 5), seed 42, 30 iterations.
"""
import itertools
import math
import re

import numpy as np
from sklearn.decomposition import LatentDirichletAllocation
from sklearn.feature_extraction.text import CountVectorizer

from _common import q, q_all, save
from topik_bertopic import STOPWORDS  # same stop-word list as the topic model

pubs = q_all("MATCH (p:Publikasi) RETURN p.dedup_key AS k, p.judul AS j, p.abstrak AS a ORDER BY p.dedup_key")
texts = [(p["j"] or "") + ". " + (p["a"] or "") for p in pubs]
docs = [" " + re.sub(r"[^a-z0-9]+", " ", t.lower()) + " " for t in texts]

ID = set("yang dan di dengan untuk pada ini dari dalam adalah tersebut dapat akan oleh juga sebagai karena bahwa telah".split())
EN = set("the and of to in is for with this that are was by on as be from an which were".split())
lang = []
for d in docs:
    w = d.split()
    i, e = sum(x in ID for x in w), sum(x in EN for x in w)
    lang.append("id" if i > e else "en" if e > i else "x")
lang = np.array(lang)

_has = {}


def has(word):
    if word not in _has:
        _has[word] = np.array([" " + word + " " in d for d in docs])
    return _has[word]


def npmi(a, b):
    A, B = has(a), has(b)
    pab = (A & B).mean()
    if pab == 0:
        return -1.0
    if pab == 1:
        return 1.0
    return math.log(pab / (A.mean() * B.mean())) / -math.log(pab)


def evaluate(topic_words):
    flat = [w for t in topic_words for w in t]
    return dict(topics=len(topic_words), diversity_top10=round(len(set(flat)) / len(flat), 3),
                npmi_top10=round(float(np.mean([np.mean([npmi(a, b) for a, b in itertools.combinations(t, 2)])
                                                for t in topic_words])), 3))


rows = q("MATCH (t:Topik) RETURN t.topik_id AS id, t.kata_kunci AS kw ORDER BY t.topik_id")
bertopic = [[x.strip() for x in r["kw"].split(",")][:10] for r in rows]
R = {"bertopic": evaluate(bertopic)}

# Why BERTopic NPMI is low: keyword pairs that never co-occur, and how many are cross-language
total = never = cross = 0
cooc = []
for t in bertopic:
    for a, b in itertools.combinations(t, 2):
        A, B = has(a), has(b)
        total += 1
        if not (A & B).any():
            never += 1
            la = (lang[A] == "id").mean() if A.any() else 0.5
            lb = (lang[B] == "id").mean() if B.any() else 0.5
            cross += abs(la - lb) > 0.5
        else:
            cooc.append(npmi(a, b))
R["bertopic_keyword_pairs"] = dict(pairs=total, never_cooccur=never, never_cooccur_pct=round(never / total * 100, 1),
                                   of_which_cross_language=int(cross), cross_language_pct=round(int(cross) / never * 100, 1),
                                   mean_npmi_cooccurring_pairs=round(float(np.mean(cooc)), 3))

cv = CountVectorizer(stop_words=STOPWORDS, ngram_range=(1, 2), min_df=5)
X = cv.fit_transform(texts)
vocab = np.array(cv.get_feature_names_out())
lda = LatentDirichletAllocation(n_components=len(bertopic), random_state=42, learning_method="batch", max_iter=30).fit(X)
lda_topics = [list(vocab[np.argsort(-c)[:10]]) for c in lda.components_]
R["lda"] = evaluate(lda_topics)
R["lda"]["examples"] = [", ".join(t[:5]) for t in lda_topics[:3]]
save("topic_eval.json", R)
