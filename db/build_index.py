"""
Construye la base vectorial del buscador SEA.

Lee:
    data/text/*.txt          (texto extraído de los PDFs)
    data/metadata/pdf_map.json  (relación archivo → metadatos)

Produce:
    data/seia.db        SQLite con tablas documentos y chunks
    data/seia.index     Índice FAISS con los embeddings (1024-dim)

Estrategia:
    1. Carga metadatos
    2. Trocea cada texto en chunks de ~500 tokens con solapamiento
       (sentence-aware: respeta finales de frase)
    3. Envía los chunks a Voyage AI en lotes de 100 → embeddings
    4. Guarda todo: SQLite con metadatos + chunks, FAISS con vectores
       (los IDs FAISS son la columna 'faiss_id' en chunks → trazabilidad 1:1)

Uso:
    python db/build_index.py

Si lo vuelves a correr, RECONSTRUYE TODO desde cero (idempotente pero no
incremental — para 93 docs es cuestión de minutos).
"""
from __future__ import annotations

import json
import os
import re
import sqlite3
import sys
import time
from datetime import datetime
from pathlib import Path

import numpy as np
from dotenv import load_dotenv
from tqdm import tqdm

# --------------------- Configuración ---------------------

load_dotenv()

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data"
TEXT_DIR = DATA_DIR / "text"
META_DIR = DATA_DIR / "metadata"
DB_PATH = DATA_DIR / "seia.db"
INDEX_PATH = DATA_DIR / "seia.index"
SCHEMA_PATH = ROOT / "db" / "schema.sql"

# Chunking
TARGET_TOKENS = 500     # tamaño objetivo de cada chunk
OVERLAP_TOKENS = 100    # solapamiento entre chunks (para no perder contexto)
CHARS_PER_TOKEN = 4     # aproximación para español
TARGET_CHARS = TARGET_TOKENS * CHARS_PER_TOKEN
OVERLAP_CHARS = OVERLAP_TOKENS * CHARS_PER_TOKEN

# Voyage AI
VOYAGE_MODEL = os.getenv("VOYAGE_MODEL", "voyage-3")
EMBEDDING_DIM = 1024     # voyage-3

# Tier "free" (sin tarjeta de crédito): límites estrictos.
#   - 3 peticiones/minuto  → 22s entre llamadas (margen de seguridad)
#   - 10.000 tokens/minuto → máximo ~20 chunks/lote (500 tokens c/u)
# Tier "paid" (con tarjeta, igual gratis hasta 200M tokens/mes): límites altos.
VOYAGE_TIER = os.getenv("VOYAGE_TIER", "free").lower()
if VOYAGE_TIER == "paid":
    BATCH_SIZE = 100
    DELAY_SECONDS = 0.0
else:
    BATCH_SIZE = 20
    DELAY_SECONDS = 22.0


# --------------------- Chunking sentence-aware ---------------------

PAGE_MARKER_RE = re.compile(r"--- Página (\d+) ---")
# Separador de oraciones: punto/exclamación/interrogación + espacio, manteniendo
# la puntuación con el final de la oración anterior.
SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?])\s+(?=[A-ZÁÉÍÓÚÑ])")


def chunk_text(text: str) -> list[dict]:
    """
    Trocea un texto en chunks con solapamiento, respetando límites de oración
    y tracking de la página de inicio. Devuelve [{text, page_start}, ...]
    """
    chunks: list[dict] = []
    current_sents: list[str] = []
    current_len = 0
    current_page = 1
    chunk_start_page = 1

    # Partimos por marcadores de página (extract_text los inserta como "--- Página N ---")
    parts = PAGE_MARKER_RE.split(text)
    # PAGE_MARKER_RE.split deja [pre, page_num, text, page_num, text, ...]
    # Si no había marcadores, parts = [text]
    if len(parts) == 1:
        page_segments = [(1, parts[0])]
    else:
        # alternar: el primer elemento es lo que va ANTES del primer marcador (a veces vacío)
        page_segments = []
        if parts[0].strip():
            page_segments.append((1, parts[0]))
        for i in range(1, len(parts), 2):
            page = int(parts[i])
            content = parts[i + 1] if i + 1 < len(parts) else ""
            page_segments.append((page, content))

    for page_num, segment in page_segments:
        current_page = page_num
        # dividir en oraciones
        sentences = [s.strip() for s in SENTENCE_SPLIT_RE.split(segment) if s.strip()]

        for sent in sentences:
            if not current_sents:
                chunk_start_page = current_page

            if current_len + len(sent) > TARGET_CHARS and current_sents:
                # cerrar chunk actual
                chunks.append({
                    "text": " ".join(current_sents).strip(),
                    "page_start": chunk_start_page,
                })
                # preparar solapamiento: tomar las últimas oraciones hasta OVERLAP_CHARS
                overlap: list[str] = []
                overlap_len = 0
                for s in reversed(current_sents):
                    overlap.insert(0, s)
                    overlap_len += len(s)
                    if overlap_len >= OVERLAP_CHARS:
                        break
                current_sents = overlap
                current_len = overlap_len
                chunk_start_page = current_page

            current_sents.append(sent)
            current_len += len(sent) + 1  # +1 por el espacio

    if current_sents:
        chunks.append({
            "text": " ".join(current_sents).strip(),
            "page_start": chunk_start_page,
        })

    # Filtrar chunks demasiado cortos (probablemente basura de extracción)
    return [c for c in chunks if len(c["text"]) >= 100]


