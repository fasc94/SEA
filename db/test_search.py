"""
Prueba rápida de búsqueda semántica sobre el índice ya construido.

Uso:
    python db/test_search.py
    python db/test_search.py "tu pregunta aquí"
"""
from __future__ import annotations

import os
import sqlite3
import sys
from pathlib import Path

import numpy as np
from dotenv import load_dotenv

load_dotenv()

ROOT = Path(__file__).resolve().parent.parent
DB_PATH = ROOT / "data" / "seia.db"
INDEX_PATH = ROOT / "data" / "seia.index"

PREGUNTAS_PRUEBA = [
    "¿qué dice el SEA sobre el efecto sombra en parques eólicos?",
    "¿cómo se evalúa el ruido en proyectos de energía?",
    "¿cuáles son las consideraciones para proyectos de litio?",
    "¿qué guías existen sobre participación ciudadana?",
]


def buscar(pregunta: str, k: int = 5):
    import faiss
    import voyageai

    print(f"\n{'=' * 70}")
    print(f"  PREGUNTA: {pregunta}")
    print("=" * 70)

    # 1. Embedding de la pregunta (input_type='query', no 'document')
    vo = voyageai.Client()
    model = os.getenv("VOYAGE_MODEL", "voyage-3")
    q_emb = vo.embed(texts=[pregunta], model=model, input_type="query").embeddings[0]
    q_np = np.asarray([q_emb], dtype="float32")
    faiss.normalize_L2(q_np)

    # 2. Búsqueda en FAISS
    index = faiss.read_index(str(INDEX_PATH))
    sims, ids = index.search(q_np, k)
    sims = sims[0]
    ids = ids[0]

    # 3. Traer textos + metadatos de SQLite
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    cur = conn.cursor()

    for rank, (faiss_id, sim) in enumerate(zip(ids, sims), start=1):
        row = cur.execute("""
            SELECT c.text, c.page_start, c.chunk_index,
                   d.titulo, d.categoria, d.anio, d.url_pdf
            FROM chunks c
            JOIN documentos d ON d.id = c.documento_id
            WHERE c.faiss_id = ?
        """, (int(faiss_id),)).fetchone()
        if not row:
            continue

        print(f"\n  [{rank}]  similitud: {sim:.3f}  ({row['categoria']}, {row['anio']})")
        print(f"  Doc: {row['titulo'][:90]}")
        print(f"  Página ~{row['page_start']}, chunk #{row['chunk_index']}")
        snippet = row["text"][:300].replace("\n", " ").strip()
        print(f"  → {snippet}...")
    conn.close()


def main():
    if len(sys.argv) > 1:
        buscar(" ".join(sys.argv[1:]))
    else:
        for q in PREGUNTAS_PRUEBA:
            buscar(q, k=3)


if __name__ == "__main__":
    main()
