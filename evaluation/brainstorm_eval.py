"""ReCollabGraph-Compare and -Brainstorm on 12 random UB x BRIN pairs (Section 3.4).

    .venv/bin/python evaluation/brainstorm_eval.py      # server must be running
        ->  results/brainstorm_eval.json

For each pair: Compare (/api/banding) gives the evidence level; Brainstorm
(/api/brainstorm, mode "compare", abstracts on) is asked for three
collaboration ideas. Every evidence code the answer cites is checked against
the evidence it was given; unknown codes and answers without any code are
counted. The server reads codes inside [ ], ( ) and 【 】; "codes_any_format"
also counts codes written outside brackets. Researchers appear in the log as
pseudonyms (UB-01, BRIN-01, ...). The LLM runs at temperature 0.4, so answers and citation counts vary
between runs. --rescore recomputes the summary from an existing log.
"""
import collections
import json
import os
import random
import re
import statistics
import sys
import time
import urllib.error
import urllib.request

from _common import anonymize, normalize, pseudonym, save

BASE = os.environ.get("SRE_URL", "http://127.0.0.1:8000")
PROMPT = "Suggest 3 collaboration ideas"


def get(path):
    with urllib.request.urlopen(BASE + path, timeout=120) as r:
        return json.load(r)


def post(path, body):
    req = urllib.request.Request(BASE + path, data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=240) as r:
            return r.status, json.load(r)
    except urllib.error.HTTPError as e:
        return e.code, json.load(e)


people = get("/api/peneliti")
names = {p["id"]: p["nama"] for p in people}
ub = sorted(p["id"] for p in people if p["institusi"] == "UB")
brin = sorted(p["id"] for p in people if p["institusi"] == "BRIN")
rng = random.Random(7)
pairs = set()
while len(pairs) < 12:
    pairs.add((rng.choice(ub), rng.choice(brin)))


CODE = re.compile(r"\b([PRT])(\d{1,2})\b")


def mask(text):
    return anonymize(text)


def any_format(answer):
    return sorted({h + n for h, n in CODE.findall(normalize(answer))})


def summarize(log):
    cited = [x["codes_cited"] for x in log]
    tokens = [x["input_tokens"] for x in log if x["input_tokens"]]
    seconds = [x["seconds"] for x in log if x["seconds"]]
    for x in log:
        x["codes_any_format"] = any_format(x["answer"])
    return dict(pairs=len(log), levels=dict(collections.Counter(x["level"] for x in log)),
                codes_cited_total=sum(cited), codes_cited_median=statistics.median(cited),
                unknown_codes=sum(len(x["unknown_codes"]) for x in log),
                answers_citing_a_publication=sum(x["publication_codes"] > 0 for x in log),
                answers_flagged_no_citation=sum(x["no_citation"] for x in log),
                answers_without_any_code=sum(not x["codes_any_format"] for x in log),
                input_tokens_range=[min(tokens), max(tokens)] if tokens else None,
                seconds_range=[min(seconds), max(seconds)] if seconds else None)


if "--rescore" in sys.argv:
    old = json.load(open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "results", "brainstorm_eval.json")))
    for x in old["pairs"]:
        x["answer"] = mask(x["answer"])
        x["pair"] = [pseudonym(i) for i in x["pair"]]
    old["summary"] = summarize(old["pairs"])
    save("brainstorm_eval.json", old)
    sys.exit()


log = []
for a, b in sorted(pairs):
    status, d = post("/api/banding", {"ids": [a, b]})
    assert status == 200, d
    level = d["bukti"]["tingkat"]
    body = {"mode": "compare", "bukti": d["bukti"], "pesan": PROMPT, "abstrak": True}
    for _ in range(3):
        status, h = post("/api/brainstorm", body)
        if status != 429:
            break
        time.sleep(40)
    assert status == 200, h
    codes = [c["kode"] for c in h.get("rujukan") or []]
    warnings = h.get("peringatan") or []
    unknown = [c for w in warnings if w.startswith("Unknown") for c in re.findall(r"\b[RTP]\d+\b", w)]
    log.append(dict(pair=[pseudonym(a), pseudonym(b)], level=level, codes_cited=len(codes),
                    publication_codes=sum(c.startswith("P") for c in codes),
                    code_types=dict(collections.Counter(c[0] for c in codes)), unknown_codes=unknown,
                    no_citation=any("cites no evidence" in w for w in warnings),
                    input_tokens=h.get("perkiraan_token_masukan"), abstract_chars=h.get("abstrak_huruf"),
                    seconds=h.get("detik"), answer=mask(h.get("jawaban", ""))))
    x = log[-1]
    print(f"{pseudonym(a)} x {pseudonym(b)}: {level:<11} codes={x['codes_cited']:<3} P={x['publication_codes']:<2} unknown={len(unknown)}")
    time.sleep(30)  # free Groq tier: 8,000 tokens per minute

summary = summarize(log)
save("brainstorm_eval.json", dict(summary=summary, model_temperature=0.4, prompt=PROMPT, pairs=log))
