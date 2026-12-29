"""Antarmuka baris perintah SRE Harvester."""
from __future__ import annotations

import logging
from pathlib import Path

import typer
from rich.console import Console
from rich.logging import RichHandler
from rich.table import Table

from .config import Config
from .export import (export_csv, export_json, export_missing_report,
                     export_neo4j)
from .pipeline import Pipeline, load_researchers
from .store import Store

app = typer.Typer(add_completion=False, help="Pengumpul data peneliti untuk SRE")
console = Console()


def setup_logging(verbose: bool = False) -> None:
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.INFO,
        format="%(message)s",
        datefmt="[%X]",
        handlers=[RichHandler(console=console, rich_tracebacks=True,
                              show_path=False, markup=True)],
    )
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)


# ----------------------------------------------------------------------
@app.command()
def harvest(
    only: str = typer.Option(None, help="Ambil hanya local_id tertentu (pisahkan koma)"),
    sources: str = typer.Option(None, help="Batasi sumber, mis. sinta,openalex"),
    resume: bool = typer.Option(False, help="Lewati pekerjaan yang sudah berstatus done"),
    skip_enrich: bool = typer.Option(False, help="Jangan lengkapi abstrak sekarang"),
    verbose: bool = typer.Option(False, "-v", help="Log detail"),
):
    """Kumpulkan profil & publikasi dari semua sumber aktif."""
    setup_logging(verbose)
    cfg = Config.load()
    pipe = Pipeline(cfg)
    try:
        pipe.harvest(
            only=only,
            sources=[s.strip() for s in sources.split(",")] if sources else None,
            resume=resume,
            skip_enrich=skip_enrich,
        )
    finally:
        pipe.close()


# ----------------------------------------------------------------------
@app.command()
def enrich(verbose: bool = typer.Option(False, "-v")):
    """Lengkapi abstrak & metadata yang masih kosong (tanpa menarik ulang publikasi)."""
    setup_logging(verbose)
    cfg = Config.load()
    pipe = Pipeline(cfg)
    try:
        pipe.enrich_only()
    finally:
        pipe.close()


# ----------------------------------------------------------------------
@app.command("import-excel")
def import_excel_cmd(
    file: str = typer.Option(..., "--file", "-f", help="Path file .xlsx daftar peneliti"),
    out: str = typer.Option(None, help="Tujuan CSV (default: data/researchers.csv)"),
    prefix: str = typer.Option(
        None,
        help="Awalan ID per sheet, mis. 'Sheet1=PRSDI,PTI UB=UB'",
    ),
    institution: str = typer.Option(
        None,
        help="Institusi per sheet, mis. 'Sheet1=BRIN PRSDI,PTI UB=Universitas Brawijaya'",
    ),
):
    """Ubah Excel berisi link Scopus/Scholar/SINTA menjadi data/researchers.csv."""
    setup_logging()
    from .importer import import_excel

    cfg = Config.load()
    out_csv = Path(out) if out else cfg.path("paths.researchers_csv")
    report = out_csv.parent / "import_report.csv"

    def parse_map(raw: str | None) -> dict[str, str]:
        if not raw:
            return {}
        result = {}
        for pair in raw.split(","):
            if "=" in pair:
                k, v = pair.split("=", 1)
                result[k.strip()] = v.strip()
        return result

    stats = import_excel(
        Path(file), out_csv, report,
        sheet_prefix=parse_map(prefix),
        institution_map=parse_map(institution),
    )

    t = Table(title="Hasil Impor")
    t.add_column("Item")
    t.add_column("Jumlah", justify="right")
    total = stats["total"]
    for key, label in [("total", "Peneliti terbaca"), ("scopus", "Punya ID Scopus"),
                       ("scholar", "Punya ID Scholar"), ("sinta", "Punya ID SINTA"),
                       ("orcid", "Punya ORCID"), ("tanpa_id", "Tanpa ID sama sekali"),
                       ("bermasalah", "Baris perlu diperiksa")]:
        val = stats[key]
        pct = f" ({val/total*100:.0f}%)" if total and key not in ("total", "bermasalah") else ""
        t.add_row(label, f"{val}{pct}")
    console.print(t)
    console.print(f"[green]tersimpan[/] {stats['out_csv']}")
    console.print(f"[green]laporan  [/] {stats['report_csv']}")
    if stats["bermasalah"]:
        console.print(
            "[yellow]Buka laporan itu[/] - berisi baris dengan link salah kolom, "
            "URL tanpa ID, atau ID kembar. Perbaiki di Excel lalu impor ulang."
        )


