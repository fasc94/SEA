-- Esquema de la base de datos del buscador SEA.
-- Dos tablas: documentos (un PDF = una fila) y chunks (trozos de texto + ID FAISS).

PRAGMA foreign_keys = ON;

-- Cada PDF descargado del SEA
CREATE TABLE IF NOT EXISTS documentos (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    pdf_name    TEXT    NOT NULL UNIQUE,   -- nombre del archivo (hash.pdf)
    titulo      TEXT    NOT NULL,
    tipo        TEXT,                       -- 'guia_o_criterio' | 'instructivo'
    categoria   TEXT,                       -- p. ej. "Guías de descripción de proyectos"
    anio        INTEGER,
    url_pdf     TEXT,                       -- enlace original al PDF en sea.gob.cl
    vigencia    TEXT,                       -- "Vigente" / "No vigente"
    tematicas   TEXT,                       -- temas del Excel del SEA
    hoja        TEXT,                       -- "Guías" | "Criterios de Evaluación" | NULL
    fuente      TEXT,                       -- "excel_oficial_sea" | "scraper_html" | etc.
    n_chunks    INTEGER NOT NULL DEFAULT 0
);

CREATE INDEX IF NOT EXISTS idx_doc_anio       ON documentos(anio);
CREATE INDEX IF NOT EXISTS idx_doc_categoria  ON documentos(categoria);
CREATE INDEX IF NOT EXISTS idx_doc_tipo       ON documentos(tipo);


-- Cada chunk es un trozo de ~500 tokens, con un ID que mapea 1:1 al índice FAISS
CREATE TABLE IF NOT EXISTS chunks (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    documento_id   INTEGER NOT NULL,
    chunk_index    INTEGER NOT NULL,       -- orden del chunk dentro del documento (0, 1, 2, ...)
    page_start     INTEGER,                -- página del PDF donde empieza (aprox.)
    n_tokens       INTEGER,                -- estimado
    text           TEXT    NOT NULL,
    faiss_id       INTEGER NOT NULL UNIQUE, -- posición en el índice FAISS (0-based)
    FOREIGN KEY (documento_id) REFERENCES documentos(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_chunks_doc    ON chunks(documento_id);
CREATE INDEX IF NOT EXISTS idx_chunks_faiss  ON chunks(faiss_id);


-- Metadatos del propio índice (modelo de embeddings, fecha de construcción, etc.)
CREATE TABLE IF NOT EXISTS index_meta (
    key    TEXT PRIMARY KEY,
    value  TEXT
);