# --------------------- Base de datos ---------------------

def init_db() -> sqlite3.Connection:
    """Borra DB previa y crea una nueva con el schema."""
    if DB_PATH.exists():
        DB_PATH.unlink()
    if INDEX_PATH.exists():
        INDEX_PATH.unlink()

    conn = sqlite3.connect(DB_PATH)
    with SCHEMA_PATH.open(encoding="utf-8") as f:
        conn.executescript(f.read())
    conn.commit()
    return conn


def load_metadata() -> dict[str, dict]:
    """Devuelve {pdf_filename: meta_dict}"""
    pdf_map_path = META_DIR / "pdf_map.json"
    if not pdf_map_path.exists():
        raise FileNotFoundError(
            f"No existe {pdf_map_path}. Corre primero scraper/download_pdfs.py"
        )
    with pdf_map_path.open(encoding="utf-8") as f:
        pdf_map = json.load(f)

    # pdf_map tiene metadatos básicos. Lo enriquecemos con guias.json
    # para los campos extra que el Excel oficial provee (vigencia, tematicas, etc.).
    guias_path = META_DIR / "guias.json"
    if guias_path.exists():
        with guias_path.open(encoding="utf-8") as f:
            guias = json.load(f)
        # indexar por URL
        url_to_extra = {g["url_pdf"]: g for g in guias}
        for fname, meta in pdf_map.items():
            extra = url_to_extra.get(meta.get("url_pdf"))
            if extra:
                meta["vigencia"] = extra.get("vigencia", "")
                meta["tematicas"] = extra.get("tematicas", "")
                meta["hoja"] = extra.get("hoja", "")
                meta["fuente"] = extra.get("fuente", "")

    return pdf_map


# --------------------- Pipeline principal ---------------------