# ----------------------------------------------------------------------
@app.command()
def validate(
    online: bool = typer.Option(False, help="Uji beberapa ID ke server (butuh koneksi)"),
    sample: int = typer.Option(5, help="Berapa peneliti diuji bila --online"),
):
    """Periksa researchers.csv sebelum harvest: ID hilang, format salah, duplikat."""
    setup_logging()
    cfg = Config.load()
    researchers = load_researchers(cfg.path("paths.researchers_csv"))

    import re as _re
    problems: list[tuple[str, str, str]] = []
    seen: dict[str, str] = {}

    for r in researchers:
        if not r.has_any_id():
            problems.append((r.local_id, r.full_name, "tidak punya ID apa pun"))
        if r.scopus_author_id and not r.scopus_author_id.isdigit():
            problems.append((r.local_id, r.full_name, "scopus_author_id bukan angka"))
        if r.sinta_id and not r.sinta_id.isdigit():
            problems.append((r.local_id, r.full_name, "sinta_id bukan angka"))
        if r.scholar_id and not _re.fullmatch(r"[A-Za-z0-9_-]{10,14}", r.scholar_id):
            problems.append((r.local_id, r.full_name, "scholar_id format tidak lazim"))
        if r.orcid and not _re.fullmatch(r"\d{4}-\d{4}-\d{4}-\d{3}[\dX]", r.orcid):
            problems.append((r.local_id, r.full_name, "orcid format salah"))
        for field in ("scopus_author_id", "scholar_id", "sinta_id", "orcid"):
            val = getattr(r, field)
            if not val:
                continue
            key = f"{field}:{val}"
            if key in seen:
                problems.append(
                    (r.local_id, r.full_name, f"{field} sama dengan {seen[key]}")
                )
            else:
                seen[key] = r.local_id

    n = len(researchers)
    t = Table(title="Validasi Daftar Peneliti")
    t.add_column("Item"); t.add_column("Jumlah", justify="right")
    t.add_row("Total peneliti", str(n))
    for field, label in [("scopus_author_id", "Scopus"), ("scholar_id", "Scholar"),
                         ("sinta_id", "SINTA"), ("orcid", "ORCID")]:
        c = sum(1 for r in researchers if getattr(r, field))
        t.add_row(f"Punya {label}", f"{c} ({c/max(n,1)*100:.0f}%)")
    t.add_row("Masalah ditemukan", str(len(problems)))
    console.print(t)

    if problems:
        t2 = Table(title="Perlu diperiksa")
        t2.add_column("ID"); t2.add_column("Nama"); t2.add_column("Masalah", overflow="fold")
        for row in problems[:40]:
            t2.add_row(*row)
        console.print(t2)

    n_orcid = sum(1 for r in researchers if r.orcid)
    if n_orcid < n:
        console.print(
            f"[yellow]{n - n_orcid} peneliti tanpa ORCID.[/] Pencocokan akan bergantung "
            "pada Scopus ID / nama. Untuk yang hanya punya nama, hasil bisa salah orang - "
            "periksa manual setelah harvest."
        )

    if online:
        from .http import HttpClient
        store = Store(cfg.path("paths.database"))
        http = HttpClient(cfg, store)
        base = cfg.get("sources.openalex.base_url")
        console.print(f"\nMenguji {sample} peneliti ke OpenAlex...")
        tested = 0
        for r in researchers:
            if tested >= sample:
                break
            if not (r.orcid or r.scopus_author_id):
                continue
            tested += 1
            try:
                if r.orcid:
                    d = http.get_json(f"{base}/authors/https://orcid.org/{r.orcid}")
                else:
                    d = http.get_json(
                        f"{base}/authors", params={"filter": f"scopus:{r.scopus_author_id}"}
                    )
                    d = (d.get("results") or [{}])[0]
                console.print(
                    f"  [green]OK[/] {r.local_id} {r.full_name} -> "
                    f"{d.get('display_name', '?')} ({d.get('works_count', '?')} karya)"
                )
            except Exception as exc:
                console.print(f"  [red]--[/] {r.local_id} {r.full_name}: {exc}")
        http.close(); store.close()


