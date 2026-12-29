"""Orkestrasi: baca daftar peneliti -> panggil tiap sumber -> dedup -> enrich -> simpan."""
from __future__ import annotations

import csv
import logging
import signal
from pathlib import Path

from rich.console import Console
from rich.progress import (BarColumn, Progress, SpinnerColumn, TextColumn,
                           TimeElapsedColumn)

from .enrich import Enricher
from .http import HttpClient, PermanentError
from .models import Publication, Researcher
from .normalize import dedup
from .sources.crossref import CrossrefSource
from .sources.openalex import OpenAlexSource
from .sources.scholar import ScholarSource
from .sources.scopus import ScopusSource
from .sources.semanticscholar import SemanticScholarSource
from .sources.sinta import SintaSource
from .store import Store

log = logging.getLogger("sre.pipeline")
console = Console()

# Sumber yang menghasilkan daftar publikasi (bukan sekadar pengaya)
HARVEST_SOURCES = ["sinta", "scopus", "openalex", "scholar"]

SOURCE_CLASSES = {
    "sinta": SintaSource,
    "scopus": ScopusSource,
    "openalex": OpenAlexSource,
    "scholar": ScholarSource,
    "crossref": CrossrefSource,
    "semanticscholar": SemanticScholarSource,
}


class CircuitBreaker:
    """
    Matikan sumber yang gagal beruntun.

    Kegunaan nyata: bila IP diblokir SINTA atau API key Scopus ditolak,
    tanpa ini scraper akan mencoba 72 kali dan menghabiskan waktu berjam-jam.
    Dengan ini, setelah N kegagalan beruntun sumber tersebut dilewati
    untuk sisa run, sementara sumber lain tetap berjalan.
    """

    def __init__(self, threshold: int = 5):
        self.threshold = threshold
        self.consecutive: dict[str, int] = {}
        self.tripped: set[str] = set()

    def record_success(self, source: str) -> None:
        self.consecutive[source] = 0

    def record_failure(self, source: str) -> bool:
        n = self.consecutive.get(source, 0) + 1
        self.consecutive[source] = n
        if n >= self.threshold and source not in self.tripped:
            self.tripped.add(source)
            console.print(
                f"\n[red]Sumber '{source}' dimatikan[/] setelah {n} kegagalan beruntun. "
                "Sumber lain tetap berjalan. Periksa koneksi / API key / blokir IP, "
                f"lalu ulangi dengan: harvest --resume --sources {source}\n"
            )
            return True
        return False

    def is_open(self, source: str) -> bool:
        return source in self.tripped


class GracefulExit:
    """Ctrl+C menyelesaikan peneliti yang sedang diproses, lalu berhenti rapi."""

    def __init__(self):
        self.requested = False
        self._original = None

    def __enter__(self):
        def handler(signum, frame):  # noqa: ARG001
            if self.requested:       # Ctrl+C kedua = paksa berhenti
                console.print("\n[red]Dihentikan paksa.[/]")
                raise KeyboardInterrupt
            self.requested = True
            console.print(
                "\n[yellow]Berhenti setelah peneliti ini selesai...[/] "
                "(tekan Ctrl+C lagi untuk paksa berhenti). "
                "Data yang sudah terkumpul tetap tersimpan."
            )

        self._original = signal.signal(signal.SIGINT, handler)
        return self

    def __exit__(self, *exc):
        if self._original is not None:
            signal.signal(signal.SIGINT, self._original)


def load_researchers(path: Path) -> list[Researcher]:
    if not path.exists():
        raise FileNotFoundError(
            f"{path} tidak ditemukan. Salin dari data/researchers.example.csv"
        )
    out: list[Researcher] = []
    with open(path, newline="", encoding="utf-8-sig") as fh:
        for i, row in enumerate(csv.DictReader(fh), start=2):
            row = {k.strip(): (v or "").strip() for k, v in row.items() if k}
            if not row.get("local_id") or not row.get("full_name"):
                log.warning("Baris %d dilewati: local_id / full_name kosong", i)
                continue
            out.append(Researcher(
                local_id=row["local_id"],
                full_name=row["full_name"],
                department=row.get("department") or None,
                faculty=row.get("faculty") or None,
                institution=row.get("institution") or None,
                email=row.get("email") or None,
                sinta_id=row.get("sinta_id") or None,
                scholar_id=row.get("scholar_id") or None,
                scopus_author_id=row.get("scopus_author_id") or None,
                orcid=(row.get("orcid") or "").replace("https://orcid.org/", "") or None,
            ))
    return out


