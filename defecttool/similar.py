"""Similar passages: every paper's text split into passages of a few sentences, each embedded with the same small
local model as the Cause web and the Explore map (BAAI's bge-small-en-v1.5, in .venv-embed, through
embed_worker.py), so a sentence highlighted in one paper finds the passages in other papers closest in meaning.

Like the retrieval half of RAG: chunk, embed, keep the vectors; at search time embed the query and rank the passages
by cosine similarity. A highlighted sentence is embedded as a query (with bge's query prefix); a whole passage is
compared by its own stored vector.

The index is its own SQLite file (data/similar/index.db), not the paper database: it's large, and it can always be
rebuilt from the papers' text. Nothing here changes the paper database.
"""

from __future__ import annotations

import datetime
import hashlib
import json
import re
import sqlite3
import subprocess
import threading
from pathlib import Path

import numpy as np

from . import DATA, TEXT_DIR

SIM_DIR = DATA / "similar"
INDEX_DB = SIM_DIR / "index.db"
MODEL = "BAAI/bge-small-en-v1.5"          # what embed_worker.py runs
DIMS = 384
QUERY = "Represent this sentence for searching relevant passages: "   # bge's prefix for a query against passages
CHUNKER = 2                               # bump when the chunking changes, so papers are split again
MIN_WORDS, MAX_WORDS, MIN_KEEP = 60, 150, 8
BATCH = 64


# ---------------------------------------------------------------- splitting a paper into passages

PAGE_RE = re.compile(r"^=== PAGE (\d+) ===[ \t]*$", re.M)
NOT_AN_END = re.compile(r"(?:\b(?:Fig|Figs|Eq|Eqs|Ref|Refs|Tab|Sect|Sec|al|e\.g|i\.e|vs|approx|ca|cf|resp|No|Nos|Vol|"
                        r"Ch|pp|wt|at|ref|fig|eq|etc)|\b[A-Z])\.$")
EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
SPLIT = re.compile(r"(?<=[.!?])\s+(?=[A-Z0-9(\[])")


def _pages(text: str) -> list[tuple[int, str]]:
    marks = list(PAGE_RE.finditer(text))
    if not marks:
        return [(1, text)]
    return [(int(m.group(1)), text[m.end(): marks[k + 1].start() if k + 1 < len(marks) else len(text)])
            for k, m in enumerate(marks)]


def _join_lines(body: str) -> str:
    out = ""
    for line in body.splitlines():
        line = line.strip()
        if not line or re.fullmatch(r"[0-9ivxlcIVXLC]{1,4}", line):    # blank lines and page numbers
            continue
        if EMAIL.search(line):                         # author and correspondence lines
            continue
        if out.endswith("-") and line[:1].islower() and len(out) > 1 and out[-2].isalpha():
            out = out[:-1] + line                     # a word broken across lines
        else:
            out = f"{out} {line}" if out else line
    return re.sub(r"\s+", " ", out).strip()


def sentences(s: str) -> list[str]:
    out = []
    for piece in SPLIT.split(s):
        if out and NOT_AN_END.search(out[-1]):        # "Fig. 3", "et al. (2020)", "J. Smith": not a sentence end
            out[-1] += " " + piece
        else:
            out.append(piece)
    return [p.strip() for p in out if p.strip()]


def _wordy(text: str) -> bool:
    """Prose rather than a flattened table, a list of numbers or an affiliation line."""
    words = [w for w in text.split() if sum(c.isalpha() for c in w) >= 3]
    return len(words) >= MIN_KEEP and sum(c.isalpha() for c in text) >= 0.55 * len(text)