# ----------------------------------------------------------------------
@app.command("add-links")
def add_links(
    file: str = typer.Option(
        None, "--file", "-f",
        help="File .txt berisi link (satu peneliti per baris/blok). "
             "Kosongkan untuk tempel langsung di terminal.",
    ),
    prefix: str = typer.Option("R", help="Awalan local_id"),
    append: bool = typer.Option(
        True, help="Tambahkan ke researchers.csv yang ada (bukan menimpa)"
    ),
):
    """
    Ubah link mentah menjadi peneliti di researchers.csv - tanpa Excel.

    Contoh isi file / tempelan:
        Budi Santoso | https://www.scopus.com/authid/detail.uri?authorId=123  https://scholar.google.com/citations?user=AbCdEfGhIjKl
        https://sinta.kemdiktisaintek.go.id/authors/profile/6000001
    """
    setup_logging()
    from .linkinput import parse_links

    if file:
        text = Path(file).read_text(encoding="utf-8")
    else:
        console.print(
            "[cyan]Tempel link (satu peneliti per baris atau blok). "
            "Akhiri dengan baris kosong lalu Ctrl+D (Ctrl+Z lalu Enter di Windows):[/]"
        )
        import sys
        text = sys.stdin.read()

    parsed = parse_links(text, prefix=prefix)
    if not parsed:
        console.print("[red]Tidak ada link yang bisa dibaca.[/]")
        raise typer.Exit(1)

    cfg = Config.load()
    out_csv = cfg.path("paths.researchers_csv")

    fields = ["local_id", "full_name", "display_name", "department", "faculty",
              "institution", "email", "sinta_id", "scholar_id",
              "scopus_author_id", "orcid"]

    existing_rows: list[dict] = []
    existing_ids: set[str] = set()
    if append and out_csv.exists():
        import csv as _csv
        with open(out_csv, newline="", encoding="utf-8-sig") as fh:
            for row in _csv.DictReader(fh):
                existing_rows.append(row)
                for f_ in ("scopus_author_id", "scholar_id", "sinta_id", "orcid"):
                    if row.get(f_):
                        existing_ids.add(f"{f_}:{row[f_]}")

    # renumber prefix agar tidak bentrok dengan yang sudah ada
    start_n = sum(1 for r in existing_rows if r["local_id"].startswith(prefix)) if append else 0

    new_rows: list[dict] = []
    skipped = 0
    for i, p in enumerate(parsed, start=start_n + 1):
        # lewati bila semua ID-nya sudah ada
        dup = all(
            (not p.ids.get(f_)) or (f"{f_}:{p.ids[f_]}" in existing_ids)
            for f_ in ("scopus_author_id", "scholar_id", "sinta_id", "orcid")
        ) and p.has_any_id()
        if append and dup:
            skipped += 1
            continue
        new_rows.append({
            "local_id": f"{prefix}{i:03d}",
            "full_name": p.full_name, "display_name": p.display_name,
            "department": "", "faculty": "", "institution": "", "email": "",
            "sinta_id": p.ids.get("sinta_id") or "",
            "scholar_id": p.ids.get("scholar_id") or "",
            "scopus_author_id": p.ids.get("scopus_author_id") or "",
            "orcid": p.ids.get("orcid") or "",
        })

    import csv as _csv
    out_csv.parent.mkdir(parents=True, exist_ok=True)
    with open(out_csv, "w", newline="", encoding="utf-8") as fh:
        w = _csv.DictWriter(fh, fieldnames=fields)
        w.writeheader()
        w.writerows(existing_rows + new_rows)

    t = Table(title="Hasil Baca Link")
    t.add_column("Item"); t.add_column("Jumlah", justify="right")
    t.add_row("Peneliti terbaca", str(len(parsed)))
    t.add_row("Ditambahkan", str(len(new_rows)))
    t.add_row("Dilewati (sudah ada)", str(skipped))
    for f_, label in [("scopus_author_id", "Scopus"), ("scholar_id", "Scholar"),
                      ("sinta_id", "SINTA"), ("orcid", "ORCID")]:
        c = sum(1 for p in parsed if p.ids.get(f_))
        t.add_row(f"Punya {label}", str(c))
    console.print(t)

    flagged = [p for p in parsed if p.notes]
    if flagged:
        t2 = Table(title="Perlu diperhatikan")
        t2.add_column("Nama"); t2.add_column("Catatan", overflow="fold")
        for p in flagged[:20]:
            t2.add_row(p.display_name, "; ".join(p.notes))
        console.print(t2)
    console.print(f"[green]tersimpan[/] {out_csv}")
    console.print("Lanjutkan dengan: [bold]validate[/] lalu [bold]harvest --resume[/]")


