"""Manual backups: the database and the papers, copied to a folder you choose.

Each backup is a new dated folder (or one .zip file) inside the place you pick, so older backups are never
overwritten. The database (and the similar-passage index, when ticked) is copied with SQLite's own backup, which
gives a consistent copy even while jobs are writing to it. Not included: data/cache (rebuilt on demand),
data/inbox/done (the originals of PDFs already copied in), data/causes/model (the embedding model, downloaded again
when needed), and .env (it holds your API keys; keep those somewhere safe yourself).

To restore: put the backup's `data/` folder (and `vocab/`, `prompts/`) back in the tool folder, then restart.
"""

from __future__ import annotations

import datetime
import json
import os
import shutil
import sqlite3
import zipfile
from pathlib import Path

from . import DATA, DB_PATH, ROOT

LOG_FILE = DATA / "backups.json"
PREFIX = "WAAM-defects-backup"

# (key, label, description, on by default, always included)
SECTIONS = [
    ("core", "Database and your work", "the database, drafts, quote checks, equipment, cameras, microphones, accuracy, datasets, "
     "relevance, the cause web's replies and groups, second opinions, adjacent-field settings and graphs, paper text "
     "(including OCR), reports, batch and job records, vocabulary and prompts", True, True),
    ("pdfs", "Paper PDFs", "the PDF of every paper in the database", True, False),
    ("pending", "Downloaded PDFs not added yet", "PDFs on the suggestions list waiting to be added (copies of papers "
     "already added are left out: they're in Paper PDFs)", True, False),
    ("refs", "Reference PDFs", "open-access PDFs downloaded for papers' reference lists", False, False),
    ("adjfiles", "Adjacent-field copies", "the free copies of adjacent-field items (PDFs and saved web pages); they can "
     "be downloaded again", False, False),
    ("similar", "Similar-passage index", "every paper's passages and their vectors for Similar passages; it can be "
     "rebuilt from the papers' text with the Embed job (about 1.5 hours, free)", False, False),
]
CORE_DIRS = ["data/drafts", "data/support", "data/equipment", "data/vision", "data/audio", "data/accuracy", "data/datasets", "data/text", "data/reports", "data/batches",
             "data/jobs", "data/relevance", "data/causes", "data/causal", "data/consequences", "data/crosscheck",
             "data/adjacent", "vocab", "prompts"]
# Inside CORE_DIRS but left out of the core: big and rebuildable (the model downloads again; the copies have their
# own section)
CORE_EXCLUDE = ["data/causes/model", "data/adjacent/files"]


def _similar_db() -> Path:
    return DATA / "similar" / "index.db"


def _snapshot(src: Path, dst: Path) -> None:
    """A consistent copy of an SQLite file, even while a job writes to it."""
    a = sqlite3.connect(src, timeout=60)
    b = sqlite3.connect(dst)
    with b:
        a.backup(b)
    a.close(); b.close()


def _files(folder: Path):
    if folder.is_dir():
        for p in sorted(folder.rglob("*")):
            if p.is_file() and not p.name.startswith(".") and not p.name.endswith(".tmp"):
                yield p


def plan(con, sections: set[str]) -> list[Path]:
    """The files to copy (the database itself is added separately, as a consistent snapshot)."""
    out = []
    skip = [ROOT / d for d in CORE_EXCLUDE]
    for d in CORE_DIRS:                              # the core is always included
        out += [f for f in _files(ROOT / d) if not any(s in f.parents for s in skip)]
    if "adjfiles" in sections:
        out += _files(DATA / "adjacent" / "files")
    if "similar" in sections and _similar_db().is_file():
        out.append(_similar_db())                    # copied as a snapshot in run()
    if "pdfs" in sections:
        out += _files(DATA / "pdfs")
    if "pending" in sections:
        for r in con.execute("SELECT pdf_file FROM pile WHERE status = 'downloaded' AND pdf_file IS NOT NULL"):
            f = DATA / r[0]
            if f.is_file():
                out.append(f)
    if "refs" in sections:
        out += _files(DATA / "refs")
    return out


def size_of(con, sections: set[str]) -> tuple[int, int]:
    """(files, bytes) a backup with these sections would copy, database included."""
    files = plan(con, sections)
    return len(files) + 1, sum(f.stat().st_size for f in files) + DB_PATH.stat().st_size


def history() -> list[dict]:
    try:
        return json.loads(LOG_FILE.read_text()) if LOG_FILE.exists() else []
    except (OSError, json.JSONDecodeError):
        return []


def _record(entry: dict) -> None:
    h = history()
    h.insert(0, entry)
    LOG_FILE.write_text(json.dumps(h[:50], indent=2))


