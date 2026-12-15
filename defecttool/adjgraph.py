"""The Adjacent fields graph: detection methods → the defects they find, in the fields next to WAAM, with the gaps.

Every adjacent item carries method and defect tags (written by Claude when it saved the item). Each pair of a method
and a defect on the same item is a link. The tags are messy (one method under a dozen spellings), so names are
grouped by meaning the same way as the Cause web: embedded with the small local model (BAAI/bge-small-en-v1.5, in
.venv-embed) and put in merge trees, one for methods and one for defects, cut live in the browser by a slider.

The paper database's own detection results (WAAM papers: which sensor found which defect, and when) are grouped in
the same trees, so each link can be marked:
  - gap:          no WAAM paper in the database uses a method of this group on a defect of this group;
  - after build:  WAAM papers do, but only after the build (post-print), never during it;
  - in WAAM:      WAAM papers already do it during the build (in situ or between layers).
The paper database is only read, never changed.

Files: data/adjacent/graph/ holds the trees (nodes-method.json, tree-method.json, nodes-defect.json,
tree-defect.json) and Claude Haiku's group names (group_names.json). Embeddings and the model are shared with the
Cause web (data/causes/). Your merge and split fixes live in vocab/adjacent_graph.yaml.
"""

from __future__ import annotations

import hashlib
import json
import subprocess
from collections import defaultdict

import yaml

from . import DATA, VOCAB_DIR
from .causegraph import CAUSES_DIR, MAX_DIST, NAME_MIN, SCRIPT, VENV_PYTHON, named_clusters
from .vocab import Vocab, key

GRAPH_DIR = DATA / "adjacent" / "graph"
NAMES_FILE = GRAPH_DIR / "group_names.json"
FIXES_FILE = VOCAB_DIR / "adjacent_graph.yaml"
KINDS = ("method", "defect")
TAG = {"method": "methods", "defect": "defects"}
TERM = {"method": "sensor", "defect": "defect"}
TIMING = {"in_situ": 0, "between_layers": 1, "post_print": 2}
NAME_BATCH = 50
FIXES_HEADER = """# Fixes for the Adjacent fields graph's grouping. The graph's merge and split buttons write this file; you can edit
# it too (then press Rebuild groups on the graph).
#   method / defect: lists for that tree
#     together: each list is names that always share a group
#     apart:    each list is names that never share a group
"""


def norm(text) -> str:
    return key(text).strip(" .,;:")


def nodes_file(kind: str):
    return GRAPH_DIR / f"nodes-{kind}.json"


def tree_file(kind: str):
    return GRAPH_DIR / f"tree-{kind}.json"


# ---------------------------------------------------------------- the names and links

def items(con) -> list[dict]:
    """The adjacent items that aren't hidden, with their method and defect names normalised. A tag spelled exactly
    like one of the database's aliases takes that term's name ("ae sensor" → acoustic emission sensor), so it
    lines up with the WAAM papers' names."""
    alias = {k: aliases(con, k) for k in KINDS}
    canon = lambda k, x: alias[k].get(norm(x), norm(x))
    out = []
    for r in con.execute("SELECT id, title, url, field, kind, year, tags, file_status, rating FROM adjacent_items "
                         "WHERE status <> 'hidden' ORDER BY id"):
        tags = json.loads(r["tags"] or "{}")
        out.append(dict(r) | {k: sorted({canon(k, x) for x in tags.get(TAG[k]) or [] if norm(x)}) for k in KINDS})
    return out


def waam(con) -> list[dict]:
    """The paper database's detection results: sensor, defect, paper, timing, result."""
    rows = con.execute(
        "SELECT s.name AS sensor, d.name AS defect, e.paper_id, f.timing, f.result FROM facts f "
        "JOIN examples e ON e.id = f.example_id JOIN terms s ON s.id = f.sensor_id JOIN terms d ON d.id = e.defect_id "
        "WHERE f.kind = 'detection'")
    return [{"method": norm(r["sensor"]), "defect": norm(r["defect"]), "paper": r["paper_id"],
             "timing": TIMING.get(r["timing"], 2), "result": r["result"]} for r in rows]