# ----------------------------------------------------------------------
@app.command()
def changes(
    last: int = typer.Option(10, help="Berapa run terakhir ditampilkan"),
):
    """Lihat riwayat run & perubahan metrik antar-sinkronisasi."""
    setup_logging()
    cfg = Config.load()
    store = Store(cfg.path("paths.database"))

    runs = store.recent_runs(last)
    if not runs:
        console.print("[dim]Belum ada run tercatat.[/]")
        store.close()
        return

    import time as _t
    t = Table(title="Riwayat Sinkronisasi")
    t.add_column("Run"); t.add_column("Waktu"); t.add_column("Peneliti", justify="right")
    t.add_column("Publikasi", justify="right"); t.add_column("Berubah", justify="right")
    for r in runs:
        when = _t.strftime("%Y-%m-%d %H:%M", _t.localtime(r["started_at"])) if r["started_at"] else "-"
        t.add_row(r["run_id"], when, str(r.get("n_researchers") or "-"),
                  str(r.get("n_publications") or "-"), str(r.get("n_changed") or "0"))
    console.print(t)
    console.print(
        "[dim]Detail perubahan tiap metrik tersimpan di tabel metric_history. "
        "Nilai 'Berubah' > 0 menandakan data di sumber (Scopus/SINTA/dll) "
        "sudah berbeda sejak run sebelumnya.[/]"
    )
    store.close()


# ----------------------------------------------------------------------
@app.command()
def embed():
    """Bangun index pencarian semantik dari publikasi yang sudah terkumpul."""
    setup_logging()
    cfg = Config.load()
    store = Store(cfg.path("paths.database"))
    from .semantic import SemanticIndex

    try:
        idx = SemanticIndex(cfg, store)
        console.print("Membangun index embedding (butuh sentence-transformers + chromadb)...")
        result = idx.build()
        if result.get("chunks"):
            console.print(
                f"[green]Selesai.[/] {result['chunks']} publikasi ter-index "
                f"dari {result.get('researchers', '?')} peneliti."
            )
            console.print("Cari ahli dengan: [bold]find-expert \"topik Anda\"[/]")
        else:
            console.print(f"[yellow]{result.get('note', 'tidak ada data')}[/]")
    except RuntimeError as exc:
        console.print(f"[red]{exc}[/]")
    finally:
        store.close()


# ----------------------------------------------------------------------
@app.command("find-expert")
def find_expert(
    query: str = typer.Argument(..., help='Topik, mis. "deep learning citra satelit"'),
    top_k: int = typer.Option(20, help="Jumlah publikasi teratas yang dipertimbangkan"),
):
    """Cari peneliti paling relevan dengan sebuah topik (expertise matching)."""
    setup_logging()
    cfg = Config.load()
    store = Store(cfg.path("paths.database"))
    from .semantic import SemanticIndex

    try:
        idx = SemanticIndex(cfg, store)
        results = idx.search(query, top_k=top_k)
        if not results:
            console.print("[yellow]Tidak ada hasil. Sudah menjalankan `embed`?[/]")
            return
        console.print(f'\n[bold]Ahli untuk:[/] "{query}"\n')
        for rank, r in enumerate(results, 1):
            console.print(
                f"[bold]{rank}. {r['nama']}[/] "
                f"[dim]({r['afiliasi']})[/] "
                f"— kemiripan {r['best_similarity']:.2f}"
            )
            for p in r["papers"]:
                console.print(f"     · {p['judul'][:78]} [{p['similarity']:.2f}]")
            console.print()
    except RuntimeError as exc:
        console.print(f"[red]{exc}[/]")
    finally:
        store.close()


