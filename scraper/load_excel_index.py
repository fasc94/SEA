"""
Loader del Índice oficial de documentos observables del SEA.

A diferencia del scraper HTML, esta fuente es:
  - Mantenida directamente por el SEA (autoritativa)
  - Más estable (URL pública, formato Excel)
  - Más rica en metadatos (incluye temáticas, resolución, fecha exacta, etc.)

Flujo:
  1. Visita https://www.sea.gob.cl/criterios-de-evaluacion-en-el-seia
  2. Busca el enlace al Excel "índice de documentos observables"
  3. Descarga el Excel a data/metadata/indice_oficial.xlsx
  4. Parsea las columnas con auto-detección (los headers pueden variar entre versiones)
  5. Guarda data/metadata/guias.{csv,json} con el mismo schema que produce
     scrape_guias.py — así el resto del pipeline funciona sin cambios.

Uso:
    python scraper/load_excel_index.py
"""
from __future__ import annotations

import csv
import json
import re
import unicodedata
from pathlib import Path
from urllib.parse import urljoin, unquote

import requests
from bs4 import BeautifulSoup
from openpyxl import load_workbook

BASE_URL = "https://www.sea.gob.cl"
# Páginas donde el SEA enlaza al Excel (cualquiera de las dos sirve)
INDEX_PAGES = [
    f"{BASE_URL}/criterios-de-evaluacion-en-el-seia",
    f"{BASE_URL}/guias-para-la-evaluacion-de-impacto-ambiental",
]

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data" / "metadata"
DATA_DIR.mkdir(parents=True, exist_ok=True)
EXCEL_PATH = DATA_DIR / "indice_oficial.xlsx"

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (compatible; SEA-Buscador-Bot/1.0; "
        "Proyecto educativo - contacto: tu-email@ejemplo.cl)"
    )
}


# -------------------- 1. Descubrir URL actual del Excel --------------------

def find_excel_url() -> str:
    """
    Recorre las páginas principales del SEA buscando el enlace al Excel del
    índice de documentos observables. La URL incluye la fecha de actualización
    (ej. .../2026/03/20/índice de guías y DT_20-03-2026b.xlsx), por lo que
    no podemos hardcodearla — la descubrimos cada vez.
    """
    for page_url in INDEX_PAGES:
        r = requests.get(page_url, headers=HEADERS, timeout=30)
        r.raise_for_status()
        soup = BeautifulSoup(r.text, "lxml")
        for a in soup.find_all("a", href=True):
            href = a["href"]
            text = a.get_text(" ", strip=True).lower()
            # El Excel siempre es .xlsx y el enlace dice "documentos observables"
            if href.lower().endswith(".xlsx") and "observables" in text:
                return urljoin(BASE_URL, href)
        # Fallback: cualquier xlsx con "índice" o "indice" en el texto
        for a in soup.find_all("a", href=True):
            href = a["href"]
            text = a.get_text(" ", strip=True).lower()
            if href.lower().endswith(".xlsx") and ("índice" in text or "indice" in text):
                return urljoin(BASE_URL, href)
    raise RuntimeError(
        "No se encontró el enlace al Excel de documentos observables. "
        "Es posible que el SEA haya cambiado la estructura de la página."
    )


# -------------------- 2. Descargar el Excel --------------------

def download_excel(url: str, dest: Path) -> None:
    print(f"  Descargando: {url}")
    with requests.get(url, headers=HEADERS, timeout=60, stream=True) as r:
        r.raise_for_status()
        with dest.open("wb") as f:
            for chunk in r.iter_content(chunk_size=64 * 1024):
                f.write(chunk)
    print(f"  ✔ Guardado en: {dest}  ({dest.stat().st_size // 1024} KB)")


# -------------------- 3. Parsear el Excel con auto-detección --------------------

def _normalize(s: str) -> str:
    """Quita tildes, mayúsculas y espacios para comparar headers."""
    s = unicodedata.normalize("NFKD", str(s))
    s = "".join(c for c in s if not unicodedata.combining(c))
    return s.lower().strip().replace(" ", "").replace("_", "")