def run(con, dest: str, sections: set[str], as_zip: bool = False, log=print, progress=None, should_stop=None) -> Path | None:
    """Back up into a new dated folder (or .zip) inside `dest`. Returns its path, or None if it didn't finish.
    While it's being written the name ends in .partial, so an interrupted backup is never mistaken for a whole one."""
    target_dir = Path(dest).expanduser()
    if not target_dir.is_dir():
        log(f"Backup: {target_dir} isn't a folder (or isn't reachable: is the drive plugged in?)"); return None
    if target_dir.resolve() == DATA.resolve() or DATA.resolve() in target_dir.resolve().parents:
        log("Backup: choose a folder outside the tool's data folder (a backup there would copy itself)"); return None
    sections = set(sections) | {"core"}
    files = plan(con, sections)
    total = sum(f.stat().st_size for f in files) + DB_PATH.stat().st_size
    free = shutil.disk_usage(target_dir).free
    if total * 1.05 > free:
        log(f"Backup: needs {total / 1e9:.2f} GB but {target_dir} has only {free / 1e9:.2f} GB free; nothing written.")
        return None
    stamp = datetime.datetime.now().strftime("%Y-%m-%d-%H%M%S")
    name = f"{PREFIX}-{stamp}" + (".zip" if as_zip else "")
    final, partial = target_dir / name, target_dir / (name + ".partial")
    log(f"Backing up {len(files) + 1:,} files ({total / 1e9:.2f} GB) to {final}")

    # the database: a consistent snapshot via SQLite's backup, even while jobs write to it
    snap = DATA / f".backup-{stamp}.db"
    sim_snap = DATA / f".backup-{stamp}-similar.db"
    _snapshot(DB_PATH, snap)
    entries = [(snap, "data/defects.db")]
    for f in files:
        if f == _similar_db():                       # the similar-passage index: also a live SQLite file
            _snapshot(f, sim_snap)
            entries.append((sim_snap, str(f.relative_to(ROOT))))
        else:
            entries.append((f, str(f.relative_to(ROOT))))

    done_bytes, stopped = 0, False
    try:
        if as_zip:
            with zipfile.ZipFile(partial, "w", allowZip64=True) as z:
                for i, (f, arc) in enumerate(entries, 1):
                    if should_stop and should_stop():
                        stopped = True; break
                    already = f.suffix.lower() in (".pdf", ".png", ".jpg", ".zip")   # don't recompress these
                    z.write(f, arc, compress_type=zipfile.ZIP_STORED if already else zipfile.ZIP_DEFLATED)
                    done_bytes += f.stat().st_size
                    if progress and (i % 50 == 0 or i == len(entries)):
                        progress(done_bytes, total)
        else:
            partial.mkdir()
            for i, (f, arc) in enumerate(entries, 1):
                if should_stop and should_stop():
                    stopped = True; break
                out = partial / arc
                out.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(f, out)
                done_bytes += f.stat().st_size
                if progress and (i % 50 == 0 or i == len(entries)):
                    progress(done_bytes, total)
            if not stopped:
                (partial / "BACKUP-README.txt").write_text(
                    f"WAAM defect tool backup, {stamp}\nIncluded: {', '.join(sorted(sections))}\n\n"
                    "To restore: copy data/, vocab/ and prompts/ from here into the tool folder (replacing what's\n"
                    "there), then restart the explorer. Your .env (API keys) isn't in backups.\n")
    finally:
        snap.unlink(missing_ok=True)
        sim_snap.unlink(missing_ok=True)
    if stopped:
        log(f"Backup stopped; the unfinished copy is left as {partial.name} (safe to delete)")
        return None
    partial.rename(final)
    _record({"when": datetime.datetime.now().isoformat(timespec="seconds"), "path": str(final),
             "bytes": total, "files": len(entries), "sections": sorted(sections), "zip": as_zip})
    log(f"Backup done: {final} ({total / 1e9:.2f} GB, {len(entries):,} files)")
    return final


def choose_folder(prompt: str = "Choose where to save the backup") -> str | None:
    """Show the macOS folder picker (the explorer runs on this Mac). None if cancelled or not on a Mac."""
    import subprocess
    import sys
    if sys.platform != "darwin":
        return None
    script = f'POSIX path of (choose folder with prompt "{prompt}")'
    try:
        r = subprocess.run(["osascript", "-e", script], capture_output=True, text=True, timeout=600)
    except (OSError, subprocess.TimeoutExpired):
        return None
    path = r.stdout.strip()
    if r.returncode != 0 or not path:                # cancelled
        return None
    return path.rstrip("/") or "/"


def default_folder() -> str:
    from .extract import load_dotenv
    load_dotenv()
    return os.environ.get("BACKUP_DIR", "")