# ----------------------------------------------------------------------
@app.command()
def inspect(
    local_id: str = typer.Argument(..., help="ID peneliti, mis. PRSDI001"),
    show_papers: int = typer.Option(3, help="Berapa contoh publikasi ditampilkan"),
):
    """Lihat data lengkap satu peneliti + ringkasan kelengkapan field."""
    setup_logging()
    cfg = Config.load()
    store = Store(cfg.path("paths.database"))

    r = store.get_researcher(local_id)
    if not r:
        console.print(f"[red]Peneliti {local_id} tidak ditemukan. Sudah harvest?[/]")
        store.close()
        return

    pubs = store.all_publications(local_id)

    # --- profil ---
    console.print(f"\n[bold cyan]{r.get('full_name')}[/] ({local_id})")
    console.print(f"  Institusi : {r.get('institution') or '-'}")
    console.print(f"  ORCID     : {r.get('orcid') or '-'}")
    metrics = r.get("metrics", {}) or {}
    for src, m in metrics.items():
        h = m.get("h_index"); c = m.get("cited_by_count"); w = m.get("works_count")
        console.print(f"  Metrik [{src}]: h-index={h or '-'}, sitasi={c or '-'}, karya={w or '-'}")

    # --- kelengkapan field publikasi ---
    n = len(pubs)
    def pct(field):
        got = sum(1 for p in pubs if p.get(field) not in (None, "", [], 0))
        return f"{got}/{n} ({got/max(n,1)*100:.0f}%)"

    t = Table(title=f"Kelengkapan {n} Publikasi")
    t.add_column("Field"); t.add_column("Terisi", justify="right")
    for f in ["title", "doi", "abstract", "year", "venue", "authors",
              "cited_by_count", "topics", "keywords", "quartile", "type",
              "is_open_access"]:
        t.add_row(f, pct(f))
    console.print(t)

    # --- sumber ---
    src_count: dict[str, int] = {}
    for p in pubs:
        for s in p.get("sources", []):
            root = s.split(":")[0]
            src_count[root] = src_count.get(root, 0) + 1
    console.print(f"  Sumber publikasi: {src_count}")

    # --- contoh publikasi ---
    console.print(f"\n[bold]Contoh {min(show_papers, n)} publikasi:[/]")
    for p in pubs[:show_papers]:
        console.print(f"\n  [bold]{(p.get('title') or '-')[:70]}[/]")
        console.print(f"    tahun={p.get('year') or '-'}  doi={p.get('doi') or '-'}  "
                      f"quartile={p.get('quartile') or '-'}  sitasi={p.get('cited_by_count') or '-'}")
        console.print(f"    penulis: {len(p.get('authors') or [])} orang  "
                      f"| sumber: {'|'.join(p.get('sources') or [])}")
        abs_ = (p.get("abstract") or "").strip()
        console.print(f"    abstrak: {'ada ('+str(len(abs_))+' huruf)' if abs_ else '[kosong]'}")
    console.print()
    store.close()


