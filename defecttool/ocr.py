"""OCR for scanned PDFs: pages that are pictures of text, with no text layer to read.

Pages are drawn by macOS's own PDF engine (PDFKit, via tools/render_pages.swift, compiled once into
data/cache/render_pages) and read by Tesseract (`brew install tesseract`). Both run on this Mac: free,
and the text doesn't come from Claude, so the quote check stays an independent check.
"""

from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from . import DATA, ROOT

SWIFT_SRC = ROOT / "tools" / "render_pages.swift"
RENDERER = DATA / "cache" / "render_pages"
PDFTOPPM = shutil.which("pdftoppm") or next((p for p in ("/usr/bin/pdftoppm", "/usr/local/bin/pdftoppm")
                                             if Path(p).exists()), None)
DPI = 300
THIN_PAGE = 100          # a page with fewer characters than this is treated as scanned
THIN_PAPER = 1500        # a whole paper with fewer characters than this has no usable text


def tesseract() -> str | None:
    return shutil.which("tesseract") or next((p for p in ("/opt/homebrew/bin/tesseract", "/usr/local/bin/tesseract")
                                              if Path(p).exists()), None)


def renderer(log=print) -> Path | None:
    """The page renderer. macOS uses the PDFKit helper; Linux uses poppler's pdftoppm."""
    if sys.platform != "darwin":
        if PDFTOPPM:
            return Path(PDFTOPPM)
        log("OCR needs poppler-utils (pdftoppm) on Linux")
        return None
    if RENDERER.exists() and RENDERER.stat().st_mtime >= SWIFT_SRC.stat().st_mtime:
        return RENDERER
    swiftc = shutil.which("swiftc") or "/usr/bin/swiftc"
    if not Path(swiftc).exists():
        log("OCR needs the Swift compiler (Xcode command line tools: xcode-select --install)")
        return None
    RENDERER.parent.mkdir(parents=True, exist_ok=True)
    log("Preparing the page renderer for OCR (one-off, about a minute)…")
    r = subprocess.run([swiftc, "-O", str(SWIFT_SRC), "-o", str(RENDERER)], capture_output=True, text=True, timeout=600)
    if r.returncode != 0:
        log(f"Couldn't build the page renderer: {r.stderr.strip()[:300]}")
        return None
    return RENDERER


def available(log=print) -> bool:
    if not tesseract():
        log("OCR needs Tesseract: brew install tesseract")
        return False
    return renderer(log) is not None


def _ocr_image(img: Path, log=print) -> str:
    """Read one rendered page with Tesseract."""
    tess = tesseract()
    if not tess:
        return ""
    t = subprocess.run([tess, str(img), "-", "-l", "eng", "--psm", "1"],
                       capture_output=True, text=True, timeout=180)
    if t.returncode != 0:
        log(f"{img.name}: Tesseract failed ({t.stderr.strip()[:200]})")
        return ""
    return t.stdout


def ocr_pages(pdf: Path, pages: list[int], log=print) -> dict[int, str]:
    """{page number: text} for the given 1-based pages."""
    if not pages or not available(log):
        return {}
    out = {}
    with tempfile.TemporaryDirectory() as tmp:
        if sys.platform == "darwin":
            r = subprocess.run([str(RENDERER), str(pdf), tmp, str(DPI), *map(str, pages)],
                               capture_output=True, text=True, timeout=60 + 10 * len(pages))
            if r.returncode != 0:
                log(f"{pdf.name}: couldn't draw the pages ({r.stderr.strip()[:200]})")
                return {}
            for n in pages:
                img = Path(tmp) / f"page-{n:03d}.png"
                if img.exists():
                    out[n] = _ocr_image(img, log)
        else:
            # Linux: poppler renders one page at a time; no Swift/PDFKit dependency.
            for n in pages:
                prefix = Path(tmp) / f"page-{n:03d}"
                r = subprocess.run([str(PDFTOPPM), "-f", str(n), "-l", str(n), "-r", str(DPI),
                                    "-png", "-singlefile", str(pdf), str(prefix)],
                                   capture_output=True, text=True, timeout=60 + 10 * len(pages))
                if r.returncode != 0:
                    log(f"{pdf.name}: couldn't draw page {n} ({r.stderr.strip()[:200]})")
                    continue
                img = prefix.with_suffix(".png")
                if img.exists():
                    out[n] = _ocr_image(img, log)
    return out


