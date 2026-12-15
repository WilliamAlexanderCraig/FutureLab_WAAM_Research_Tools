"""The Explore map: a graph you build yourself, starting blank. You add a node (any text); "expand" uses the
embedding model to find the topics and references closest to it and adds them, joined to it; "find connections"
looks for links between nodes already on the map that aren't joined yet.

What it searches (the "corpus"), all embedded with the same small local model as the Cause web (bge-small-en-v1.5):
  - topics:     the method, defect, material and process names tagged on the adjacent items, plus the paper
                database's own terms for these (sensors, defects, materials, processes);
  - references: the adjacent items (title and summary) and the papers in the database (title).
The model runs in .venv-embed, in a worker process kept alive between requests (embed_worker.py); the vectors are
cached in data/adjacent/explore/vectors.npz, so only new texts are embedded. Nothing here changes either database.

Connection strength: raw similarity isn't comparable between a short topic name and a long summary, so each link's
strength is how its similarity ranks against random pairs of the same two kinds (0.99 = closer than 99% of them).
"""

from __future__ import annotations

import atexit
import json
import random
import subprocess
import threading
from collections import defaultdict
from pathlib import Path

import numpy as np

from . import DATA
from .causegraph import CAUSES_DIR, VENV_PYTHON

EXPLORE_DIR = DATA / "adjacent" / "explore"
VEC_FILE = EXPLORE_DIR / "vectors.npz"
WORKER = Path(__file__).with_name("embed_worker.py")
QUERY = "Represent this sentence for searching relevant passages: "   # bge's prefix for a short query vs passages
TOPIC_KINDS = ("method", "defect", "material", "process")
TERM_KIND = {"method": "sensor", "defect": "defect", "material": "material", "process": "process"}
DUP = 0.93                     # a candidate this similar to a node already chosen (or on the map) is a duplicate
SPELLING_CUT = 0.15            # method and defect names grouped this closely (the graph's trees) are one idea
SAMPLE = 20000                 # random pairs per kind of pair, for the strength scale


# ---------------------------------------------------------------- the embedder

class Embedder:
    """Talks to the worker process; caches every vector by its text."""

    def __init__(self):
        self.proc = None
        self.lock = threading.Lock()
        self.cache: dict[str, np.ndarray] = {}
        self.dirty = False
        if VEC_FILE.exists():
            z = np.load(VEC_FILE, allow_pickle=False)
            self.cache = dict(zip(z["texts"].tolist(), z["vectors"].astype(np.float32)))

    def _start(self):
        if not VENV_PYTHON.exists():
            raise RuntimeError(f"The embedding environment is missing ({VENV_PYTHON.parent.parent}).")
        self.proc = subprocess.Popen([str(VENV_PYTHON), str(WORKER), str(CAUSES_DIR / "model")], stdin=subprocess.PIPE,
                                     stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, bufsize=1)
        first = self.proc.stdout.readline()
        if not first.startswith('{"ready"'):
            raise RuntimeError("the embedding worker didn't start")

    def embed(self, texts: list[str]) -> np.ndarray:
        with self.lock:
            new = [t for t in dict.fromkeys(texts) if t not in self.cache]
            for i in range(0, len(new), 256):
                batch = new[i:i + 256]
                if self.proc is None or self.proc.poll() is not None:
                    self._start()
                self.proc.stdin.write(json.dumps({"texts": batch}) + "\n")
                self.proc.stdin.flush()
                reply = json.loads(self.proc.stdout.readline() or '{"error": "the embedding worker stopped"}')
                if "error" in reply:
                    raise RuntimeError(reply["error"])
                for t, v in zip(batch, reply["vectors"]):
                    self.cache[t] = np.asarray(v, dtype=np.float32)
                self.dirty = True
            return np.stack([self.cache[t] for t in texts]) if texts else np.zeros((0, 384), np.float32)

    def save(self):
        with self.lock:
            if not self.dirty:
                return
            EXPLORE_DIR.mkdir(parents=True, exist_ok=True)
            keys = list(self.cache)
            tmp = VEC_FILE.with_suffix(".tmp.npz")
            np.savez(tmp, texts=np.array(keys), vectors=np.stack([self.cache[k] for k in keys]))
            tmp.replace(VEC_FILE)
            self.dirty = False

    def close(self):
        if self.proc and self.proc.poll() is None:
            self.proc.stdin.close()
            self.proc.terminate()