def aliases(con, kind: str) -> dict[str, str]:
    """{alias: term name} (both normalised) for the database's sensor or defect terms."""
    out = {}
    for r in con.execute("SELECT a.alias, t.name FROM term_aliases a JOIN terms t ON t.id = a.term_id WHERE t.kind = ?",
                         (TERM[kind],)):
        out[norm(r[0])] = norm(r[1])
    for t in Vocab.load().terms:
        if t.kind == TERM[kind]:
            for a in t.aliases:
                out[norm(a)] = norm(t.name)
    return out


def names(con, kind: str, its=None, wa=None) -> list[str]:
    its = items(con) if its is None else its
    wa = waam(con) if wa is None else wa
    return sorted({n for it in its for n in it[kind]} | {w[kind] for w in wa})


# ---------------------------------------------------------------- fixes

def load_fixes(path=None) -> dict:
    path = path or FIXES_FILE
    data = (yaml.safe_load(path.read_text()) if path.exists() else None) or {}
    clean = lambda groups: [[str(x) for x in g] for g in groups or [] if isinstance(g, list) and len(g) >= 2]
    return {k: {"together": clean((data.get(k) or {}).get("together")), "apart": clean((data.get(k) or {}).get("apart"))}
            for k in KINDS}


def save_fix(kind: str, how: str, group: list[str], remove: bool = False, path=None) -> dict:
    if kind not in KINDS or how not in ("together", "apart"):
        raise ValueError("unknown fix")
    group = [str(x) for x in group]
    if len(set(group)) < 2:
        raise ValueError("a fix needs two different names")
    path = path or FIXES_FILE
    fixes = load_fixes(path)
    lst = fixes[kind][how]
    same = [g for g in lst if sorted(g) == sorted(group)]
    if remove:
        for g in same:
            lst.remove(g)
    elif not same:
        lst.append(group)
    path.write_text(FIXES_HEADER + yaml.safe_dump(fixes, allow_unicode=True, sort_keys=False))
    return fixes


# ---------------------------------------------------------------- building the trees

def build(con, log=print, name: bool = True) -> dict:
    """Embed and group the method names and the defect names (two trees), then name the groups."""
    if not VENV_PYTHON.exists():
        raise RuntimeError(f"The embedding environment is missing ({VENV_PYTHON.parent.parent}).")
    GRAPH_DIR.mkdir(parents=True, exist_ok=True)
    its, wa, fixes = items(con), waam(con), load_fixes()
    out = {}
    for kind in KINDS:
        labels = names(con, kind, its, wa)
        together = fixes[kind]["together"]
        log(f"Grouping {len(labels)} {kind} names by meaning"
            + (f" ({len(fixes[kind]['together'])} merge and {len(fixes[kind]['apart'])} split fix(es) of yours)"
               if fixes[kind]["together"] or fixes[kind]["apart"] else "") + ".")
        tmp = nodes_file(kind).with_suffix(".building.json")
        tmp.write_text(json.dumps({"labels": labels, "together": together, "apart": fixes[kind]["apart"]}, ensure_ascii=False))
        proc = subprocess.run([str(VENV_PYTHON), str(SCRIPT), str(tmp), str(tree_file(kind)) + ".building", str(CAUSES_DIR)],
                              capture_output=True, text=True, timeout=1800)
        for line in proc.stdout.splitlines():
            log(line)
        if proc.returncode:
            log(proc.stderr[-2000:])
            raise RuntimeError(f"building the {kind} tree failed")
        tmp.replace(nodes_file(kind))
        (tree_file(kind).parent / (tree_file(kind).name + ".building")).replace(tree_file(kind))
        out[kind] = len(labels)
    if name:
        try:
            for kind in KINDS:
                name_groups(con, kind, log=log)
        except Exception as e:                   # names are a nicety: the groups work without them
            log(f"Naming the groups failed ({e!r}); they keep their most common name for now.")
    return out


