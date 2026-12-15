# tools/: helpers in other languages

| File | What it is |
|---|---|
| `render_pages.swift` | Draws PDF pages as PNG images with macOS's own PDF engine (PDFKit), for OCR of scanned papers. Usage: `swift render_pages.swift <pdf> <out_dir> <dpi> [pages...]` (pages 1-based; default all). |

`defecttool/ocr.py` compiles it once into `data/cache/render_pages` (`ocr.renderer()`, about a minute) and then runs
the compiled binary at 300 dpi for pages with almost no text; Tesseract (`brew install tesseract`) reads the
images. Both are local and free. Editing the Swift file is enough: `ocr.renderer()` compiles it again when the
source is newer than the binary.

This only works on macOS with `swiftc` (Xcode command-line tools: `xcode-select --install`);
`ocr.available()` reports whether OCR can run.
