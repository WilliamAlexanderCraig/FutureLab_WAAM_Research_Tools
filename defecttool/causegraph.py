"""The cause web's grouping (phase 2): nodes from cause_links, and a merge tree that groups node names by meaning.

Nodes: every name in cause_links. Defects (the defect vocabulary, and other defects a chain passes through) keep
their own names; they're grouped by the Defect × sensor groups instead, if at all. Every other name (process
parameters, conditions, mechanisms) is embedded with a small local model and put in one merge tree (average linkage
on cosine distance): one tree for all types, because the model doesn't always type the same thing the same way. A
group's type is its members' most common one.

The tree is built in the tool's own environment (.venv-embed, see embed_cluster.py) by "Rebuild groups", and saved
as data/causes/nodes.json (the names, in the tree's leaf order) and data/causes/tree.json (the merges). The page
cuts the tree at the slider's distance in the browser: everything merged below it is one group.

Your fixes (phase 4) live in vocab/causes.yaml: "together" lists of names always in one group, "apart" lists of names
never in one group. The page's merge and split buttons write them and rebuild the tree; you can also edit the file.

Group names: every group of 3 or more names that forms within the slider's range gets a short name from Claude Haiku
(name_groups), kept in data/causes/group_names.json by its member names, so a rebuild only names groups that changed.
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
from collections import Counter, defaultdict
from pathlib import Path

import yaml

from . import DATA, VOCAB_DIR

CAUSES_DIR = DATA / "causes"
NODES_FILE = CAUSES_DIR / "nodes.json"
TREE_FILE = CAUSES_DIR / "tree.json"
DEFECT_NODES_FILE = CAUSES_DIR / "nodes-defects.json"     # defects get their own tree, so a defect never merges
DEFECT_TREE_FILE = CAUSES_DIR / "tree-defects.json"       # with a cause
TOOL_DIR = Path(__file__).resolve().parent.parent
VENV_PYTHON = TOOL_DIR / ".venv-embed" / "bin" / "python"
SCRIPT = Path(__file__).with_name("embed_cluster.py")
FIXES_FILE = VOCAB_DIR / "causes.yaml"
NAMES_FILE = CAUSES_DIR / "group_names.json"
MAX_DIST = 0.35                     # the slider's range: groups that only form above it are never shown
NAME_MIN = 3                        # groups this big or bigger get a name of their own
NAME_BATCH = 50
FIXES_HEADER = """# Fixes for the Cause web's grouping. The page's merge and split buttons write this file; you can edit it too
# (then press Rebuild groups on the page).
#   together: each list is names that always share a group
#   apart:    each list is names that never share a group, at any slider position
"""


def load_fixes(path: Path | None = None) -> dict:
    path = path or FIXES_FILE
    data = (yaml.safe_load(path.read_text()) if path.exists() else None) or {}
    clean = lambda groups: [[str(x) for x in g] for g in groups or [] if isinstance(g, list) and len(g) >= 2]
    return {"together": clean(data.get("together")), "apart": clean(data.get("apart"))}


def save_fix(kind: str, names: list[str], remove: bool = False, path: Path | None = None) -> dict:
    """Add (or remove) one "together" or "apart" list. Returns the fixes as saved."""
    if kind not in ("together", "apart"):
        raise ValueError(kind)
    path = path or FIXES_FILE
    names = list(dict.fromkeys(n.strip() for n in names if n and n.strip()))
    fixes = load_fixes(path)
    same = lambda g: set(g) == set(names)
    if remove:
        fixes[kind] = [g for g in fixes[kind] if not same(g)]
    elif len(names) >= 2 and not any(same(g) for g in fixes[kind]):
        fixes[kind].append(names)
        other = "apart" if kind == "together" else "together"     # a pair can't be both: the newer fix wins
        fixes[other] = [g for g in fixes[other] if not set(names) <= set(g)]
    path.write_text(FIXES_HEADER + yaml.safe_dump(fixes, default_flow_style=None, allow_unicode=True, sort_keys=False,
                                                  width=120))
    return fixes


SOURCES = ["defect example", "paper reading: own results", "paper reading: cited or general", "consequence reading"]
CONSEQ_KEY = 10_000_000              # a consequence's key is -(CONSEQ_KEY + its id): apart from relations' -id


def all_links(con):
    """Every cause link, from both sources, as (key, paper_id, src, src_type, src_state, dst, dst_type, grounded,
    source, supported): the defect examples' causes (causes.py; key = the cause fact's id, source 0) and the
    full-paper reading (causal.py; key = minus the relation's id, source 1 for the authors' own results, 2 for cited
    or general). supported: 0 when the support check (causal_support.py) found the paper doesn't support the link."""
    yield from con.execute("SELECT fact_id, paper_id, src, src_type, src_state, dst, dst_type, grounded, 0, 1 "
                           "FROM cause_links ORDER BY id")
    yield from con.execute("SELECT -l.relation_id, l.paper_id, l.src, l.src_type, l.src_state, l.dst, l.dst_type, "
                           "l.grounded, CASE r.basis WHEN 'own results' THEN 1 ELSE 2 END, coalesce(l.supported, 1) "
                           "FROM relation_links l JOIN causal_relations r ON r.id = l.relation_id ORDER BY l.id")
    # what defects result in (consequences.py): defect -> consequence group, source 3; "no clear effect" left out
    yield from con.execute(f"SELECT -({CONSEQ_KEY} + id), paper_id, defect, 'defect', 'present', grp, 'consequence', "
                           "1, 3, 1 FROM consequence_items WHERE effect = 'worse' ORDER BY id")