def chunk(text: str) -> list[dict]:
    """The paper as passages of a few sentences (about MIN_WORDS to MAX_WORDS words), never across a page:
    [{"n", "page", "text"}], n counting from 0."""
    out = []
    for page, body in _pages(text):
        cur: list[str] = []
        n_words = 0
        page_chunks = []

        def emit():
            nonlocal cur, n_words
            if cur:
                page_chunks.append(" ".join(cur))
            cur, n_words = [], 0
        for sent in sentences(_join_lines(body)):
            words = sent.split()
            if len(words) > MAX_WORDS:                 # one huge "sentence" (a table run together): cut it up
                emit()
                for i in range(0, len(words), MAX_WORDS):
                    page_chunks.append(" ".join(words[i:i + MAX_WORDS]))
                continue
            if n_words + len(words) > MAX_WORDS and n_words >= 25:
                emit()
            cur.append(sent); n_words += len(words)
            if n_words >= MIN_WORDS:
                emit()
        if cur and n_words < 25 and page_chunks and len(page_chunks[-1].split()) + n_words <= MAX_WORDS + 25:
            page_chunks[-1] += " " + " ".join(cur)     # a short tail joins the passage before it
        else:
            emit()
        out += [{"page": page, "text": t} for t in page_chunks if _wordy(t)]
    for n, c in enumerate(out):
        c["n"] = n
    return out


def paper_text(slug: str) -> str | None:
    from .extract import paper_text as pt
    if not (TEXT_DIR / f"{slug}.txt").exists():
        return None
    return pt(slug)


def signature(text: str) -> str:
    return hashlib.md5(f"{CHUNKER}|{MODEL}|{text}".encode()).hexdigest()[:16]


# ---------------------------------------------------------------- the embedding model

class Worker:
    """embed_worker.py in .venv-embed, kept running; one request at a time."""

    def __init__(self):
        self.proc = None
        self.lock = threading.Lock()

    def _start(self):
        from .causegraph import CAUSES_DIR, VENV_PYTHON
        from .explore import WORKER
        if not VENV_PYTHON.exists():
            raise RuntimeError(f"The embedding environment is missing ({VENV_PYTHON.parent.parent}).")
        self.proc = subprocess.Popen([str(VENV_PYTHON), str(WORKER), str(CAUSES_DIR / "model")], stdin=subprocess.PIPE,
                                     stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, bufsize=1)
        if not self.proc.stdout.readline().startswith('{"ready"'):
            raise RuntimeError("the embedding worker didn't start")

    def embed(self, texts: list[str]) -> np.ndarray:
        """Unit vectors, one row per text."""
        if not texts:
            return np.zeros((0, DIMS), np.float32)
        order = sorted(range(len(texts)), key=lambda i: len(texts[i]))   # alike lengths together: less padding
        texts = [texts[i] for i in order]
        with self.lock:
            rows = []
            for i in range(0, len(texts), BATCH):
                if self.proc is None or self.proc.poll() is not None:
                    self._start()
                self.proc.stdin.write(json.dumps({"texts": texts[i:i + BATCH]}) + "\n")
                self.proc.stdin.flush()
                reply = json.loads(self.proc.stdout.readline() or '{"error": "the embedding worker stopped"}')
                if "error" in reply:
                    raise RuntimeError(reply["error"])
                rows.append(np.asarray(reply["vectors"], np.float32))
        out = np.empty((len(texts), DIMS), np.float32)
        out[order] = np.concatenate(rows)
        return out

    def close(self):
        if self.proc and self.proc.poll() is None:
            self.proc.stdin.close()
            self.proc.terminate()


_worker: Worker | None = None


def worker() -> Worker:
    global _worker
    if _worker is None:
        import atexit
        _worker = Worker()
        atexit.register(_worker.close)
    return _worker


# ---------------------------------------------------------------- the index file

def connect(path: Path | None = None) -> sqlite3.Connection:
    path = path or INDEX_DB
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(path, timeout=30, check_same_thread=False)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA journal_mode = WAL")
    con.executescript("""
        CREATE TABLE IF NOT EXISTS papers (slug TEXT PRIMARY KEY, model TEXT, sig TEXT, chunks INTEGER,
                                           embedded_on TEXT);
        CREATE TABLE IF NOT EXISTS chunks (id INTEGER PRIMARY KEY AUTOINCREMENT, slug TEXT NOT NULL, n INTEGER NOT NULL,
                                           page INTEGER, text TEXT NOT NULL, vec BLOB NOT NULL);
        CREATE INDEX IF NOT EXISTS chunks_slug ON chunks (slug, n);
    """)
    return con


def done_sigs(icon) -> dict[str, str]:
    return {r["slug"]: r["sig"] for r in icon.execute("SELECT slug, sig FROM papers WHERE model = ?", (MODEL,))}


