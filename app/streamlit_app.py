"""
Buscador IA del SEA - Interfaz Streamlit.

Uso local:
    streamlit run app/streamlit_app.py

Despliegue:
    Streamlit Community Cloud — las claves van en Settings → Secrets
"""
from __future__ import annotations

import os
import sqlite3
import sys
from pathlib import Path

import streamlit as st

# --- Bridge entre Streamlit secrets y os.environ (debe ir ANTES de importar rag) ---
# Localmente: rag.py llama a load_dotenv() y lee del archivo .env
# En Streamlit Cloud: secrets vive en st.secrets, lo pasamos a os.environ aquí
try:
    for _key in ("ANTHROPIC_API_KEY", "VOYAGE_API_KEY",
                 "ANTHROPIC_MODEL", "VOYAGE_MODEL", "VOYAGE_TIER"):
        if _key in st.secrets:
            os.environ[_key] = str(st.secrets[_key])
except (FileNotFoundError, st.errors.StreamlitSecretNotFoundError):
    pass  # corriendo en local, usa .env

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app.rag import answer, get_db_connection, get_facets


# ============================================================
# Configuración de la página
# ============================================================
st.set_page_config(
    page_title="Buscador IA · SEA Chile",
    page_icon="🌱",
    layout="wide",
)


# ============================================================
# Estado de la base
# ============================================================
@st.cache_data(show_spinner=False)
def stats():
    conn = get_db_connection()
    n_docs = conn.execute("SELECT COUNT(*) FROM documentos").fetchone()[0]
    n_chunks = conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]
    meta = {row[0]: row[1] for row in conn.execute("SELECT key, value FROM index_meta")}
    return {"n_docs": n_docs, "n_chunks": n_chunks, **meta}


# ============================================================
# Sidebar: filtros + info
# ============================================================
with st.sidebar:
    st.markdown("### Filtros")
    facetas = get_facets()

    categoria_sel = st.selectbox(
        "Categoría",
        ["Todas"] + facetas["categorias"],
        index=0,
    )
    categoria_filtro = None if categoria_sel == "Todas" else categoria_sel

    anios = facetas["anios"]
    if anios:
        anio_min, anio_max = min(anios), max(anios)
        anio_rango = st.slider(
            "Rango de años",
            min_value=anio_min, max_value=anio_max,
            value=(anio_min, anio_max),
        )
    else:
        anio_rango = (None, None)

    st.markdown("### Ajustes")
    k_chunks = st.slider("Fragmentos a recuperar", 3, 12, 6,
                          help="Más fragmentos = más contexto para Claude (y más costo).")

    st.markdown("---")
    s = stats()
    st.markdown("### Estado del índice")
    st.metric("Documentos", s["n_docs"])
    st.metric("Fragmentos", s["n_chunks"])
    st.caption(f"Modelo: `{s.get('model', '?')}`")
    st.caption(f"Construido: {s.get('built_at', '?')}")


# ============================================================
# Cuerpo principal
# ============================================================
st.title("Buscador IA · Guías y Criterios del SEA")
st.caption(
    "Hace búsqueda semántica + respuesta con citas sobre documentos oficiales "
    "del Servicio de Evaluación Ambiental de Chile."
)

# Estado de la sesión: última respuesta
if "ultima" not in st.session_state:
    st.session_state.ultima = None

# Ejemplos de preguntas
with st.expander("💡 Ejemplos de preguntas", expanded=False):
    ejemplos = [
        "¿Cómo se evalúan los impactos sobre aves y quirópteros en parques eólicos?",
        "¿Qué metodología debe usarse para la consideración de impactos acumulativos?",
        "¿Cuáles son los requisitos para describir el área de influencia de un proyecto?",
        "¿Qué dice el SEA sobre cambio climático en la evaluación ambiental?",
        "¿Cómo se mide el ruido submarino en proyectos costeros?",
    ]
    cols = st.columns(2)
    for i, e in enumerate(ejemplos):
        if cols[i % 2].button(e, key=f"ej_{i}", use_container_width=True):
            st.session_state.pregunta_pendiente = e

# Caja de entrada
pregunta_default = st.session_state.pop("pregunta_pendiente", "")
pregunta = st.text_area(
    "Tu pregunta",
    value=pregunta_default,
    placeholder="Escribe tu consulta sobre evaluación ambiental...",
    height=100,
)

cols = st.columns([1, 1, 4])
buscar = cols[0].button("Buscar", type="primary", use_container_width=True)
limpiar = cols[1].button("Limpiar", use_container_width=True)
if limpiar:
    st.session_state.ultima = None
    st.rerun()


# ============================================================
# Procesamiento
# ============================================================
if buscar and pregunta.strip():
    with st.spinner("Buscando documentos relevantes y consultando a Claude..."):
        try:
            resp = answer(
                pregunta=pregunta.strip(),
                k=k_chunks,
                categoria=categoria_filtro,
                anio_desde=anio_rango[0],
                anio_hasta=anio_rango[1],
            )
            st.session_state.ultima = resp
        except Exception as e:
            st.error(f"Error: {e}")


# ============================================================
# Visualización de la respuesta
# ============================================================
if st.session_state.ultima:
    r = st.session_state.ultima

    st.markdown("---")
    st.markdown(f"### Respuesta")
    st.markdown(r.texto)

    st.markdown("---")
    st.markdown(f"### Fuentes ({len(r.fuentes)} fragmentos)")

    # Agrupar fragmentos por documento para que sea más legible
    by_doc: dict[str, list] = {}
    for ch in r.fuentes:
        by_doc.setdefault(ch.titulo, []).append(ch)

    for doc_title, chs in by_doc.items():
        primer = chs[0]
        encabezado = f"📄 **{doc_title}**"
        meta_line = f"_{primer.categoria} · {primer.anio}_ · "
        meta_line += f"[Ver PDF original]({primer.url_pdf})"

        with st.expander(encabezado, expanded=False):
            st.markdown(meta_line)
            for ch in chs:
                etq = f"**[doc {r.fuentes.index(ch) + 1}]**  similitud {ch.similitud:.2f}"
                if ch.page_start:
                    etq += f"  · página ~{ch.page_start}"
                st.markdown(etq)
                st.markdown(f"> {ch.text}")
                st.markdown("")


# ============================================================
# Pie
# ============================================================
st.markdown("---")
st.caption(
    "Las respuestas son generadas por Claude (Anthropic) a partir de documentos "
    "oficiales del SEA. Verifica siempre con los PDFs originales antes de usar "
    "la información en trámites o decisiones."
)