def nodes(con) -> dict[str, dict]:
    """{name: {type, kind ("defect" or "factor"), links, papers}} for every name in cause_links."""
    types: dict[str, Counter] = defaultdict(Counter)
    links: Counter = Counter()
    papers: dict[str, set] = defaultdict(set)
    for _, pid, s, st, _, d, dt, _, _, _ in all_links(con):
        for name, typ in ((s, st), (d, dt)):
            types[name][typ] += 1
            links[name] += 1
            papers[name].add(pid)
    out = {}
    for name, c in types.items():
        typ = "defect" if c.get("defect") else "consequence" if c.get("consequence") else c.most_common(1)[0][0]
        out[name] = {"type": typ, "kind": typ if typ in ("defect", "consequence") else "factor", "links": links[name],
                     "papers": len(papers[name])}
    return out


def factor_names(con) -> list[str]:
    return sorted(n for n, d in nodes(con).items() if d["kind"] == "factor")


def _build_tree(names: list[str], nodes_file: Path, tree_file: Path, log) -> None:
    """Embed `names` and build their merge tree (in .venv-embed), with your fixes; write nodes_file and tree_file."""
    tmp = nodes_file.with_suffix(".building.json")
    fixes = load_fixes()
    tmp.write_text(json.dumps({"labels": names, **fixes}, ensure_ascii=False))
    proc = subprocess.run([str(VENV_PYTHON), str(SCRIPT), str(tmp), str(tree_file) + ".building", str(CAUSES_DIR)],
                          capture_output=True, text=True, timeout=1800)
    for line in proc.stdout.splitlines():
        log(line)
    if proc.returncode:
        log(proc.stderr[-2000:])
        raise RuntimeError("building the merge tree failed")
    tmp.replace(nodes_file)
    Path(str(tree_file) + ".building").replace(tree_file)


def build(con, log=print) -> dict:
    """Embed and group the cause names, and (separately) the defect names; name the groups. Returns the cause tree."""
    if not VENV_PYTHON.exists():
        raise RuntimeError(f"The embedding environment is missing ({VENV_PYTHON.parent.parent}). Create it with: "
                           f"python3 -m venv .venv-embed && .venv-embed/bin/pip install fastembed scipy")
    CAUSES_DIR.mkdir(parents=True, exist_ok=True)
    nd = nodes(con)
    fixes = load_fixes()
    factors = sorted(n for n, d in nd.items() if d["kind"] == "factor")
    defects = sorted(n for n, d in nd.items() if d["kind"] == "defect")
    log(f"Grouping {len(factors)} cause names (process parameters, conditions and mechanisms) and {len(defects)} defect "
        f"names by meaning, in two separate trees"
        + (f", with your {len(fixes['together'])} merge and {len(fixes['apart'])} split fix(es)."
           if fixes["together"] or fixes["apart"] else "."))
    _build_tree(factors, NODES_FILE, TREE_FILE, log)
    _build_tree(defects, DEFECT_NODES_FILE, DEFECT_TREE_FILE, log)
    tree, dtree = load(), load("defect")
    try:
        name_groups(con, tree, log=log)
        name_groups(con, dtree, log=log, kind="defect")
    except Exception as e:                       # names are a nicety: the groups work without them
        log(f"Naming the groups failed ({e!r}); they keep their most common name for now.")
    return tree


