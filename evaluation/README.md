# Evaluation

Scripts that reproduce every number reported in the ReCollabGraph paper.
All scripts read the graph through the read-only endpoint in
`scripts/lib/arcadedb.py` and write JSON to `evaluation/results/`.

Run from the repository root with ArcadeDB running:

    .venv/bin/python evaluation/corpus_stats.py
    .venv/bin/python evaluation/topic_eval.py
    .venv/bin/python evaluation/similarity_eval.py
    .venv/bin/python evaluation/brainstorm_eval.py     # server on port 8000, LLM key in .env
    .venv/bin/python evaluation/query_benchmark.py     # server on port 8000, LLM key in .env

`topic_eval.py` reuses the stop-word list of the topic model, so it needs the
pipeline dependencies (BERTopic, scikit-learn). The first three scripts are
deterministic (fixed seeds); the last two call the LLM and vary between runs.

## Where each number comes from

| Paper | Number | File | Key |
|---|---|---|---|
| Data | 6,607 publications, 96 internal researchers (PRSDI 58, PTI 12, SI 15, TI 11) | corpus_stats.json | `publications`, `researchers_per_unit` |
| Data | 14,852 nodes, 65,913 relationships | corpus_stats.json | `nodes`, `relationships` |
| Data | years 2010 to 2026 for 6,430 publications; 70 without a year | corpus_stats.json | `years` |
| Data | abstracts 52.8% Indonesian, 47.1% English | corpus_stats.json | `abstract_language` |
| Data | 3 to 361 publications per researcher (median 44) | corpus_stats.json | `publications_per_internal_researcher` |
| Topics | 81 topics, 16 to 251 publications (median 65) | corpus_stats.json, data/topik.csv | `topic_size`, `largest_topics` |
| Topics | 2 to 64 topics per researcher (median 18.5) | corpus_stats.json | `topics_per_internal_researcher` |
| Topics | ASJC mapping, mean score 0.461 (19 areas), 0.523 (45 fields) | corpus_stats.json | `asjc_mapping` |
| Topics | diversity 0.878 vs LDA 0.754; NPMI -0.131 vs 0.113 | topic_eval.json | `bertopic`, `lda` |
| Topics | 36.2% of keyword pairs never co-occur, 34% of them cross-language | topic_eval.json | `bertopic_keyword_pairs` |
| Matching | SIMILAR_FIELD threshold 0.30 gives 1,155 of 4,560 pairs (74.7th percentile) | similarity_eval.json | `similar_field_threshold_scan` |
| Matching | thresholds 0.39 (moderate, p99) and 0.57 (strong, p99.9) | similarity_eval.json | `calibration_random_publication_pairs` |
| Matching | raw cosine: random pairs median 0.71 | similarity_eval.json | `raw_max_similarity_internal_pairs` |
| Matching | AUC 0.716 raw, 0.761 centered, difference CI [0.033, 0.056] | similarity_eval.json | `auc`, `auc_ci95` |
| Matching | all 10 UB-BRIN co-author pairs run through one BRIN researcher | corpus_stats.json | `ub_brin_coauthor_pairs_by_brin_researcher` |
| Query | 18 questions (12 Indonesian, 6 English): 10 checked automatically, 8 by review | query_benchmark.json, query_manual_review.csv | `summary`, `verdict` |
| Brainstorm | 12 UB x BRIN pairs: evidence levels, cited codes, unknown codes | brainstorm_eval.json | `summary`, `pairs` |

## Notes

- Positive pairs for the AUC are internal researchers who have co-authored.
  Each pair is scored by the highest similarity between their publications,
  with joint publications removed, so the score does not see the co-authorship
  it is tested against. The AUC of the topic profile (0.858) is circular for
  the same reason and is not reported in the paper.
- The query questions use `{researcher}` instead of a name. The script fills it
  with the internal researcher who has the most internal co-authors and masks
  the name again in the log. Other researchers appear only as pseudonyms
  (UB-01, BRIN-01, ...), never by name or database ID.
- ArcadeDB silently truncates results at 20,000 rows, so publications are read
  in pages and the count is checked.
