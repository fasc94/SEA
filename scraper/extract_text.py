"""
Extrae el texto de cada PDF en data/pdfs/ y lo guarda como .txt
en data/text/, manteniendo el mismo nombre base.

Usa pdfplumber (mejor para documentos con layout complejo) y cae a pypdf
como fallback si pdfplumber falla.
"""
from __future__ import annotations

import json
from pathlib import Path

from tqdm import tqdm

ROOT = Path(__file__).resolve().parent.parent
PDF_DIR = ROOT / "data" / "pdfs"
TEXT_DIR = ROOT / "data" / "text"
META_DIR = ROOT / "data" / "metadata"
TEXT_DIR.mkdir(parents=True, exist_ok=True)


def extract_with_pdfplumber(path: Path) -> str | None:
    try:
        import pdfplumber
    except ImportError:
        return None
    try:
        out: list[str] = []
        with pdfplumber.open(path) as pdf:
            for i, page in enumerate(pdf.pages, start=1):
                text = page.extract_text() or ""
                if text.strip():
                    out.append(f"--- Página {i} ---\n{text}")
        return "\n\n".join(out) if out else None
    except Exception as e:
        print(f"  ! pdfplumber falló en {path.name}: {e}")
        return None


def extract_with_pypdf(path: Path) -> str | None:
    try:
        from pypdf import PdfReader
    except ImportError:
        return None
    try:
        reader = PdfReader(str(path))
        out: list[str] = []
        for i, page in enumerate(reader.pages, start=1):
            text = page.extract_text() or ""
            if text.strip():
                out.append(f"--- Página {i} ---\n{text}")
        return "\n\n".join(out) if out else None
    except Exception as e:
        print(f"  ! pypdf falló en {path.name}: {e}")
        return None


def extract(path: Path) -> str:
    text = extract_with_pdfplumber(path)
    if text is None or len(text.strip()) < 50:
        text = extract_with_pypdf(path) or text or ""
    return text or ""


def main() -> None:
    pdfs = sorted(PDF_DIR.glob("*.pdf"))
    if not pdfs:
        print(f"No hay PDFs en {PDF_DIR}. Corre antes scraper/download_pdfs.py")
        return

    stats = {"ok": 0, "empty": 0, "total": len(pdfs)}
    for pdf in tqdm(pdfs, desc="Extrayendo texto"):
        out_path = TEXT_DIR / (pdf.stem + ".txt")
        if out_path.exists() and out_path.stat().st_size > 0:
            stats["ok"] += 1
            continue

        text = extract(pdf)
        out_path.write_text(text, encoding="utf-8")
        if text.strip():
            stats["ok"] += 1
        else:
            stats["empty"] += 1

    # Resumen
    summary_path = META_DIR / "extraction_summary.json"
    with summary_path.open("w", encoding="utf-8") as f:
        json.dump(stats, f, ensure_ascii=False, indent=2)

    print(f"\n✔ Texto extraído OK: {stats['ok']}   ✘ Vacíos: {stats['empty']}")
    print(f"   Resumen: {summary_path}")


if __name__ == "__main__":
    main()