def to_embed(con, icon, n: int | None = None, slugs: list[str] | None = None) -> list[str]:
    """Papers with text that aren't in the index (or whose text has changed since): the extracted ones first."""
    done = done_sigs(icon)
    rows = [r["slug"] for r in con.execute("SELECT slug FROM papers ORDER BY extracted DESC, id")] if slugs is None \
        else slugs
    out = []
    for s in rows:
        if not (TEXT_DIR / f"{s}.txt").exists():
            continue
        if s in done:
            text = paper_text(s)
            if text is None or done[s] == signature(text):
                continue
        out.append(s)
        if n and len(out) >= n:
            break
    return out


def embed_paper(icon, slug: str, w: Worker | None = None) -> int:
    """Split one paper, embed its passages and save them (replacing any earlier ones). Returns how many."""
    text = paper_text(slug)
    if text is None:
        return 0
    parts = chunk(text)
    vecs = (w or worker()).embed([c["text"] for c in parts])
    with icon:
        icon.execute("DELETE FROM chunks WHERE slug = ?", (slug,))
        icon.executemany("INSERT INTO chunks (slug, n, page, text, vec) VALUES (?, ?, ?, ?, ?)",
                         [(slug, c["n"], c["page"], c["text"], v.astype(np.float16).tobytes())
                          for c, v in zip(parts, vecs)])
        icon.execute("INSERT OR REPLACE INTO papers (slug, model, sig, chunks, embedded_on) VALUES (?, ?, ?, ?, ?)",
                     (slug, MODEL, signature(text), len(parts), datetime.date.today().isoformat()))
    return len(parts)


def embed_papers(slugs: list[str], log=print, progress=None, should_stop=None, icon=None) -> dict:
    icon = icon or connect()
    stats = {"papers": 0, "passages": 0, "failed": 0}
    log(f"Embedding {len(slugs)} paper(s) with {MODEL}, a few sentences per passage.")
    for i, s in enumerate(slugs, start=1):
        if should_stop and should_stop():
            log("Stopped."); break
        try:
            k = embed_paper(icon, s)
            stats["papers"] += 1; stats["passages"] += k
            if i % 25 == 0 or i == len(slugs):
                log(f"{i} of {len(slugs)} papers: {stats['passages']:,} passages so far")
        except Exception as e:                         # one bad paper shouldn't stop the rest
            stats["failed"] += 1
            log(f"{s[:50]}: {e}")
        if progress:
            progress(i, len(slugs))
    log(f"Finished: {stats['papers']} paper(s), {stats['passages']:,} passages; {stats['failed']} failed.")
    return stats


# ---------------------------------------------------------------- searching

class Index:
    """All passage vectors in memory (float16), refreshed when the file gains or loses passages."""

    def __init__(self):
        self.lock = threading.Lock()
        self.ids = np.zeros(0, np.int64)
        self.slugs = np.zeros(0, np.int32)
        self.slug_names: list[str] = []
        self.slug_no: dict[str, int] = {}
        self.vecs = np.zeros((0, DIMS), np.float16)
        self.top_id = 0

    def _rows(self, icon, after: int):
        cur = icon.execute("SELECT id, slug, vec FROM chunks WHERE id > ? ORDER BY id", (after,))
        ids, slugs, vecs = [], [], []
        for r in cur:
            ids.append(r["id"])
            if r["slug"] not in self.slug_no:
                self.slug_no[r["slug"]] = len(self.slug_names); self.slug_names.append(r["slug"])
            slugs.append(self.slug_no[r["slug"]])
            vecs.append(np.frombuffer(r["vec"], np.float16))
        return (np.asarray(ids, np.int64), np.asarray(slugs, np.int32),
                np.stack(vecs) if vecs else np.zeros((0, DIMS), np.float16))

    def refresh(self, icon) -> None:
        with self.lock:
            count, top = icon.execute("SELECT count(*), coalesce(max(id), 0) FROM chunks").fetchone()
            if count == len(self.ids) and top == self.top_id:
                return
            new = icon.execute("SELECT count(*) FROM chunks WHERE id > ?", (self.top_id,)).fetchone()[0]
            if count != len(self.ids) + new:          # passages were replaced or removed: load everything again
                self.__init__()
            ids, slugs, vecs = self._rows(icon, self.top_id)
            self.ids = np.concatenate([self.ids, ids])
            self.slugs = np.concatenate([self.slugs, slugs])
            self.vecs = np.concatenate([self.vecs, vecs])
            self.top_id = int(self.ids.max()) if len(self.ids) else 0

    def search(self, q: np.ndarray, k: int = 30, per_paper: int = 3, exclude: str | None = None,
               pool: int = 600) -> list[tuple[int, float]]:
        """(passage id, cosine similarity), best first, at most `per_paper` from any one paper."""
        with self.lock:
            if not len(self.ids):
                return []
            q = q.astype(np.float32).ravel()
            scores = np.empty(len(self.ids), np.float32)
            for i in range(0, len(self.ids), 50000):  # float16 in memory, float32 to multiply
                scores[i:i + 50000] = self.vecs[i:i + 50000].astype(np.float32) @ q
            if exclude is not None and exclude in self.slug_no:
                scores[self.slugs == self.slug_no[exclude]] = -2.0
            top = np.argpartition(-scores, min(pool, len(scores) - 1))[:pool]
            top = top[np.argsort(-scores[top])]
            out, per = [], {}
            for j in top:
                if scores[j] <= -2.0:
                    break
                s = int(self.slugs[j])
                if per.get(s, 0) >= per_paper:
                    continue
                per[s] = per.get(s, 0) + 1
                out.append((int(self.ids[j]), float(scores[j])))
                if len(out) >= k:
                    break
            return out

    def vector(self, chunk_id: int) -> np.ndarray | None:
        with self.lock:
            hit = np.nonzero(self.ids == chunk_id)[0]
            return self.vecs[hit[0]].astype(np.float32) if len(hit) else None


