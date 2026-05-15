"""
Descarga los PDFs listados en data/metadata/{guias,instructivos}.json
hacia data/pdfs/.

Cada PDF se guarda con un nombre estable basado en un hash corto de la URL,
y un mapeo nombre↔URL queda en data/metadata/pdf_map.json para que el resto
del pipeline pueda saber qué PDF corresponde a qué documento.
"""
from __future__ import annotations

import hashlib
import json
import time
from pathlib import Path

import requests
from tqdm import tqdm

ROOT = Path(__file__).resolve().parent.parent
METADATA_DIR = ROOT / "data" / "metadata"
PDF_DIR = ROOT / "data" / "pdfs"
PDF_DIR.mkdir(parents=True, exist_ok=True)

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (compatible; SEA-Buscador-Bot/1.0; "
        "Proyecto educativo - contacto: tu-email@ejemplo.cl)"
    )
}


def pdf_filename(url: str) -> str:
    """Genera un nombre estable y corto para el PDF."""
    h = hashlib.sha1(url.encode("utf-8")).hexdigest()[:12]
    return f"{h}.pdf"


def load_all_metadata() -> list[dict]:
    items: list[dict] = []
    for name in ("guias.json", "instructivos.json"):
        p = METADATA_DIR / name
        if not p.exists():
            print(f"  ! No existe {p} — corre primero el scraper correspondiente.")
            continue
        with p.open(encoding="utf-8") as f:
            items.extend(json.load(f))
    return items


def download_one(url: str, dest: Path, retries: int = 3) -> bool:
    if dest.exists() and dest.stat().st_size > 0:
        return True
    for attempt in range(retries):
        try:
            with requests.get(url, headers=HEADERS, timeout=60, stream=True) as r:
                r.raise_for_status()
                with dest.open("wb") as f:
                    for chunk in r.iter_content(chunk_size=64 * 1024):
                        f.write(chunk)
            return True
        except requests.RequestException as e:
            print(f"  ! Fallo {attempt + 1}/{retries} en {url}: {e}")
            time.sleep(2 * (attempt + 1))
    return False


def main() -> None:
    items = load_all_metadata()
    print(f"Total documentos a descargar: {len(items)}")

    pdf_map: dict[str, dict] = {}
    ok = 0
    fail = 0

    for it in tqdm(items, desc="Descargando PDFs"):
        url = it["url_pdf"]
        fname = pdf_filename(url)
        dest = PDF_DIR / fname

        success = download_one(url, dest)
        if success:
            ok += 1
            pdf_map[fname] = {
                "url_pdf": url,
                "titulo": it.get("titulo", ""),
                "tipo": it.get("tipo", ""),
                "anio": it.get("anio"),
                "categoria": it.get("categoria") or it.get("descripcion", ""),
            }
        else:
            fail += 1
        time.sleep(0.3)  # delay cortés

    map_path = METADATA_DIR / "pdf_map.json"
    with map_path.open("w", encoding="utf-8") as f:
        json.dump(pdf_map, f, ensure_ascii=False, indent=2)

    print(f"\n✔ Descargados: {ok}    ✘ Fallidos: {fail}")
    print(f"   Mapeo en: {map_path}")


if __name__ == "__main__":
    main()
