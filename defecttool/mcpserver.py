"""The MCP link: lets an AI app (the Claude desktop chat, or any app that speaks MCP) use the defects explorer.

The app starts this as a small program of its own (`python -m defecttool mcp`) and talks to it over stdin/stdout
in JSON-RPC (the Model Context Protocol). It offers the AI tools, much as the explorer offers a person pages:

- reading (free, read-only, works even when the explorer is off): an overview, papers, defect examples with their
  evidence, the defect × sensor matrix, a paper's page text, the vocabulary, adjacent-field items, the Clipboard,
  past jobs, and plain SQL against the database (read-only);
- similar passages (asks the running explorer, which keeps the embedding index warm);
- acting (through the running explorer, so everything shows on its Jobs tab): saving links to the Clipboard,
  estimating and starting background jobs, stopping them, and starting the explorer itself.

Jobs that call Claude cost money, so they need two steps, as on the pages: `estimate_job` says what it would cost;
the AI must tell the user and get a yes in the chat, then call `start_job` with that cost as `approved_cost_usd`.
`start_job` works the estimate out again and refuses if it's higher than what was approved.

No MCP library is needed: the protocol is a handful of JSON-RPC methods (initialize, tools/list, tools/call), so
this file speaks it directly and the tool keeps to the one Anaconda Python.
"""
from __future__ import annotations

import json
import math
import os
import re
import socket
import sqlite3
import subprocess
import sys
import time
import traceback
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from . import DATA, DB_PATH, ROOT, TEXT_DIR

SERVER_NAME = "defects-explorer"
SERVER_VERSION = "1.0"
PROTOCOLS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")   # newest first
EXPLORER = os.environ.get("DEFECTS_EXPLORER", "http://127.0.0.1:5050").rstrip("/")
MAX_ROWS = 200            # rows a list or a query returns at most
MAX_TEXT = 60_000         # characters in one reply; more is cut, with a note saying so
SQL_SECONDS = 20          # a query running longer is stopped
MAX_JOB_PAPERS = 500      # papers in one job started from here
JOB_DIR = DATA / "jobs"
SERVE_LOG = DATA / "serve.log"

INSTRUCTIONS = """\
These tools drive the user's WAAM defects explorer, a local evidence base on detecting defects in wire-arc additive
manufacturing: which sensors detect which defects, when (in_situ during the build, between_layers, post_print), how
well, and where nothing has been tried. LLMs read ~2,300 research papers into defect examples (one defect seen in
one paper's own experiment). Each example has facts (defect, cause, detection, mitigation); each fact has evidence
quotes with page numbers that code checked against the paper's text (status verified or flagged).

How to work:
- Start with `overview`, then narrow: `find_examples` (filter by defect, sensor, material, timing...), `get_paper`,
  `defect_sensor_matrix` (counts of examples per defect × sensor), `read_paper_text` to check a quote in context,
  `similar_passages` to find other papers saying something similar. Use `vocabulary` for the exact names the
  filters take. `run_sql` answers anything else (read-only; `describe_database` lists the tables).
- Back every claim with the paper (slug, title, year), page and quote, and say when evidence is flagged or thin.
  Give the explorer links the tools return, so the user can open what you looked at.
- Jobs: `estimate_job`, then `start_job`, then `jobs` / `job_log` to follow progress. A job that calls Claude costs
  money: always tell the user the estimate and wait for their yes in the chat before starting it; never approve a
  cost yourself. Local-LLM (backend lmstudio) and download jobs are free but can take a long time.
- Never invent results: if a tool returns nothing, say so.
"""


class ToolError(Exception):
    """A problem to tell the AI (shown as the tool's error, not a crash)."""


# ---------------------------------------------------------------- the tool table

TOOLS: dict[str, dict] = {}


def tool(name: str, title: str, description: str, properties: dict | None = None, required: list | None = None,
         read_only: bool = True, destructive: bool = False, open_world: bool = False):
    """Register a function as a tool. Annotations let the app decide what to ask the user about: read-only tools
    can run unasked; the others are marked so the app asks first (if the user hasn't allowed them always)."""
    def wrap(fn):
        TOOLS[name] = {"fn": fn, "spec": {
            "name": name, "title": title, "description": description,
            "inputSchema": {"type": "object", "properties": properties or {}, "required": required or [],
                            "additionalProperties": False},
            "annotations": {"title": title, "readOnlyHint": read_only, "destructiveHint": destructive,
                            "idempotentHint": read_only, "openWorldHint": open_world}}}
        return fn
    return wrap


def _raise(msg: str):
    raise ToolError(msg)


def _s(desc: str, **kw) -> dict:
    return {"type": "string", "description": desc, **kw}


def _i(desc: str, **kw) -> dict:
    return {"type": "integer", "description": desc, **kw}


def _b(desc: str) -> dict:
    return {"type": "boolean", "description": desc}


TIMING = _s("When the detection happened.", enum=["in_situ", "between_layers", "post_print"])


# ---------------------------------------------------------------- helpers

def db() -> sqlite3.Connection:
    """The paper database, read-only (the explorer may be writing to it at the same time; WAL lets both)."""
    if not DB_PATH.exists():
        raise ToolError(f"the database isn't there ({DB_PATH})")
    con = sqlite3.connect(f"file:{DB_PATH}?mode=ro", uri=True, timeout=30)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA query_only = 1")
    return con


def canon(con, kind: str, value: str) -> str:
    """The exact name a filter needs, from a name or alias in any case (the AI often writes "porosity" for
    "Porosity"). Raises ToolError with the nearest names if nothing matches."""
    v = (value or "").strip()
    if not v:
        return ""
    r = con.execute("SELECT name FROM terms WHERE kind = ? AND lower(name) = lower(?)", (kind, v)).fetchone() or \
        con.execute("SELECT t.name FROM term_aliases a JOIN terms t ON t.id = a.term_id "
                    "WHERE t.kind = ? AND a.alias = lower(?)", (kind, v)).fetchone()
    if r:
        return r[0]
    import difflib
    names = [x[0] for x in con.execute("SELECT name FROM terms WHERE kind = ?", (kind,))]
    near = difflib.get_close_matches(v, names, n=5, cutoff=0.5) or \
        [n for n in names if v.lower() in n.lower()][:5]
    raise ToolError(f"no {kind} called “{v}”" + (f"; did you mean: {', '.join(near)}?" if near else
                                                 "; see vocabulary for the names"))


