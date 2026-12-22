#!/usr/bin/env python3
"""topik_bertopic.py — Menemukan topik dari judul dan abstrak dengan BERTopic.

Langkah 1 pipeline. Setiap publikasi masuk tepat satu topik; pencilan HDBSCAN
ditugaskan ke topik terdekat dan skornya tetap dicatat.

    (:Topik {topik_id: "bt_<n>", nama, sumber: "bertopic", kata_kunci, jumlah_dok})
    (:Publikasi)-[:MEMBAHAS {skor, sumber: "bertopic"}]->(:Topik)

skor = kosinus publikasi ke centroid topiknya.

Pengaturan: paraphrase-multilingual-MiniLM-L12-v2; UMAP n_neighbors 15,
n_components 5, kosinus, seed 42; min_topic_size 15; CountVectorizer stop word
Indonesia + Inggris, 1-2 gram, min_df 5; representasi KeyBERTInspired.

Jalankan:
    .venv/bin/python pipeline/topik_bertopic.py --dry-run    # lihat topik saja
    .venv/bin/python pipeline/topik_bertopic.py              # tulis ke ArcadeDB
"""
import argparse
import os
import sys
import time

import numpy as np
import requests
from bertopic import BERTopic
from bertopic.representation import KeyBERTInspired
from bertopic.vectorizers import ClassTfidfTransformer
from sentence_transformers import SentenceTransformer
from sklearn.feature_extraction.text import CountVectorizer
from sklearn.feature_extraction.text import ENGLISH_STOP_WORDS
from umap import UMAP

AKAR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(AKAR, "scripts"))
from lib.arcadedb import ARCADEDB_AUTH, ARCADEDB_URL  # noqa: E402

EMBED_MODEL = "paraphrase-multilingual-MiniLM-L12-v2"
BATCH_SIZE = 300
# Cache embedding (di luar repo): fit ulang tidak perlu menghitung ulang vektor.
CACHE_EMB = os.path.join(AKAR, "cache_embedding_abstrak.npy")
CACHE_KEY = os.path.join(AKAR, "cache_embedding_abstrak_keys.txt")

# Stopword Indonesia. Tanpa ini topik bernama "yang dan untuk pada".
STOPWORDS_ID = """
ada adalah adanya adapun agar akan akhir akhirnya aku antara apa apabila
apakah artinya atas atau ataupun bagaimana bagi bahkan bahwa baik banyak
bagian banyaknya baru bawah beberapa begitu belum benar berada berapa
berbagai berikut berupa besar bila bisa boleh buat bukan bukanlah cukup
cara dahulu dalam dan dapat dari daripada demikian dengan di dia diri
dirinya dll dsb dua enam empat guna hal hampir hanya harus hingga ia ialah
ingin ini itu jadi jelas jika juga jumlah kali kalau kami kamu kan karena
ke kecuali kedua keduanya kelima keempat kemudian kepada ketiga ketika
kita kurang lagi lain lainnya lalu lama lebih lima maka makin mampu masih
masing maupun melalui memang mempunyai menjadi menuju menurut mereka
merupakan meski meskipun mungkin nya oleh pada padahal paling para pasti
per pernah pertama pula pun rata saat saja sama sampai sangat satu saya
sebab sebagai sebagian sebanyak sebelum sebuah secara sedang sedangkan
sehingga sejak sekali sekarang selain selama seluruh sementara semua
sendiri seperti sering serta sesuai sesudah setelah setiap setiap sini
suatu sudah supaya tadi tahu tak tanpa tapi telah tentang tentu terdapat
terhadap terjadi termasuk tersebut tetapi tetap tiap tidak tiga tujuh
untuk waktu walaupun yaitu yakni yang
penelitian peneliti diteliti meneliti bertujuan tujuan hasil hasilnya
menunjukkan menunjukan diperoleh didapatkan dilakukan melakukan
berdasarkan menggunakan digunakan penggunaan pengaruh terhadapnya
kesimpulan disimpulkan saran abstrak abstract nilai
kajian studi metode cara teknik proses jenis tingkat jumlah bentuk
sedangkan didapat dihasilkan menghasilkan memberikan diberikan
""".split()

# Stopword akademik Inggris. Bawaan sklearn hanya kata fungsi; tanpa ini
# label topik menjadi "research, study, analysis, using, based".
STOPWORDS_EN_AKADEMIK = """
research researcher researchers study studies studied analysis analyses
analyze analyzed analyzing analytical using used use uses useful based
approach approaches paper papers article articles journal conducted conduct
aim aims aimed method methods methodology model models modeling modelling
result results resulting obtained obtain show shows showed shown found
findings finding propose proposed proposes present presented presents
develop developed developing development evaluate evaluated evaluation
test tested testing case cases new high low higher lower different various
several significant significantly indicate indicates indicated suggest
suggests therefore however according respectively applied apply
implementation implemented implement performed perform performance
purpose objective objectives background conclusion conclusions discussion
literature review previous current furthermore moreover addition
percent value values total number numbers level levels type types
""".split()