_embedder: Embedder | None = None


def embedder() -> Embedder:
    global _embedder
    if _embedder is None:
        _embedder = Embedder()
        atexit.register(_embedder.close)
    return _embedder


# ---------------------------------------------------------------- the corpus

def topic_key(kind: str, name: str) -> str:
    return f"t:{kind}:{name}"


def gather(con) -> dict:
    """Everything that can appear on the map: {key: {type, sub, label, text}}, plus which items carry each topic and
    which WAAM papers use each method or defect."""
    from . import adjgraph
    from .adjgraph import norm
    entries: dict[str, dict] = {}
    tagged: dict[str, set] = defaultdict(set)          # topic key -> adjacent item ids
    papers_of: dict[str, set] = defaultdict(set)       # topic key -> WAAM paper ids
    alias = {k: adjgraph.aliases(con, k) for k in ("method", "defect")}
    for r in con.execute("SELECT id, title, summary, field, kind, year, tags FROM adjacent_items WHERE status <> 'hidden'"):
        entries[f"a:{r['id']}"] = {"type": "ref", "sub": "adjacent", "label": r["title"],
                                   "text": r["title"] + (". " + r["summary"] if r["summary"] else ""),
                                   "field": r["field"], "kind": r["kind"], "year": r["year"]}
        tags = json.loads(r["tags"] or "{}")
        for kind in TOPIC_KINDS:
            for x in tags.get(kind + "s") or []:
                name = alias[kind].get(norm(x), norm(x)) if kind in alias else norm(x)
                if name:
                    tagged[topic_key(kind, name)].add(r["id"])
    for kind in TOPIC_KINDS:                            # the paper database's own vocabulary
        for (name,) in con.execute("SELECT name FROM terms WHERE kind = ?", (TERM_KIND[kind],)):
            tagged.setdefault(topic_key(kind, norm(name)), set())
    for w in adjgraph.waam(con):
        papers_of[topic_key("method", w["method"])].add(w["paper"])
        papers_of[topic_key("defect", w["defect"])].add(w["paper"])
    for col, kind in (("material_id", "material"), ("process_id", "process")):
        for name, pid in con.execute(f"SELECT t.name, e.paper_id FROM examples e JOIN terms t ON t.id = e.{col}"):
            papers_of[topic_key(kind, norm(name))].add(pid)
    for k in set(tagged) | set(papers_of):
        _, kind, name = k.split(":", 2)
        entries[k] = {"type": "topic", "sub": kind, "label": name, "text": name}
    for r in con.execute("SELECT id, slug, title, year FROM papers WHERE title IS NOT NULL AND title <> ''"):
        entries[f"p:{r['id']}"] = {"type": "ref", "sub": "paper", "label": r["title"], "text": r["title"],
                                   "slug": r["slug"], "year": r["year"]}
    return {"entries": entries, "tagged": tagged, "papers_of": papers_of}