def canon_group(con, kind: str, value: str) -> str:
    """A defect or sensor group's exact name, in any case."""
    v = (value or "").strip()
    if not v:
        return ""
    from .groups import Groups
    G = Groups.load()
    if kind == "defect":
        names = [g for g, _ in G.arrange("defect", [r[0] for r in con.execute("SELECT DISTINCT defect FROM example_overview")])]
    else:
        cats = dict(con.execute("SELECT DISTINCT sensor, sensor_category FROM detection_overview WHERE sensor IS NOT NULL").fetchall())
        names = [g for g, _ in G.arrange("sensor", list(cats), cats)]
    for n in names:
        if n.lower() == v.lower():
            return n
    raise ToolError(f"no {kind} group called “{v}”; the groups are: {', '.join(names)}")


def link(path: str, **params) -> str:
    q = urllib.parse.urlencode({k: v for k, v in params.items() if v not in (None, "", False)})
    return f"{EXPLORER}{path}" + (f"?{q}" if q else "")


def _rows(rows, limit: int = MAX_ROWS, cut: int = 2000) -> list[dict]:
    out = []
    for r in list(rows)[:limit]:
        d = dict(r)
        for k, v in d.items():
            if isinstance(v, str) and len(v) > cut:
                d[k] = v[:cut] + f"… [{len(v) - cut} more characters]"
            elif isinstance(v, bytes):
                d[k] = f"<{len(v)} bytes>"
        out.append(d)
    return out


def _json_list(s):
    try:
        v = json.loads(s) if s else []
        return v if isinstance(v, list) else []
    except (TypeError, json.JSONDecodeError):
        return []


def _paper(con, slug: str) -> sqlite3.Row:
    p = con.execute("SELECT * FROM papers WHERE slug = ?", (slug or "",)).fetchone()
    if not p:
        hits = con.execute("SELECT slug FROM papers WHERE slug LIKE ? LIMIT 5", (f"%{slug}%",)).fetchall()
        raise ToolError(f"no paper with the id “{slug}”" +
                        (f"; did you mean: {', '.join(h[0] for h in hits)}?" if hits else "; use search_papers to find it"))
    return p


