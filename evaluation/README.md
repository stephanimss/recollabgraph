# Evaluation

Scripts and records behind every number reported in the ReCollabGraph paper.
Most numbers are recomputed by the scripts below; the rest come from
development tests and are listed under "Numbers from the development history".
All scripts read the graph through the read-only endpoint in
`scripts/lib/arcadedb.py` and write JSON to `evaluation/results/`.

Run from the repository root with ArcadeDB running:

    .venv/bin/python evaluation/corpus_stats.py
    .venv/bin/python evaluation/topic_eval.py
    .venv/bin/python evaluation/similarity_eval.py
    .venv/bin/python evaluation/detail_stats.py        # after similarity_eval.py
    .venv/bin/python evaluation/compare_stats.py       # about 2 minutes
    .venv/bin/python evaluation/brainstorm_eval.py     # server on port 8000, LLM key in .env
    .venv/bin/python evaluation/query_benchmark.py     # server on port 8000, LLM key in .env

`topic_eval.py` reuses the stop-word list of the topic model, so it needs the
pipeline dependencies (BERTopic, scikit-learn). The first three scripts are
deterministic (fixed seeds); the last two call the LLM and vary between runs.
`detail_stats.py` reads `similarity_eval.json`, imports the interface view and
the Query prompt from `scripts/`, and counts prompt tokens with `tiktoken`.
`compare_stats.py` runs `scripts/banding.py`, the code behind
ReCollabGraph-Compare, and needs `data/vektor_abstrak.npy`.

## Where each number comes from

| Paper | Number | File | Key |
|---|---|---|---|
| Data | 6,607 publications, 96 internal researchers (PRSDI 58, PTI 12, SI 15, TI 11) | corpus_stats.json | `publications`, `researchers_per_unit` |
| Data | 14,852 nodes, 65,913 relationships | corpus_stats.json | `nodes`, `relationships` |
| Data | years 2010 to 2026 for 6,430 publications; 70 without a year | corpus_stats.json | `years` |
| Data | abstracts 52.8% Indonesian, 47.1% English | corpus_stats.json | `abstract_language` |
| Data | 3 to 361 publications per researcher (median 44) | corpus_stats.json | `publications_per_internal_researcher` |
| Data | 2,107 (31.9%) with a DOI; 6,430 (97.3%) from 2010 to 2026 | detail_stats.json | `doi_share`, `years_2010_2026_share` |
| Data | 3,451 external researchers | detail_stats.json | `external_researchers` |
| Data | venue names stored as citation strings | detail_stats.json | `venue_citation_strings` |
| Data | largest author list and the pairs it would create | detail_stats.json | `largest_author_list` |
| Topics | median abstract of 200 words, 19,051 chunks of 90 words | detail_stats.json | `abstract_chunks` |
| Topics | mean publication-to-topic similarity 0.692 | corpus_stats.json | `topic_mean_similarity` |
| Topics | Table 2: four largest topics with ASJC area and score | detail_stats.json | `largest_topics_asjc` |
| Topics | 23 topics (28.4%) corrected manually, 7 below 0.30 | detail_stats.json | `asjc_manual_corrections` |
| Topics | 81 topics, 16 to 251 publications (median 65) | corpus_stats.json, data/topik.csv | `topic_size`, `largest_topics` |
| Topics | 2 to 64 topics per researcher (median 18.5) | corpus_stats.json | `topics_per_internal_researcher` |
| Topics | ASJC mapping, mean score 0.461 (19 areas), 0.523 (45 fields) | corpus_stats.json | `asjc_mapping` |
| Topics | diversity 0.878 vs LDA 0.754; NPMI -0.131 vs 0.113 | topic_eval.json | `bertopic`, `lda` |
| Topics | 36.2% of keyword pairs never co-occur, 34% of them cross-language | topic_eval.json | `bertopic_keyword_pairs` |
| Matching | SIMILAR_FIELD threshold 0.30 gives 1,155 of 4,560 pairs (74.7th percentile) | similarity_eval.json | `similar_field_threshold_scan` |
| Matching | thresholds 0.39 (moderate, p99) and 0.57 (strong, p99.9) | similarity_eval.json | `calibration_random_publication_pairs` |
| Matching | raw cosine: random pairs median 0.71 | similarity_eval.json | `raw_max_similarity_internal_pairs` |
| Matching | AUC 0.716 raw, 0.761 centered, difference CI [0.033, 0.056] | similarity_eval.json | `auc`, `auc_ci95` |
| Matching | difference 0.045; SIMILAR_FIELD covers 25.3% of internal pairs | detail_stats.json | `auc_difference`, `similar_field_share` |
| Interface | Figure 3: 200 nodes (96, 80, 18, 4, 2) and 2,324 relationships | detail_stats.json | `initial_view` |
| Query | size of the Query prompt in tokens | detail_stats.json | `query_prompt_tokens` |
| Matching | all 10 UB-BRIN co-author pairs run through one BRIN researcher | corpus_stats.json | `ub_brin_coauthor_pairs_by_brin_researcher` |
| Matching | 638 internal pairs (14.0%) have co-authored | compare_stats.json | `internal_coauthor_pairs` |
| Compare | Figure 4: direct level, 9 shared topics, 5 similar publication pairs, 4 shared categories, best similarity 0.57 | compare_stats.json | `figure_4_pair` |
| Limitations | all 101 UB-BRIN pairs without a shared topic get "Via a bridge", 54 only through a bridging researcher | compare_stats.json | `ub_brin_pairs` |
| Query | "machine learning" is no topic label; a title search finds 35 internal researchers | compare_stats.json | `machine_learning_search` |
| Query | 26 saved queries run by the automatic checker | compare_stats.json | `saved_queries` |
| Query | 18 questions (12 Indonesian, 6 English): 10 checked automatically, 8 by review | query_benchmark.json, query_manual_review.csv | `summary`, `verdict` |
| Query | Table 3 rows Benchmark, Paraphrase, Negative, Cross-institution | query_dev_tests.csv | `test`, `verdict` |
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