# ----------------------------------------------------------------------
@app.command()
def coverage(
    tolerance: float = typer.Option(
        0.15, help="Selisih relatif yang masih wajar (0.15 = 15%)"
    ),
    save: bool = typer.Option(True, help="Simpan coverage_report.csv"),
):
    """
    Periksa apakah ada data terpotong/terlewat.

    Membandingkan jumlah karya menurut metrik profil (works_count / document-count)
    dengan jumlah yang benar-benar terambil. Selisih besar ditandai.
    """
    setup_logging()
    from .coverage import check_coverage, coverage_summary

    cfg = Config.load()
    store = Store(cfg.path("paths.database"))
    findings = check_coverage(store, tolerance)
    summary = coverage_summary(findings)

    t = Table(title="Ringkasan Kelengkapan")
    t.add_column("Item"); t.add_column("Nilai", justify="right")
    t.add_row("Peneliti diperiksa", str(summary["peneliti"]))
    t.add_row("Peneliti kemungkinan kurang", str(summary["peneliti_kurang"]))
    t.add_row("Total publikasi", str(summary["total_publikasi"]))
    t.add_row("Tanpa abstrak", str(summary["tanpa_abstrak"]))
    t.add_row("Abstrak lengkap", f"{summary['persen_abstrak']:.0f}%")
    console.print(t)

    if summary["detail_kurang"]:
        t2 = Table(title="Perlu diperiksa - kemungkinan terpotong")
        t2.add_column("ID"); t2.add_column("Nama")
        t2.add_column("Terambil", justify="right")
        t2.add_column("Catatan", overflow="fold")
        for f in summary["detail_kurang"][:40]:
            t2.add_row(f["local_id"], (f["name"] or "")[:26],
                       str(f["collected"]), f["notes"])
        console.print(t2)
        console.print(
            "[yellow]Kalau server punya jauh lebih banyak dari yang terambil:[/] "
            "naikkan max_results (Scopus) / max_pages (SINTA) di config.yaml, "
            "lalu jalankan: harvest --resume"
        )
    else:
        console.print("[green]Tidak ada indikasi data terpotong.[/]")

    if save:
        import csv as _csv
        out = cfg.path("paths.output_dir", "data/output")
        out.mkdir(parents=True, exist_ok=True)
        path = out / "coverage_report.csv"
        with open(path, "w", newline="", encoding="utf-8") as fh:
            w = _csv.writer(fh)
            w.writerow(["local_id", "nama", "terambil", "expected", "by_source",
                        "status", "catatan", "tanpa_abstrak", "tanpa_doi", "tanpa_tahun"])
            for f in findings:
                w.writerow([
                    f["local_id"], f["name"], f["collected"],
                    f["expected"], f["by_source"], f["status"], f["notes"],
                    f["tanpa_abstrak"], f["tanpa_doi"], f["tanpa_tahun"],
                ])
        console.print(f"[green]tersimpan[/] {path}")
    store.close()


# ----------------------------------------------------------------------
@app.command("group-coverage")
def group_coverage():
    """
    Rekap abstrak/DOI per kelompok peneliti (mis. BRIN vs tiap prodi UB).

    Kelompok dideteksi otomatis dari awalan huruf local_id (PRSDI, PTIUB,
    SIUB, TIUB, dst) - tidak perlu dikonfigurasi, ikut bertambah kalau ada
    prefix baru.
    """
    setup_logging()
    import re

    cfg = Config.load()
    store = Store(cfg.path("paths.database"))
    min_chars = int(cfg.get("enrich.min_abstract_chars", 120))

    pub_by_key = store.publications_by_key()
    groups: dict[str, dict] = {}
    for local_id, dedup_key in store.authorships():
        pub = pub_by_key.get(dedup_key)
        if pub is None:
            continue
        prefix_match = re.match(r"^[A-Za-z]+", local_id)
        prefix = prefix_match.group(0) if prefix_match else local_id
        g = groups.setdefault(
            prefix, {"total": 0, "with_abs": 0, "no_doi": 0, "researchers": set()}
        )
        g["total"] += 1
        if len((pub.get("abstract") or "").strip()) >= min_chars:
            g["with_abs"] += 1
        if not pub.get("doi"):
            g["no_doi"] += 1
        g["researchers"].add(local_id)

    t = Table(title="Rekap per Kelompok")
    t.add_column("Kelompok")
    t.add_column("Peneliti", justify="right")
    t.add_column("Publikasi", justify="right")
    t.add_column("Abstrak Lengkap", justify="right")
    t.add_column("Tanpa DOI", justify="right")
    for prefix in sorted(groups):
        g = groups[prefix]
        total = g["total"]
        abs_pct = g["with_abs"] / total * 100 if total else 0
        doi_pct = g["no_doi"] / total * 100 if total else 0
        t.add_row(
            prefix,
            str(len(g["researchers"])),
            str(total),
            f"{g['with_abs']} ({abs_pct:.0f}%)",
            f"{g['no_doi']} ({doi_pct:.0f}%)",
        )
    console.print(t)
    store.close()


