#!/usr/bin/env bash
# bangun_ulang.sh — Bangun ulang lapisan turunan sesudah data baru dimuat
# (muat_ke_arcadedb.py) dan ditempatkan ke topik (tetapkan_topik.py).
#
#   bash feeder/bangun_ulang.sh            # keahlian, kolaborasi, vektor, pemeriksa
#   bash feeder/bangun_ulang.sh --tanpa-vektor
#
# Urutan:
#   1. BIDANG_KEAHLIAN dan SEBIDANG (dari MENULIS + MEMBAHAS)
#   2. KOLABORASI (dari MENULIS)
#   3. data/vektor_abstrak.npy (~5 menit; perlu bila publikasi bertambah)
#   4. pemeriksa view (duplikat sudah dicegah oleh muat_ke_arcadedb.py)
# Sesudahnya restart server visual: sesi, prompt, dan skema di-cache.
set -euo pipefail
cd "$(dirname "$0")/.."
PY=.venv/bin/python

echo "== 1/4 keahlian dan SEBIDANG"
$PY pipeline/bangun_keahlian_arcadedb.py
echo "== 2/4 kolaborasi"
$PY pipeline/bangun_kolaborasi_arcadedb.py
if [[ "${1:-}" != "--tanpa-vektor" ]]; then
  echo "== 3/4 vektor abstrak"
  $PY pipeline/bangun_vektor_abstrak.py
else
  echo "== 3/4 vektor abstrak dilewati (--tanpa-vektor); Compare memakai vektor lama"
fi
echo "== 4/4 pemeriksa"
$PY scripts/ekspor_visual.py --periksa-view | tail -3
echo
echo "Selesai. Restart server visual agar data baru terbaca."
