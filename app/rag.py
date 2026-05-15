"""
Lógica RAG del buscador SEA.

Tiene dos funciones públicas:

    retrieve(pregunta, k, filtros) -> [chunk, ...]
        Embedea la pregunta, busca en FAISS, trae texto y metadatos.

    answer(pregunta, k, filtros) -> {"texto": ..., "fuentes": [...]}
        Hace retrieve y luego pasa los chunks a Claude para generar
        una respuesta natural con citas.

Las conexiones a FAISS / SQLite y los clientes de Voyage / Anthropic
se cachean con lru_cache para que cada llamada sea rápida.
"""
from __future__ import annotations

import os
import sqlite3
from dataclasses import dataclass, field, asdict
from functools import lru_cache
from pathlib import Path
from typing import Optional

import numpy as np
from dotenv import load_dotenv

load_dotenv()

ROOT = Path(__file__).resolve().parent.parent
DB_PATH = ROOT / "data" / "seia.db"
INDEX_PATH = ROOT / "data" / "seia.index"

VOYAGE_MODEL = os.getenv("VOYAGE_MODEL", "voyage-3")
ANTHROPIC_MODEL = os.getenv("ANTHROPIC_MODEL", "claude-sonnet-4-5")


# --------------------- Modelos de datos ---------------------

@dataclass
class Chunk:
    """Un chunk recuperado con su contexto de documento."""
    chunk_id: int
    faiss_id: int
    similitud: float
    text: str
    page_start: Optional[int]
    titulo: str
    categoria: str
    anio: Optional[int]
    url_pdf: str
    tipo: str


@dataclass
class Respuesta:
    """Lo que devuelve answer() para la UI."""
    pregunta: str
    texto: str
    fuentes: list[Chunk] = field(default_factory=list)


# --------------------- Recursos cacheados ---------------------

@lru_cache(maxsize=1)
def get_faiss_index():
    import faiss
    if not INDEX_PATH.exists():
        raise FileNotFoundError(
            f"No existe {INDEX_PATH}. Construye el índice con db/build_index.py"
        )
    return faiss.read_index(str(INDEX_PATH))