def build():
    print("=" * 60)
    print(" Construcción del índice vectorial del buscador SEA")
    print("=" * 60)

    # 0. API key check
    if not os.getenv("VOYAGE_API_KEY"):
        sys.exit("ERROR: VOYAGE_API_KEY no está definida. Edita el archivo .env")

    # 1. Inicializar DB
    print("\n[1/5] Inicializando base de datos...")
    conn = init_db()
    cur = conn.cursor()

    # 2. Cargar metadatos
    print("\n[2/5] Cargando metadatos...")
    pdf_map = load_metadata()
    print(f"      {len(pdf_map)} documentos en pdf_map.json")

    # 3. Chunking de todos los textos
    print("\n[3/5] Troceando textos...")
    text_files = sorted(TEXT_DIR.glob("*.txt"))
    if not text_files:
        sys.exit(f"ERROR: No hay .txt en {TEXT_DIR}. Corre scraper/extract_text.py")

    # cada item: (doc_row_id, chunk_index, page_start, text)
    all_chunks: list[tuple[int, int, int, str]] = []

    for txt_path in tqdm(text_files, desc="      Documentos"):
        pdf_name = txt_path.stem + ".pdf"
        meta = pdf_map.get(pdf_name)
        if not meta:
            continue  # text sin metadata, ignorar

        text = txt_path.read_text(encoding="utf-8")
        if len(text.strip()) < 200:
            continue  # texto demasiado corto (PDF escaneado, etc.)

        chunks = chunk_text(text)
        if not chunks:
            continue

        # Insertar el documento
        cur.execute(
            """INSERT INTO documentos
               (pdf_name, titulo, tipo, categoria, anio, url_pdf,
                vigencia, tematicas, hoja, fuente, n_chunks)
               VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
            (
                pdf_name,
                meta.get("titulo", "")[:500],
                meta.get("tipo", ""),
                meta.get("categoria", ""),
                meta.get("anio"),
                meta.get("url_pdf", ""),
                meta.get("vigencia", ""),
                meta.get("tematicas", ""),
                meta.get("hoja", ""),
                meta.get("fuente", ""),
                len(chunks),
            ),
        )
        doc_id = cur.lastrowid

        for i, ch in enumerate(chunks):
            all_chunks.append((doc_id, i, ch["page_start"], ch["text"]))

    conn.commit()
    n_docs = cur.execute("SELECT COUNT(*) FROM documentos").fetchone()[0]
    print(f"      {n_docs} documentos indexados, {len(all_chunks)} chunks totales")
    if not all_chunks:
        sys.exit("ERROR: 0 chunks generados. Revisa que data/text/ tenga contenido.")

    # 4. Embeddings con Voyage AI (en lotes)
    print(f"\n[4/5] Generando embeddings con {VOYAGE_MODEL} (tier: {VOYAGE_TIER})...")
    n_batches = (len(all_chunks) + BATCH_SIZE - 1) // BATCH_SIZE
    eta_min = (n_batches * DELAY_SECONDS) / 60 if DELAY_SECONDS else (n_batches * 3) / 60
    print(f"      {n_batches} lotes de {BATCH_SIZE} chunks, ETA ≈ {eta_min:.1f} min")
    if VOYAGE_TIER == "free":
        print(f"      (Si quieres ir más rápido: agrega tarjeta en voyageai.com y")
        print(f"       define VOYAGE_TIER=paid en .env — los 200M tokens gratis siguen vigentes)")

    import voyageai
    vo = voyageai.Client()

    all_embeddings: list[list[float]] = []
    bar = tqdm(total=len(all_chunks), desc="      Chunks embebidos")

    for batch_idx, batch_start in enumerate(range(0, len(all_chunks), BATCH_SIZE)):
        batch = all_chunks[batch_start : batch_start + BATCH_SIZE]
        texts = [c[3] for c in batch]
        for attempt in range(5):
            try:
                result = vo.embed(
                    texts=texts,
                    model=VOYAGE_MODEL,
                    input_type="document",
                )
                all_embeddings.extend(result.embeddings)
                break
            except Exception as e:
                msg = str(e)
                if "rate" in msg.lower() or "RPM" in msg or "TPM" in msg:
                    wait = 30 * (attempt + 1)
                    bar.write(f"  ! Rate limit; esperando {wait}s y reintentando...")
                    time.sleep(wait)
                else:
                    bar.write(f"  ! Lote falló (intento {attempt + 1}): {e}")
                    if attempt == 4:
                        raise
                    time.sleep(5 * (attempt + 1))
        bar.update(len(batch))
        # Pausa entre lotes para respetar el rate limit (solo si quedan más)
        if DELAY_SECONDS and batch_idx + 1 < n_batches:
            time.sleep(DELAY_SECONDS)
    bar.close()

    assert len(all_embeddings) == len(all_chunks), "Embeddings ≠ chunks"

    # 5. Insertar chunks en SQLite + construir FAISS
    print("\n[5/5] Insertando chunks y construyendo FAISS...")
    import faiss

    embeddings_np = np.asarray(all_embeddings, dtype="float32")
    # Normalizar L2 para que IndexFlatIP equivalga a similitud coseno
    faiss.normalize_L2(embeddings_np)

    index = faiss.IndexFlatIP(EMBEDDING_DIM)
    index.add(embeddings_np)
    faiss.write_index(index, str(INDEX_PATH))

    rows = []
    for faiss_id, (doc_id, idx, page, text) in enumerate(all_chunks):
        n_tok = max(1, len(text) // CHARS_PER_TOKEN)
        rows.append((doc_id, idx, page, n_tok, text, faiss_id))
    cur.executemany(
        """INSERT INTO chunks
           (documento_id, chunk_index, page_start, n_tokens, text, faiss_id)
           VALUES (?,?,?,?,?,?)""",
        rows,
    )

    # Metadatos del índice
    cur.executemany(
        "INSERT INTO index_meta (key, value) VALUES (?, ?)",
        [
            ("model", VOYAGE_MODEL),
            ("dim", str(EMBEDDING_DIM)),
            ("n_vectors", str(len(all_chunks))),
            ("n_documents", str(n_docs)),
            ("target_tokens", str(TARGET_TOKENS)),
            ("overlap_tokens", str(OVERLAP_TOKENS)),
            ("built_at", datetime.now().isoformat(timespec="seconds")),
        ],
    )
    conn.commit()
    conn.close()

    # Resumen
    print("\n" + "=" * 60)
    print(" ✔ Listo")
    print("=" * 60)
    print(f"   Base de datos:  {DB_PATH}  ({DB_PATH.stat().st_size // 1024} KB)")
    print(f"   Índice FAISS:   {INDEX_PATH}  ({INDEX_PATH.stat().st_size // 1024} KB)")
    print(f"   Documentos:     {n_docs}")
    print(f"   Chunks:         {len(all_chunks)}")
    print(f"   Dimensión:      {EMBEDDING_DIM}")


if __name__ == "__main__":
    build()