def _group_key(members) -> str:
    import hashlib
    return hashlib.sha1("\n".join(sorted(members)).encode()).hexdigest()[:16]


def named_clusters(names: list[str], merges: list) -> list[tuple[int, list[str]]]:
    """(merge index, members) for every group of NAME_MIN or more names that forms within the slider's range."""
    n, members, out = len(names), {}, []
    for i, (a, b, d, _) in enumerate(merges):
        m = (members.pop(a, None) if a >= n else [names[a]]) + (members.pop(b, None) if b >= n else [names[b]])
        members[n + i] = m
        if d <= MAX_DIST and len(m) >= NAME_MIN:
            out.append((i, m))
    return out


def load_names() -> dict[str, str]:
    return json.loads(NAMES_FILE.read_text()) if NAMES_FILE.exists() else {}


def name_groups(con, tree: dict | None, log=print, model_id: str | None = None, kind: str = "factor") -> int:
    """Ask Claude Haiku for a short name for each group not named yet. Returns how many were named."""
    from . import extract as ex
    from . import vision as vis
    if not tree:
        return 0
    cache = load_names()
    papers = {k: v["papers"] for k, v in nodes(con).items()}
    todo, seen = [], set()
    for _, m in named_clusters(tree["names"], tree["merges"]):
        k = _group_key(m)
        if k not in cache and k not in seen:
            seen.add(k)
            todo.append((k, sorted(m, key=lambda x: -papers.get(x, 0))))
    if not todo:
        return 0
    if not ex.has_credentials():
        log("No Claude API key, so the groups keep their most common name."); return 0
    schema = {"type": "object", "additionalProperties": False, "required": ["results"], "properties": {"results": {
        "type": "array", "items": {"type": "object", "additionalProperties": False, "required": ["n", "name"],
                                   "properties": {"n": {"type": "integer"}, "name": {"type": "string"}}}}}}
    system = ("You name groups of short phrases. Each phrase is a cause of welding or wire-arc additive manufacturing "
              "defects, taken from research papers (process parameters, conditions, materials or physical "
              "mechanisms). For each numbered group give one short name (1 to 4 words, lower case except names and "
              "chemical symbols) that covers every phrase in it, in the same plain style, without direction words "
              "(no high, low, excessive, insufficient). When one phrase already covers the whole group, use it. The "
              "phrases are listed most common first.")
    if kind == "defect":
        system = ("You name groups of short phrases. Each phrase is a defect or irregularity in welded or wire-arc "
                  "additively manufactured parts, as research papers name it. For each numbered group give one short "
                  "name (1 to 4 words, in Title Case like 'Lack of Fusion') that covers every phrase in it. When a "
                  "standard defect name covers the group (Porosity, Cracking, Lack of Fusion, Residual Stress, "
                  "Distortion, Humping, Spatter, Oxidation, Inclusions, Surface Roughness, ...), use it. The phrases "
                  "are listed most common first.")
    log(f"Naming {len(todo)} {'defect ' if kind == 'defect' else ''}group(s) with Claude Haiku.")
    named = 0
    batches = [todo[i:i + NAME_BATCH] for i in range(0, len(todo), NAME_BATCH)]

    def ask(batch):
        user = "\n".join(f"{i}. " + "; ".join(m[:15]) + (f"; and {len(m) - 15} more" if len(m) > 15 else "")
                         for i, (_, m) in enumerate(batch, start=1))
        return vis._claude_reply(system, user, "group names", log, model_id or "claude-haiku-5-5", schema)

    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(max_workers=4) as pool:
        replies = list(pool.map(ask, batches))
    for batch, got in zip(batches, replies):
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
    log(f"Named {named} group(s).")
    return named


def load(kind: str = "factor") -> dict | None:
    """The last build of the cause tree (or with kind="defect", the defect tree): {"names": [...], "merges":
    [[a, b, distance, size], ...], "model"}, or None."""
    nodes_file, tree_file = (DEFECT_NODES_FILE, DEFECT_TREE_FILE) if kind == "defect" else (NODES_FILE, TREE_FILE)
    if not (nodes_file.exists() and tree_file.exists()):
        return None
    tree = json.loads(tree_file.read_text())
    names = json.loads(nodes_file.read_text())["labels"]
    if tree.get("n") != len(names):
        return None
    return {"names": names, "merges": tree["merges"], "model": tree.get("model")}


