"""Uji logika inti tanpa jaringan. Jalankan: python -m pytest tests/ -v"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from sre_harvester.models import Author, Publication          # noqa: E402
from sre_harvester.normalize import clean_doi, dedup, merge_two  # noqa: E402
from sre_harvester.sources.openalex import reconstruct_abstract  # noqa: E402
from sre_harvester.sources.crossref import strip_jats           # noqa: E402


def test_reconstruct_abstract():
    inverted = {"Deep": [0], "learning": [1], "for": [2], "education": [3]}
    assert reconstruct_abstract(inverted) == "Deep learning for education"
    assert reconstruct_abstract(None) is None
    assert reconstruct_abstract({}) is None


def test_strip_jats():
    raw = "<jats:p>Abstract: Penelitian ini membahas <jats:italic>graph</jats:italic>.</jats:p>"
    out = strip_jats(raw)
    assert "jats" not in out
    assert out.startswith("Penelitian ini")


def test_clean_doi():
    assert clean_doi("https://doi.org/10.1234/ABC.567") == "10.1234/abc.567"
    assert clean_doi("DOI: 10.1000/xyz123.") == "10.1000/xyz123"
    assert clean_doi("bukan doi") is None
    assert clean_doi(None) is None


def test_dedup_by_doi_and_longer_abstract_wins():
    """Kasus nyata: SINTA memberi judul+DOI tanpa abstrak,
    OpenAlex memberi abstrak penuh. Keduanya harus menyatu."""
    from_sinta = Publication(
        doi="10.1234/abc", title="Belajar Daring di Masa Pandemi",
        year=2021, quartile="Q2", sources=["sinta:garuda"],
    )
    from_openalex = Publication(
        doi="https://doi.org/10.1234/ABC", title="Belajar Daring di Masa Pandemi",
        abstract="A" * 400, abstract_source="openalex",
        year=2021, venue="Jurnal Pendidikan", cited_by_count=12,
        sources=["openalex"],
    )
    merged = dedup([from_sinta, from_openalex])
    assert len(merged) == 1
    p = merged[0]
    assert len(p.abstract) == 400            # abstrak panjang menang
    assert p.abstract_source == "openalex"
    assert p.quartile == "Q2"                # data khas SINTA tidak hilang
    assert p.venue == "Jurnal Pendidikan"
    assert set(p.sources) == {"sinta:garuda", "openalex"}


def test_dedup_by_title_when_no_doi():
    a = Publication(title="Sistem Informasi Akademik Berbasis Web", year=2020)
    b = Publication(title="Sistem  Informasi Akademik  Berbasis Web", year=2020,
                    abstract="B" * 300)
    merged = dedup([a, b])
    assert len(merged) == 1
    assert merged[0].abstract is not None


def test_dedup_does_not_merge_different_papers():
    a = Publication(title="Deteksi Banjir dengan Citra Satelit", year=2020)
    b = Publication(title="Deteksi Kebakaran dengan Sensor IoT", year=2020)
    assert len(dedup([a, b])) == 2


def test_short_abstract_marked_truncated():
    p = Publication(title="X", abstract="Terlalu pendek")
    merged = dedup([p])[0]
    assert merged.abstract is None
    assert merged.abstract_truncated is True


def test_needs_abstract():
    assert Publication(title="X").needs_abstract()
    assert Publication(title="X", abstract="pendek").needs_abstract(120)
    assert not Publication(title="X", abstract="A" * 200).needs_abstract(120)


def test_merge_keeps_longest_author_list():
    a = Publication(title="X", authors=[Author(name="Budi")])
    b = Publication(title="X", authors=[Author(name="Budi"), Author(name="Siti")])
    m = merge_two(a, b)
    assert len(m.authors) == 2


def test_dedup_key_stability():
    p1 = Publication(title="Judul", doi="10.1/x")
    p2 = Publication(title="Judul Berbeda", doi="10.1/x")
    assert p1.dedup_key() == p2.dedup_key()


# ---------------------------------------------------------------- importer
from sre_harvester.importer import clean_name, extract_ids  # noqa: E402


def test_clean_name_keeps_initials():
    """Inisial bukan gelar - kasus nyata 'M. Teduh Uliniansyah'."""
    assert clean_name("M. Teduh Uliniansyah") == "M. Teduh Uliniansyah"
    assert clean_name("M. Yudhi Rezaldi") == "M. Yudhi Rezaldi"


def test_clean_name_strips_degrees():
    assert clean_name("Ir. Budi Santoso, S.ST., M.TI.") == "Budi Santoso"
    assert clean_name("Prof. Dr. Ir. Budi Santoso, M.Sc., Ph.D.") == "Budi Santoso"
    assert clean_name("Dr. Budi Contoh, S.Kom., M.Kom.") == "Budi Contoh"
    assert clean_name("Ambar Yoganingrum") == "Ambar Yoganingrum"


def test_extract_sinta_url_variants():
    """Semua bentuk URL SINTA harus menghasilkan ID yang sama."""
    for url in [
        "https://sinta.kemdiktisaintek.go.id/authors/profile/6000001",
        "https://sinta.kemdiktisaintek.go.id/authors/profile/6000001/?view=goog",
        "https://sinta.kemdiktisaintek.go.id/authors/scopusanalysis/6000001",
    ]:
        ids, _ = extract_ids(url)
        assert ids["sinta_id"] == "6000001", url


def test_extract_scholar_domain_variants():
    for url in [
        "https://scholar.google.com/citations?user=AbCdEfGhIjKl&hl=id",
        "https://scholar.google.co.id/citations?user=AbCdEfGhIjKl&hl=",
        "https://scholar.google.com.vn/citations?user=AbCdEfGhIjKl",
    ]:
        ids, _ = extract_ids(url)
        assert ids["scholar_id"] == "AbCdEfGhIjKl", url


def test_extract_handles_swapped_columns():
    """Kolom Scopus berisi URL Scholar - harus dipindah, bukan dibuang."""
    ids, notes = extract_ids(
        "https://scholar.google.com/citations?user=KyBrZEYAAAAJ&hl=id",  # kolom Scopus
        "",
        "https://sinta.kemdiktisaintek.go.id/authors/profile/123456",
    )
    assert ids["scholar_id"] == "KyBrZEYAAAAJ"
    assert ids["scopus_author_id"] is None
    assert any("dipindahkan" in n for n in notes)


def test_extract_flags_name_search_url():
    ids, notes = extract_ids(
        "https://www.scopus.com/results/authorNamesList.uri?name=name&st1=Grahi"
    )
    assert ids["scopus_author_id"] is None
    assert any("pencarian nama" in n for n in notes)


def test_extract_scopus_authorid():
    ids, _ = extract_ids("https://www.scopus.com/authid/detail.uri?authorId=57000000002")
    assert ids["scopus_author_id"] == "57000000002"

# ---------------------------------------------------------------- linkinput
from sre_harvester.linkinput import parse_links  # noqa: E402


def test_parse_single_line_with_name():
    txt = ("Budi Santoso | https://www.scopus.com/authid/detail.uri?authorId=123456 "
           "https://scholar.google.com/citations?user=AbCdEfGhIjKl")
    res = parse_links(txt)
    assert len(res) == 1
    assert res[0].full_name == "Budi Santoso"
    assert res[0].ids["scopus_author_id"] == "123456"
    assert res[0].ids["scholar_id"] == "AbCdEfGhIjKl"


def test_parse_multiline_block():
    txt = """Siti Contoh