def version() -> str:
    t = tesseract()
    if not t:
        return "tesseract"
    r = subprocess.run([t, "--version"], capture_output=True, text=True)
    return (r.stdout or r.stderr).splitlines()[0] if (r.stdout or r.stderr) else "tesseract"


_CHARS: dict[str, tuple[tuple[int, int], int]] = {}   # slug -> ((mtime, size) of its text file, length)


def text_chars(slug: str) -> int:
    """Length of the paper's text without its references. Remembered until the text file changes: every page's
    to-do count asks this for every paper waiting for extraction, and working it out reads the whole paper."""
    from .extract import paper_text
    from . import TEXT_DIR
    try:
        st = (TEXT_DIR / f"{slug}.txt").stat()
    except OSError:
        return 0
    key = (st.st_mtime_ns, st.st_size)
    hit = _CHARS.get(slug)
    if hit and hit[0] == key:
        return hit[1]
    n = len(paper_text(slug).strip())
    _CHARS[slug] = (key, n)
    return n


def warm(slugs) -> None:
    """Work out, ahead of time, what the pages ask of every paper's text (the server does this in the background at
    start): its length, and the word counts the Datasets, Accuracy and Microphones tabs pick their papers by."""
    from . import accuracy, audio, datasets
    for s in slugs:
        for fn in (text_chars, datasets.ml_mentions, accuracy._count, audio.mention_count):
            try:
                fn(s)
            except Exception:      # one unreadable file mustn't stop the rest
                pass


def unreadable_papers(con) -> list[str]:
    """Papers whose text is too thin to extract from (scans not yet read by OCR)."""
    return [r["slug"] for r in con.execute("SELECT slug FROM papers ORDER BY slug") if text_chars(r["slug"]) < THIN_PAPER]


def reread_paper(con, slug: str, log=print) -> bool:
    """Read a paper's PDF again with OCR for its scanned pages. If that gives usable text, parse its reference list
    (when it had none) and mark it as needing extraction again (when the earlier extraction found nothing)."""
    from . import PDF_DIR, pdftext, refs
    p = con.execute("SELECT * FROM papers WHERE slug = ?", (slug,)).fetchone()
    if not p or not p["pdf_file"] or not (PDF_DIR / p["pdf_file"]).exists():
        log(f"{slug}: no PDF to read"); return False
    before = text_chars(slug)
    pdftext.extract(PDF_DIR / p["pdf_file"], log=log)
    after = text_chars(slug)
    info = pdftext.ocr_info(slug)
    if after < THIN_PAPER:
        log(f"{slug[:50]}: still no usable text after OCR ({after} characters); the scan may be too poor to read")
        return False
    log(f"{slug[:50]}: {after:,} characters of text now (was {before:,})"
        + (f"; pages {', '.join(map(str, info['pages']))} read by OCR" if info else ""))
    if not con.execute("SELECT count(*) FROM refs WHERE paper_id = ?", (p["id"],)).fetchone()[0]:
        for s, n, d in refs.extract(con, slug):
            log(f"{s[:50]}: parsed {n} references ({d} with a printed DOI)")
    if not con.execute("SELECT count(*) FROM examples WHERE paper_id = ?", (p["id"],)).fetchone()[0]:
        with con:
            con.execute("UPDATE papers SET extracted = 0 WHERE id = ?", (p["id"],))
        log(f"{slug[:50]}: marked as needing extraction")
    return True