def _explorer(path: str, data: dict | None = None, timeout: float = 120) -> dict:
    """Ask the running explorer (GET, or POST a form). Raises ToolError if it isn't running."""
    body = None
    if data is not None:
        pairs = [(k, x) for k, v in data.items() if v is not None for x in (v if isinstance(v, list) else [v])]
        body = urllib.parse.urlencode(pairs).encode()
    req = urllib.request.Request(EXPLORER + path, data=body, method="POST" if body is not None else "GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode() or "{}")
    except urllib.error.HTTPError as e:
        try:
            msg = json.loads(e.read().decode()).get("error")
        except Exception:
            msg = None
        raise ToolError(f"the explorer said: {msg or e}") from None
    except (urllib.error.URLError, ConnectionError, socket.timeout, TimeoutError) as e:
        raise ToolError(f"the explorer isn't answering at {EXPLORER} ({getattr(e, 'reason', e)}). "
                        "Call start_explorer, or ask the user to start it.") from None


def explorer_running() -> bool:
    try:
        with urllib.request.urlopen(EXPLORER + "/jobs/active", timeout=3):
            return True
    except Exception:
        return False


# ---------------------------------------------------------------- reading

@tool("overview", "Overview of the evidence base",
      "Start here. Counts of papers, defect examples and facts; the most common defects and sensors; whether the "
      "explorer is running and which jobs are running now.")
def overview() -> dict:
    with db() as con:
        one = lambda sql: con.execute(sql).fetchone()[0]
        out = {
            "papers": one("SELECT count(*) FROM papers"),
            "papers_extracted": one("SELECT count(*) FROM papers WHERE extracted = 1"),
            "defect_examples": one("SELECT count(*) FROM examples"),
            "examples_verified": one("SELECT count(*) FROM examples WHERE status = 'verified'"),
            "facts": one("SELECT count(*) FROM facts"),
            "detection_facts": one("SELECT count(*) FROM facts WHERE kind = 'detection'"),
            "wire_laser_or_eb_papers": one("SELECT count(*) FROM papers WHERE wire_beam = 1"),
            "adjacent_field_items": one("SELECT count(*) FROM adjacent_items WHERE status <> 'hidden'"),
            "clipboard_links": one("SELECT count(*) FROM clips"),
            "top_defects": [dict(r) for r in con.execute(
                "SELECT defect, count(*) examples FROM example_overview GROUP BY defect ORDER BY 2 DESC LIMIT 12")],
            "top_detecting_sensors": [dict(r) for r in con.execute(
                "SELECT sensor, sensor_category, count(DISTINCT example_id) examples FROM detection_overview "
                "WHERE purpose = 'detection' AND result IN ('detected', 'partial') AND support <> 'unsupported' "
                "GROUP BY sensor ORDER BY 3 DESC LIMIT 12")],
            "detections_by_timing": {r[0]: r[1] for r in con.execute(
                "SELECT timing, count(DISTINCT example_id) FROM detection_overview WHERE purpose = 'detection' "
                "AND result IN ('detected', 'partial') AND support <> 'unsupported' GROUP BY timing")},
        }
    running = explorer_running()
    out["explorer"] = {"url": EXPLORER, "running": running}
    if running:
        out["jobs_now"] = _explorer("/jobs/active").get("jobs", [])
    out["pages"] = {"examples": link("/"), "matrix": link("/matrix"), "papers": link("/papers"),
                    "jobs": link("/jobs"), "charts": link("/charts")}
    return out


@tool("search_papers", "Search papers",
      "Find papers by words in the title, authors, DOI or id (slug). Returns each paper's slug (its id in every "
      "other tool), year, how many defect examples it has, and its explorer page.",
      {"query": _s("Words to look for; every word must match. Empty lists the newest papers."),
       "extracted_only": _b("Only papers whose defect examples have been extracted."),
       "limit": _i("At most this many (default 25).", minimum=1, maximum=MAX_ROWS)})
def search_papers(query: str = "", extracted_only: bool = False, limit: int = 25) -> dict:
    where, params = [], []
    for w in (query or "").split():
        where.append("(p.title LIKE ? OR p.authors LIKE ? OR p.doi LIKE ? OR p.slug LIKE ?)")
        params += [f"%{w}%"] * 4
    if extracted_only:
        where.append("p.extracted = 1")
    sql = ("SELECT p.slug, p.title, p.year, p.doi, p.paper_type, p.extracted, p.wire_beam, "
           "(SELECT count(*) FROM examples e WHERE e.paper_id = p.id) examples FROM papers p"
           + (" WHERE " + " AND ".join(where) if where else "") + " ORDER BY p.year DESC, p.title LIMIT ?")
    with db() as con:
        rows = [dict(r) | {"page": link(f"/paper/{r['slug']}")} for r in con.execute(sql, params + [limit])]
    return {"papers": rows, "shown": len(rows)}


def _facts(con, example_ids: list[int], with_evidence: bool) -> dict[int, list[dict]]:
    from collections import defaultdict
    if not example_ids:
        return {}
    marks = ",".join("?" * len(example_ids))
    facts = con.execute(
        f"SELECT f.id, f.example_id, f.kind, f.text, s.name sensor, s.category sensor_category, f.timing, f.purpose, "
        f"f.result, f.tested, f.verified, f.support, f.support_note FROM facts f LEFT JOIN terms s ON s.id = f.sensor_id "
        f"WHERE f.example_id IN ({marks}) ORDER BY f.id", example_ids).fetchall()
    ev = defaultdict(list)
    if with_evidence and facts:
        ids = [f["id"] for f in facts]
        for e in con.execute(f"SELECT fact_id, page, quote, result, found_page FROM evidence "
                             f"WHERE fact_id IN ({','.join('?' * len(ids))})", ids):
            ev[e["fact_id"]].append({k: e[k] for k in ("page", "quote", "result", "found_page") if e[k] is not None})
    out = defaultdict(list)
    for f in facts:
        d = {k: f[k] for k in f.keys() if f[k] is not None and k not in ("id", "example_id")}
        if not d.get("verified"):
            d["verified"] = 0
        if with_evidence:
            d["evidence"] = ev[f["id"]]
        out[f["example_id"]].append(d)
    return out


@tool("find_examples", "Find defect examples",
      "Defect examples (one defect seen in one paper's experiment) matching filters, with their facts: the defect, "
      "causes, detections (sensor, timing, result) and mitigations. Filters take the exact names from `vocabulary` "
      "(or group names from the matrix, with defect_group / sensor_group). A sensor/timing filter keeps examples "
      "that sensor detected (or partly detected) then.",
      {"defect": _s("Defect name, e.g. porosity."), "defect_group": _s("Defect group, e.g. Pores and gas."),
       "sensor": _s("Sensor name, e.g. acoustic microphone."), "sensor_group": _s("Sensor group, e.g. Vision."),
       "sensor_category": _s("Sensor category, e.g. acoustic, optical, thermal."),
       "material": _s("Material name."), "process": _s("Process name."), "timing": TIMING,
       "origin": _s("Made on purpose or not.", enum=["induced", "natural", "unclear"]),
       "text": _s("Words in the paper title, mechanism or material detail."),
       "verified_only": _b("Only examples whose quotes were all found in the paper."),
       "with_evidence": _b("Include each fact's quotes and pages (longer replies)."),
       "limit": _i("At most this many examples (default 20).", minimum=1, maximum=100)})
def find_examples(defect="", defect_group="", sensor="", sensor_group="", sensor_category="", material="",
                  process="", timing="", origin="", text="", verified_only=False, with_evidence=False,
                  limit=20) -> dict:
    from . import web
    f = {"defect": defect, "dgroup": defect_group, "sensor": sensor, "sgroup": sensor_group,
         "category": sensor_category, "material": material, "process": process, "timing": timing,
         "origin": origin, "q": text, "verified": "1" if verified_only else ""}
    with db() as con:
        for key, kind in (("defect", "defect"), ("sensor", "sensor"), ("material", "material"), ("process", "process")):
            f[key] = canon(con, kind, f[key])
        f["dgroup"], f["sgroup"] = canon_group(con, "defect", f["dgroup"]), canon_group(con, "sensor", f["sgroup"])
        if f["category"]:
            cats = [r[0] for r in con.execute("SELECT DISTINCT category FROM terms WHERE kind = 'sensor' AND category IS NOT NULL")]
            f["category"] = next((c for c in cats if c.lower() == f["category"].lower()), None) or \
                _raise(f"no sensor category “{sensor_category}”; they are: {', '.join(sorted(cats))}")
        rows = web.find_examples(con, f)
        shown = rows[:limit]
        facts = _facts(con, [r["example_id"] for r in shown], with_evidence)
        out = []
        for r in shown:
            out.append({"example_id": r["example_id"], "defect": r["defect"], "mechanism": r["mechanism"],
                        "material": r["material"], "material_detail": r["material_detail"], "process": r["process"],
                        "origin": r["origin"], "status": r["status"], "check_notes": r["check_notes"],
                        "paper": {"slug": r["slug"], "title": r["paper"], "year": r["year"], "doi": r["doi"],
                                  "page": link(f"/paper/{r['slug']}")},
                        "facts": facts.get(r["example_id"], [])})
    params = {k: v for k, v in f.items() if v}
    return {"matching": len(rows), "shown": len(out), "examples": out, "explorer": link("/", **params)}


@tool("get_paper", "One paper in full",
      "Everything the explorer knows about one paper: its details, defect examples with facts (and evidence "
      "quotes if asked), and what the extra passes found (equipment, cameras, microphones, accuracy, datasets, "
      "relevance).",
      {"slug": _s("The paper's id (from search_papers or find_examples)."),
       "with_evidence": _b("Include each fact's quotes and pages.")}, ["slug"])
def get_paper(slug: str, with_evidence: bool = False) -> dict:
    with db() as con:
        p = _paper(con, slug)
        ex = con.execute(
            "SELECT o.example_id, o.defect, o.mechanism, o.material, o.material_detail, o.process, o.origin, "
            "o.status, e.shielding_gas, e.check_notes FROM example_overview o JOIN examples e ON e.id = o.example_id "
            "WHERE e.paper_id = ? ORDER BY o.example_id", (p["id"],)).fetchall()
        facts = _facts(con, [r["example_id"] for r in ex], with_evidence)
        extra = {}
        for key, sql in (
                ("equipment", "SELECT e.category, e.what, e.manufacturer, e.model, s.name sensor FROM equipment e "
                              "LEFT JOIN terms s ON s.id = e.sensor_id WHERE e.paper_id = ?"),
                ("cameras", "SELECT * FROM vision_cameras WHERE paper_id = ? ORDER BY position"),
                ("microphones_and_acoustic_sensors", "SELECT * FROM audio_sensors WHERE paper_id = ? ORDER BY position"),
                ("accuracy_results", "SELECT * FROM accuracy_results WHERE paper_id = ? ORDER BY position"),
                ("datasets", "SELECT * FROM dataset_entries WHERE paper_id = ? ORDER BY position"),
                ("relevance", "SELECT * FROM relevance WHERE paper_id = ?")):
            try:
                rows = _rows(con.execute(sql, (p["id"],)), cut=600)
            except sqlite3.Error:
                continue
            rows = [{k: v for k, v in r.items() if v not in (None, "") and k not in ("id", "paper_id")} for r in rows]
            if rows:
                extra[key] = rows
        info = {k: p[k] for k in p.keys() if p[k] not in (None, "") and k not in ("id", "pdf_file")}
        info["authors"] = _json_list(p["authors"]) or p["authors"]
        has_text = (TEXT_DIR / f"{p['slug']}.txt").exists()
    return {"paper": info, "page": link(f"/paper/{p['slug']}"), "pdf": link(f"/pdfof/{p['slug']}"),
            "has_text": has_text,
            "examples": [dict(r) | {"facts": facts.get(r["example_id"], [])} for r in ex], "extra_passes": extra}


@tool("defect_sensor_matrix", "Defect × sensor matrix",
      "How many defect examples each sensor detected (or partly detected), per defect: the explorer's Matrix tab. "
      "Empty cells are gaps: nothing in the papers tried that sensor on that defect. level 'groups' (default) "
      "gives defect groups × sensor groups; 'names' gives individual defects × sensors (only cells with examples).",
      {"level": _s("groups or names.", enum=["groups", "names"]), "timing": TIMING,
       "material": _s("Only examples of this material."),
       "exclude_wire_beam": _b("Leave out wire-laser and electron-beam papers (wire-arc only).")})
def defect_sensor_matrix(level: str = "groups", timing: str = "", material: str = "",
                         exclude_wire_beam: bool = False) -> dict:
    from . import web
    with db() as con:
        material = canon(con, "material", material)
        m = web.matrix(con, timing or None, material or None, exclude_wire_beam)
    a, b = ("D", "S") if level != "names" else ("d", "s")
    cells = [{"defect" + ("_group" if a == "D" else ""): k[1], "sensor" + ("_group" if a == "D" else ""): k[3],
              "examples": n} for k, n in m["counts"].items() if k[0] == a and k[2] == b]
    cells.sort(key=lambda c: -c["examples"])
    out = {"total_examples_with_a_detection": m["total"], "timing": timing or "any", "material": material or "any",
           "cells": cells[:400 if level == "names" else 10_000],
           "explorer": link("/matrix", timing=timing, material=material)}
    if level != "names":
        out["defect_groups"] = {g: names for g, names in m["dgroups"]}
        out["sensor_groups"] = {g: names for g, names in m["sgroups"]}
        rows = [g for g, _ in m["dgroups"]]
        cols = [g for g, _ in m["sgroups"]]
        have = {(c["defect_group"], c["sensor_group"]) for c in cells}
        out["gaps"] = [{"defect_group": r, "sensor_group": c} for r in rows for c in cols if (r, c) not in have]
    return out


def _pages(slug: str) -> list[tuple[int, str]]:
    f = TEXT_DIR / f"{slug}.txt"
    if not f.exists():
        raise ToolError(f"there's no text for “{slug}” (its PDF hasn't been read yet)")
    parts = re.split(r"^=== PAGE (\d+) ===\s*$", f.read_text(errors="replace"), flags=re.M)
    return [(int(parts[i]), parts[i + 1].strip()) for i in range(1, len(parts) - 1, 2)]


@tool("read_paper_text", "Read a paper's text",
      "The text of a paper, as the quote check reads it (from its PDF, with OCR for scanned pages). Give a page "
      "to read that page, or `find` to get every passage containing those words (with page numbers), e.g. to "
      "check a quote in context. With neither, returns the first pages.",
      {"slug": _s("The paper's id."), "page": _i("Page number to read.", minimum=1),
       "find": _s("Words or a quote to look for (case and spacing ignored)."),
       "pages": _i("With `page`: how many pages from there (default 1, at most 5).", minimum=1, maximum=5)},
      ["slug"])
def read_paper_text(slug: str, page: int | None = None, find: str = "", pages: int = 1) -> dict:
    with db() as con:
        p = _paper(con, slug)
    allp = _pages(p["slug"])
    out = {"slug": p["slug"], "title": p["title"], "pages_in_paper": len(allp), "pdf": link(f"/pdfof/{p['slug']}")}
    if find:
        words = re.sub(r"\s+", " ", find).strip().lower()
        if len(words) < 3:
            raise ToolError("give at least a few characters to find")
        pat = re.compile(r"\s+".join(re.escape(w) for w in words.split(" ")), re.I)
        hits = []
        for n, t in allp:
            for m in pat.finditer(t):
                a, b = max(0, m.start() - 400), min(len(t), m.end() + 400)
                hits.append({"page": n, "passage": ("…" if a else "") + t[a:b] + ("…" if b < len(t) else "")})
                if len(hits) >= 20:
                    break
        out["found"] = hits or f"“{find}” isn't in the text (try fewer words: line breaks and hyphens can split them)"
        return out
    start = page or 1
    chosen = [(n, t) for n, t in allp if start <= n < start + (pages if page else 3)]
    if not chosen:
        raise ToolError(f"the paper has pages 1 to {len(allp)}")
    out["pages"] = [{"page": n, "text": t} for n, t in chosen]
    return out


@tool("similar_passages", "Find similar passages",
      "Passages in other papers that say something close in meaning to the given text (embedding search over "
      "every paper, the Similar passages tab). Needs the explorer running; the first search after it starts "
      "takes ~20 s while the model loads.",
      {"text": _s("A sentence or short paragraph to match."),
       "exclude_slug": _s("Leave out this paper (e.g. the one the text came from)."),
       "per_paper": _i("At most this many passages from one paper (default 2).", minimum=1, maximum=10)},
      ["text"])
def similar_passages(text: str, exclude_slug: str = "", per_paper: int = 2) -> dict:
    r = _explorer("/similar/search", {"text": text[:2000], "exclude": exclude_slug or None, "per_paper": per_paper},
                  timeout=180)
    for h in r.get("results", []):
        h["paper_page"] = link(f"/paper/{h['slug']}")
        h.pop("id", None)
    return r


@tool("vocabulary", "Names the filters take",
      "The canonical names of defects, sensors (with their category), materials and processes, with how many "
      "examples use each; and the defect and sensor groups the matrix uses.",
      {"kind": _s("Which list (default all).", enum=["defect", "sensor", "material", "process", "all"])})
def vocabulary(kind: str = "all") -> dict:
    from .groups import Groups
    with db() as con:
        out = {}
        uses = {"defect": "SELECT d.name, count(*) FROM examples e JOIN terms d ON d.id = e.defect_id GROUP BY 1",
                "material": "SELECT t.name, count(*) FROM examples e JOIN terms t ON t.id = e.material_id GROUP BY 1",
                "process": "SELECT t.name, count(*) FROM examples e JOIN terms t ON t.id = e.process_id GROUP BY 1",
                "sensor": "SELECT t.name, count(DISTINCT f.example_id) FROM facts f JOIN terms t ON t.id = f.sensor_id GROUP BY 1"}
        for k in ("defect", "sensor", "material", "process"):
            if kind not in (k, "all", ""):
                continue
            n = dict(con.execute(uses[k]).fetchall())
            out[k] = sorted(({"name": r["name"], **({"category": r["category"]} if r["category"] else {}),
                              "examples": n.get(r["name"], 0)}
                             for r in con.execute("SELECT name, category FROM terms WHERE kind = ?", (k,))),
                            key=lambda d: -d["examples"])
        G = Groups.load()
        if kind in ("defect", "all", ""):
            out["defect_groups"] = {g: ns for g, ns in G.arrange("defect", [d["name"] for d in out["defect"]])}
        if kind in ("sensor", "all", ""):
            cats = {d["name"]: d.get("category") or "" for d in out["sensor"]}
            out["sensor_groups"] = {g: ns for g, ns in G.arrange("sensor", list(cats), cats)}
    return out


@tool("describe_database", "Tables in the database",
      "Every table and view in the paper database with its columns, for writing run_sql queries. Main ones: "
      "papers → examples (one defect in one paper) → facts (kind defect/cause/detection/mitigation; detection "
      "facts have sensor_id, timing, purpose, result) → evidence (page, quote, result). terms holds the names "
      "(kind defect/material/process/sensor). Views example_overview and detection_overview join these up.")
def describe_database() -> dict:
    with db() as con:
        out = {}
        for r in con.execute("SELECT name, type FROM sqlite_master WHERE type IN ('table', 'view') "
                             "AND name NOT LIKE 'sqlite_%' ORDER BY type, name"):
            cols = [c[1] for c in con.execute(f"PRAGMA table_info('{r['name']}')")]
            out[r["name"]] = {"type": r["type"], "columns": cols}
    return {"tables": out, "note": "papers.wire_beam = 1 marks wire-laser / EB papers; facts.support 'unsupported' "
                                   "means a judge found the quote doesn't back the fact (the matrix leaves those out)."}


@tool("run_sql", "Run a read-only SQL query",
      "Run one SQLite SELECT against the paper database (read-only: nothing can be changed). For questions the "
      "other tools don't answer, e.g. counts by year or material. Returns at most 200 rows; long text is cut. Use "
      "describe_database first for the columns.",
      {"sql": _s("One SELECT (or WITH ... SELECT) statement."),
       "params": {"type": "array", "items": {"type": ["string", "number", "null"]},
                  "description": "Values for ? placeholders."}}, ["sql"])
def run_sql(sql: str, params: list | None = None) -> dict:
    if not re.match(r"\s*(select|with|explain|pragma\s+table_info)\b", sql or "", re.I):
        raise ToolError("only SELECT queries (the database is read-only here)")
    with db() as con:
        t0 = time.time()
        con.set_progress_handler(lambda: 1 if time.time() - t0 > SQL_SECONDS else 0, 10_000)
        try:
            cur = con.execute(sql, params or [])
            rows = cur.fetchmany(MAX_ROWS + 1)
        except sqlite3.OperationalError as e:
            if "interrupted" in str(e):
                raise ToolError(f"the query took more than {SQL_SECONDS} s and was stopped") from None
            raise ToolError(f"SQLite: {e}") from None
        except sqlite3.Error as e:
            raise ToolError(f"SQLite: {e}") from None
        cols = [d[0] for d in cur.description or []]
    def cell(v):
        if isinstance(v, str) and len(v) > 1000:
            return v[:1000] + f"… [{len(v) - 1000} more characters]"
        return f"<{len(v)} bytes>" if isinstance(v, bytes) else v
    return {"columns": cols, "rows": [[cell(v) for v in r] for r in rows[:MAX_ROWS]], "more_rows": len(rows) > MAX_ROWS}


@tool("adjacent_items", "Adjacent-field items",
      "Material from neighbouring fields (welding, laser powder bed, casting, NDT...) that the research agent and "
      "lookups collected, kept apart from the papers: title, field, kind, summary and why it matters for WAAM.",
      {"query": _s("Words in the title, summary, relevance or tags."), "field": _s("Only this field."),
       "limit": _i("At most this many (default 20).", minimum=1, maximum=100)})
def adjacent_items(query: str = "", field: str = "", limit: int = 20) -> dict:
    where, params = ["status <> 'hidden'"], []
    for w in (query or "").split():
        where.append("(title LIKE ? OR summary LIKE ? OR relevance LIKE ? OR tags LIKE ?)")
        params += [f"%{w}%"] * 4
    if field:
        where.append("field = ?"); params.append(field)
    with db() as con:
        rows = _rows(con.execute(
            f"SELECT id, field, kind, title, url, year, source, summary, relevance, tags, status FROM adjacent_items "
            f"WHERE {' AND '.join(where)} ORDER BY id DESC LIMIT ?", params + [limit]), cut=800)
        fields = [r[0] for r in con.execute("SELECT DISTINCT field FROM adjacent_items ORDER BY 1")]
    for r in rows:
        try:
            r["tags"] = json.loads(r["tags"]) if r["tags"] else {}
        except json.JSONDecodeError:
            pass
    return {"items": rows, "fields": fields, "explorer": link("/adjacent")}


@tool("clipboard", "Links on the Clipboard",
      "The Clipboard tab: links the user saved quickly to sort out later, with their notes and tags.",
      {"query": _s("Words in the link, title, note or tags."), "tag": _s("Only links with this tag."),
       "limit": _i("At most this many (default 30).", minimum=1, maximum=MAX_ROWS)})
def clipboard(query: str = "", tag: str = "", limit: int = 30) -> dict:
    from . import clips
    with db() as con:
        rows = clips.listing(con)
    out = []
    for c in rows:
        tags = [t.get("name") for t in c.get("tags") or [] if isinstance(t, dict)]
        hay = " ".join(str(c.get(k) or "") for k in ("url", "title", "note", "description", "site")) + " " + " ".join(tags)
        if tag and tag.lower() not in (t.lower() for t in tags):
            continue
        if query and not all(w.lower() in hay.lower() for w in query.split()):
            continue
        out.append({k: c.get(k) for k in ("id", "url", "title", "site", "note", "added_on") if c.get(k)} | {"tags": tags})
    return {"links": out[:limit], "matching": len(out), "explorer": link("/clips")}


# ---------------------------------------------------------------- jobs

def _job_file(job_id: str) -> dict | None:
    f = JOB_DIR / f"{job_id}.json"
    if not re.fullmatch(r"[0-9a-f]{8}", job_id or "") or not f.exists():
        return None
    try:
        return json.loads(f.read_text())
    except (OSError, json.JSONDecodeError):
        return None


@tool("jobs", "Running and recent jobs",
      "The background jobs: what's running or queued now (with progress) and the most recent finished ones, as on "
      "the Jobs tab.",
      {"recent": _i("How many finished jobs to list (default 10).", minimum=0, maximum=50)})
def jobs(recent: int = 10) -> dict:
    running = explorer_running()
    now = _explorer("/jobs/active").get("jobs", []) if running else []
    live = {j["id"] for j in now}
    past = []
    if JOB_DIR.exists():
        for f in sorted(JOB_DIR.glob("*.json"), key=lambda f: f.stat().st_mtime, reverse=True)[: recent * 2 + 10]:
            j = _job_file(f.stem)
            if not j or j["id"] in live:
                continue
            status = j.get("status")
            if status in ("queued", "running"):
                status = "interrupted"            # the explorer stopped while it ran
            past.append({"id": j["id"], "label": j.get("label"), "status": status,
                         "started": time.strftime("%Y-%m-%d %H:%M", time.localtime(j.get("started") or 0)),
                         "last_line": (j.get("log") or [""])[-1][:300]})
            if len(past) >= recent:
                break
    return {"explorer_running": running, "now": now, "recent": past, "explorer": link("/jobs")}


@tool("job_log", "A job's log",
      "The log of one job (running or finished): what it did, paper by paper, and any errors.",
      {"job_id": _s("The job's id (from start_job or jobs)."),
       "lines": _i("The last this many lines (default 60).", minimum=1, maximum=2000)}, ["job_id"])
def job_log(job_id: str, lines: int = 60) -> dict:
    if explorer_running():
        try:
            j = _explorer(f"/jobs/{urllib.parse.quote(job_id)}?full=1")
        except ToolError:
            j = None
    else:
        j = None
    j = j or _job_file(job_id)
    if not j:
        raise ToolError(f"no job “{job_id}”")
    log = j.get("log") or []
    return {"id": j.get("id"), "label": j.get("label"), "status": j.get("status"), "current": j.get("current"),
            "lines_in_log": len(log), "log": log[-lines:]}


# Jobs that can be started from here: what they need and which backends they take. Others (backups, Zotero, the
# suggested pile, second opinions) need choices the pages make clear; start those in the explorer.
PAPER_JOBS = {
    "extract": ("Extract defect examples (the main reading)", ("claude", "claude-batch", "lmstudio")),
    "triage": ("Quick check: is the paper worth extracting", ("claude", "lmstudio")),
    "relevance": ("Sort papers: is it a WAAM defect paper", ("claude", "lmstudio")),
    "equipment": ("Read papers for the equipment used", ("claude", "claude-batch", "lmstudio")),
    "vision": ("Read papers for their cameras", ("claude", "lmstudio")),
    "audio": ("Read papers for their microphones and acoustic sensors", ("claude", "lmstudio")),
    "accuracy": ("Read papers for how accurate their detection methods were", ("claude", "lmstudio")),
    "datasets": ("Read machine-learning papers for their training data", ("claude", "lmstudio")),
    "causalpass": ("Read papers for the cause-and-effect relations they state", ("claude", "lmstudio")),
    "consequences": ("Read papers for what their defects result in", ("claude", "lmstudio")),
    "ocr": ("Read scanned pages with OCR (free, local)", ("local",)),
    "find": ("Look up the papers' references online (free)", ("local",)),
    "download": ("Download free PDFs of the papers' references (free)", ("local",)),
    "similar_embed": ("Embed papers for Similar passages (free, local)", ("local",)),
}
OTHER_JOBS = {
    "adjacent": "Look up a topic in an adjacent field on the web (Claude with web search, or a local model)",
    "adjacent_fetch": "Download free copies of new adjacent-field items (free)",
}
MODEL_CHOICE = {"vision", "audio", "accuracy", "datasets", "relevance", "causalpass", "consequences"}


def _cost(action: str, slugs: list[str], backend: str, model: str | None, count: int) -> tuple[float, str]:
    """(estimated US$, model label) for a job, worked out the way the pages do."""
    if action == "adjacent":
        from . import adjacent, adjlocal
        m = model or adjacent.DEFAULT_MODEL
        if adjlocal.is_local(m):
            return 0.0, adjlocal.label(m)
        return adjacent.estimate(count, m), adjacent.MODELS.get(m, m)
    if backend in ("lmstudio", "local") or action not in PAPER_JOBS:
        return 0.0, "local LLM in LM Studio" if backend == "lmstudio" else "no AI model"
    from . import vision
    if action == "extract":
        from . import extract
        c = extract.estimate(slugs)[1]
        return (c / 2 if backend == "claude-batch" else c), extract.MODEL
    if action == "equipment":
        from . import equipment
        c = equipment.estimate(slugs)[1]
        return (c / 2 if backend == "claude-batch" else c), equipment.model()
    if action == "triage":
        from . import triage
        return triage.estimate(slugs)[1], triage.model()
    m = model or vision.model()
    if action in ("vision", "audio", "accuracy", "datasets"):
        return vision.estimate(slugs, m)[1], vision.MODELS.get(m, m)
    mod = __import__(f"defecttool.{ {'causalpass': 'causal'}.get(action, action)}", fromlist=["estimate"])
    return mod.estimate(slugs, m)[1], vision.MODELS.get(m, m)


def _plan(action: str, slugs: list | None, backend: str, model: str, topic: str, field: str, count: int) -> dict:
    """Check a job's choices and work out what it would do and cost (shared by estimate_job and start_job)."""
    from . import adjlocal, vision
    slugs = list(dict.fromkeys(s.strip() for s in (slugs or []) if s and s.strip()))
    if action in PAPER_JOBS:
        label, backends = PAPER_JOBS[action]
        if backend == "local" or backends == ("local",):
            backend = backends[0] if backends == ("local",) else backend
        if backend not in backends:
            raise ToolError(f"{action} runs with backend {' or '.join(backends)}")
        if action != "similar_embed" and not slugs:
            raise ToolError("give the papers (slugs) to work on")
        if len(slugs) > MAX_JOB_PAPERS:
            raise ToolError(f"at most {MAX_JOB_PAPERS} papers in one job from here")
        if model and action not in MODEL_CHOICE:
            raise ToolError(f"{action} uses its usual model; leave model out")
        if model and model not in vision.MODELS:
            raise ToolError(f"model should be one of {', '.join(vision.MODELS)}")
        with db() as con:
            known = {r[0]: r[1] for r in con.execute(
                f"SELECT slug, extracted FROM papers WHERE slug IN ({','.join('?' * len(slugs))})", slugs)} if slugs else {}
        unknown = [s for s in slugs if s not in known]
        if unknown:
            raise ToolError(f"no paper with the id(s): {', '.join(unknown[:10])}; use search_papers")
        no_text = [s for s in slugs if not (TEXT_DIR / f"{s}.txt").exists()] if action not in ("find", "download") else []
        if no_text and action != "ocr":
            raise ToolError(f"no text yet for: {', '.join(no_text[:10])} (run ocr first)")
        if action == "similar_embed" and not slugs and count < 1:
            raise ToolError("give the papers (slugs), or count: how many not-yet-embedded papers to embed")
        note = []
        if action == "extract":
            again = [s for s in slugs if known.get(s)]
            if again:
                note.append(f"{len(again)} of these are already extracted: extracting again replaces their draft "
                            "(the old one is archived) and their examples")
        form_backend = "claude" if backend == "local" else backend
    elif action == "adjacent":
        from . import adjacent
        label = OTHER_JOBS[action]
        if not topic.strip():
            raise ToolError("give the topic to look up")
        if field and field not in adjacent.FIELDS:
            raise ToolError(f"field should be one of {', '.join(adjacent.FIELDS)}")
        model = model or adjacent.DEFAULT_MODEL
        if not adjlocal.is_local(model) and model not in adjacent.MODELS:
            raise ToolError(f"model should be one of {', '.join(adjacent.MODELS)}, or a model loaded in LM Studio")
        backend = form_backend = "lmstudio" if adjlocal.is_local(model) else "claude"
        note = []
    elif action == "adjacent_fetch":
        label, backend, form_backend, note = OTHER_JOBS[action], "local", "claude", []
    else:
        raise ToolError(f"unknown job “{action}”; these can be started from here: "
                        f"{', '.join([*PAPER_JOBS, *OTHER_JOBS])}")
    cost, model_label = _cost(action, slugs, backend, model or None, count)
    paid = backend in ("claude", "claude-batch") and (action in PAPER_JOBS and PAPER_JOBS[action][1] != ("local",)
                                                     or action == "adjacent")
    if paid:
        from . import extract
        if not extract.has_credentials():
            raise ToolError("there's no Anthropic API key set up, so Claude jobs can't run; use backend lmstudio")
    return {"action": action, "label": label, "backend": backend, "form_backend": form_backend, "slugs": slugs,
            "model": model or None, "model_label": model_label, "topic": topic.strip(), "field": field,
            "count": count, "paid": paid, "notes": note,
            # a paid job is never shown as $0.00: a tiny cost rounded to nothing would let any approval through
            "cost": max(0.01, math.ceil(round(cost * 100, 4)) / 100) if paid else 0.0}


JOB_PROPS = {
    "action": _s("Which job: " + "; ".join(f"{k}: {v[0]}" for k, v in PAPER_JOBS.items()) + "; "
                 + "; ".join(f"{k}: {v}" for k, v in OTHER_JOBS.items()) + "."),
    "slugs": {"type": "array", "items": {"type": "string"}, "description": "The papers to work on (their ids)."},
    "backend": _s("claude (Claude API), claude-batch (Batch API: half price, results in about an hour; extract "
                  "and equipment only) or lmstudio (the local LLM: free, slower). Default claude.",
                  enum=["claude", "claude-batch", "lmstudio"]),
    "model": _s("Only for the passes with a model choice (claude-haiku-5-5 or claude-opus-5-5), or for adjacent "
                "(claude-haiku-5-5, claude-sonnet-5-5, or a model loaded in LM Studio). Leave out for the usual."),
    "topic": _s("adjacent only: the topic to look up."),
    "field": _s("adjacent only: the neighbouring field (see adjacent_items for the list)."),
    "count": _i("adjacent: how many items to look for (default 8); similar_embed: how many not-yet-embedded "
                "papers to embed when no slugs are given.", minimum=1, maximum=200),
}


@tool("estimate_job", "Estimate a job",
      "What a background job would do and cost, without starting it. Call this before start_job and tell the user "
      "the cost; a job that calls Claude needs their yes in the chat first.",
      JOB_PROPS, ["action"])
def estimate_job(action: str, slugs: list | None = None, backend: str = "claude", model: str = "", topic: str = "",
                 field: str = "", count: int = 8) -> dict:
    p = _plan(action, slugs, backend, model, topic, field, count)
    out = {"job": p["label"], "papers": len(p["slugs"]), "backend": p["backend"], "model": p["model_label"],
           "costs_money": p["paid"], "estimated_cost_usd": p["cost"], "notes": p["notes"]}
    out["next"] = (f"Tell the user it would cost about ${p['cost']:.2f} with {p['model_label']} and ask whether to go "
                   f"ahead; if they say yes, call start_job with approved_cost_usd={p['cost']:.2f}."
                   if p["paid"] else "Free: start_job can start it without an approved cost.")
    return out


@tool("start_job", "Start a background job",
      "Start a job in the explorer (it shows on the Jobs tab and runs on its own; follow it with jobs and "
      "job_log). A job that calls Claude needs approved_cost_usd: the cost from estimate_job that the user said "
      "yes to in this chat. Never fill it in without their yes.",
      JOB_PROPS | {"approved_cost_usd": {"type": "number", "description":
                   "The estimated cost the user agreed to (US$). Needed for Claude jobs."}},
      ["action"], read_only=False, open_world=True)
def start_job(action: str, slugs: list | None = None, backend: str = "claude", model: str = "", topic: str = "",
              field: str = "", count: int = 8, approved_cost_usd: float | None = None) -> dict:
    p = _plan(action, slugs, backend, model, topic, field, count)
    if p["paid"]:
        if approved_cost_usd is None:
            raise ToolError(f"this job costs about ${p['cost']:.2f} ({p['model_label']}). Ask the user first; if they "
                            f"agree, call again with approved_cost_usd={p['cost']:.2f}")
        if float(approved_cost_usd) + 1e-9 < p["cost"]:
            raise ToolError(f"the estimate is ${p['cost']:.2f}, more than the ${float(approved_cost_usd):.2f} approved; "
                            "ask the user about the new figure")
    form = {"action": action, "backend": p["form_backend"], "slug": p["slugs"] or None, "model": p["model"]}
    if action == "adjacent":
        form |= {"topic": p["topic"], "field": p["field"] or None, "count": str(count), "kind": "any"}
    if action == "similar_embed" and not p["slugs"]:
        form["count"] = str(count)
    r = _explorer("/jobs", form)
    return {"started": True, "job_id": r.get("id"), "job": p["label"], "backend": p["backend"],
            "model": p["model_label"], "estimated_cost_usd": p["cost"],
            "follow": "call job_log with this job_id to see progress", "explorer": link("/jobs")}


@tool("stop_job", "Stop a running job",
      "Ask a running job to stop. What it has finished is kept; items being worked on finish first.",
      {"job_id": _s("The job's id.")}, ["job_id"], read_only=False)
def stop_job(job_id: str) -> dict:
    if not re.fullmatch(r"[0-9a-f]{8}", job_id or ""):
        raise ToolError("a job id is 8 letters and digits (from jobs)")
    _explorer(f"/jobs/{job_id}/stop", {})
    return {"asked_to_stop": job_id}


@tool("save_link", "Save links to the Clipboard",
      "Save one or more links to the Clipboard tab (with an optional note), for the user to sort out later. The "
      "same page isn't saved twice. Free; it doesn't tag them (the user can auto tag on the tab).",
      {"urls": _s("One or more links, separated by spaces or new lines."), "note": _s("A short note (optional).")},
      ["urls"], read_only=False)
def save_link(urls: str, note: str = "") -> dict:
    r = _explorer("/clips", {"url": urls, "note": note or None})
    return {"added": len(r.get("added") or []), "already_saved": len(r.get("already") or []),
            "not_links": r.get("not_links") or [], "explorer": link("/clips")}


@tool("start_explorer", "Start the explorer",
      "Start the explorer web app (http://127.0.0.1:5050) if it isn't running, so jobs and similar passages work. "
      "It keeps running after this chat ends.", read_only=False)
def start_explorer() -> dict:
    if explorer_running():
        return {"running": True, "already": True, "url": EXPLORER}
    port = urllib.parse.urlparse(EXPLORER).port or 5050
    log = open(SERVE_LOG, "a")
    log.write(f"\n--- started from the MCP link, {time.strftime('%Y-%m-%d %H:%M:%S')} ---\n"); log.flush()
    subprocess.Popen([sys.executable, "-m", "defecttool", "serve", "--port", str(port)], cwd=str(ROOT),
                     stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
    for _ in range(60):
        time.sleep(1)
        if explorer_running():
            return {"running": True, "url": EXPLORER, "log": str(SERVE_LOG)}
    raise ToolError(f"it didn't answer within a minute; see {SERVE_LOG}")


# ---------------------------------------------------------------- the protocol

def call(name: str, args: dict | None) -> tuple[str, bool]:
    """Run one tool. Returns (text, is_error)."""
    t = TOOLS.get(name)
    if not t:
        return f"unknown tool “{name}”", True
    props = t["spec"]["inputSchema"]["properties"]
    args = {k: v for k, v in (args or {}).items() if v is not None}
    extra = [k for k in args if k not in props]
    if extra:
        return f"unknown argument(s): {', '.join(extra)}", True
    missing = [k for k in t["spec"]["inputSchema"]["required"] if k not in args]
    if missing:
        return f"missing argument(s): {', '.join(missing)}", True
    try:
        result = t["fn"](**args)
    except ToolError as e:
        return str(e), True
    except Exception as e:                       # a bug: say what, keep serving
        traceback.print_exc(file=sys.stderr)
        return f"the tool failed: {e!r}", True
    text = json.dumps(result, ensure_ascii=False, default=str)
    if len(text) > MAX_TEXT:
        text = text[:MAX_TEXT] + f"\n… [cut: {len(text) - MAX_TEXT} more characters; ask for fewer rows or narrower filters]"
    return text, False


def handle(msg: dict) -> dict | None:
    """One JSON-RPC message in, one reply out (None for notifications)."""
    mid, method, params = msg.get("id"), msg.get("method"), msg.get("params") or {}
    if mid is None:                               # a notification (initialized, cancelled...): nothing to say
        return None
    def ok(result):
        return {"jsonrpc": "2.0", "id": mid, "result": result}
    if method == "initialize":
        asked = params.get("protocolVersion")
        return ok({"protocolVersion": asked if asked in PROTOCOLS else PROTOCOLS[0],
                   "capabilities": {"tools": {"listChanged": False}},
                   "serverInfo": {"name": SERVER_NAME, "title": "WAAM defects explorer", "version": SERVER_VERSION},
                   "instructions": INSTRUCTIONS})
    if method == "ping":
        return ok({})
    if method == "tools/list":
        return ok({"tools": [t["spec"] for t in TOOLS.values()]})
    if method == "tools/call":
        name = params.get("name")
        t0 = time.time()
        text, err = call(name, params.get("arguments"))
        print(f"[mcp] {name} {json.dumps(params.get('arguments') or {})[:300]} -> "
              f"{'error' if err else 'ok'} in {time.time() - t0:.1f}s", file=sys.stderr, flush=True)
        return ok({"content": [{"type": "text", "text": text}], "isError": err})
    if method in ("resources/list", "prompts/list", "resources/templates/list"):
        return ok({method.split("/")[0] if method != "resources/templates/list" else "resourceTemplates": []})
    return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": f"method not found: {method}"}}


def serve(stdin=None, stdout=None) -> None:
    """Read JSON-RPC messages, one per line, until the app closes stdin. Anything a module prints goes to stderr,
    so stdout carries only the protocol."""
    stdin = stdin or sys.stdin
    out = stdout or sys.stdout
    sys.stdout = sys.stderr
    print(f"[mcp] {SERVER_NAME} ready: {len(TOOLS)} tools; explorer at {EXPLORER}", file=sys.stderr, flush=True)
    for line in stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError:
            reply = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "parse error"}}
        else:
            msgs = msg if isinstance(msg, list) else [msg]
            replies = [r for r in (handle(m) for m in msgs if isinstance(m, dict)) if r]
            reply = replies if isinstance(msg, list) else (replies[0] if replies else None)
        if reply:
            out.write(json.dumps(reply, ensure_ascii=False) + "\n")
            out.flush()


def main() -> None:
    serve()


if __name__ == "__main__":
    main()