# Mapeo: nuestro campo → palabras clave a buscar en los headers del Excel
# (ordenadas por prioridad — la primera que matchee gana).
# Headers reales del SEA: IDGuía, TIPO, AÑO PUBLICACIÓN, NOMBRE, RESOLUCIÓN,
# VIGENCIA, EXTRACTO EN EL DIARIO OFICIAL, AFICHE CIUDADANO
COLUMN_HINTS = {
    "titulo":     ["nombre", "titulo", "documento"],
    "categoria":  ["tipo", "categoria", "clasificacion"],
    "anio":       ["anopublicacion", "aniopublicacion", "publicacion", "anio", "ano", "year"],
    "resolucion": ["resolucion", "resol"],
    "vigencia":   ["vigencia", "vigente", "estado"],
    "extracto":   ["extracto"],
    "tematicas":  ["tematica", "topico", "area"],
    "url_pdf":    ["url", "enlace", "link", "hipervinculo"],
    "edicion":    ["edicion", "version"],
}

# Palabras específicas que indican que una fila ES la fila de headers
# del Excel del SEA (no una fila de datos casualmente similar).
HEADER_KEYWORDS = [
    "idguia", "tipo", "nombre", "publicacion",
    "vigencia", "extracto", "afiche", "resolucion",
]


def detect_columns(headers: list[str]) -> dict[str, int]:
    """Devuelve mapping {nombre_de_campo: índice_de_columna}."""
    mapping: dict[str, int] = {}
    norm_headers = [_normalize(h) if h else "" for h in headers]

    for field, hints in COLUMN_HINTS.items():
        for i, h in enumerate(norm_headers):
            if not h:
                continue
            if any(hint in h for hint in hints):
                mapping[field] = i
                break
    return mapping


def find_header_row(ws, max_scan: int = 15) -> int | None:
    """
    Identifica la fila de headers buscando una con varias palabras clave
    típicas (TIPO, NOMBRE, AÑO PUBLICACIÓN...) y celdas cortas.
    Devuelve None si no se encuentra (la hoja se saltará).
    """
    for row_idx in range(1, max_scan + 1):
        cells = [ws.cell(row=row_idx, column=c).value for c in range(1, 15)]
        non_empty = [str(c).strip() for c in cells if c not in (None, "")]
        if len(non_empty) < 3:
            continue

        # Las cabeceras son etiquetas cortas; las filas de datos tienen texto largo.
        max_len = max(len(s) for s in non_empty)
        if max_len > 40:
            continue

        joined = _normalize(" ".join(non_empty))
        # Requerir al menos 3 palabras clave específicas del SEA.
        matches = sum(1 for kw in HEADER_KEYWORDS if kw in joined)
        if matches >= 3:
            return row_idx
    return None


def extract_pdf_url(cell) -> str | None:
    """
    Las URLs pueden estar como hyperlink de celda (openpyxl: cell.hyperlink.target)
    o como texto plano. Probamos ambos.
    """
    if cell.hyperlink and cell.hyperlink.target:
        target = cell.hyperlink.target
        if target.lower().endswith(".pdf") or "/sites/default/files/" in target:
            return target
    value = cell.value
    if isinstance(value, str):
        m = re.search(r"https?://\S+\.pdf", value)
        if m:
            return m.group(0)
    return None