# ----------------------------------------------------------------------
@app.command()
def export(
    format: str = typer.Option("all", help="json | csv | neo4j | all"),
):
    """Ekspor hasil ke data/output/.

    format=neo4j menghasilkan CSV skema Neo4j LAMA (deprecated) dari
    src/sre_harvester/export.py — skema kanon sekarang ada di
    load_to_neo4j.py (root repo), jalankan itu langsung untuk memuat ke
    Neo4j. Karena itu 'neo4j' TIDAK termasuk di format=all lagi, supaya
    export --format all tidak diam-diam meregenerasi skema yang sudah
    ditinggalkan.
    """
    setup_logging()
    cfg = Config.load()
    store = Store(cfg.path("paths.database"))
    out = cfg.path("paths.output_dir", "data/output")

    made: list[Path] = []
    if format in ("json", "all"):
        made.append(export_json(store, out))
    if format in ("csv", "all"):
        made.append(export_csv(store, out))
    if format == "neo4j":
        console.print(
            "[yellow]peringatan:[/] format 'neo4j' ini deprecated dan tidak "
            "sinkron dengan skema kanon di load_to_neo4j.py. Jalankan "
            "'python load_to_neo4j.py' langsung untuk memuat ke Neo4j."
        )
        made.append(export_neo4j(store, out))
    made.append(export_missing_report(
        store, out, int(cfg.get("enrich.min_abstract_chars", 120))
    ))

    for p in made:
        console.print(f"[green]tersimpan[/] {p}")
    store.close()


# ----------------------------------------------------------------------
@app.command()
def report():
    """Ringkasan kelengkapan data dan daftar pekerjaan yang gagal."""
    setup_logging()
    cfg = Config.load()
    store = Store(cfg.path("paths.database"))
    s = store.stats()

    t = Table(title="Ringkasan Data", show_header=False)
    t.add_row("Peneliti", str(s["researchers"]))
    t.add_row("Publikasi unik", str(s["publications"]))
    t.add_row("Punya DOI", f"{s['with_doi']} ({s['with_doi']/max(s['publications'],1)*100:.0f}%)")
    t.add_row("Punya abstrak", f"{s['with_abstract']} ({s['with_abstract']/max(s['publications'],1)*100:.0f}%)")
    t.add_row("Entri cache HTTP", str(s["cache_entries"]))
    console.print(t)

    # sumber abstrak
    counts: dict[str, int] = {}
    for p in store.all_publications():
        key = p.get("abstract_source") or "(tidak ada)"
        counts[key] = counts.get(key, 0) + 1
    t2 = Table(title="Abstrak berasal dari")
    t2.add_column("Sumber")
    t2.add_column("Jumlah", justify="right")
    for k, v in sorted(counts.items(), key=lambda x: -x[1]):
        t2.add_row(k, str(v))
    console.print(t2)

    failed = [x for x in store.states() if x["status"] == "failed"]
    if failed:
        t3 = Table(title=f"Pekerjaan gagal ({len(failed)})")
        t3.add_column("Peneliti")
        t3.add_column("Sumber")
        t3.add_column("Pesan", overflow="fold")
        for f in failed[:40]:
            t3.add_row(f["local_id"], f["source"], (f["message"] or "")[:110])
        console.print(t3)
        console.print("[dim]Ulangi dengan: harvest --resume[/]")
    store.close()


