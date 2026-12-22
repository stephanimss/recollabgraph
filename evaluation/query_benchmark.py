"""ReCollabGraph-Query benchmark (Section 3.3): 18 questions, 12 Indonesian and 6 English.

    .venv/bin/python evaluation/query_benchmark.py      # server must be running
        ->  results/query_benchmark.json

Each question goes through /api/tanya exactly as the page sends it. Questions
with a checkable answer are compared with a ground-truth Cypher query
("check" column); the rest are logged for manual review. {researcher} is filled
with the internal researcher who has the most internal co-authors, so the
question set contains no personal names. In the log that researcher appears as
{researcher} and every other internal researcher as a pseudonym (UB-01, ...). Questions marked
"manual" were judged by reading the answer against the graph; the judgments
are in query_manual_review.csv. --rescore recomputes verdicts from the log.
The LLM runs at a nonzero temperature, so the generated Cypher can differ
between runs.
"""
import csv
import json
import os
import sys
import time
import urllib.error
import urllib.request

from _common import anonymize, normalize, q, save

BASE = os.environ.get("SRE_URL", "http://127.0.0.1:8000")
HERE = os.path.dirname(os.path.abspath(__file__))

who = q("MATCH (a:Peneliti {is_internal:true})-[:KOLABORASI]-(b:Peneliti {is_internal:true}) "
        "RETURN a.nama AS nama, count(DISTINCT b) AS n ORDER BY n DESC, nama LIMIT 1")[0]["nama"]
name_lc = who.lower().replace("'", "\\'")

TRUTH = {
    "publications_of_researcher": f"MATCH (p:Peneliti)-[:MENULIS]->(b:Publikasi) WHERE toLower(p.nama) = '{name_lc}' RETURN count(DISTINCT b) AS v",
    "researchers_in_pti": "MATCH (:UnitKerja {kode:'PTI'})-[:MEMILIKI]->(p:Peneliti) RETURN count(p) AS v",
    "internal_researchers": "MATCH (p:Peneliti {is_internal:true}) RETURN count(p) AS v",
    "most_cited": "MATCH (b:Publikasi) WHERE b.sitasi IS NOT NULL RETURN b.judul AS v ORDER BY b.sitasi DESC LIMIT 1",
    "top_coauthor": f"MATCH (p:Peneliti)-[r:KOLABORASI]-(c:Peneliti) WHERE toLower(p.nama) = '{name_lc}' RETURN c.nama AS v ORDER BY r.jumlah DESC LIMIT 1",
    "no_collaboration": "MATCH (p:Peneliti {is_internal:true}) WHERE NOT (p)-[:KOLABORASI]-() RETURN count(p) AS v",
}


def ask(question):
    req = urllib.request.Request(BASE + "/api/tanya", data=json.dumps({"pertanyaan": question}).encode(),
                                 headers={"Content-Type": "application/json"})
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=240) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            body = json.load(e)
            if "429" in json.dumps(body) or "quota" in json.dumps(body).lower() or "kuota" in json.dumps(body).lower():
                time.sleep(60)
                continue
            return {"error": body.get("error"), "status": "error", "baris": 0, "kalimat": ""}
    return {"error": "quota", "status": "error", "baris": 0, "kalimat": ""}


def mask(text):
    return anonymize(text, extra={who: "{researcher}"})


def verdict(check, sentence, rows, truth):
    if check == "manual" or truth is None:
        return "manual"
    if check == "no_collaboration":
        return "correct" if str(truth) == "0" and rows == 0 else "check"
    return "correct" if mask(str(truth)).lower()[:40] in mask(sentence).lower() else "check"


if "--rescore" in sys.argv:
    path = os.path.join(HERE, "results", "query_benchmark.json")
    old = json.load(open(path, encoding="utf-8"))
    checks = {int(r["no"]): r["check"] for r in csv.DictReader(open(os.path.join(HERE, "query_questions.csv"), encoding="utf-8"))}
    for x in old["questions"]:
        for k in ("cypher", "answer", "ground_truth"):
            x[k] = mask(x[k]) if x[k] is not None else None
        x["verdict"] = verdict(checks[x["no"]], x["answer"], x["rows"], x["ground_truth"])
    old["summary"] = {v: sum(x["verdict"] == v for x in old["questions"]) for v in ("correct", "check", "manual")}
    save("query_benchmark.json", old)
    sys.exit()


log = []
with open(os.path.join(HERE, "query_questions.csv"), encoding="utf-8") as f:
    for row in csv.DictReader(f):
        question = row["question"].replace("{researcher}", who)
        t0 = time.time()
        a = ask(question)
        truth = q(TRUTH[row["check"]])[0]["v"] if row["check"] in TRUTH else None
        log.append(dict(no=int(row["no"]), language=row["language"], question=row["question"],
                        status=a.get("status"), rows=a.get("baris"), via_title=a.get("lewat_judul", False),
                        attempts=len(a.get("riwayat") or []) or 1, cypher=mask(a.get("cypher")),
                        answer=mask(a.get("kalimat")), error=a.get("error"),
                        ground_truth=mask(str(truth)) if truth is not None else None,
                        verdict=verdict(row["check"], a.get("kalimat", ""), a.get("baris", 0), truth), seconds=round(time.time() - t0, 1)))
        print(f"{row['no']:>2} {log[-1]['status']:<8} rows={log[-1]['rows']!s:<4} {log[-1]['verdict']}")
        time.sleep(20)  # free Groq tier: 8,000 tokens per minute

summary = {v: sum(x["verdict"] == v for x in log) for v in ("correct", "check", "manual")}
save("query_benchmark.json", dict(summary=summary, questions=log))