_index: Index | None = None


def index() -> Index:
    global _index
    if _index is None:
        _index = Index()
    return _index


def find(icon, con, text: str | None = None, chunk_id: int | None = None, exclude: str | None = None,
         k: int = 30, per_paper: int = 3, w: Worker | None = None) -> dict:
    """Passages closest to a highlighted text (embedded as a query) or to a stored passage (its own vector)."""
    ix = index()
    ix.refresh(icon)
    if chunk_id is not None:
        q = ix.vector(chunk_id)
        if q is None:
            raise ValueError("that passage isn't in the index any more")
    else:
        text = re.sub(r"\s+", " ", text or "").strip()
        if len(text) < 3:
            raise ValueError("highlight or type a few words first")
        q = (w or worker()).embed([QUERY + text[:2000]])[0]
    hits = ix.search(q, k=k, per_paper=per_paper, exclude=exclude)
    if not hits:
        return {"results": [], "passages": len(ix.ids)}
    rows = {r["id"]: r for r in icon.execute(
        f"SELECT id, slug, n, page, text FROM chunks WHERE id IN ({','.join('?' * len(hits))})", [h[0] for h in hits])}
    slugs = list({rows[h[0]]["slug"] for h in hits if h[0] in rows})
    titles = {r["slug"]: (r["title"], r["year"]) for r in con.execute(
        f"SELECT slug, title, year FROM papers WHERE slug IN ({','.join('?' * len(slugs))})", slugs)}
    out = []
    for cid, score in hits:
        r = rows.get(cid)
        if not r:
            continue
        title, year = titles.get(r["slug"], (r["slug"], None))
        out.append({"id": cid, "slug": r["slug"], "n": r["n"], "page": r["page"], "text": r["text"],
                    "score": round(score, 3), "title": title, "year": year})
    return {"results": out, "passages": len(ix.ids)}


def status(icon, con) -> dict:
    papers, passages = icon.execute("SELECT count(*), coalesce(sum(chunks), 0) FROM papers WHERE model = ?",
                                    (MODEL,)).fetchone()
    with_text = sum(1 for r in con.execute("SELECT slug FROM papers") if (TEXT_DIR / f"{r['slug']}.txt").exists())
    size = sum(p.stat().st_size for p in SIM_DIR.glob("index.db*")) if SIM_DIR.exists() else 0
    return {"papers": papers, "passages": passages, "with_text": with_text, "mb": round(size / 1e6, 1), "model": MODEL}


def passages_of(icon, slug: str) -> dict[int, int]:
    """Stored passage ids of a paper, by their number."""
    return {r["n"]: r["id"] for r in icon.execute("SELECT id, n FROM chunks WHERE slug = ?", (slug,))}