@lru_cache(maxsize=1)
def get_db_connection():
    if not DB_PATH.exists():
        raise FileNotFoundError(
            f"No existe {DB_PATH}. Construye la BD con db/build_index.py"
        )
    conn = sqlite3.connect(DB_PATH, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    return conn


@lru_cache(maxsize=1)
def get_voyage_client():
    import voyageai
    if not os.getenv("VOYAGE_API_KEY"):
        raise RuntimeError("VOYAGE_API_KEY no definida en .env")
    return voyageai.Client()


@lru_cache(maxsize=1)
def get_anthropic_client():
    from anthropic import Anthropic
    if not os.getenv("ANTHROPIC_API_KEY"):
        raise RuntimeError("ANTHROPIC_API_KEY no definida en .env")
    return Anthropic()


@lru_cache(maxsize=1)
def get_facets() -> dict:
    """Categorías, años y tipos únicos para llenar los filtros de la UI."""
    conn = get_db_connection()
    cats = [r[0] for r in conn.execute(
        "SELECT DISTINCT categoria FROM documentos WHERE categoria<>'' ORDER BY categoria"
    )]
    anios = [r[0] for r in conn.execute(
        "SELECT DISTINCT anio FROM documentos WHERE anio IS NOT NULL ORDER BY anio DESC"
    )]
    return {"categorias": cats, "anios": anios}


# --------------------- Retrieval ---------------------

def retrieve(
    pregunta: str,
    k: int = 6,
    categoria: Optional[str] = None,
    anio_desde: Optional[int] = None,
    anio_hasta: Optional[int] = None,
    over_fetch: int = 4,
) -> list[Chunk]:
    """
    Devuelve los top-k chunks más relevantes para la pregunta.
    Filtros opcionales por categoría y rango de años.

    'over_fetch' = factor para sobre-pedir a FAISS antes de filtrar en SQL.
    Si pedimos 6 chunks finales pero hay filtros activos, traemos 6*4=24
    y luego filtramos, para no quedarnos cortos.
    """
    import faiss

    # 1. Embedding de la pregunta (input_type='query' es crítico para Voyage)
    vo = get_voyage_client()
    emb = vo.embed(texts=[pregunta], model=VOYAGE_MODEL, input_type="query").embeddings[0]
    q = np.asarray([emb], dtype="float32")
    faiss.normalize_L2(q)

    # 2. Búsqueda inicial en FAISS
    index = get_faiss_index()
    n_fetch = k * over_fetch if (categoria or anio_desde or anio_hasta) else k
    n_fetch = min(n_fetch, index.ntotal)
    sims, ids = index.search(q, n_fetch)

    # 3. Construir resultados desde SQLite (en orden de similitud)
    conn = get_db_connection()
    placeholders = ",".join("?" * len(ids[0]))
    rows = conn.execute(f"""
        SELECT c.id           AS chunk_id,
               c.faiss_id     AS faiss_id,
               c.text         AS text,
               c.page_start   AS page_start,
               d.titulo, d.categoria, d.anio, d.url_pdf, d.tipo
          FROM chunks c
          JOIN documentos d ON d.id = c.documento_id
         WHERE c.faiss_id IN ({placeholders})
    """, [int(i) for i in ids[0]]).fetchall()

    # Mapear faiss_id → fila y mantener el orden de FAISS
    row_by_id = {r["faiss_id"]: r for r in rows}
    sim_by_id = {int(fid): float(sim) for fid, sim in zip(ids[0], sims[0])}

    chunks: list[Chunk] = []
    for faiss_id in ids[0]:
        row = row_by_id.get(int(faiss_id))
        if not row:
            continue
        if categoria and row["categoria"] != categoria:
            continue
        if anio_desde is not None and (row["anio"] or 0) < anio_desde:
            continue
        if anio_hasta is not None and (row["anio"] or 9999) > anio_hasta:
            continue
        chunks.append(Chunk(
            chunk_id=row["chunk_id"],
            faiss_id=int(faiss_id),
            similitud=sim_by_id[int(faiss_id)],
            text=row["text"],
            page_start=row["page_start"],
            titulo=row["titulo"],
            categoria=row["categoria"],
            anio=row["anio"],
            url_pdf=row["url_pdf"],
            tipo=row["tipo"],
        ))
        if len(chunks) >= k:
            break
    return chunks


# --------------------- Generación con Claude ---------------------

SYSTEM_PROMPT = """Eres un asistente experto en evaluación de impacto ambiental \
en Chile, especializado en la normativa y documentación del Servicio de \
Evaluación Ambiental (SEA).

Tu tarea es responder preguntas usando EXCLUSIVAMENTE los fragmentos de \
documentos oficiales del SEA que te proporciono. Reglas:

1. Si la información necesaria no está en los fragmentos, responde literalmente: \
"No tengo información suficiente sobre eso en los documentos del SEA cargados." \
No inventes datos ni completes con conocimiento general.

2. Cuando uses información de un fragmento, cita la fuente al final de la \
oración o párrafo así: [doc N] donde N es el número del fragmento. Ejemplo: \
"El criterio establece distancias mínimas de 300 metros [doc 2]."

3. Responde en español, con tono técnico pero claro, en estilo de respuesta \
profesional (no en formato de carta).

4. Si la pregunta es ambigua o muy amplia, ofrece una respuesta acotada e \
indica cómo el usuario podría reformularla.

5. NO repitas literalmente los fragmentos; sintetiza y reformula con tus \
propias palabras, citando."""


def _build_user_message(pregunta: str, chunks: list[Chunk]) -> str:
    if not chunks:
        return (
            "No se encontraron fragmentos relevantes en los documentos del SEA "
            "para esta pregunta. Indícale al usuario que no hay información.\n\n"
            f"PREGUNTA: {pregunta}"
        )

    bloques = []
    for i, ch in enumerate(chunks, start=1):
        cabecera = f"[doc {i}] {ch.titulo} ({ch.categoria}, {ch.anio})"
        if ch.page_start:
            cabecera += f" · página ~{ch.page_start}"
        bloques.append(f"{cabecera}\n{ch.text}")

    fragmentos = "\n\n---\n\n".join(bloques)
    return (
        f"FRAGMENTOS DE DOCUMENTOS DEL SEA:\n\n{fragmentos}\n\n"
        f"===\n\nPREGUNTA: {pregunta}"
    )


def answer(
    pregunta: str,
    k: int = 6,
    categoria: Optional[str] = None,
    anio_desde: Optional[int] = None,
    anio_hasta: Optional[int] = None,
    max_tokens: int = 1024,
) -> Respuesta:
    """Pipeline RAG completo: retrieve → generate."""
    chunks = retrieve(
        pregunta, k=k,
        categoria=categoria,
        anio_desde=anio_desde,
        anio_hasta=anio_hasta,
    )

    client = get_anthropic_client()
    resp = client.messages.create(
        model=ANTHROPIC_MODEL,
        max_tokens=max_tokens,
        system=SYSTEM_PROMPT,
        messages=[
            {"role": "user", "content": _build_user_message(pregunta, chunks)}
        ],
    )
    texto = "".join(
        block.text for block in resp.content if getattr(block, "type", None) == "text"
    ).strip()

    return Respuesta(pregunta=pregunta, texto=texto, fuentes=chunks)


if __name__ == "__main__":
    # smoke test
    import sys
    q = " ".join(sys.argv[1:]) or "¿qué dice el SEA sobre el efecto sombra en parques eólicos?"
    r = answer(q, k=5)
    print("=" * 70)
    print(r.texto)
    print("\n--- Fuentes ---")
    for i, f in enumerate(r.fuentes, 1):
        print(f"  [{i}] {f.titulo}  ({f.categoria}, {f.anio})  sim={f.similitud:.3f}")
        print(f"      {f.url_pdf}")
