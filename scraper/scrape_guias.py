"""
Scraper de Guías y Criterios del SEA Chile.

Recorre las páginas paginadas de:
    https://www.sea.gob.cl/documentacion/guias-y-criterios
y extrae para cada documento:
    - título
    - categoría (Criterios, Guías PAC, etc.)
    - año de publicación
    - URL del PDF
    - URL de la página de detalle ("ver")
    - resolución(es) asociadas

Guarda el resultado en data/metadata/guias.csv y data/metadata/guias.json
"""
from __future__ import annotations

import csv
import json
import re
import time
from pathlib import Path
from urllib.parse import urljoin

import requests
from bs4 import BeautifulSoup
from tqdm import tqdm

BASE_URL = "https://www.sea.gob.cl"
LIST_URL = f"{BASE_URL}/documentacion/guias-y-criterios"

# Carpeta data/ en la raíz del proyecto
ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data" / "metadata"
DATA_DIR.mkdir(parents=True, exist_ok=True)

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (compatible; SEA-Buscador-Bot/1.0; "
        "Proyecto educativo - contacto: tu-email@ejemplo.cl)"
    )
}


def fetch(url: str, retries: int = 3, delay: float = 1.5) -> str:
    """GET con reintentos y delay cortés con el servidor."""
    for attempt in range(retries):
        try:
            r = requests.get(url, headers=HEADERS, timeout=30)
            r.raise_for_status()
            return r.text
        except requests.RequestException as e:
            if attempt == retries - 1:
                raise
            print(f"  ! Reintento {attempt + 1} para {url}: {e}")
            time.sleep(delay * (attempt + 1))
    return ""


_CAT_RE = re.compile(r"Categor[íi]a:\s*")


def _find_item_container(node):
    """
    Sube por la jerarquía buscando el ancestro MÁS PEQUEÑO que contenga:
      - exactamente una mención de "Categoría:"
      - al menos un "Año de publicación"
      - al menos un <a href*=".pdf">
    Así separamos correctamente cada item del listado.
    """
    parent = node.parent
    while parent is not None:
        text = parent.get_text(" ", strip=True)
        cat_count = len(_CAT_RE.findall(text))
        has_year = "Año de publicación" in text
        has_pdf = any(
            a.get("href", "").lower().endswith(".pdf")
            for a in parent.find_all("a", href=True)
        )
        if cat_count == 1 and has_year and has_pdf:
            return parent
        # Si ya hay más de una categoría, hemos subido demasiado
        if cat_count > 1:
            return None
        parent = parent.parent
    return None


def parse_listing_page(html: str) -> list[dict]:
    """
    Cada item en el listado vive en un bloque que contiene:
      - "Categoría: ..."
      - "Año de publicación: ..."
      - un <a> con el título que apunta al PDF
      - una o varias "Resolución(es): <a>..."
      - un <a>ver</a> que apunta a la página de detalle
    """
    soup = BeautifulSoup(html, "lxml")
    items: list[dict] = []

    # Buscar todos los nodos de texto "Categoría:" y, desde ahí, subir hasta
    # el ancestro que englobe el bloque completo del item.
    text_nodes = soup.find_all(string=re.compile(r"Categor[íi]a:\s*"))

    for node in text_nodes:
        container = _find_item_container(node)
        if container is None:
            continue

        block_text = container.get_text("\n", strip=True)

        cat_match = re.search(r"Categor[íi]a:\s*([^\n]+)", block_text)
        year_match = re.search(r"Año de publicación:\s*(\d{4})", block_text)

        if not cat_match:
            continue

        categoria = cat_match.group(1).strip()
        anio = int(year_match.group(1)) if year_match else None

        # Primer link a PDF dentro del bloque = título principal
        pdf_link = None
        title = None
        ver_link = None
        resoluciones: list[str] = []

        for a in container.find_all("a", href=True):
            href = a["href"].strip()
            text = a.get_text(strip=True)
            full_url = urljoin(BASE_URL, href)

            if href.lower().endswith(".pdf"):
                if pdf_link is None and text and text.lower() not in {"resolución", "resolucion"}:
                    pdf_link = full_url
                    title = text
                else:
                    resoluciones.append(full_url)
            elif text.lower() == "ver" and "/documentacion/" in href:
                ver_link = full_url

        if not pdf_link or not title:
            continue

        items.append({
            "tipo": "guia_o_criterio",
            "titulo": title,
            "categoria": categoria,
            "anio": anio,
            "url_pdf": pdf_link,
            "url_detalle": ver_link,
            "resoluciones": resoluciones,
        })

    # Deduplicar por URL del PDF (por si un mismo bloque se captura dos veces)
    seen = set()
    unique = []
    for it in items:
        if it["url_pdf"] in seen:
            continue
        seen.add(it["url_pdf"])
        unique.append(it)
    return unique


def scrape_all(max_pages: int = 20) -> list[dict]:
    """Recorre las páginas hasta no encontrar más resultados."""
    all_items: list[dict] = []
    for page in tqdm(range(max_pages), desc="Páginas"):
        url = f"{LIST_URL}?page={page}"
        html = fetch(url)
        items = parse_listing_page(html)
        if not items:
            print(f"  · Página {page} vacía → fin de paginación.")
            break
        all_items.extend(items)
        time.sleep(1.0)  # delay cortés
    return all_items


def save(items: list[dict]) -> None:
    csv_path = DATA_DIR / "guias.csv"
    json_path = DATA_DIR / "guias.json"

    # JSON
    with json_path.open("w", encoding="utf-8") as f:
        json.dump(items, f, ensure_ascii=False, indent=2)

    # CSV (resoluciones como string separado por ;)
    with csv_path.open("w", encoding="utf-8", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["tipo", "titulo", "categoria", "anio", "url_pdf", "url_detalle", "resoluciones"])
        for it in items:
            writer.writerow([
                it["tipo"],
                it["titulo"],
                it["categoria"],
                it["anio"] or "",
                it["url_pdf"],
                it["url_detalle"] or "",
                ";".join(it["resoluciones"]),
            ])

    print(f"\n✔ Guardados {len(items)} documentos en:")
    print(f"   {csv_path}")
    print(f"   {json_path}")


if __name__ == "__main__":
    items = scrape_all()
    save(items)