## Numbers from the development history

The paper also reports a few numbers measured while the graph was being built.
They describe decisions, not results, and cannot be recomputed from the current
graph because the earlier data or settings no longer exist.

| Paper | Number | Why it cannot be rerun |
|---|---|---|
| Topics | two unseeded fits gave 103 and 105 topics | seed fixed at 42 since then |
| Topics | minimum topic size 30 gave 31 topics (about 214 publications each); size 10 gave 127 topics | calibration runs on the corpus before duplicates were merged |
| Data | 67 duplicate researcher nodes and 42 duplicate publications merged | the merge removed the duplicates |
| Data | 4 of a sample of 60 DOIs point to another work (about 7%) | manual Crossref check of a sample |
| Data | a filter on the share of internal co-authors (median 51.9%) missed merged profiles; one profile at 36.6% | measured before the affected profiles were corrected |
| Matching | 74.2% of internal pairs linked under an earlier rule (two shared topics) | rule replaced by topic-profile similarity |
| Compare | with raw shared-topic counts, one researcher with 64 topics was the top bridge in 57 of 200 random pairs | scoring rule replaced by the normalized overlap |
| Topics | 21% of the Louvain communities fall within one subject area | computed in Gephi, whose Louvain run is not seeded |
| Data | Table 4: 955 to 97 and 110 to 13 publications on two profiles; 858 and 97 publications moved | measured before the profiles were corrected |
| Query | Table 3: benchmark 10 correct and 2 partial, paraphrases 2/2, negative questions 3/3 without hallucination, cross-institution questions 2 of 7 (query_dev_tests.csv) | manual tests in September 2026 with an earlier prompt; the Regression row is the rerunnable version |