def groups_at(names: list[str], merges: list, distance: float) -> list[list[str]]:
    """Cut the tree: names merged at or below `distance` share a group. The same cut the page makes."""
    n = len(names)
    parent = list(range(2 * n))

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x
    for i, (a, b, d, _) in enumerate(merges):
        if d <= distance:
            parent[find(a)] = n + i
            parent[find(b)] = n + i
    out: dict[int, list[str]] = defaultdict(list)
    for i, name in enumerate(names):
        out[find(i)].append(name)
    return sorted(out.values(), key=lambda g: (-len(g), g[0]))


OTHER_STEELS, OTHER_METALS, NOT_STATED = "Other steels", "Other metals", "Not stated"


def material_families(name: str | None, vocab=None) -> list[str]:
    """The material families an example's material belongs to, for the Cause web's material filter: the vocabulary's
    families (Mild Steel, Stainless Steel, Aluminium Alloys, ...), "Other steels", "Other metals", or "Not stated".
    "X and Y" gives both."""
    from .vocab import Vocab
    vocab = vocab or Vocab.load()
    whole = (name or "").strip().lower()
    if not whole or whole in ("null", "n/a", "none") or re.search(r"\bnot\b|unspecified|unknown", whole) or len(whole) > 60:
        return [NOT_STATED]
    out = []
    for part in re.split(r"\s+and\s+|\s*,\s*", (name or "").strip()):
        p = part.strip()
        low = p.lower()
        fam = vocab.canonical("material", p)
        if fam:
            out.append(fam)
        elif not p:
            continue
        elif re.search(r"stainless|\bss ?3\d\d|\b3[01]\dl?\b|duplex", low):
            out.append("Stainless Steel")
        elif re.search(r"\bti\b|cp-ti|titan|ti-?6al", low):
            out.append("Titanium Alloys")
        elif re.search(r"inconel|nickel|\bin ?(625|718)\b|hastelloy", low):
            out.append("Nickel Superalloys")
        elif re.search(r"alumin", low):
            out.append("Aluminium Alloys")
        elif re.search(r"magnes|\baz\d", low):
            out.append("Magnesium Alloys")
        elif re.search(r"copper|bronze|brass", low):
            out.append("Copper Alloys")
        elif "steel" in low or "aermet" in low:
            out.append(OTHER_STEELS)
        else:
            out.append(OTHER_METALS)
    return list(dict.fromkeys(out)) or [NOT_STATED]


def _materials(con) -> tuple[list[str], dict, dict]:
    """(families most used first, {fact key: [family index...]}, {paper id: [family index...]}). A defect example's
    cause gets its example's material; a full-paper relation gets the materials of its paper's examples."""
    from .vocab import Vocab
    vocab = Vocab.load()
    fams_of: dict[str | None, list[str]] = {}
    by_example, by_paper = {}, defaultdict(set)
    for eid, pid, name in con.execute("SELECT e.id, e.paper_id, t.name FROM examples e LEFT JOIN terms t ON t.id = e.material_id"):
        if name not in fams_of:
            fams_of[name] = material_families(name, vocab)
        by_example[eid] = fams_of[name]
        by_paper[pid].update(fams_of[name])
    count = Counter(f for fs in by_paper.values() for f in fs)
    order = sorted(count, key=lambda f: (f in (OTHER_STEELS, OTHER_METALS, NOT_STATED), -count[f], f))
    at = {f: i for i, f in enumerate(order)}
    facts = {r[0]: [at[f] for f in by_example.get(r[1], [NOT_STATED]) if f in at] for r in
             con.execute("SELECT id, example_id FROM facts WHERE kind = 'cause'")}
    papers = {pid: sorted(at[f] for f in fs) for pid, fs in by_paper.items()}
    return order, facts, papers


TYPES = ["process parameter", "condition or material", "mechanism", "defect", "consequence"]
STATES = ["high", "low", "present"]
LEVEL_CODE = {"WAAM defect paper": 0, "related": 1, "not relevant": 2}