# Nama tempat yang muncul di hampir semua topik.
STOPWORDS_KORPUS = """
indonesia indonesian indonesias jakarta sumatera sumatra jawa java bali
malang surabaya bandung yogyakarta universitas university brin lipi
""".split()

STOPWORDS = (list(ENGLISH_STOP_WORDS) + STOPWORDS_ID
             + STOPWORDS_EN_AKADEMIK + STOPWORDS_KORPUS)

# Token diawali huruf dan minimal 3 karakter (membuang angka dan token pendek).
POLA_TOKEN = r"(?u)\b[a-zA-Z][a-zA-Z-]{2,}\b"

Q_AMBIL_PUBLIKASI = """
MATCH (pub:Publikasi)
WHERE pub.abstrak IS NOT NULL AND pub.abstrak <> ''
RETURN pub.dedup_key AS dedup_key, pub.judul AS judul, pub.abstrak AS abstrak
"""

Q_BUAT_TOPIK = """
UNWIND $rows AS row
MERGE (t:Topik {topik_id: row.topik_id})
  SET t.nama = row.nama, t.sumber = 'bertopic',
      t.kata_kunci = row.kata_kunci, t.jumlah_dok = row.jumlah_dok
"""

Q_TULIS_MEMBAHAS = """
UNWIND $rows AS row
MATCH (pub:Publikasi {dedup_key: row.dedup_key})
MATCH (t:Topik {topik_id: row.topik_id})
MERGE (pub)-[m:MEMBAHAS {sumber: 'bertopic'}]->(t)
  SET m.skor = row.skor
"""


def jalankan_opencypher(command, params=None, timeout=180):
    body = {"language": "opencypher", "command": command}
    if params:
        body["params"] = params
    r = requests.post(ARCADEDB_URL, json=body, auth=ARCADEDB_AUTH, timeout=timeout)
    if r.status_code >= 400:
        raise RuntimeError(f"ArcadeDB error {r.status_code}: {r.text[:500]}")
    return r.json()


def batched(seq, n):
    for i in range(0, len(seq), n):
        yield seq[i:i + n]


def ambil_embedding(model, pubs, teks):
    """Embedding dari cache bila daftar publikasinya sama persis."""
    kunci = [p["dedup_key"] for p in pubs]
    if os.path.exists(CACHE_EMB) and os.path.exists(CACHE_KEY):
        with open(CACHE_KEY, encoding="utf-8") as f:
            kunci_lama = f.read().splitlines()
        if kunci_lama == kunci:
            print("      (pakai cache embedding)")
            return np.load(CACHE_EMB)
        print("      (cache tidak cocok, hitung ulang)")
    emb = model.encode(teks, show_progress_bar=True, batch_size=64)
    np.save(CACHE_EMB, emb)
    with open(CACHE_KEY, "w", encoding="utf-8") as f:
        f.write("\n".join(kunci))
    return emb


