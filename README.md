# Buscador IA — Circulares y Guías del SEA Chile

Plataforma de búsqueda con IA sobre la documentación oficial del **Servicio de Evaluación Ambiental (SEA) de Chile**: guías, criterios de evaluación, instructivos y circulares.

## Arquitectura

```
SCRAPER  ──▶  BASE DE DATOS  ──▶  APP STREAMLIT
(Python)      SQLite + FAISS       (Buscador RAG)
```

## Estructura del proyecto

```
SEA/
├── scraper/                       # Fase 1: Ingesta de fuentes del SEA
│   ├── load_excel_index.py        # Guías + criterios desde Excel oficial (recomendado)
│   ├── scrape_guias.py            # Guías y criterios desde el buscador HTML (backup)
│   ├── scrape_instructivos.py     # Instructivos por año (no están en el Excel)
│   ├── download_pdfs.py           # Descarga de los PDFs
│   └── extract_text.py            # Extrae texto de los PDFs
├── db/                       # Fase 2: Base de datos
│   ├── schema.sql
│   └── build_index.py        # Genera embeddings + FAISS
├── app/                      # Fase 4: Aplicación web
│   └── streamlit_app.py
├── data/
│   ├── metadata/             # CSV/JSON con metadatos scrapeados
│   ├── pdfs/                 # PDFs descargados
│   ├── text/                 # Texto extraído de cada PDF
│   └── seia.db               # Base de datos SQLite
├── .env.example
├── requirements.txt
└── README.md
```

## Fases

1. **Scraper** — Extrae listados desde sea.gob.cl, descarga PDFs y extrae texto.
2. **Base de datos** — SQLite con metadatos + FAISS con embeddings.
3. **Indexación** — Chunks + embeddings (OpenAI o Anthropic).
4. **App** — Streamlit con búsqueda semántica + RAG con Claude.
5. **Despliegue** — Streamlit Community Cloud (gratis).

## Uso rápido

```bash
# 1. Instalar dependencias
pip install -r requirements.txt

# 2. Copiar y editar variables
cp .env.example .env
# (añadir tu ANTHROPIC_API_KEY)

# 3. Scrapear metadatos
python scraper/scrape_guias.py
python scraper/scrape_instructivos.py

# 4. Descargar PDFs y extraer texto
python scraper/download_pdfs.py
python scraper/extract_text.py

# 5. Construir índice vectorial
python db/build_index.py

# 6. Lanzar app localmente
streamlit run app/streamlit_app.py
```

## Despliegue en Streamlit Community Cloud

1. Sube el código a un repositorio público en GitHub.
2. En https://share.streamlit.io conecta tu cuenta de GitHub y selecciona el repo.
3. Configura:
   - **Main file path**: `app/streamlit_app.py`
   - **Python version**: 3.11
4. En *Settings → Secrets*, pega el contenido de `.streamlit/secrets.toml.example`
   con tus claves reales.
5. *Deploy*. La app queda disponible en `https://<tu-app>.streamlit.app`.

Los archivos `data/seia.db` y `data/seia.index` se versionan junto con el código,
por lo que la app despliega lista para responder consultas. Los PDFs originales
NO se suben (están en `.gitignore`) — la app referencia las URLs originales de
sea.gob.cl.

## Fuentes oficiales

- Guías y criterios: https://www.sea.gob.cl/documentacion/guias-y-criterios
- Instructivos: https://www.sea.gob.cl/instructivos-para-la-evaluacion-del-impacto-ambiental