def web_data(con) -> dict:
    """Everything the Cause web page needs, compact: names (the tree's leaves first, then names added since the last
    build, then defects), the merges, every link as [src, dst, state, paper, grounded, fact], and per paper its
    relevance level (0 WAAM defect paper, 1 related, 2 not relevant, 3 not sorted) and wire-laser / EB tag."""
    from . import relevance
    from .groups import Groups
    tree = load()
    nd = nodes(con)
    in_tree = tree["names"] if tree else []
    known = set(in_tree)
    new = sorted(n for n, d in nd.items() if d["kind"] == "factor" and n not in known)
    dtree = load("defect")
    d_in = [n for n in (dtree["names"] if dtree else [])]
    d_known = set(d_in)
    d_new = sorted(n for n, d in nd.items() if d["kind"] == "defect" and n not in d_known)
    conseqs = sorted(n for n, d in nd.items() if d["kind"] == "consequence")
    names = in_tree + new + d_in + d_new + conseqs
    idx = {n: i for i, n in enumerate(names)}
    groups = Groups.load()
    links, pids = [], set()
    mats, fact_mats, paper_mats = _materials(con)
    msets: dict[tuple, int] = {}
    not_stated = [mats.index(NOT_STATED)] if NOT_STATED in mats else []

    def mset(key, pid):
        """The id of this link's set of material families (shared, to keep the data small)."""
        m = tuple(fact_mats.get(key) or paper_mats.get(pid) or not_stated) if key > 0 else \
            tuple(paper_mats.get(pid) or not_stated)
        return msets.setdefault(m, len(msets))
    for k, pid, s, _, state, d, _, g, source, sup in all_links(con):
        if s in idx and d in idx:
            links.append([idx[s], idx[d], STATES.index(state) if state in STATES else 2, pid, int(g), k, source, int(sup),
                          mset(k, pid)])
            pids.add(pid)
    papers = {}
    for r in con.execute("SELECT p.id, p.wire_beam, rl.process, rl.defects, rl.paper_id IS NOT NULL FROM papers p "
                         "LEFT JOIN relevance rl ON rl.paper_id = p.id"):
        if r[0] in pids:
            papers[r[0]] = [LEVEL_CODE[relevance.level(r[2], r[3])] if r[4] else 3, int(r[1] or 0)]
    return {"names": names, "n_tree": len(in_tree), "n_new": len(new),
            # a name in the tree but no longer in any link (its paper re-extracted since the build) just has no links
            "types": [TYPES.index(nd[n]["type"]) if n in nd and nd[n]["type"] in TYPES else 2 for n in names],
            "dgroup": {i: groups.of("defect", n) for n, i in idx.items() if n in nd and nd[n]["kind"] == "defect"},
            "merges": tree["merges"] if tree else [], "links": links, "papers": papers,
            "model": tree.get("model") if tree else None,
            # the name of the group each merge makes, where it has one: [merge index, name]
            "gnames": [[i, cache[_group_key(m)]] for i, m in named_clusters(in_tree, tree["merges"] if tree else [])
                       if _group_key(m) in cache] if (cache := load_names()) is not None else [],
            # the defect tree: its leaves are names[d_off : d_off + n_dtree]
            "d_off": len(in_tree) + len(new), "n_dtree": len(d_in), "dmerges": dtree["merges"] if dtree else [],
            "dgnames": _defect_group_names(dtree, nd, cache),
            "fixes": load_fixes(), **_defect_view(con, groups, mset, idx),
            "mats": mats, "msets": [list(m) for m in sorted(msets, key=msets.get)]}


def _defect_group_names(dtree, nd, cache) -> list:
    """[[merge index, name]] for the defect tree. A group led by a standard defect name (the vocabulary) keeps that
    name rather than Claude's, which sometimes picked a smaller member ("Lack of Fusion" for a group led by Porosity)."""
    if not dtree:
        return []
    from .vocab import Vocab
    standard = set(Vocab.load().names("defect"))
    out = []
    for i, m in named_clusters(dtree["names"], dtree["merges"]):
        top = max(m, key=lambda x: nd.get(x, {}).get("papers", 0))
        if top not in standard and _group_key(m) in cache:
            out.append([i, cache[_group_key(m)]])
    return out