def parse_excel(path: Path) -> list[dict]:
    wb = load_workbook(path, data_only=True)
    items: list[dict] = []

    for sheet_name in wb.sheetnames:
        ws = wb[sheet_name]
        header_row = find_header_row(ws)
        if header_row is None:
            print(f"  · Hoja '{sheet_name}': sin headers reconocibles — se omite.")
            continue

        headers = [ws.cell(row=header_row, column=c).value for c in range(1, ws.max_column + 1)]
        cols = detect_columns(headers)

        if "titulo" not in cols:
            print(f"  ! Hoja '{sheet_name}': no encontré columna de título. Headers: {headers}")
            continue

        print(f"  Hoja '{sheet_name}': header en fila {header_row}, columnas detectadas: {cols}")
        print(f"     Headers reales: {[h for h in headers if h]}")

        for row in range(header_row + 1, ws.max_row + 1):
            cells = {field: ws.cell(row=row, column=idx + 1) for field, idx in cols.items()}
            titulo = cells["titulo"].value
            if not titulo or not str(titulo).strip():
                continue
            titulo = str(titulo).strip()

            # URL del PDF: prioridad al hyperlink de la celda de título
            # (en el Excel del SEA el nombre del documento tiene el link al PDF)
            url_pdf = extract_pdf_url(cells["titulo"])
            if not url_pdf and "url_pdf" in cells:
                url_pdf = extract_pdf_url(cells["url_pdf"])
            if not url_pdf:
                # Fallback: cualquier celda de la fila con hyperlink a PDF
                for c in range(1, ws.max_column + 1):
                    cell = ws.cell(row=row, column=c)
                    u = extract_pdf_url(cell)
                    if u:
                        url_pdf = u
                        break
            if not url_pdf:
                # sin PDF no podemos indexar
                continue

            anio_val = cells["anio"].value if "anio" in cells else None
            anio: int | None = None
            if isinstance(anio_val, int):
                anio = anio_val
            elif isinstance(anio_val, str):
                m = re.search(r"(20\d{2})", anio_val)
                if m:
                    anio = int(m.group(1))
            elif hasattr(anio_val, "year"):  # datetime
                anio = anio_val.year

            categoria = ""
            if "categoria" in cells:
                v = cells["categoria"].value
                categoria = str(v).strip() if v else ""

            tematicas = ""
            if "tematicas" in cells:
                v = cells["tematicas"].value
                tematicas = str(v).strip() if v else ""

            resolucion = ""
            if "resolucion" in cells:
                v = cells["resolucion"].value
                resolucion = str(v).strip() if v else ""

            vigencia = ""
            if "vigencia" in cells:
                v = cells["vigencia"].value
                vigencia = str(v).strip() if v else ""

            items.append({
                "tipo": "guia_o_criterio",
                "titulo": titulo,
                "categoria": categoria,
                "anio": anio,
                "url_pdf": url_pdf,
                "url_detalle": None,
                "resoluciones": [resolucion] if resolucion else [],
                "tematicas": tematicas,
                "vigencia": vigencia,
                "hoja": sheet_name,
                "fuente": "excel_oficial_sea",
            })

    # Deduplicar por url_pdf
    seen = set()
    unique = []
    for it in items:
        if it["url_pdf"] in seen:
            continue
        seen.add(it["url_pdf"])
        unique.append(it)
    return unique


# -------------------- 4. Guardar en el mismo formato que scrape_guias.py --------------------

def save(items: list[dict]) -> None:
    csv_path = DATA_DIR / "guias.csv"
    json_path = DATA_DIR / "guias.json"

    with json_path.open("w", encoding="utf-8") as f:
        json.dump(items, f, ensure_ascii=False, indent=2)

    with csv_path.open("w", encoding="utf-8", newline="") as f:
        writer = csv.writer(f)
        writer.writerow([
            "tipo", "titulo", "categoria", "anio",
            "url_pdf", "url_detalle", "resoluciones", "tematicas",
            "vigencia", "hoja", "fuente",
        ])
        for it in items:
            writer.writerow([
                it["tipo"], it["titulo"], it["categoria"], it["anio"] or "",
                it["url_pdf"], it["url_detalle"] or "",
                ";".join(it.get("resoluciones", [])),
                it.get("tematicas", ""),
                it.get("vigencia", ""),
                it.get("hoja", ""),
                it.get("fuente", ""),
            ])

    print(f"\n✔ Guardados {len(items)} documentos en:")
    print(f"   {csv_path}")
    print(f"   {json_path}")


def main() -> None:
    print("1. Buscando URL del Excel oficial en la web del SEA...")
    excel_url = find_excel_url()
    print(f"   URL: {excel_url}")

    print("\n2. Descargando el Excel...")
    download_excel(excel_url, EXCEL_PATH)

    print("\n3. Parseando el Excel...")
    items = parse_excel(EXCEL_PATH)

    if not items:
        raise RuntimeError(
            "El Excel se descargó pero no se extrajo ningún documento. "
            "Revisa el archivo manualmente y dime qué columnas tiene."
        )

    print("\n4. Guardando salida...")
    save(items)

    print("\n--- Resumen ---")
    from collections import Counter
    hojas = Counter(it.get("hoja", "?") for it in items)
    print(f"Por hoja del Excel:")
    for h, n in hojas.most_common():
        print(f"  {h}: {n}")

    cats = Counter(it["categoria"] for it in items if it["categoria"])
    print(f"\nCategorías encontradas: {len(cats)}")
    for c, n in cats.most_common(10):
        print(f"  {c}: {n}")

    anios = Counter(it["anio"] for it in items if it["anio"])
    print(f"\nDistribución por año (top 10):")
    for a, n in sorted(anios.items()):
        print(f"  {a}: {n}")


if __name__ == "__main__":
    main()