def load(kind: str) -> dict | None:
    if not (nodes_file(kind).exists() and tree_file(kind).exists()):
        return None
    tree = json.loads(tree_file(kind).read_text())
    labels = json.loads(nodes_file(kind).read_text())["labels"]
    if tree.get("n") != len(labels):
        return None
    return {"names": labels, "merges": tree["merges"]}


def group_key(kind: str, members) -> str:
    return kind + ":" + hashlib.sha1("\n".join(sorted(members)).encode()).hexdigest()[:16]


def load_names() -> dict[str, str]:
    return json.loads(NAMES_FILE.read_text()) if NAMES_FILE.exists() else {}


def name_groups(con, kind: str, log=print, model_id: str | None = None) -> int:
    """Ask Claude Haiku for a short name for each group (of NAME_MIN or more names) not named yet."""
    from . import extract as ex
    from . import vision as vis
    tree = load(kind)
    if not tree:
        return 0
    cache = load_names()
    count = defaultdict(int)
    for it in items(con):
        for n in it[kind]:
            count[n] += 1
    for w in waam(con):
        count[w[kind]] += 1
    todo, seen = [], set()
    for _, m in named_clusters(tree["names"], tree["merges"]):
        k = group_key(kind, m)
        if k not in cache and k not in seen:
            seen.add(k)
            todo.append((k, sorted(m, key=lambda x: -count.get(x, 0))))
    if not todo:
        return 0
    if not ex.has_credentials():
        log("No Claude API key, so the groups keep their most common name."); return 0
    schema = {"type": "object", "additionalProperties": False, "required": ["results"], "properties": {"results": {
        "type": "array", "items": {"type": "object", "additionalProperties": False, "required": ["n", "name"],
                                   "properties": {"n": {"type": "integer"}, "name": {"type": "string"}}}}}}
    system = {
        "method": "You name groups of short phrases. Each phrase is a method or sensor for inspecting, monitoring or "
                  "measuring metal parts (non-destructive testing, process monitoring, measurement), as research "
                  "papers, patents and standards name it. For each numbered group give one short name (1 to 4 words, "
                  "in Title Case like 'Phased Array Ultrasonics') that covers every phrase in it. When a standard name "
                  "covers the group (Ultrasonic Testing, Eddy Current Testing, Acoustic Emission, X-ray CT, Infrared "
                  "Thermography, Magnetic Barkhausen Noise, ...), use it. The phrases are listed most common first.",
        "defect": "You name groups of short phrases. Each phrase is a defect or irregularity in welded, cast, "
                  "additively manufactured or other metal parts, as research papers name it. For each numbered group "
                  "give one short name (1 to 4 words, in Title Case like 'Lack of Fusion') that covers every phrase in "
                  "it. When a standard defect name covers the group (Porosity, Cracking, Lack of Fusion, Residual "
                  "Stress, Distortion, Inclusions, ...), use it. The phrases are listed most common first.",
    }[kind]
    log(f"Naming {len(todo)} {kind} group(s) with Claude Haiku.")
    named = 0
    for i0 in range(0, len(todo), NAME_BATCH):
        batch = todo[i0:i0 + NAME_BATCH]
        user = "\n".join(f"{i}. " + "; ".join(m[:15]) + (f"; and {len(m) - 15} more" if len(m) > 15 else "")
                         for i, (_, m) in enumerate(batch, start=1))
        got = vis._claude_reply(system, user, f"adjacent {kind} group names", log, model_id or "claude-haiku-5-5", schema)
        if not got:
            continue
        try:
            answers = {a["n"]: a["name"].strip() for a in json.loads(got[0])["results"] if a.get("name")}
        except (json.JSONDecodeError, KeyError, TypeError):
            continue
        for i, (k, _) in enumerate(batch, start=1):
            if answers.get(i):
                cache[k] = answers[i][:60]
                named += 1
        NAMES_FILE.write_text(json.dumps(cache, ensure_ascii=False, indent=0))
    log(f"Named {named} {kind} group(s).")
    return named