class Pipeline:
    def __init__(self, cfg):
        self.cfg = cfg
        self.store = Store(cfg.path("paths.database", "data/sre.sqlite"))
        self.http = HttpClient(cfg, self.store)
        self.enricher = Enricher(cfg, self.http, self.store)

    def close(self) -> None:
        self.http.close()
        self.store.close()

    # ------------------------------------------------------------------
    def build_sources(self, names: list[str]) -> dict:
        active = {}
        for name in names:
            cls = SOURCE_CLASSES.get(name)
            if not cls:
                console.print(f"[yellow]Sumber tidak dikenal: {name}[/]")
                continue
            src = cls(self.cfg, self.http, self.store)
            ok, why = src.available()
            if ok:
                active[name] = src
                if why:
                    console.print(f"[yellow]{name}: {why}[/]")
            else:
                console.print(f"[dim]{name} dilewati - {why}[/]")
        return active

    # ------------------------------------------------------------------
    def harvest(
        self,
        only: str | None = None,
        sources: list[str] | None = None,
        resume: bool = False,
        skip_enrich: bool = False,
    ) -> None:
        researchers = load_researchers(self.cfg.path("paths.researchers_csv"))
        if only:
            wanted = {x.strip() for x in only.split(",")}
            researchers = [r for r in researchers if r.local_id in wanted]
            if not researchers:
                console.print(f"[red]Tidak ada peneliti dengan local_id: {only}[/]")
                return

        names = sources or HARVEST_SOURCES
        active = self.build_sources(names)
        if not active:
            console.print("[red]Tidak ada sumber aktif. Periksa config.yaml dan .env[/]")
            return

        console.print(
            f"\n[bold]{len(researchers)} peneliti[/] x "
            f"[bold]{len(active)} sumber[/]: {', '.join(active)}\n"
        )

        breaker = CircuitBreaker(
            threshold=int(self.cfg.get("http.circuit_breaker_threshold", 5))
        )
        per_source: dict[str, dict[str, int]] = {
            n: {"ok": 0, "gagal": 0, "lewat": 0, "publikasi": 0} for n in active
        }
        all_changes: list[dict] = []
        import time as _t
        run_id = _t.strftime("run-%Y%m%d-%H%M%S")
        self.store.start_run(run_id)

        with GracefulExit() as stopper, Progress(
            SpinnerColumn(), TextColumn("[progress.description]{task.description}"),
            BarColumn(), TextColumn("{task.completed}/{task.total}"), TimeElapsedColumn(),
            console=console,
        ) as progress:
            task = progress.add_task("Mengumpulkan", total=len(researchers))

            for r in researchers:
                if stopper.requested:
                    console.print("[yellow]Dihentikan atas permintaan pengguna.[/]")
                    break

                progress.update(task, description=f"[cyan]{r.local_id}[/] {r.full_name[:28]}")

                if not r.has_any_id():
                    log.warning("%s tidak punya satu pun ID - dilewati", r.local_id)
                    self.store.set_state(r.local_id, "all", "skipped", "tidak ada ID")
                    progress.advance(task)
                    continue

                collected: list[Publication] = []

                for name, src in active.items():
                    # ---- sumber sudah dimatikan circuit breaker ----
                    if breaker.is_open(name):
                        per_source[name]["lewat"] += 1
                        continue
                    # ---- checkpoint: lewati yang sudah selesai ----
                    if resume and self.store.is_done(r.local_id, name):
                        log.debug("%s/%s sudah selesai, dilewati", r.local_id, name)
                        per_source[name]["lewat"] += 1
                        continue
                    if not src.can_handle(r):
                        self.store.set_state(r.local_id, name, "skipped", "ID tidak tersedia")
                        per_source[name]["lewat"] += 1
                        continue

                    # ---- isolasi kegagalan per sumber ----
                    try:
                        profile = src.fetch_profile(r)
                        if profile:
                            changes = self._apply_profile(r, name, profile)
                            all_changes.extend(changes)

                        pubs = src.fetch_publications(r)
                        collected.extend(pubs)
                        # Simpan segera agar sumber berikutnya (OpenAlex) bisa
                        # memakai DOI publikasi ini untuk resolusi identitas.
                        if pubs:
                            tmp = []
                            for pp in pubs:
                                dd = pp.model_dump()
                                dd["dedup_key"] = pp.dedup_key()
                                tmp.append(dd)
                            self.store.save_publications(r.local_id, tmp)
                        self.store.set_state(r.local_id, name, "done", "", len(pubs))
                        breaker.record_success(name)
                        per_source[name]["ok"] += 1
                        per_source[name]["publikasi"] += len(pubs)

                    except PermanentError as exc:
                        log.error("%s/%s gagal: %s", r.local_id, name, exc)
                        self.store.set_state(r.local_id, name, "failed", str(exc))
                        per_source[name]["gagal"] += 1
                        breaker.record_failure(name)
                    except KeyboardInterrupt:
                        raise
                    except Exception as exc:  # noqa: BLE001
                        log.exception("%s/%s error tak terduga", r.local_id, name)
                        self.store.set_state(r.local_id, name, "failed", str(exc))
                        per_source[name]["gagal"] += 1
                        breaker.record_failure(name)

                # ---- gabungkan dengan data lama, dedup, lengkapi ----
                existing = [Publication(**p) for p in self.store.all_publications(r.local_id)]
                merged = dedup(
                    existing + collected,
                    float(self.cfg.get("dedup.title_similarity_threshold", 0.92)),
                )

                if not skip_enrich:
                    try:
                        merged = self.enricher.run(merged)
                    except Exception:  # noqa: BLE001
                        # enrich gagal tidak boleh menghilangkan publikasi yang sudah didapat
                        log.exception("Enrich gagal untuk %s - publikasi tetap disimpan", r.local_id)

                payload = []
                for p in merged:
                    d = p.model_dump()
                    d["dedup_key"] = p.dedup_key()
                    payload.append(d)
                self.store.save_publications(r.local_id, payload)
                self.store.save_researcher(r.local_id, r.model_dump())

                progress.advance(task)

        self._source_table(per_source)
        stats = self.store.stats()
        self.store.finish_run(
            run_id, stats["researchers"], stats["publications"], len(all_changes)
        )
        self._changes_table(all_changes)
        self._summary()

    # ------------------------------------------------------------------
    def _changes_table(self, changes: list[dict]) -> None:
        if not changes:
            console.print("[dim]Tidak ada metrik yang berubah sejak run sebelumnya "
                          "(atau ini run pertama).[/]")
            return
        from rich.table import Table

        t = Table(title=f"Perubahan Metrik ({len(changes)})")
        t.add_column("Peneliti"); t.add_column("Sumber"); t.add_column("Metrik")
        t.add_column("Lama", justify="right"); t.add_column("Baru", justify="right")
        t.add_column("Delta", justify="right")
        for c in sorted(changes, key=lambda x: -abs(x["delta"]))[:30]:
            delta = c["delta"]
            arrow = "[green]+%g[/]" % delta if delta > 0 else "[red]%g[/]" % delta
            t.add_row(c["local_id"], c["source"], c["metric"],
                      f"{c['old']:g}", f"{c['new']:g}", arrow)
        console.print(t)
        console.print("[dim]Perubahan ini juga tersimpan di tabel metric_history "
                      "untuk evaluasi sinkronisasi.[/]")

    # ------------------------------------------------------------------
    def enrich_only(self) -> None:
        """Lengkapi abstrak yang masih kosong tanpa mengambil ulang publikasi."""
        min_chars = int(self.cfg.get("enrich.min_abstract_chars", 120))
        rows = self.store.publications_missing_abstract(min_chars)
        if not rows:
            console.print("[green]Semua publikasi sudah punya abstrak.[/]")
            return

        console.print(f"Melengkapi [bold]{len(rows)}[/] publikasi tanpa abstrak...")

        # peta dedup_key -> daftar peneliti, agar kaitan penulis tidak hilang
        owners: dict[str, list[str]] = {}
        for local_id, key in self.store.authorships():
            owners.setdefault(key, []).append(local_id)

        pubs = [Publication(**row) for row in rows]
        filled = self.enricher.run(pubs)

        for p in filled:
            d = p.model_dump()
            key = p.dedup_key()
            d["dedup_key"] = key
            for local_id in owners.get(key, []):
                self.store.save_publication(local_id, d)

        self._summary()

    # ------------------------------------------------------------------
    def _apply_profile(self, r: Researcher, source: str, profile: dict) -> list[dict]:
        changes: list[dict] = []
        if profile.get("metrics"):
            r.metrics[source] = profile["metrics"]
            # catat perubahan metrik antar-run (untuk sinkronisasi mingguan)
            changes = self.store.record_metrics(r.local_id, source, profile["metrics"])
        for fld in ("institution", "email", "openalex_id"):
            if profile.get(fld) and not getattr(r, fld, None):
                setattr(r, fld, profile[fld])
        return changes

    # ------------------------------------------------------------------
    def _source_table(self, per_source: dict[str, dict[str, int]]) -> None:
        from rich.table import Table

        t = Table(title="Hasil per Sumber")
        t.add_column("Sumber")
        t.add_column("Berhasil", justify="right")
        t.add_column("Gagal", justify="right")
        t.add_column("Dilewati", justify="right")
        t.add_column("Publikasi", justify="right")
        for name, s in per_source.items():
            t.add_row(name, str(s["ok"]), str(s["gagal"]),
                      str(s["lewat"]), str(s["publikasi"]))
        console.print(t)

    # ------------------------------------------------------------------
    def _summary(self) -> None:
        s = self.store.stats()
        pct = (s["with_abstract"] / s["publications"] * 100) if s["publications"] else 0
        console.print(
            f"\n[bold green]Selesai.[/] "
            f"{s['researchers']} peneliti, {s['publications']} publikasi unik, "
            f"{s['with_doi']} punya DOI, "
            f"{s['with_abstract']} punya abstrak ([bold]{pct:.0f}%[/])."
        )
        failed = [x for x in self.store.states() if x["status"] == "failed"]
        if failed:
            console.print(
                f"[yellow]{len(failed)} pekerjaan gagal.[/] "
                "Jalankan `report` untuk detail, lalu `harvest --resume` untuk mengulang."
            )
