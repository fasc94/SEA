"""
Scraper de Instructivos del SEA Chile.

A diferencia de las guías (que están paginadas), los instructivos viven en una
sola página estructurada por encabezados de año (Año 2026, Año 2025, ...):
    https://www.sea.gob.cl/instructivos-para-la-evaluacion-del-impacto-ambiental

Cada item es típicamente un bullet en un <ul> con:
    - un <a> al PDF (el "número de ordinario" o "número de instructivo")
    - texto descriptivo que explica qué instruye

Guarda los metadatos en data/metadata/instructivos.{csv,json}
"""
from __future__ import annotations

import csv
import json
import re
from pathlib import Path
from urllib.parse import urljoin

import requests
from bs4 import BeautifulSoup, Tag

BASE_URL = "https://www.sea.gob.cl"
PAGE_URL = f"{BASE_URL}/instructivos-para-la-evaluacion-del-impacto-ambiental"

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data" / "metadata"
DATA_DIR.mkdir(parents=True, exist_ok=True)

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (compatible; SEA-Buscador-Bot/1.0; "
        "Proyecto educativo - contacto: tu-email@ejemplo.cl)"
    )
}

YEAR_RE = re.compile(r"Año\s+(\d{4})", re.IGNORECASE)


def fetch(url: str) -> str:
    r = requests.get(url, headers=HEADERS, timeout=30)
    r.raise_for_status()
    return r.text


def parse(html: str) -> list[dict]:
    """
    Estrategia:
      1. Buscar todos los <h4> (u otros encabezados) que contengan 'Año NNNN'.
      2. Para cada uno, tomar los <li> hasta el siguiente encabezado.
      3. De cada <li>, extraer:
           - primer <a> que apunte a un .pdf → url_pdf + título corto
           - texto completo del <li> → descripción
    """
    soup = BeautifulSoup(html, "lxml")

    # El contenido principal del SEA suele estar en <article> o el primer
    # contenedor que tenga muchos <h4> de año. Para robustez, escaneamos todo
    # el body y filtramos por relación entre <h4> "Año NNNN" y los <li>
    # que vienen después.
    headers = []
    for tag in soup.find_all(["h2", "h3", "h4", "h5"]):
        m = YEAR_RE.search(tag.get_text(" ", strip=True))
        if m:
            headers.append((int(m.group(1)), tag))

    items: list[dict] = []
    for i, (anio, header) in enumerate(headers):
        # Determinamos el "límite" hasta donde llega esta sección:
        # cualquier elemento entre este header y el siguiente.
        next_header = headers[i + 1][1] if i + 1 < len(headers) else None

        # Recorremos siblings (y descendientes de siblings) hasta llegar
        # al siguiente header. Buscamos <li>.
        for sibling in header.find_all_next():
            if next_header is not None and sibling is next_header:
                break
            if not isinstance(sibling, Tag):
                continue
            if sibling.name != "li":
                continue

            # Asegurar que el <li> está realmente entre estos headers
            # (a veces find_all_next entra a la navegación lateral, etc.)
            # Heurística: el <li> debe contener un <a href*=".pdf">
            pdf_a = None
            for a in sibling.find_all("a", href=True):
                if a["href"].lower().endswith(".pdf") or ".pdf" in a["href"].lower():
                    pdf_a = a
                    break
            if pdf_a is None:
                continue

            url_pdf = urljoin(BASE_URL, pdf_a["href"].strip())
            titulo = pdf_a.get_text(" ", strip=True)
            descripcion = sibling.get_text(" ", strip=True)

            items.append({
                "tipo": "instructivo",
                "anio": anio,
                "titulo": titulo,
                "descripcion": descripcion,
                "url_pdf": url_pdf,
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


def save(items: list[dict]) -> None:
    csv_path = DATA_DIR / "instructivos.csv"
    json_path = DATA_DIR / "instructivos.json"

    with json_path.open("w", encoding="utf-8") as f:
        json.dump(items, f, ensure_ascii=False, indent=2)

    with csv_path.open("w", encoding="utf-8", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["tipo", "anio", "titulo", "descripcion", "url_pdf"])
        for it in items:
            writer.writerow([
                it["tipo"], it["anio"], it["titulo"],
                it["descripcion"], it["url_pdf"],
            ])

    print(f"\n✔ Guardados {len(items)} instructivos en:")
    print(f"   {csv_path}")
    print(f"   {json_path}")


if __name__ == "__main__":
    print(f"Descargando {PAGE_URL} ...")
    html = fetch(PAGE_URL)
    items = parse(html)
    save(items)