def main():
    ap = argparse.ArgumentParser()
    # min_topic_size 30 memberi 31 topik (satu topik menampung >1.200
    # publikasi); 10 memberi 127. Nilai 15 memberi 81 topik yang masih bisa
    # ditinjau satu per satu. Kalibrasi ulang bila korpus berubah banyak.
    ap.add_argument("--min-topic-size", type=int, default=15,
                    help="minimum dokumen per topik (makin kecil = makin banyak topik)")
    ap.add_argument("--semua", action="store_true",
                    help="tampilkan SELURUH topik, bukan 40 teratas")
    ap.add_argument("--dry-run", action="store_true",
                    help="fit + tampilkan topik, TIDAK menulis ke ArcadeDB")
    ap.add_argument("--biarkan-outlier", action="store_true",
                    help="jangan tugaskan ulang publikasi outlier ke topik terdekat")
    args = ap.parse_args()

    print("[1/5] Ambil Publikasi berabstrak dari ArcadeDB...")
    pubs = jalankan_opencypher(Q_AMBIL_PUBLIKASI, timeout=120)["result"]
    teks = [(p["judul"] or "") + ". " + (p["abstrak"] or "") for p in pubs]
    print(f"      {len(pubs)} publikasi.")

    print(f"[2/5] Embedding ({EMBED_MODEL})...")
    model = SentenceTransformer(EMBED_MODEL)
    emb = ambil_embedding(model, pubs, teks)

    print(f"[3/5] Fit BERTopic (min_topic_size={args.min_topic_size})...")
    t0 = time.time()
    topic_model = BERTopic(
        embedding_model=model,
        min_topic_size=args.min_topic_size,
        # random_state wajib: tanpa itu jumlah topik berubah antarjalan.
        umap_model=UMAP(n_neighbors=15, n_components=5, min_dist=0.0,
                        metric="cosine", random_state=42),
        # 1-2 gram, stopword ID+EN, kata di <5 dokumen dibuang.
        vectorizer_model=CountVectorizer(stop_words=STOPWORDS, ngram_range=(1, 2),
                                         min_df=5, token_pattern=POLA_TOKEN),
        # "informasi", "data", "aplikasi" ada di hampir semua topik. Bukan
        # stopword, karena bigram "sistem informasi" ikut hilang;
        # reduce_frequent_words menurunkan bobotnya saja.
        ctfidf_model=ClassTfidfTransformer(reduce_frequent_words=True),
        # KeyBERTInspired: label dipilih dari kemiripan semantik, lebih
        # bersih untuk dipetakan ke ASJC.
        representation_model=KeyBERTInspired(),
        calculate_probabilities=False,
        verbose=True,
    )
    topics, probs = topic_model.fit_transform(teks, embeddings=emb)
    print(f"      selesai ({time.time()-t0:.1f}s)")

    n_outlier_awal = int((np.array(topics) == -1).sum())
    if not args.biarkan_outlier and n_outlier_awal:
        # Pencilan HDBSCAN ditugaskan ke topik terdekat. m.skor tetap mencatat
        # kedekatan sebenarnya, jadi penugasan lemah bisa disaring.
        print(f"      {n_outlier_awal} outlier -> tugaskan ulang ke topik terdekat...")
        topics = topic_model.reduce_outliers(teks, topics, strategy="embeddings",
                                             embeddings=emb)
        topic_model.update_topics(
            teks, topics=topics,
            vectorizer_model=CountVectorizer(stop_words=STOPWORDS, ngram_range=(1, 2),
                                             min_df=5, token_pattern=POLA_TOKEN),
            ctfidf_model=ClassTfidfTransformer(reduce_frequent_words=True),
            representation_model=KeyBERTInspired(),
        )

    info = topic_model.get_topic_info()
    n_outlier = int((np.array(topics) == -1).sum())
    n_topik = len(info[info.Topic != -1])
    print(f"\n[4/5] {n_topik} topik ditemukan; "
          f"{n_outlier} publikasi outlier ({100*n_outlier/len(pubs):.1f}%)\n")

    print(f"{'id':>5} {'jml':>5}  kata kunci")
    print("-" * 100)
    # 40 topik cukup untuk sekilas; --semua menampilkan ekornya (penting saat
    # mengkalibrasi min_topic_size).
    batas = len(info) if args.semua else 40
    for _, r in info[info.Topic != -1].head(batas).iterrows():
        kata = ", ".join(w for w, _ in topic_model.get_topic(r.Topic)[:8])
        print(f"{r.Topic:5d} {r.Count:5d}  {kata[:88]}")
    if n_topik > batas:
        print(f"      ... dan {n_topik - batas} topik lain (pakai --semua)")

    if args.dry_run:
        print("\n[DRY-RUN] Tidak menulis ke ArcadeDB.")
        return

    print("\n[5/5] Menulis Topik + relasi MEMBAHAS ke ArcadeDB...")
    topik_rows, nama_topik = [], {}
    for _, r in info[info.Topic != -1].iterrows():
        kata = [w for w, _ in topic_model.get_topic(r.Topic)[:10]]
        nama = ", ".join(kata[:4])
        nama_topik[r.Topic] = nama
        topik_rows.append({
            "topik_id": f"bt_{r.Topic}", "nama": nama,
            "kata_kunci": ", ".join(kata), "jumlah_dok": int(r.Count),
        })
    jalankan_opencypher(Q_BUAT_TOPIK, params={"rows": topik_rows})
    print(f"      {len(topik_rows)} node Topik.")

    # skor = kosinus dokumen ke centroid topiknya.
    rel_rows = []
    emb_norm = emb / np.linalg.norm(emb, axis=1, keepdims=True)
    for tid in nama_topik:
        idx = [i for i, t in enumerate(topics) if t == tid]
        centroid = emb_norm[idx].mean(axis=0)
        centroid /= np.linalg.norm(centroid)
        for i in idx:
            rel_rows.append({
                "dedup_key": pubs[i]["dedup_key"], "topik_id": f"bt_{tid}",
                "skor": round(float(emb_norm[i] @ centroid), 4),
            })

    total = 0
    for chunk in batched(rel_rows, BATCH_SIZE):
        jalankan_opencypher(Q_TULIS_MEMBAHAS, params={"rows": chunk})
        total += len(chunk)
        print(f"      ...{total}/{len(rel_rows)} relasi MEMBAHAS", end="\r")

    n_t = jalankan_opencypher(
        "MATCH (t:Topik {sumber:'bertopic'}) RETURN count(t) AS n")["result"][0]["n"]
    n_r = jalankan_opencypher(
        "MATCH ()-[r:MEMBAHAS {sumber:'bertopic'}]->() RETURN count(r) AS n"
    )["result"][0]["n"]
    print(f"\n\nSelesai. Topik bertopic: {n_t}, relasi MEMBAHAS bertopic: {n_r}")


if __name__ == "__main__":
    main()