def stale(con) -> int:
    """How many names aren't in the trees yet (new tags since the last build)."""
    out = 0
    its, wa = items(con), waam(con)
    for kind in KINDS:
        tree = load(kind)
        have = set(tree["names"]) if tree else set()
        out += len(set(names(con, kind, its, wa)) - have)
    return out


# ---------------------------------------------------------------- what the page draws

def web_data(con) -> dict:
    """Everything the graph page needs; the grouping, filtering and adding up happen in the browser.

    For each kind: names (the tree's leaves first, then names added since the last build), merges, n_tree, gnames
    [[merge index, name]], counts (adjacent items per name), waam (WAAM papers per name).
    items: [[id, title, url, field, kind, year, copy, rating, [methods], [defects]]]; alinks: [[method, defect, item]] (indexes);
    wlinks: [[method, defect, paper, timing, result]]; papers: [[id, slug, title, year]]."""
    from . import adjacent
    its, wa = items(con), waam(con)
    gn = load_names()
    out = {"fields": adjacent.FIELDS, "kinds": adjacent.KINDS, "timings": ["in situ", "between layers", "after the build"],
           "fixes": load_fixes()}
    idx = {}
    for kind in KINDS:
        tree = load(kind) or {"names": [], "merges": []}
        labels = list(tree["names"])
        have = set(labels)
        labels += [n for n in names(con, kind, its, wa) if n not in have]
        idx[kind] = {n: i for i, n in enumerate(labels)}
        counts, wcount = [0] * len(labels), [set() for _ in labels]
        for it in its:
            for n in it[kind]:
                counts[idx[kind][n]] += 1
        for w in wa:
            wcount[idx[kind][w[kind]]].add(w["paper"])
        gnames = [[i, gn[group_key(kind, m)]] for i, m in named_clusters(tree["names"], tree["merges"])
                  if group_key(kind, m) in gn]
        out[kind] = {"names": labels, "merges": tree["merges"], "n_tree": len(tree["names"]), "gnames": gnames,
                     "counts": counts, "waam": [len(s) for s in wcount]}
    fi = {f: i for i, f in enumerate(adjacent.FIELDS)}
    ki = {k: i for i, k in enumerate(adjacent.KINDS)}
    out["items"] = [[it["id"], it["title"], it["url"], fi.get(it["field"], len(fi) - 1), ki.get(it["kind"], 0),
                     it["year"], 1 if it["file_status"] == "pdf" else 2 if it["file_status"] == "page" else 0,
                     it["rating"] or 0, [idx["method"][m] for m in it["method"]], [idx["defect"][d] for d in it["defect"]]]
                    for it in its]
    out["alinks"] = [[idx["method"][m], idx["defect"][d], j]
                     for j, it in enumerate(its) for m in it["method"] for d in it["defect"]]
    pids = sorted({w["paper"] for w in wa})
    pi = {p: i for i, p in enumerate(pids)}
    seen, wl = set(), []
    for w in wa:
        k = (idx["method"][w["method"]], idx["defect"][w["defect"]], pi[w["paper"]], w["timing"])
        if k not in seen:
            seen.add(k)
            wl.append([*k, w["result"] or "detected"])
    out["wlinks"] = wl
    rows = {r[0]: r for r in con.execute(f"SELECT id, slug, title, year FROM papers WHERE id IN ({','.join('?' * len(pids))})",
                                         pids)} if pids else {}
    out["papers"] = [[p, rows[p][1], rows[p][2], rows[p][3]] if p in rows else [p, "", "", None] for p in pids]
    out["stale"] = sum(1 for kind in KINDS for i in range(out[kind]["n_tree"], len(out[kind]["names"])))
    return out