https://www.scopus.com/authid/detail.uri?authorId=57000000001
https://scholar.google.com/citations?user=XyZaBcDeFgHi

Ambar Yoganingrum
https://sinta.kemdiktisaintek.go.id/authors/profile/6197564
"""
    res = parse_links(txt)
    assert len(res) == 2
    assert res[0].ids["scopus_author_id"] == "57000000001"
    assert res[1].ids["sinta_id"] == "6197564"


def test_parse_block_without_name_flagged():
    txt = "https://sinta.kemdiktisaintek.go.id/authors/profile/6018051"
    res = parse_links(txt, prefix="X")
    assert len(res) == 1
    assert res[0].ids["sinta_id"] == "6018051"
    assert any("nama tidak ada" in n for n in res[0].notes)


def test_parse_strips_leading_number():
    txt = "1. Dr. Budi Contoh, S.Kom., M.Kom. | https://www.scopus.com/authid/detail.uri?authorId=57000000003"
    res = parse_links(txt)
    assert res[0].full_name == "Budi Contoh"

# ---------------------------------------------------------------- coverage
from sre_harvester.store import Store as _Store  # noqa: E402
from sre_harvester.coverage import check_coverage  # noqa: E402
import tempfile, os as _os  # noqa: E402


def test_coverage_flags_truncated():
    fd, path = tempfile.mkstemp(suffix=".sqlite"); _os.close(fd); _os.remove(path)
    s = _Store(path)
    s.save_researcher("R1", {"local_id":"R1","full_name":"X",
                             "metrics":{"openalex":{"works_count":100}}})
    for i in range(40):
        pub = Publication(title=f"t{i}", doi=f"10.1/r1-{i}", sources=["openalex"])
        d = pub.model_dump(); d["dedup_key"]=pub.dedup_key(); s.save_publication("R1", d)
    f = check_coverage(s, tolerance=0.15)[0]
    assert f["status"] == "kurang"
    assert f["collected"] == 40
    s.close(); _os.remove(path)


def test_coverage_ok_when_complete():
    fd, path = tempfile.mkstemp(suffix=".sqlite"); _os.close(fd); _os.remove(path)
    s = _Store(path)
    s.save_researcher("R2", {"local_id":"R2","full_name":"Y",
                             "metrics":{"openalex":{"works_count":10}}})
    for i in range(10):
        pub = Publication(title=f"t{i}", doi=f"10.1/r2-{i}", sources=["openalex"])
        d = pub.model_dump(); d["dedup_key"]=pub.dedup_key(); s.save_publication("R2", d)
    f = check_coverage(s, tolerance=0.15)[0]
    assert f["status"] == "ok"
    s.close(); _os.remove(path)


def test_metric_change_detection():
    fd, path = tempfile.mkstemp(suffix=".sqlite"); _os.close(fd); _os.remove(path)
    s = _Store(path)
    assert s.record_metrics("R", "scopus", {"h_index": 5}) == []      # pertama
    ch = s.record_metrics("R", "scopus", {"h_index": 6})              # naik
    assert len(ch) == 1 and ch[0]["delta"] == 1
    assert s.record_metrics("R", "scopus", {"h_index": 6}) == []      # tetap
    s.close(); _os.remove(path)



if __name__ == "__main__":
    import traceback
    passed = failed = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print(f"  PASS  {name}")
                passed += 1
            except Exception:
                print(f"  FAIL  {name}")
                traceback.print_exc()
                failed += 1
    print(f"\n{passed} lulus, {failed} gagal")
    sys.exit(1 if failed else 0)
