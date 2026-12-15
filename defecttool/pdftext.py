"""PDF -> page-numbered text, and helpers for reading it back."""

from __future__ import annotations

import re
from pathlib import Path

from pypdf import PdfReader

from . import TEXT_DIR

PAGE_MARK = re.compile(r"^=== PAGE (\d+) ===$", re.M)


CYRILLIC = dict(zip("абвгдеёжзийклмнопрстуфхцчшщъыьэюя",
                    ["a", "b", "v", "g", "d", "e", "e", "zh", "z", "i", "i", "k", "l", "m", "n", "o", "p", "r", "s", "t",
                     "u", "f", "kh", "ts", "ch", "sh", "shch", "", "y", "", "e", "yu", "ya"]))


def slug_for(pdf: Path) -> str:
    """Short file-safe id for a paper, from its PDF file name.

    Never empty. The usual rule keeps a-z and 0-9; when that leaves nothing (a title in Russian, Chinese, ...),
    Cyrillic is spelled in Latin letters and accents dropped, and failing that the id comes from a hash.
    (The usual rule is kept for everything else, so existing papers keep their ids.)"""
    import hashlib
    import unicodedata
    s = re.sub(r"[^a-z0-9]+", "-", pdf.stem.lower()).strip("-")[:80].rstrip("-")
    if s:
        return s
    stem = "".join(CYRILLIC.get(c, c) for c in pdf.stem.lower())
    stem = unicodedata.normalize("NFKD", stem).encode("ascii", "ignore").decode()
    s = re.sub(r"[^a-z0-9]+", "-", stem).strip("-")[:80].rstrip("-")
    return s or "paper-" + hashlib.sha1(pdf.stem.encode()).hexdigest()[:10]


def extract(pdf: Path, out_dir: Path | None = None, ocr: bool = True, log=print) -> Path:
    """Write the PDF's text with '=== PAGE n ===' markers (1-based, as in a PDF viewer).

    Pages with (almost) no text are scanned images: with ocr=True they're read by OCR instead (see ocr.py),
    and <slug>.ocr.json next to the text records which pages, so the explorer can say so."""
    import json
    from . import ocr as ocrmod

    out_dir = out_dir or TEXT_DIR
    out_dir.mkdir(parents=True, exist_ok=True)
    reader = PdfReader(str(pdf))
    # Some PDFs yield lone "surrogate" characters that can't be saved as UTF-8: drop them.
    texts = [re.sub(r"[\ud800-\udfff]", "", page.extract_text() or "") for page in reader.pages]
    scanned = [i for i, s in enumerate(texts, start=1) if len(s.strip()) < ocrmod.THIN_PAGE]
    done = {}
    if ocr and scanned:
        log(f"{pdf.name[:60]}: {len(scanned)} of {len(texts)} page(s) have no text layer; reading them with OCR…")
        done = {n: s for n, s in ocrmod.ocr_pages(pdf, scanned, log=log).items() if len(s.strip()) > len(texts[n - 1].strip())}
        for n, s in done.items():
            texts[n - 1] = re.sub(r"[\ud800-\udfff]", "", s)
    slug = slug_for(pdf)
    out = out_dir / f"{slug}.txt"
    out.write_text("\n".join(f"=== PAGE {i} ===\n{s}\n" for i, s in enumerate(texts, start=1)))
    note = out_dir / f"{slug}.ocr.json"
    if done:
        note.write_text(json.dumps({"pages": sorted(done), "of": len(texts), "engine": ocrmod.version(), "dpi": ocrmod.DPI}))
    elif note.exists() and not scanned:
        note.unlink()
    return out


def ocr_info(slug: str) -> dict | None:
    """Which pages of a paper's text came from OCR, if any."""
    import json
    note = TEXT_DIR / f"{slug}.ocr.json"
    return json.loads(note.read_text()) if note.exists() else None


def read_pages(text_file: Path) -> dict[int, str]:
    """{page number: text} from a file written by extract()."""
    text = text_file.read_text()
    marks = list(PAGE_MARK.finditer(text))
    pages = {}
    for i, m in enumerate(marks):
        end = marks[i + 1].start() if i + 1 < len(marks) else len(text)
        pages[int(m.group(1))] = text[m.end():end]
    return pages