class Corpus:
    def __init__(self, con, log=print):
        g = gather(con)
        self.entries, self.tagged, self.papers_of = g["entries"], g["tagged"], g["papers_of"]
        self.keys = list(self.entries)
        self.index = {k: i for i, k in enumerate(self.keys)}
        emb = embedder()
        texts = [self.entries[k]["text"] for k in self.keys]
        new = sum(1 for t in texts if t not in emb.cache)
        if new:
            log(f"Embedding {new} new text(s) for the Explore map.")
        self.V = emb.embed(texts)
        topics = [i for i, k in enumerate(self.keys) if k.startswith("t:")]
        self.topic_rows = np.array(topics, dtype=int)
        self.ref_rows = np.array([i for i, k in enumerate(self.keys) if not k.startswith("t:")], dtype=int)
        # topics as queries against references (bge's query prefix), for topic → reference similarity
        self.Q = emb.embed([QUERY + self.entries[self.keys[i]]["text"] for i in topics])
        self.qrow = {int(i): j for j, i in enumerate(topics)}
        emb.save()
        self.scale = self._scale()
        self.group = spelling_groups()
        self.signature = signature(con)

    def _scale(self) -> dict[str, np.ndarray]:
        """Similarities of random pairs, per kind of pair, sorted: how a link's similarity ranks among them."""
        rnd = random.Random(7)
        T, R = self.topic_rows, self.ref_rows
        out = {}
        for name, (A, B) in {"tt": (T, T), "rr": (R, R), "tr": (T, R)}.items():
            if len(A) < 2 or len(B) < 2:
                out[name] = np.array([0.0, 1.0]); continue
            a = np.array([A[rnd.randrange(len(A))] for _ in range(SAMPLE)])
            b = np.array([B[rnd.randrange(len(B))] for _ in range(SAMPLE)])
            out[name] = np.sort(self._sim_rows(a, b))
        return out

    def _sim_rows(self, a: np.ndarray, b: np.ndarray) -> np.ndarray:
        """Similarity of corpus rows a[i] and b[i] (topic → reference uses the topic's query vector)."""
        out = np.empty(len(a), np.float32)
        for i, (x, y) in enumerate(zip(a, b)):
            out[i] = self.pair(int(x), int(y))
        return out

    def is_topic(self, row: int) -> bool:
        return self.keys[row].startswith("t:")

    def pair(self, x: int, y: int) -> float:
        tx, ty = self.is_topic(x), self.is_topic(y)
        if tx and not ty:
            return float(self.Q[self.qrow[x]] @ self.V[y])
        if ty and not tx:
            return float(self.Q[self.qrow[y]] @ self.V[x])
        return float(self.V[x] @ self.V[y])

    def strength(self, sim: float, kinds: str) -> float:
        s = self.scale[kinds]
        return round(float(np.searchsorted(s, sim)) / len(s), 4)


def spelling_groups() -> dict[str, str]:
    """{topic key: group id} for method and defect names that the graph's trees put together at SPELLING_CUT, so an
    expansion offers different ideas, not five spellings of one."""
    from . import adjgraph
    from .causegraph import groups_at
    out = {}
    for kind in ("method", "defect"):
        tree = adjgraph.load(kind)
        if not tree:
            continue
        for gi, members in enumerate(groups_at(tree["names"], tree["merges"], SPELLING_CUT)):
            if len(members) > 1:
                for name in members:
                    out[topic_key(kind, name)] = f"{kind}{gi}"
    return out


def signature(con) -> tuple:
    return (con.execute("SELECT count(*), coalesce(max(id), 0) FROM adjacent_items WHERE status <> 'hidden'").fetchone()[:],
            con.execute("SELECT count(*), coalesce(max(id), 0) FROM papers").fetchone()[:],
            con.execute("SELECT count(*) FROM terms").fetchone()[0])


_corpus: Corpus | None = None
_corpus_lock = threading.Lock()
_building = {"on": False, "error": None}


def corpus(con, log=print) -> Corpus:
    """The corpus, rebuilt when items or papers have been added since (only their new texts are embedded)."""
    global _corpus
    with _corpus_lock:
        if _corpus is None or _corpus.signature != signature(con):
            _corpus = Corpus(con, log)
        return _corpus


def status(con) -> dict:
    ready = _corpus is not None and _corpus.signature == signature(con)
    return {"ready": ready, "building": _building["on"], "error": _building["error"],
            "size": len(_corpus.keys) if _corpus else 0}


def prepare_async(connect) -> None:
    """Build the corpus in the background (the first time takes about a minute)."""
    if _building["on"]:
        return
    _building.update(on=True, error=None)

    def run():
        try:
            corpus(connect(), log=lambda *_: None)
        except Exception as e:
            _building["error"] = str(e)
        finally:
            _building["on"] = False
    threading.Thread(target=run, daemon=True, name="explore-index").start()