def _defect_view(con, groups, mset, idx=None) -> dict:
    """The defect -> defect view's data: dnames, their Defect x sensor group, and dlinks [[a, b, paper, fact, direct,
    grounded, source, supported, material set]] (a and b index dnames); and what the defects result in: cnames (the
    consequence groups) and clinks [[defect (dnames index), consequence (cnames index), paper, key, own results 1/0,
    material set]]."""
    rows = defect_links(con)
    cons = con.execute(f"SELECT -({CONSEQ_KEY} + id), paper_id, defect, grp, basis FROM consequence_items "
                       "WHERE effect = 'worse' ORDER BY id").fetchall()
    dnames = sorted({r["a"] for r in rows} | {r["b"] for r in rows} | {r[2] for r in cons})
    from .consequences import GROUPS
    cnames = [g for g in GROUPS if any(r[3] == g for r in cons)]
    di = {n: i for i, n in enumerate(dnames)}
    return {"dnames": dnames, "ddgroup": [groups.of("defect", n) for n in dnames],
            "dlinks": [[di[r["a"]], di[r["b"]], r["paper"], r["fact"], int(r["direct"]), int(r["grounded"]), r["source"],
                        int(r["supported"]), mset(r["fact"], r["paper"])] for r in rows],
            "cnames": cnames,
            "dn_idx": [(idx or {}).get(n, -1) for n in dnames],      # each defect's place in names (its tree group)
            "clinks": [[di[r[2]], cnames.index(r[3]), r[1], r[0], int(r[4] == "own results"), mset(r[0], r[1])] for r in cons]}


def defect_names(con) -> dict[str, str]:
    """{matching key: defect name} for every defect term and its aliases. A cause node whose name is exactly a defect
    ("residual stress", "arc instability") counts as that defect; looser matching ("arc deflection" -> Deflection)
    went wrong too often."""
    from .vocab import Vocab, key
    out = {key(r[0]): r[0] for r in con.execute("SELECT name FROM terms WHERE kind = 'defect'")}
    for t in Vocab.load().terms:
        if t.kind == "defect":
            for x in (t.name, *t.aliases):
                out[key(x)] = t.name
    return out


def defect_links(con) -> list[dict]:
    """Defect -> defect relations from the cause chains: within one cause's chain, defect A leads to defect B either
    directly (a link A -> B) or through mechanisms in between (A -> gas entrapment -> B; then `via` lists them).
    One row per (cause, A, B): {a, b, fact, paper, direct, grounded (every link on the way in the paper's words), via}."""
    from .vocab import key
    names = defect_names(con)
    as_defect = lambda name, typ: name if typ == "defect" else names.get(key(name))
    chains: dict[int, list] = defaultdict(list)
    for r in all_links(con):
        if r[8] == 3:                 # a consequence (defect -> what it results in) is not a defect -> defect link,
            continue                  # even when its group shares a defect's name ("anisotropy")
        chains[r[0]].append(r)
    out = []
    for fact, links in chains.items():
        paper, source = links[0][1], links[0][8]
        nxt: dict[str, list] = defaultdict(list)
        defect = {}
        for _, _, s, st, _, d, dt, g, _, sup in links:
            nxt[s].append((d, bool(g), bool(sup)))
            defect[s], defect[d] = as_defect(s, st), as_defect(d, dt)
        for a in list(nxt):
            if not defect.get(a):
                continue
            found = {}
            stack = [(a, [], True, True)]
            while stack:                               # depth-first along the chain, stopping at the next defect
                x, path, grounded, supported = stack.pop()
                for y, g, sup in nxt.get(x, ()):
                    if y in path or y == a:
                        continue
                    if defect.get(y):
                        if defect[y] != defect[a] and (defect[y] not in found or not path):
                            found[defect[y]] = (not path, grounded and g, path, supported and sup)
                    else:
                        stack.append((y, path + [y], grounded and g, supported and sup))
            for b, (direct, grounded, path, supported) in found.items():
                out.append({"a": defect[a], "b": b, "fact": fact, "paper": paper, "direct": direct,
                            "grounded": grounded, "via": path, "source": source, "supported": supported})
    return out


