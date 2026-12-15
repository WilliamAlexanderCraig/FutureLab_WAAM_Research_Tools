"""Paper defects tool: extract WAAM defect examples from papers into a searchable database."""

from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
PDF_DIR = DATA / "pdfs"
TEXT_DIR = DATA / "text"
DRAFT_DIR = DATA / "drafts"
REPORT_DIR = DATA / "reports"
DB_PATH = DATA / "defects.db"
VOCAB_DIR = ROOT / "vocab"