# ---------------------------------------------------------------- nodes on the map

def node_vectors(C: Corpus, nodes: list[dict]) -> dict:
    """For each map node: its corpus row (topics and references), or for a note its own vectors (as a topic-like
    query, both plain and with the query prefix)."""
    notes = [n for n in nodes if n["key"] not in C.index]
    texts = [(n.get("text") or n.get("label") or "").strip() or "(empty)" for n in notes]
    emb = embedder()
    if notes:
        plain = emb.embed(texts)
        query = emb.embed([QUERY + t for t in texts])
        emb.save()
    out = {}
    for n in nodes:
        out[n["key"]] = {"row": C.index[n["key"]]} if n["key"] in C.index else {}
    for i, n in enumerate(notes):
        out[n["key"]] = {"v": plain[i], "q": query[i]}
    return out


def _vec(C, nv: dict, as_query: bool) -> np.ndarray:
    """A node's vector to compare against topics (plain) or references (query form, for topics and notes)."""
    if "row" in nv:
        r = nv["row"]
        return C.Q[C.qrow[r]] if as_query and C.is_topic(r) else C.V[r]
    return nv["q"] if as_query else nv["v"]


def is_topicish(C, key: str) -> bool:
    return key.startswith("t:") or key not in C.index        # notes count as topics


def describe(C: Corpus, key: str) -> dict:
    e = C.entries[key]
    out = {"key": key, "type": e["type"], "sub": e["sub"], "label": e["label"]}
    if e["type"] == "topic":
        out["items"] = len(C.tagged.get(key, ())); out["waam"] = len(C.papers_of.get(key, ()))
    else:
        out.update({k: e.get(k) for k in ("field", "kind", "year", "slug") if e.get(k) is not None})
    return out


def expand(con, node: dict, on_map: list[dict], k: int = 6, what: str = "both", subs: list[str] | None = None) -> list[dict]:
    """The closest topics and/or references to `node`, leaving out what's on the map and near-duplicates."""
    C = corpus(con)
    nv = node_vectors(C, [node] + on_map)
    present = {n["key"] for n in on_map} | {node["key"]}
    taken: list[np.ndarray] = [_vec(C, v, False) for v in nv.values()]
    groups = {C.group[k] for k in present if k in C.group}       # ideas already on the map
    out = []
    for kind_of, rows in (("topic", C.topic_rows), ("ref", C.ref_rows)):
        if what not in ("both", "topics" if kind_of == "topic" else "refs"):
            continue
        q = _vec(C, nv[node["key"]], as_query=kind_of == "ref" and is_topicish(C, node["key"]))
        sims = C.V[rows] @ q
        kinds = ("tt" if is_topicish(C, node["key"]) else "tr") if kind_of == "topic" else \
                ("tr" if is_topicish(C, node["key"]) else "rr")
        picked = 0
        for j in np.argsort(-sims):
            if picked >= k:
                break
            row = int(rows[j]); key = C.keys[row]
            if key in present:
                continue
            if subs and C.entries[key]["sub"] not in subs:
                continue
            if C.group.get(key) in groups:
                continue                                  # another spelling of an idea already there
            v = C.V[row]
            if taken and max(float(v @ t) for t in taken) >= DUP:
                continue                                  # a near-duplicate of something already chosen
            taken.append(v)
            if key in C.group:
                groups.add(C.group[key])
            out.append(describe(C, key) | {"sim": round(float(sims[j]), 4), "strength": C.strength(float(sims[j]), kinds)})
            picked += 1
    return out