def evidence(con, ids: list[int]) -> list[dict]:
    """For a link's causes: the paper, the defect, the cause as extracted (or the relation the full-paper reading
    found), its quotes and the chain it became. Positive ids are cause facts, negative ones relations."""
    out = _fact_evidence(con, [i for i in ids if i > 0])
    cons = [-i - CONSEQ_KEY for i in ids if i <= -CONSEQ_KEY]
    if cons:
        q = ",".join("?" * len(cons))
        for r in con.execute(f"SELECT c.id, c.defect, c.consequence, c.grp, c.basis, c.amount, c.evidence, c.status, "
                             f"p.slug, p.title, p.year FROM consequence_items c JOIN papers p ON p.id = c.paper_id "
                             f"WHERE c.id IN ({q}) ORDER BY p.year DESC, p.title", cons):
            quotes = [{"quote": e["quote"], "page": e.get("found_page") or e.get("page"), "found": e.get("result") != "not_found"}
                      for e in json.loads(r[6] or "[]")]
            out.append({"fact": -(CONSEQ_KEY + r[0]), "defect": r[1],
                        "cause": f"result: {r[2]}" + (f" ({r[5]})" if r[5] else "") + f" [{r[4]}" + ("" if r[7] == "verified" else ", flagged") + "]",
                        "slug": r[8], "title": r[9], "year": r[10], "quotes": sorted(quotes, key=lambda x: not x["found"])[:3],
                        "chain": [{"src": r[1], "state": "present", "dst": r[3], "grounded": True}]})
    rel = [-i for i in ids if -CONSEQ_KEY < i < 0]
    if rel:
        q = ",".join("?" * len(rel))
        chains: dict[int, list] = defaultdict(list)
        for r in con.execute(f"SELECT relation_id, src, src_state, dst, grounded FROM relation_links "
                             f"WHERE relation_id IN ({q}) ORDER BY relation_id, position", rel):
            chains[r[0]].append({"src": r[1], "state": r[2], "dst": r[3], "grounded": bool(r[4])})
        for r in con.execute(f"SELECT c.id, c.basis, c.evidence, c.status, p.slug, p.title, p.year, c.support, c.support_note FROM causal_relations c "
                             f"JOIN papers p ON p.id = c.paper_id WHERE c.id IN ({q}) ORDER BY p.year DESC, p.title", rel):
            quotes = [{"quote": e["quote"], "page": e.get("found_page") or e.get("page"), "found": e.get("result") != "not_found"}
                      for e in json.loads(r[2] or "[]")]
            chain = chains[r[0]]
            check = {"supported": ", checked: supported", "partly": ", checked: partly supported",
                     "unsupported": ", checked: NOT supported"}.get(r[7], "") + (f" ({r[8]})" if r[7] in ("partly", "unsupported") and r[8] else "")
            out.append({"fact": -r[0], "cause": f"read from the whole paper ({r[1]}" + ("" if r[3] == "verified" else ", flagged") + check + ")",
                        "slug": r[4], "title": r[5], "year": r[6], "defect": chain[-1]["dst"] if chain else "",
                        "quotes": sorted(quotes, key=lambda x: not x["found"])[:3], "chain": chain})
    return out


def _fact_evidence(con, fact_ids: list[int]) -> list[dict]:
    if not fact_ids:
        return []
    q = ",".join("?" * len(fact_ids))
    rows = con.execute(
        "SELECT f.id, f.text, p.slug, p.title, p.year, t.name AS defect FROM facts f "
        "JOIN examples e ON e.id = f.example_id JOIN papers p ON p.id = e.paper_id JOIN terms t ON t.id = e.defect_id "
        f"WHERE f.id IN ({q}) ORDER BY p.year DESC, p.title", fact_ids).fetchall()
    quotes: dict[int, list] = defaultdict(list)
    for r in con.execute(f"SELECT fact_id, quote, page, found_page, result FROM evidence WHERE fact_id IN ({q}) "
                         "ORDER BY result = 'not_found', id", fact_ids):
        quotes[r[0]].append({"quote": r[1], "page": r[3] or r[2], "found": r[4] != "not_found"})
    chains: dict[int, list] = defaultdict(list)
    for r in con.execute(f"SELECT fact_id, src, src_state, dst, grounded FROM cause_links WHERE fact_id IN ({q}) "
                         "ORDER BY fact_id, position", fact_ids):
        chains[r[0]].append({"src": r[1], "state": r[2], "dst": r[3], "grounded": bool(r[4])})
    return [{"fact": r[0], "cause": r[1], "slug": r[2], "title": r[3], "year": r[4], "defect": r[5],
             "quotes": quotes[r[0]][:3], "chain": chains[r[0]]} for r in rows]


if __name__ == "__main__":      # python -m defecttool.causegraph: rebuild from the command line
    from . import db
    from .vocab import Vocab
    c = db.connect()
    db.init(c, Vocab.load())
    t = build(c)
    print(len(t["names"]), "names", file=sys.stderr)
