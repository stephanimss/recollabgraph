"""Shared helpers for the evaluation scripts (read-only access to ArcadeDB)."""
import json
import os
import re
import sys
import unicodedata

import requests

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
sys.path.insert(0, os.path.join(ROOT, "pipeline"))
from lib.arcadedb import ARCADEDB_AUTH, URL_BACA  # noqa: E402

RESULTS = os.path.join(ROOT, "evaluation", "results")
PAGE = 5000  # ArcadeDB silently truncates results at 20,000 rows


def q(cypher):
    r = requests.post(URL_BACA, json={"language": "cypher", "command": cypher},
                      auth=ARCADEDB_AUTH, timeout=600)
    r.raise_for_status()
    return [{k: v for k, v in row.items() if not k.startswith("@")} if isinstance(row, dict) else row
            for row in r.json()["result"]]


def q_all(cypher_without_paging, expected=None):
    """Run a query page by page (ORDER BY must be part of the query)."""
    rows, skip = [], 0
    while True:
        part = q(f"{cypher_without_paging} SKIP {skip} LIMIT {PAGE}")
        rows += part
        skip += PAGE
        if len(part) < PAGE:
            break
    if expected is not None:
        assert len(rows) == expected, (len(rows), expected)
    return rows


def save(name, obj):
    os.makedirs(RESULTS, exist_ok=True)
    path = os.path.join(RESULTS, name)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(obj, f, indent=1, ensure_ascii=False)
    print(f"-> {os.path.relpath(path, ROOT)}")
    return path


_DASH = re.compile(r"[\u2010-\u2015\u2212]")
_names = None


def normalize(text):
    """NFKC + plain hyphens: LLM output often has narrow spaces and Unicode dashes."""
    return _DASH.sub("-", unicodedata.normalize("NFKC", text or ""))


_pseudo = None


def pseudonym(local_id):
    """Stable label per internal researcher (UB-01, BRIN-01, ...), not the database ID."""
    global _pseudo, _names
    if _pseudo is None:
        rows = q("MATCH (p:Peneliti {is_internal:true}) RETURN p.local_id AS id, p.nama AS nama, "
                 "p.institusi AS inst ORDER BY p.institusi, p.nama")
        count, _pseudo = {}, {}
        for r in rows:
            count[r["inst"]] = count.get(r["inst"], 0) + 1
            _pseudo[r["id"]] = f"{r['inst']}-{count[r['inst']]:02d}"
        _names = sorted(((normalize(r["nama"]), _pseudo[r["id"]]) for r in rows), key=lambda x: -len(x[0]))
    return _pseudo.get(local_id, local_id)


def anonymize(text, extra=None):
    """Replace every internal researcher's name and ID with a pseudonym (case-insensitive)."""
    pseudonym(None)
    text = normalize(text)
    for name, label in ([(normalize(k), v) for k, v in (extra or {}).items()] + _names):
        pattern = r"\s+".join(re.escape(w) for w in name.split())
        text = re.sub(pattern, label, text, flags=re.I)
    return re.sub(r"\b(?:PRSDI|PTIUB|SIUB|TIUB)\d{3}\b", lambda m: pseudonym(m.group(0)), text)