def connect(con, nodes: list[dict], edges: list[list[str]], min_strength: float = 0.995) -> list[dict]:
    """Links between map nodes that aren't joined yet: "tagged" when an item carries a topic (or a WAAM paper uses
    a method or reports a defect), "similar" when the two are closer than `min_strength` of random pairs."""
    C = corpus(con)
    nv = node_vectors(C, nodes)
    joined = {tuple(sorted(e[:2])) for e in edges}
    out = []
    for i in range(len(nodes)):
        for j in range(i + 1, len(nodes)):
            a, b = nodes[i]["key"], nodes[j]["key"]
            if tuple(sorted((a, b))) in joined:
                continue
            tag = _tagged(C, a, b)
            ta, tb = is_topicish(C, a), is_topicish(C, b)
            if ta and tb:
                sim, kinds = float(_vec(C, nv[a], False) @ _vec(C, nv[b], False)), "tt"
            elif not ta and not tb:
                sim, kinds = float(_vec(C, nv[a], False) @ _vec(C, nv[b], False)), "rr"
            else:
                t, r = (a, b) if ta else (b, a)
                sim, kinds = float(_vec(C, nv[t], True) @ _vec(C, nv[r], False)), "tr"
            st = C.strength(sim, kinds)
            if tag or st >= min_strength:
                out.append({"a": a, "b": b, "sim": round(sim, 4), "strength": st, "how": "tagged" if tag else "similar",
                            "why": tag})
    return sorted(out, key=lambda x: (x["how"] != "tagged", -x["strength"]))


def _tagged(C: Corpus, a: str, b: str) -> str | None:
    for t, r in ((a, b), (b, a)):
        if t.startswith("t:") and r.startswith("a:") and int(r[2:]) in C.tagged.get(t, ()):
            return "the item is tagged with it"
        if t.startswith("t:") and r.startswith("p:") and int(r[2:]) in C.papers_of.get(t, ()):
            return "the paper uses or reports it"
    return None


def details(con, key: str) -> dict:
    """What the side panel shows for a node."""
    C = corpus(con)
    if key not in C.entries:
        return {"key": key, "type": "note"}
    out = describe(C, key)
    if key.startswith("a:"):
        r = con.execute("SELECT * FROM adjacent_items WHERE id = ?", (int(key[2:]),)).fetchone()
        if r:
            out.update({"url": r["url"], "summary": r["summary"], "relevance": r["relevance"], "source": r["source"],
                        "copy": r["file_status"] if r["file_status"] in ("pdf", "page") else None, "id": r["id"]})
    elif key.startswith("t:"):
        ids = sorted(C.tagged.get(key, ()), reverse=True)
        out["refs"] = [describe(C, f"a:{i}") for i in ids if f"a:{i}" in C.entries][:200]
        pids = sorted(C.papers_of.get(key, ()), reverse=True)
        out["papers"] = [describe(C, f"p:{i}") for i in pids if f"p:{i}" in C.entries][:200]
    return out


def search(con, q: str, limit: int = 12) -> list[dict]:
    """Corpus entries whose label contains q (for adding a topic or reference by name)."""
    C = corpus(con)
    q = (q or "").strip().lower()
    if len(q) < 2:
        return []
    hits = [k for k in C.keys if q in C.entries[k]["label"].lower()]
    hits.sort(key=lambda k: (not k.startswith("t:"), not C.entries[k]["label"].lower().startswith(q), len(C.entries[k]["label"])))
    return [describe(C, k) for k in hits[:limit]]


def researched(con, topic: str, after: int = 0) -> dict:
    """Items that web lookups of `topic` (from the map's "Research this topic", or its saved search) added after item
    id `after`, and the newest item id now (to remember for next time)."""
    max_id = con.execute("SELECT coalesce(max(id), 0) FROM adjacent_items").fetchone()[0]
    rows = con.execute(
        "SELECT a.id, a.title, a.field, a.kind, a.year FROM adjacent_items a JOIN adjacent_lookups l ON l.id = a.lookup_id "
        "WHERE lower(l.topic) = lower(?) AND a.id > ? AND a.status <> 'hidden' ORDER BY a.id", (topic.strip(), after))
    items = [{"key": f"a:{r['id']}", "type": "ref", "sub": "adjacent", "label": r["title"], "field": r["field"],
              "kind": r["kind"], "year": r["year"]} for r in rows]
    return {"max_id": max_id, "items": items}