# ----------------------------------------------------------------------
@app.command()
def doctor():
    """Periksa konfigurasi, kredensial, dan file input sebelum menjalankan harvest."""
    setup_logging()
    cfg = Config.load()
    t = Table(title="Pemeriksaan Awal")
    t.add_column("Item")
    t.add_column("Status")
    t.add_column("Catatan", overflow="fold")

    def row(name, ok, note=""):
        t.add_row(name, "[green]OK[/]" if ok else "[yellow]-[/]", note)

    csv_path = cfg.path("paths.researchers_csv")
    if csv_path.exists():
        try:
            rs = load_researchers(csv_path)
            n_id = sum(1 for r in rs if r.has_any_id())
            n_orcid = sum(1 for r in rs if r.orcid)
            row("File peneliti", True,
                f"{len(rs)} baris, {n_id} punya ID, {n_orcid} punya ORCID")
            if n_orcid < len(rs):
                t.add_row("Saran", "[cyan]i[/]",
                          f"{len(rs)-n_orcid} peneliti tanpa ORCID - "
                          "pencocokan akan mengandalkan nama, lebih rawan salah orang")
        except Exception as exc:
            row("File peneliti", False, str(exc))
    else:
        row("File peneliti", False, f"tidak ada: {csv_path}")

    row("SCOPUS_API_KEY", bool(cfg.scopus_key),
        "" if cfg.scopus_key else "Scopus akan dilewati; OpenAlex jadi sumber utama")
    row("S2_API_KEY", bool(cfg.s2_key),
        "" if cfg.s2_key else "tanpa key kuota kecil - dipakai hemat saja")
    row("CORE_API_KEY", bool(cfg.core_key),
        "" if cfg.core_key else "opsional - untuk abstrak jurnal nasional (core.ac.uk)")
    row("OPENALEX_MAILTO", bool(cfg.openalex_mailto),
        "" if cfg.openalex_mailto else "isi email untuk masuk polite pool (kuota lebih besar)")

    for name in ("sinta", "scopus", "openalex", "crossref", "semanticscholar", "core", "scholar"):
        row(f"sumber: {name}", cfg.source_enabled(name),
            "" if cfg.source_enabled(name) else "dimatikan di config.yaml")

    console.print(t)

    # uji koneksi ringan ke OpenAlex
    from .http import HttpClient
    store = Store(cfg.path("paths.database"))
    http = HttpClient(cfg, store)
    try:
        data = http.get_json(
            f"{cfg.get('sources.openalex.base_url')}/works",
            params={"per-page": 1},
        )
        console.print(f"[green]Koneksi OpenAlex OK[/] "
                      f"({(data.get('meta') or {}).get('count', '?')} karya terindeks)")
    except Exception as exc:
        console.print(f"[red]Koneksi OpenAlex gagal:[/] {exc}")
    finally:
        http.close()
        store.close()


# ----------------------------------------------------------------------
@app.command("debug-fetch")
def debug_fetch(
    url: str = typer.Option(..., help="URL yang ingin diperiksa"),
    save: bool = typer.Option(False, help="Simpan HTML ke data/debug/"),
    selector: str = typer.Option(None, help="Uji sebuah selektor CSS"),
):
    """Ambil satu halaman mentah - untuk memperbaiki selektor SINTA yang berubah."""
    setup_logging(verbose=True)
    cfg = Config.load()
    store = Store(cfg.path("paths.database"))
    from .http import HttpClient

    http = HttpClient(cfg, store)
    try:
        html = http.get_text(url, use_cache=False)
        console.print(f"[green]Berhasil[/] - {len(html)} karakter")

        if selector:
            from bs4 import BeautifulSoup
            soup = BeautifulSoup(html, "lxml")
            found = soup.select(selector)
            console.print(f"Selektor [cyan]{selector}[/] cocok {len(found)} elemen")
            for el in found[:5]:
                console.print("  •", el.get_text(" ", strip=True)[:120])

        if save:
            debug_dir = cfg.path("paths.debug_dir", "data/debug")
            debug_dir.mkdir(parents=True, exist_ok=True)
            name = url.replace("https://", "").replace("/", "_")[:120] + ".html"
            (debug_dir / name).write_text(html, encoding="utf-8")
            console.print(f"[green]tersimpan[/] {debug_dir / name}")
    finally:
        http.close()
        store.close()


# ----------------------------------------------------------------------
@app.command("clear-cache")
def clear_cache():
    """Kosongkan cache HTTP (paksa ambil ulang dari sumber)."""
    setup_logging()
    cfg = Config.load()
    store = Store(cfg.path("paths.database"))
    n = store.cache_clear()
    console.print(f"[green]{n} entri cache dihapus.[/]")
    store.close()


if __name__ == "__main__":
    app()
