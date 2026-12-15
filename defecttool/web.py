"""A small local web GUI over the defects database.

Run:  python -m defecttool serve        (then open http://127.0.0.1:5050)

Pages read data/defects.db read-only. Changes (reference lookups, downloads, adding papers, extraction,
the suggested pile) run as background jobs one at a time, or as small single writes (dismissing a pile item).
"""

from __future__ import annotations

import datetime
import json
import re
import sqlite3
import threading
import time
import uuid
from collections import defaultdict
from pathlib import Path

from flask import Flask, Response, abort, jsonify, redirect, render_template, request, send_from_directory, url_for

from . import DATA, DB_PATH, PDF_DIR

app = Flask(__name__)


@app.get("/healthz")
def healthz():
    """Liveness endpoint for Docker/Cloudflare health checks."""
    return "ok", 200


def _xlabel(extractor, extracted=1):
    from .db import label_of
    return label_of(extractor, extracted)


app.jinja_env.globals["xlabel"] = _xlabel


def _static_url(name: str) -> str:
    """A static file's address with its modification time in it, so browsers fetch it again after it changes
    (otherwise an edited script can stay cached and the page runs the old one)."""
    try:
        v = int((Path(app.static_folder) / name).stat().st_mtime)
    except OSError:
        v = 0
    return url_for("static", filename=name, v=v)


app.jinja_env.globals["static_url"] = _static_url
app.config["MAX_CONTENT_LENGTH"] = 200 * 1024 * 1024   # uploads: a handful of PDFs at once

FILTERS = ["defect", "dgroup", "material", "process", "sensor", "sgroup", "category", "timing", "origin", "q", "verified"]
TIMINGS = {"in_situ": "In-situ", "between_layers": "Between layers", "post_print": "Post-print"}


@app.template_filter("fmt_time")
def _fmt_time(ts):
    import datetime
    if not ts:
        return ""
    d = datetime.datetime.fromtimestamp(ts)
    return d.strftime("%H:%M") if d.date() == datetime.date.today() else d.strftime("%d %b, %H:%M")


@app.template_filter("fmt_dur")
def _fmt_dur(s):
    s = int(s or 0)
    return f"{s // 3600}h {s % 3600 // 60}m" if s >= 3600 else (f"{s // 60}m {s % 60}s" if s >= 60 else f"{s}s")


@app.context_processor
def _todo():
    try:
        st = workflow_state(db())
        return {"todo": len(st["unchecked"]) + len(st["ready"]) + len(st["to_extract"])}
    except Exception:
        return {"todo": 0}


BEAM_COOKIE = "wirebeam"   # "exclude": leave wire-laser / EB papers out of the analysis pages (scope.py)


def beam_excluded() -> bool:
    return request.cookies.get(BEAM_COOKIE) == "exclude"


@app.context_processor
def _beam():
    try:
        n = db().execute("SELECT count(*) FROM papers WHERE wire_beam = 1").fetchone()[0]
    except sqlite3.Error:
        n = 0
    return {"beam_excluded": beam_excluded(), "n_beam": n}


@app.route("/wirebeam/<mode>")
def wirebeam_set(mode):
    """Include or leave out wire-laser / EB papers on every analysis page (remembered in a cookie)."""
    resp = redirect(request.referrer or url_for("matrix_view"))
    resp.set_cookie(BEAM_COOKIE, "exclude" if mode == "exclude" else "include", max_age=365 * 24 * 3600, samesite="Lax")
    return resp


@app.context_processor
def _tooltips():
    from . import glossary
    m = glossary.tips()
    try:
        m["other"] = {**glossary.vocab_tips(db()), **m["other"]}   # page labels win over term names
    except sqlite3.Error:
        pass
    return {"tip_map": m}


def db() -> sqlite3.Connection:
    con = sqlite3.connect(f"file:{DB_PATH}?mode=ro", uri=True, timeout=30)
    con.row_factory = sqlite3.Row
    return con


class dbmod_connect_ro:
    """db() in a with block, closed at the end."""

    def __enter__(self):
        self.con = db(); return self.con

    def __exit__(self, *exc):
        self.con.close()


def options(con, sql):
    return [r[0] for r in con.execute(sql) if r[0]]


EXAMPLES_PER_PAGE = 100   # the whole list was a 7 MB page


def find_examples(con, f: dict):
    where, params = [], []
    for col in ("defect", "material", "process", "origin"):
        if f.get(col):
            where.append(f"o.{col} = ?"); params.append(f[col])
    if f.get("verified"):
        where.append("o.status = 'verified'")
    if f.get("q"):
        where.append("(o.paper LIKE ? OR o.mechanism LIKE ? OR o.material_detail LIKE ?)")
        params += [f"%{f['q']}%"] * 3
    if f.get("dgroup") or f.get("sgroup"):
        from .groups import Groups
        G = Groups.load()
    if f.get("dgroup"):
        names = G.members("defect", f["dgroup"], [r[0] for r in con.execute("SELECT DISTINCT defect FROM example_overview")])
        where.append(f"o.defect IN ({','.join('?' * len(names)) or 'NULL'})"); params += names
    if f.get("sensor") or f.get("category") or f.get("timing") or f.get("sgroup"):
        sub = ["d.example_id = o.example_id", "d.purpose = 'detection'",
               "d.result IN ('detected', 'partial')", "d.support <> 'unsupported'"]
        for key, col in (("sensor", "sensor"), ("category", "sensor_category"), ("timing", "timing")):
            if f.get(key):
                sub.append(f"d.{col} = ?"); params.append(f[key])
        if f.get("sgroup"):
            cats = dict(con.execute("SELECT DISTINCT sensor, sensor_category FROM detection_overview WHERE sensor IS NOT NULL").fetchall())
            names = G.members("sensor", f["sgroup"], list(cats), cats)
            sub.append(f"d.sensor IN ({','.join('?' * len(names)) or 'NULL'})"); params += names
        where.append(f"EXISTS (SELECT 1 FROM detection_overview d WHERE {' AND '.join(sub)})")
    sql = "SELECT o.*, p.slug, p.authors, p.paper_type, p.extractor, p.extracted_on, e.shielding_gas, e.check_notes FROM example_overview o " \
          "JOIN examples e ON e.id = o.example_id JOIN papers p ON p.id = e.paper_id"
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY o.defect, o.material, o.year"
    return con.execute(sql, params).fetchall()


def facts_for(con, example_ids):
    if not example_ids:
        return {}
    marks = ",".join("?" * len(example_ids))
    facts = con.execute(
        f"SELECT f.*, s.name AS sensor, s.category AS sensor_category FROM facts f "
        f"LEFT JOIN terms s ON s.id = f.sensor_id WHERE f.example_id IN ({marks}) ORDER BY f.id", example_ids
    ).fetchall()
    ev = defaultdict(list)
    fact_ids = [f["id"] for f in facts]
    if fact_ids:
        for e in con.execute(f"SELECT * FROM evidence WHERE fact_id IN ({','.join('?' * len(fact_ids))})", fact_ids):
            ev[e["fact_id"]].append(e)
    out = defaultdict(lambda: defaultdict(list))
    for f in facts:
        out[f["example_id"]][f["kind"]].append({"f": f, "evidence": ev[f["id"]]})
    return out


def matrix(con, timing: str | None, material: str | None = None, nobeam: bool = False) -> dict:
    """The Defect × sensor counts at every level: defect or defect group × sensor or sensor group. A group's
    count is the number of distinct examples (an example two vision sensors found counts once under Vision)."""
    from .groups import Groups
    sql = ("SELECT DISTINCT defect, sensor, sensor_category, example_id FROM detection_overview "
           "WHERE purpose = 'detection' AND result IN ('detected', 'partial') AND support <> 'unsupported'")
    params = []
    if timing:
        sql += " AND timing = ?"; params.append(timing)
    if material:
        sql += " AND material = ?"; params.append(material)
    if nobeam:
        sql += " AND example_id NOT IN (SELECT id FROM examples WHERE family = 'wire-beam')"
    rows = con.execute(sql, params).fetchall()
    G = Groups.load()
    cat = {r["sensor"]: r["sensor_category"] or "" for r in rows}
    sets, cols = defaultdict(set), defaultdict(set)
    for r in rows:
        dg, sg = G.of("defect", r["defect"]), G.of("sensor", r["sensor"], r["sensor_category"])
        for rk in (("d", r["defect"]), ("D", dg)):
            for ck in (("s", r["sensor"]), ("S", sg)):
                sets[rk + ck].add(r["example_id"])
        cols[("s", r["sensor"])].add(r["example_id"])
        cols[("S", sg)].add(r["example_id"])
        cols[("d", r["defect"])].add(r["example_id"])
        cols[("D", dg)].add(r["example_id"])
    # each sensor (group)'s and defect (group)'s share of all the examples in this view. Every example is of one
    # defect, so the defect shares add up to 100%; an example found by sensors in two groups counts in both, so the
    # sensor shares can add up to more than that
    total = len({r["example_id"] for r in rows})
    shares = {k: 100 * len(v) / total for k, v in cols.items()} if total else {}
    counts = {k: len(v) for k, v in sets.items()}
    tops = defaultdict(lambda: 1)
    for (a, _, b, _), n in counts.items():
        tops[a + b] = max(tops[a + b], n)
    defects = sorted({r["defect"] for r in rows})
    sensors = sorted(cat)
    unfiled = {"defect": [d for d in defects if not G.listed("defect", d)],
               "sensor": [s for s in sensors if not G.listed("sensor", s) and G.of("sensor", s, cat[s]) == "Other"]}
    dgroups, sgroups = G.arrange("defect", defects), G.arrange("sensor", sensors, cat)
    pies = {"defect": pie([(g, len(cols[("D", g)])) for g, _ in dgroups]),
            "sensor": pie([(g, len(cols[("S", g)])) for g, _ in sgroups])}
    return {"dgroups": dgroups, "sgroups": sgroups, "cat": cat, "pies": pies,
            "counts": counts, "tops": dict(tops), "unfiled": unfiled, "total": total, "shares": shares, "n_defects": len(defects), "n_sensors": len(sensors)}


PIE_SLICES = 7          # the biggest 7 get a colour each; the rest share one grey slice


def pie(parts: list[tuple[str, int]], r: float = 90.0, colours: dict | None = None) -> dict:
    """SVG slices for a pie of (name, count): the biggest first, clockwise from 12 o'clock. Past PIE_SLICES the
    smaller parts are folded into one "the rest" slice (the legend still lists them all).
    colours: a fixed colour per name (anything not listed is grey), and nothing folded: for a fixed set of categories."""
    import math
    parts = sorted([x for x in parts if x[1]], key=lambda x: -x[1])
    total = sum(n for _, n in parts)
    if not total:
        return {"total": 0, "slices": [], "legend": []}
    shown = parts if colours or len(parts) <= PIE_SLICES + 1 else parts[:PIE_SLICES]
    rest = parts[len(shown):]
    if rest:
        shown = shown + [(f"The other {len(rest)}", sum(n for _, n in rest))]
    slices, a = [], -math.pi / 2
    for i, (name, n) in enumerate(shown):
        frac = n / total
        b = a + 2 * math.pi * frac
        mid = (a + b) / 2
        if frac >= 0.9999:
            d = f"M {-r} 0 A {r} {r} 0 1 1 {r} 0 A {r} {r} 0 1 1 {-r} 0 Z"
        else:
            d = (f"M 0 0 L {r * math.cos(a):.2f} {r * math.sin(a):.2f} A {r} {r} 0 {int(b - a > math.pi)} 1 "
                 f"{r * math.cos(b):.2f} {r * math.sin(b):.2f} Z")
        slices.append({"name": name, "n": n, "pct": 100 * frac, "d": d,
                       "colour": colours.get(name, "var(--pie-rest)") if colours else
                                 "var(--pie-rest)" if rest and i == len(shown) - 1 else f"var(--pie-{i + 1})",
                       "lx": 0.66 * r * math.cos(mid), "ly": 0.66 * r * math.sin(mid), "label": frac >= 0.06})
        a = b
    return {"total": total, "slices": slices,
            "legend": [s for s in slices if not (rest and s is slices[-1])], "rest": [(nm, n, 100 * n / total) for nm, n in rest]}


@app.route("/")
def examples():
    con = db()
    f = {k: request.args.get(k, "").strip() for k in FILTERS}
    allrows = find_examples(con, f)
    pages = max(1, -(-len(allrows) // EXAMPLES_PER_PAGE))
    page = min(max(1, request.args.get("page", 1, type=int)), pages)
    rows = allrows[(page - 1) * EXAMPLES_PER_PAGE: page * EXAMPLES_PER_PAGE]
    facts = facts_for(con, [r["example_id"] for r in rows])
    opts = {
        "defect": options(con, "SELECT DISTINCT defect FROM example_overview ORDER BY 1"),
        "material": options(con, "SELECT DISTINCT material FROM example_overview ORDER BY 1"),
        "process": options(con, "SELECT DISTINCT process FROM example_overview ORDER BY 1"),
        "sensor": options(con, "SELECT DISTINCT sensor FROM detection_overview WHERE purpose='detection' ORDER BY 1"),
        "category": options(con, "SELECT DISTINCT sensor_category FROM detection_overview WHERE purpose='detection' ORDER BY 1"),
    }
    from .groups import Groups
    G = Groups.load()
    cats = dict(con.execute("SELECT DISTINCT sensor, sensor_category FROM detection_overview WHERE purpose='detection'").fetchall())
    opts["defect_groups"] = G.arrange("defect", opts["defect"])
    opts["sensor_groups"] = G.arrange("sensor", opts["sensor"], cats)
    return render_template("page.html", tab="examples", f=f, rows=rows, facts=facts, opts=opts,
                                  timings=TIMINGS, active=any(f.values()), json=json, n_rows=len(allrows),
                                  page=page, pages=pages, first=(page - 1) * EXAMPLES_PER_PAGE + 1,
                                  keep={k: v for k, v in f.items() if v})


@app.route("/matrix")
def matrix_view():
    con = db()
    timing = request.args.get("timing", "")
    material = request.args.get("material", "")
    m = matrix(con, timing or None, material or None, beam_excluded())

    def cell(a, an, b, bn):
        """(count, shade %) for one cell: a/b are 'd'/'D' (defect/group) and 's'/'S' (sensor/group)."""
        n = m["counts"].get((a, an, b, bn), 0)
        return n, int(15 + 60 * n / m["tops"].get(a + b, 1)) if n else 0
    # materials with at least one detection, and how many examples each has, for the drop-down
    materials = con.execute(
        "SELECT material, count(DISTINCT example_id) n FROM detection_overview WHERE purpose = 'detection' "
        "AND result IN ('detected', 'partial') AND support <> 'unsupported' AND material IS NOT NULL "
        "GROUP BY material ORDER BY material").fetchall()
    def pct(x):
        return "" if not x else "<1%" if x < 1 else f"{x:.0f}%"
    return render_template("page.html", tab="matrix", timing=timing, timings=TIMINGS, m=m, cell=cell, pct=pct,
                                  material=material, materials=materials, f={})


@app.route("/papers")
def papers():
    con = db()
    rows = con.execute(
        "SELECT p.*, (SELECT count(*) FROM examples e WHERE e.paper_id = p.id) n, "
        "(SELECT count(*) FROM examples e WHERE e.paper_id = p.id AND e.status = 'verified') v, "
        "(SELECT count(*) FROM refs r WHERE r.paper_id = p.id) nrefs, "
        "(SELECT count(*) FROM refs r WHERE r.paper_id = p.id AND r.status = 'downloaded') ngot, "
        "(SELECT count(*) FROM refs r WHERE r.paper_id = p.id AND r.status IN ('oa_found', 'download_failed')) noa "
        "FROM papers p ORDER BY n DESC, p.year DESC"
    ).fetchall()
    from . import batches
    open_b = batches.open_batches()
    in_batch = {slug for b in open_b for slug in b["papers"].values()}
    from . import ocr
    unreadable = {r["slug"] for r in rows if ocr.text_chars(r["slug"]) < ocr.THIN_PAPER}
    from .db import label_of
    groups = {}
    for r in rows:
        key, label = label_of(r["extractor"], r["extracted"])
        groups.setdefault(key, [label, 0])[1] += 1
    by = request.args.get("by", "")
    if by in groups:
        rows = [r for r in rows if label_of(r["extractor"], r["extracted"])[0] == by]
    order = ["claude", "claude-batch", "hand", "none"]
    groups = sorted(groups.items(), key=lambda kv: (order.index(kv[0]) if kv[0] in order else 2.5, kv[0]))
    return render_template("page.html", tab="papers", papers=rows, open_batches=open_b, in_batch=in_batch,
                                  unreadable=unreadable, groups=groups, by=by if any(k == by for k, _ in groups) else "",
                                  f={}, json=json)


REF_STATUS = {
    "downloaded": ("ok", "PDF downloaded"), "oa_found": ("info", "open-access copy found"),
    "download_failed": ("warn", "download failed"), "closed": ("mute", "paywalled / no free copy"),
    "no_doi": ("mute", "not found online"), "parsed": ("mute", "not looked up yet"),
}


@app.route("/paper/<slug>")
def paper(slug):
    con = db()
    p = con.execute("SELECT * FROM papers WHERE slug = ?", (slug,)).fetchone()
    if not p:
        abort(404)
    rf = request.args.get("status", "")
    sql, params = "SELECT * FROM refs WHERE paper_id = ?", [p["id"]]
    if rf:
        sql += " AND status = ?"; params.append(rf)
    refs = con.execute(sql + " ORDER BY n", params).fetchall()
    in_db = {r["doi"].lower(): r["slug"] for r in con.execute("SELECT doi, slug FROM papers WHERE doi IS NOT NULL")}
    cited_from = con.execute("SELECT slug, title FROM papers WHERE id = ?", (p["added_from"],)).fetchone() \
        if p["added_from"] else None
    counts = dict(con.execute("SELECT status, count(*) FROM refs WHERE paper_id = ? GROUP BY status", (p["id"],)).fetchall())
    n_examples = con.execute("SELECT count(*) FROM examples WHERE paper_id = ?", (p["id"],)).fetchone()[0]
    extractor = None
    draft_file = DATA / "drafts" / f"{slug}.json"
    if draft_file.exists():
        meta = json.loads(draft_file.read_text()).get("_meta") or {}
        extractor = meta.get("extractor") or "by hand in Claude Code"
        if meta.get("date"):
            extractor += f", {meta['date']}"
    from . import ocr, pdftext
    ocr_note = pdftext.ocr_info(slug)
    text_chars = ocr.text_chars(slug)
    from . import equipment as eqmod
    equip = con.execute("SELECT e.*, s.name sensor FROM equipment e LEFT JOIN terms s ON s.id = e.sensor_id "
                        "WHERE e.paper_id = ? ORDER BY e.category, e.model IS NULL, e.what", (p["id"],)).fetchall()
    cams = con.execute("SELECT * FROM vision_cameras WHERE paper_id = ? ORDER BY position", (p["id"],)).fetchall()
    mics = con.execute("SELECT * FROM audio_sensors WHERE paper_id = ? ORDER BY position", (p["id"],)).fetchall()
    accs = con.execute("SELECT * FROM accuracy_results WHERE paper_id = ? ORDER BY position", (p["id"],)).fetchall()
    dsets = con.execute("SELECT * FROM dataset_entries WHERE paper_id = ? ORDER BY position", (p["id"],)).fetchall()
    rel = con.execute("SELECT * FROM relevance WHERE paper_id = ?", (p["id"],)).fetchone()
    from . import relevance as relmod
    return render_template("page.html", tab="paper", p=p, refs=refs, counts=counts, rf=rf, ref_status=REF_STATUS,
                                  equip=equip, eq_labels=eqmod.CATEGORIES, cams=cams, mics=mics, accs=accs, dsets=dsets, rel=rel, rel_level=relmod.level,
                                  ocr_note=ocr_note, text_chars=text_chars, thin=ocr.THIN_PAPER,
                                  n_examples=n_examples, in_db=in_db, cited_from=cited_from, extractor=extractor,
                                  crosschecked=con.execute("SELECT 1 FROM crosschecks WHERE slug = ?", (slug,)).fetchone(),
                                  f={}, json=json)


@app.route("/similar")
def similar_view():
    from . import similar as sm
    con, icon = db(), sm.connect()
    try:
        st = sm.status(icon, con)
        done = {r["slug"]: r["chunks"] for r in icon.execute("SELECT slug, chunks FROM papers WHERE model = ?", (sm.MODEL,))}
        papers = [dict(r) | {"chunks": done[r["slug"]]} for r in
                  con.execute("SELECT slug, title, year FROM papers ORDER BY title COLLATE NOCASE") if r["slug"] in done]
        return render_template("page.html", tab="similar", st=st, papers=papers, f={}, json=json,
                               left=st["with_text"] - len(done))
    finally:
        icon.close()


@app.post("/similar/search")
def similar_search():
    from . import similar as sm
    con, icon = db(), sm.connect()
    chunk = request.form.get("chunk") or ""
    try:
        r = sm.find(icon, con, text=request.form.get("text"), chunk_id=int(chunk) if chunk.isdigit() else None,
                    exclude=request.form.get("exclude") or None,
                    per_paper=max(1, min(int(request.form.get("per_paper") or 3), 10)))
        return jsonify(r)
    except (ValueError, RuntimeError) as e:
        return jsonify(error=str(e)), 400
    finally:
        icon.close()


@app.route("/similar/read/<slug>")
def similar_read(slug):
    from . import similar as sm
    con, icon = db(), sm.connect()
    try:
        p = con.execute("SELECT slug, title, year, authors FROM papers WHERE slug = ?", (slug,)).fetchone()
        if not p:
            abort(404)
        text = sm.paper_text(slug)
        parts = sm.chunk(text) if text else []
        row = icon.execute("SELECT sig, embedded_on FROM papers WHERE slug = ? AND model = ?", (slug, sm.MODEL)).fetchone()
        stale = bool(row and text and row["sig"] != sm.signature(text))
        ids = {} if stale else sm.passages_of(icon, slug)
        return render_template("page.html", tab="similarread", p=p, parts=parts, ids=ids, embedded=row, stale=stale,
                               has_text=text is not None, f={}, json=json)
    finally:
        icon.close()


def dragdrop_data(con) -> dict:
    """Small samples of the real data for the drag-and-drop examples. Read only: the examples save nothing."""
    from .groups import OTHER, Groups
    g = Groups.load()
    defects = [{"name": r[0], "n": r[1]} for r in con.execute(
        "SELECT t.name, count(*) FROM examples e JOIN terms t ON t.id = e.defect_id "
        "GROUP BY t.name ORDER BY 2 DESC, 1 LIMIT 15")]
    by_group: dict[str, list] = {}
    for name, cat, n in con.execute(
            "SELECT t.name, t.category, count(*) FROM facts f JOIN terms t ON t.id = f.sensor_id "
            "WHERE f.kind = 'detection' GROUP BY t.id ORDER BY 3 DESC, 1"):
        grp = g.of("sensor", name, cat)
        if grp != OTHER and len(by_group.setdefault(grp, [])) < 3:       # the 3 most used sensors of each group
            by_group[grp].append({"name": name, "group": grp, "n": n})
    sgroups = [k for k in g.order["sensor"] if by_group.get(k)][:6]
    papers = [dict(r) for r in con.execute(
        "SELECT p.slug, p.title, p.year, count(e.id) AS n FROM papers p JOIN examples e ON e.paper_id = p.id "
        "WHERE p.extracted = 1 GROUP BY p.id ORDER BY p.year DESC, n DESC, p.slug LIMIT 12")]
    years = [list(r) for r in con.execute(
        "SELECT year, count(*) FROM papers WHERE year BETWEEN 1990 AND 2100 GROUP BY year ORDER BY year")]
    tree = [{"group": grp, "items": names} for grp, names in g.arrange("defect", [d["name"] for d in defects])]
    return {"defects": defects, "sensor_groups": sgroups, "sensors": [x for k in sgroups for x in by_group[k]],
            "papers": papers, "years": years, "tree": tree}


@app.route("/dragdrop")
def dragdrop_view():
    """A playground of drag-and-drop examples on real names and papers (nothing is saved)."""
    with dbmod_connect_ro() as con:
        return render_template("page.html", tab="dragdrop", dd=dragdrop_data(con), f={})


def uikit_data(con) -> dict:
    """Real numbers, names and documents for the UI elements gallery. Read only: nothing there is saved."""
    from collections import Counter
    from .db import label_of
    d = dragdrop_data(con)
    one = lambda sql: con.execute(sql).fetchone()[0]
    d["totals"] = {"papers": one("SELECT count(*) FROM papers"),
                   "extracted": one("SELECT count(*) FROM papers WHERE extracted = 1"),
                   "examples": one("SELECT count(*) FROM examples"),
                   "verified": one("SELECT count(*) FROM examples WHERE status = 'verified'"),
                   "in_situ": one("SELECT count(*) FROM facts WHERE kind = 'detection' AND timing = 'in_situ'")}
    d["table"] = [{"slug": r["slug"], "title": r["title"], "year": r["year"], "type": r["paper_type"], "n": r["n"],
                   "verified": r["verified"], "by": label_of(r["extractor"], 1)[1]} for r in con.execute(
        "SELECT p.slug, p.title, p.year, p.paper_type, p.extractor, count(e.id) AS n, "
        "coalesce(sum(e.status = 'verified'), 0) AS verified FROM papers p LEFT JOIN examples e ON e.paper_id = p.id "
        "WHERE p.extracted = 1 GROUP BY p.id ORDER BY p.year DESC, p.slug LIMIT 60")]
    # a small Defect x sensor grid: the 6 most common defects and the 6 sensors that found them most often
    rows_d = [x["name"] for x in d["defects"][:6]]
    cells = [c for c in con.execute(
        "SELECT dt.name, st.name, count(DISTINCT e.id) FROM facts f JOIN examples e ON e.id = f.example_id "
        "JOIN terms dt ON dt.id = e.defect_id JOIN terms st ON st.id = f.sensor_id WHERE f.kind = 'detection' "
        "GROUP BY 1, 2") if c[0] in rows_d]
    tot = Counter()
    for dn, sn, n in cells:
        tot[sn] += n
    cols = [sn for sn, _ in tot.most_common(6)]
    d["matrix"] = {"defects": rows_d, "sensors": cols, "cells": [list(c) for c in cells if c[1] in cols]}
    ex = con.execute(
        "SELECT e.id, p.slug, p.title, p.year, t.name AS defect, m.name AS material FROM examples e "
        "JOIN papers p ON p.id = e.paper_id JOIN terms t ON t.id = e.defect_id LEFT JOIN terms m ON m.id = e.material_id "
        "WHERE e.status = 'verified' AND EXISTS (SELECT 1 FROM facts f JOIN evidence ev ON ev.fact_id = f.id "
        "WHERE f.example_id = e.id AND f.kind = 'detection' AND f.timing = 'in_situ' AND ev.result = 'found') "
        "ORDER BY p.year DESC, e.id LIMIT 1").fetchone()
    d["example"] = None
    if ex:
        d["example"] = {**{k: ex[k] for k in ("slug", "title", "year", "defect", "material")}, "facts": [dict(r) for r in con.execute(
            "SELECT f.kind, f.text, f.timing, f.result, f.support, coalesce(ev.found_page, ev.page) AS page, ev.quote, "
            "ev.result AS found FROM facts f JOIN evidence ev ON ev.fact_id = f.id WHERE f.example_id = ? "
            "ORDER BY f.id, ev.id LIMIT 5", (ex["id"],))]}
    d["jobs"] = [{k: j.get(k) for k in ("label", "status", "started", "finished")} for j in _job_history(6)]
    # documents for the embedded-content examples: papers with a verified detection quote found in their PDF, and
    # adjacent-field web pages with a saved text copy
    pdfs, seen = [], set()
    for r in con.execute(
            "SELECT p.slug, p.title, p.year, p.pdf_file, coalesce(ev.found_page, ev.page) AS page, ev.quote, "
            "t.name AS defect, st.name AS sensor FROM evidence ev JOIN facts f ON f.id = ev.fact_id "
            "JOIN examples e ON e.id = f.example_id JOIN papers p ON p.id = e.paper_id JOIN terms t ON t.id = e.defect_id "
            "LEFT JOIN terms st ON st.id = f.sensor_id WHERE ev.result = 'found' AND f.kind = 'detection' "
            "AND e.status = 'verified' AND p.pdf_file IS NOT NULL ORDER BY p.year DESC, p.slug, ev.id"):
        if r["slug"] in seen or not (PDF_DIR / r["pdf_file"]).is_file():
            continue
        seen.add(r["slug"])
        pdfs.append({k: r[k] for k in ("slug", "title", "year", "page", "quote", "defect", "sensor")})
        if len(pdfs) == 6:
            break
    d["pdfs"] = pdfs
    d["pages"] = [dict(r) for r in con.execute(
        "SELECT id, title, url, kind FROM adjacent_items WHERE file_status = 'page' AND file LIKE '%.txt' "
        "ORDER BY kind IN ('web page', 'news') DESC, id DESC LIMIT 6")]
    return d


@app.route("/ui")
def uikit_view():
    """A gallery of interface building blocks, working on real data (nothing is saved)."""
    with dbmod_connect_ro() as con:
        return render_template("page.html", tab="uikit", uk=uikit_data(con), f={})


@app.route("/charts")
def charts_view():
    """Ways to show data: many kinds of chart and network, on the database's own numbers (chartdata.py)."""
    from . import chartdata
    with dbmod_connect_ro() as con:
        return render_template("page.html", tab="charts", cg=chartdata.build(con), f={})


class _clipcon:
    """A read-write connection for the Clipboard's small writes, closed at the end."""

    def __enter__(self):
        from . import clips
        self.con = clips.connect_rw(); return self.con

    def __exit__(self, *exc):
        self.con.close()


def _clip_data(con) -> dict:
    from . import clips
    return {"clips": clips.listing(con), "models": clips.MODELS, "default": clips.DEFAULT_MODEL,
            "cost": {m: clips.estimate(1, m) for m in clips.MODELS}}


@app.route("/clips")
def clips_view():
    """The Clipboard: links saved quickly, tagged automatically, sorted out later (clips.py)."""
    with dbmod_connect_ro() as con:
        return render_template("page.html", tab="clips", cl=_clip_data(con), f={})


@app.get("/clips.json")
def clips_json():
    from . import clips
    with dbmod_connect_ro() as con:
        return jsonify(clips=clips.listing(con))


@app.post("/clips")
def clips_add():
    from . import clips
    with _clipcon() as con:
        got = clips.add(con, request.form.get("url", ""), request.form.get("note"))
        if not got["added"] and not got["already"]:
            return jsonify(error="That doesn't look like a link."), 400
        return jsonify(**got, clips=[clips.get(con, i) for i in got["added"]])


@app.post("/clips/<int:cid>/fetch")
def clips_fetch(cid: int):
    from . import clips
    with _clipcon() as con:
        return jsonify(clip=clips.refresh(con, cid) or abort(404))


@app.post("/clips/<int:cid>/tag")
def clips_tag(cid: int):
    from . import clips
    with _clipcon() as con:
        got = clips.auto_tag(con, cid, request.form.get("model"))
    if not got["clip"]:
        abort(404)
    return jsonify(clip=got["clip"], problem=got["problem"], cost=round(got["cost"], 5))


@app.post("/clips/<int:cid>/update")
def clips_update(cid: int):
    from . import clips
    tags = request.form.get("tags")
    try:
        tags = json.loads(tags) if tags is not None else None
    except json.JSONDecodeError:
        return jsonify(error="bad tags"), 400
    with _clipcon() as con:
        return jsonify(clip=clips.update(con, cid, note=request.form.get("note"), tags=tags) or abort(404))


@app.post("/clips/<int:cid>/delete")
def clips_delete(cid: int):
    from . import clips
    with _clipcon() as con:
        clips.delete(con, cid)
    return jsonify(ok=True)


@app.get("/clips.csv")
def clips_csv():
    import csv
    import io
    from . import clips
    out = io.StringIO()
    w = csv.writer(out)
    w.writerow(["added", "title", "url", "tags", "note", "kind", "relevance", "why it matters"])
    with dbmod_connect_ro() as con:
        for c in clips.listing(con):
            n = c["tag_note"]
            w.writerow([c["added_on"], c["title"] or "", c["url"], "; ".join(t["name"] for t in c["tags"]), c["note"] or "",
                        n.get("kind", ""), n.get("relevance", ""), n.get("why", "")])
    return Response(out.getvalue(), mimetype="text/csv", headers={"Content-Disposition": "attachment; filename=clipboard.csv"})


@app.route("/pdfof/<slug>")
def pdf_of(slug):
    """A paper's PDF by its id, so a link can open it at a page: /pdfof/<slug>#page=4."""
    with dbmod_connect_ro() as con:
        row = con.execute("SELECT pdf_file FROM papers WHERE slug = ?", (slug,)).fetchone()
    if not row or not row["pdf_file"] or not (PDF_DIR / row["pdf_file"]).is_file():
        abort(404)
    return send_from_directory(PDF_DIR, row["pdf_file"])


@app.route("/crosscheck")
def crosscheck_view():
    from . import crosscheck as xc
    con = db()
    rows = xc.summary(con)
    mode = request.args.get("mode", "")
    shown = [r for r in rows if r["mode"] == mode] if mode in xc.MODES else rows
    extractors = con.execute("SELECT extractor, count(*) n FROM papers WHERE extracted AND extractor IS NOT NULL "
                             "GROUP BY extractor ORDER BY n DESC").fetchall()
    checks = [r["counts"] for r in rows if r["mode"] == "check" and not r["stale"]]
    blinds = [r["counts"] for r in rows if r["mode"] == "blind" and not r["stale"]]
    totals = {"check_papers": len(checks), "facts": sum(c.get("facts", 0) for c in checks),
              **{k: sum(c.get(k, 0) for c in checks) for k in xc.STATUS_LABELS},
              "missed": sum(c.get("missed", 0) for c in checks), "not_observed": sum(c.get("not_observed", 0) for c in checks),
              "blind_papers": len(blinds),
              "agreement": round(sum(c.get("agreement", 0) for c in blinds) / len(blinds) * 100) if blinds else None}
    one = request.args.get("slug")
    one = con.execute("SELECT slug, title, extractor FROM papers WHERE slug = ?", (one,)).fetchone() if one else None
    return render_template("page.html", tab="crosscheck", rows=shown, all_rows=rows, mode=mode, modes=xc.MODES,
                           extractors=extractors, totals=totals, one=one, labels=xc.STATUS_LABELS, f={}, json=json,
                           xc_max_parallel=xc.MAX_PARALLEL, xc_contexts=xc.CONTEXTS)


@app.get("/crosscheck/models")
def crosscheck_models():
    from . import crosscheck as xc, localllm
    st = localllm.status()
    return jsonify(reachable=st["reachable"], cli=bool(localllm.lms_cli()),
                   local=localllm.models_on_disk() if st["reachable"] else [],
                   claude=[{"id": k, "name": v} for k, v in xc.CLAUDE_MODELS.items()])


@app.get("/crosscheck/pick")
def crosscheck_pick():
    """Papers extracted by one model that haven't had this kind of second opinion (or whose draft changed since)."""
    from . import crosscheck as xc
    con = db()
    mode = request.args.get("mode", "check")
    n = min(int(request.args.get("n") or 10) if (request.args.get("n") or "10").isdigit() else 10, 2000)
    done = {r["slug"] for r in xc.summary(con) if r["mode"] == mode and not r["stale"]}
    rows = con.execute("SELECT slug FROM papers WHERE extracted AND extractor = ? ORDER BY id",
                       (request.args.get("by", ""),)).fetchall()
    todo = [r["slug"] for r in rows if r["slug"] not in done and (DATA / "drafts" / f"{r['slug']}.json").exists()]
    return jsonify(slugs=todo[:n], left=len(todo))


@app.post("/crosscheck/estimate")
def crosscheck_estimate():
    from . import crosscheck as xc
    slugs = [s for s in request.form.getlist("slug") if re.fullmatch(r"[a-z0-9-]+", s)]
    return jsonify(xc.estimate(slugs, request.form.get("model", ""), request.form.get("mode", "check"),
                               request.form.get("judge") or None))


@app.route("/crosscheck/<slug>")
def crosscheck_paper(slug):
    from . import crosscheck as xc
    con = db()
    p = con.execute("SELECT * FROM papers WHERE slug = ?", (slug,)).fetchone()
    if not p:
        abort(404)
    d = xc.detail(slug)
    return render_template("page.html", tab="crosscheckpaper", p=p, d=d, labels=xc.STATUS_LABELS,
                           lists=("defect", "causes", "detections", "mitigations"), f={}, json=json)


@app.route("/candidates")
def candidates_view():
    from . import refs as refsmod
    con = db()
    show = request.args.get("show", "suggested")
    cands = refsmod.candidates(con)
    shown = [c for c in cands if show == "all" or c["rel"]["suggested"]]
    titles = {r["slug"]: r["title"] for r in con.execute("SELECT slug, title FROM papers")}
    pending = con.execute("SELECT count(*) FROM papers WHERE extracted = 0").fetchone()[0]
    return render_template("page.html", tab="candidates", cands=shown, n_all=len(cands),
                                  n_sugg=sum(c["rel"]["suggested"] for c in cands), show=show, titles=titles,
                                  pending=pending, f={}, json=json)


PILE_STATUS = {"suggested": ("info", "to check"), "downloaded": ("ok", "PDF downloaded"), "closed": ("mute", "no free copy"),
               "download_failed": ("warn", "download failed"), "added": ("ok", "in database"), "dismissed": ("mute", "dismissed")}
PILE_TABS = [("suggested", "To check"), ("downloaded", "Ready to add"), ("nofree", "No free copy"), ("added", "Added"),
             ("dismissed", "Dismissed"), ("all", "All")]
SEARCHES: dict[str, dict] = {}   # recent web searches, so ticked results can be added without searching again
QUICK_SEARCHES = ["wire arc additive manufacturing in-situ monitoring defect detection",
                  "WAAM porosity mechanism", "WAAM acoustic monitoring", "WAAM infrared thermal camera monitoring",
                  "WAAM melt pool vision deep learning", "GMAW arc voltage current signal defect detection",
                  "WAAM humping spatter instability", "WAAM ultrasonic non-destructive testing"]


@app.route("/pile")
def pile_view():
    from . import pile as pilemod
    con = db()
    status = request.args.get("status", "suggested")
    if status not in dict(PILE_TABS):
        status = "suggested"
    source = request.args.get("source") if request.args.get("source") in ("references", "web search") else None
    q = (request.args.get("q") or "").strip() or None
    focus = request.args.get("focus") == "1"
    rows = pilemod.listing(con, status, source, q, focus)
    counts = pilemod.counts(con)
    titles = {r["slug"]: r["title"] for r in con.execute("SELECT slug, title FROM papers")}
    pending = con.execute("SELECT count(*) FROM papers WHERE extracted = 0").fetchone()[0]
    n_refs = con.execute("SELECT count(*) FROM refs").fetchone()[0]
    from . import finders
    for r in rows[:600]:
        r["hand_links"] = finders.links(r)
    inbox = [(str(d).replace(str(DATA.parent) + "/", ""), own) for d, own in finders.inbox_dirs()]
    n_inbox = len(list(finders.INBOX.glob("*.pdf"))) if finders.INBOX.exists() else 0
    import os
    has_proxy = bool(os.environ.get("LIBRARY_PROXY"))
    return render_template("page.html", tab="pile", inbox=inbox, n_inbox=n_inbox, has_proxy=has_proxy, rows=rows[:600], n_rows=len(rows), counts=counts, status=status,
                                  src=source, q=q or "", focus=focus, pile_tabs=PILE_TABS, pile_status=PILE_STATUS,
                                  titles=titles, pending=pending, n_refs=n_refs, f={}, json=json)


@app.post("/pile/status")
def pile_status():
    from . import db as dbmod, pile as pilemod
    ids = [int(x) for x in request.form.getlist("pile") if x.isdigit()]
    status = request.form.get("status")
    if not ids or status not in ("dismissed", "suggested"):
        return jsonify(error="tick at least one paper"), 400
    return jsonify(changed=pilemod.set_status(dbmod.connect(), ids, status))


@app.route("/search")
def search_view():
    from . import pile as pilemod, refs as refsmod
    q = (request.args.get("q") or "").strip()
    form = {"q": q, "limit": request.args.get("limit", "25"), "from_year": request.args.get("from_year", ""),
            "oa": request.args.get("oa") == "1", "sort": request.args.get("sort", "relevance"),
            "hide": request.args.get("hide") == "1"}
    res, error, sid = None, None, None
    if q:
        try:
            limit = int(form["limit"]) if form["limit"].isdigit() else 25
            year = int(form["from_year"]) if form["from_year"].isdigit() else None
            res = pilemod.search_web(db(), q, limit=limit, from_year=year, oa_only=form["oa"],
                                     sort=form["sort"] if form["sort"] in pilemod.SORTS else "relevance",
                                     hide_known=form["hide"])
            sid = uuid.uuid4().hex[:10]
            SEARCHES[sid] = res
            for old in list(SEARCHES)[:-20]:  # keep the last 20
                SEARCHES.pop(old, None)
        except refsmod.BudgetExhausted as e:
            error = str(e)
        except Exception as e:
            error = f"Search failed: {e}"
    return render_template("page.html", tab="search", res=res, error=error, sid=sid, form=form,
                                  quick=QUICK_SEARCHES, sorts=list(pilemod.SORTS), f={}, json=json)


@app.post("/pile/add-search")
def pile_add_search():
    from . import db as dbmod, pile as pilemod
    res = SEARCHES.get(request.form.get("sid", ""))
    if not res:
        return jsonify(error="that search has expired; run it again"), 400
    idx = [int(x) for x in request.form.getlist("i") if x.isdigit() and int(x) < len(res["results"])]
    if not idx:
        return jsonify(error="tick at least one result"), 400
    added, skipped = pilemod.add_search_results(dbmod.connect(), [res["results"][i] for i in idx], res["query"])
    return jsonify(added=added, skipped=skipped)


def workflow_state(con, ranked: bool = False) -> dict:
    """Where each step of adding papers stands, for the Add papers page and the to-do count in the menu.
    ranked: papers to extract in priority order (priority.rank_papers), highest first, with "ranking" added;
    otherwise newest added first (the menu count doesn't need the order)."""
    from . import batches, ocr, pile as pilemod
    c = pilemod.counts(con)
    in_batch = batches.pending_slugs()
    waiting = [r["slug"] for r in con.execute("SELECT slug FROM papers WHERE extracted = 0 ORDER BY added_at DESC")]
    unreadable = [s for s in waiting if ocr.text_chars(s) < ocr.THIN_PAPER]
    to_extract = [s for s in waiting if s not in in_batch and s not in unreadable]
    ranking, unchecked = [], [r["id"] for r in con.execute("SELECT id FROM pile WHERE status = 'suggested'")]
    if ranked:
        from . import priority
        ranking = priority.rank_papers(con, to_extract)
        to_extract = [r["slug"] for r in ranking]
        unchecked = [r["id"] for r in priority.rank(con, pilemod.listing(con, "suggested"))]
    tri = {r["slug"]: (r["triage"], r["triage_note"]) for r in con.execute(
        "SELECT slug, triage, triage_note FROM papers WHERE extracted = 0")}
    skipped = [{"slug": s, "title": con.execute("SELECT title FROM papers WHERE slug = ?", (s,)).fetchone()[0],
                "note": json.loads(tri[s][1] or "{}")} for s in to_extract if tri.get(s, (None,))[0] == "no"]
    return {
        "not_triaged": [s for s in to_extract if not tri.get(s, (None,))[0]],
        "worth": [s for s in to_extract if tri.get(s, (None,))[0] in ("yes", "unsure")],
        "skipped": skipped,
        "unchecked": unchecked,
        "ready": [r["id"] for r in con.execute("SELECT id FROM pile WHERE status = 'downloaded'")],
        "nofree": c.get("nofree", 0), "added": c.get("added", 0), "dismissed": c.get("dismissed", 0),
        "on_pile": c.get("all", 0), "to_extract": to_extract, "unreadable": unreadable, "in_batch": len(in_batch),
        "open_batches": batches.open_batches(), "ranking": ranking,
        "local_limit": local_limit(to_extract),
    }


def local_limit(slugs: list[str]) -> list[dict]:
    """Papers still to extract that the local model ran out of output on (extract.mark_local_limit)."""
    from .extract import hit_local_limit
    out = []
    for s in slugs:
        if hit_local_limit(s):
            row = db().execute("SELECT title FROM papers WHERE slug = ?", (s,)).fetchone()
            out.append({"slug": s, "title": row[0] if row else s})
    return out


@app.route("/add")
def workflow_view():
    con = db()
    st = workflow_state(con, ranked=True)
    stats = con.execute("SELECT (SELECT count(*) FROM papers) papers, (SELECT count(*) FROM examples) examples, "
                        "(SELECT count(*) FROM examples WHERE status = 'verified') verified, "
                        "(SELECT count(*) FROM refs) refs").fetchone()
    return render_template("page.html", tab="workflow", st=st, stats=stats, f={}, json=json)


@app.route("/help")
def help_view():
    from . import glossary
    return render_template("page.html", tab="help", sections=glossary.SECTIONS, f={}, json=json)


@app.route("/byhand")
def byhand_view():
    """Every pile paper with no free copy, with links to get it and a drop zone for the PDFs you get."""
    from . import finders, pile as pilemod
    import os
    con = db()
    q = (request.args.get("q") or "").strip() or None
    focus = request.args.get("focus") == "1"
    cited2 = request.args.get("cited2") == "1"
    from . import priority
    order = request.args.get("order", "priority")
    order = order if order in ("priority", "cited") else "priority"
    rows = priority.rank(con, pilemod.listing(con, "nofree", None, q, focus, 2 if cited2 else 0))
    if order == "cited":       # the old order: most cited by your papers first
        rows.sort(key=lambda r: (-len(r["cited"]), -r["priority"]))
    sensor = request.args.get("sensor") or ""
    if sensor in priority.SENSORS:
        rows = [r for r in rows if sensor in r["sensors"]]
    n_priority = sum(1 for r in rows if r["priority"] >= priority.HIGH)
    for r in rows:
        r["hand_links"] = finders.links(r)
        # publisher page batch: papers with a usable DOI and no free copy (those go through the browser batch above)
        r["pub_ok"] = not (r["status"] == "download_failed" and r["urls"]) and finders.publisher_url(r["doi"]) is not None
    n_pub_unopened = sum(1 for r in rows if r["pub_ok"] and not r["publisher_opened_at"])
    browser = finders.browser_candidates(rows)
    n_unopened = sum(1 for r in browser if not r["opened_at"])
    important = finders.important_first(browser)
    imp_rank = {r["id"]: i for i, r in enumerate(important)}
    n_imp_unopened = sum(1 for r in important if not r["opened_at"])
    # downloads that got a web page before landing pages were read for their PDF link, or hit a network error
    retry = [r["id"] for r in rows if r["status"] == "download_failed" and
             ("probably a landing page or bot check" in (r["note"] or "") or "network error" in (r["note"] or ""))]
    downloads = str(Path.home() / "Downloads")
    downloads_on = any(not own and str(d) == downloads for d, own in finders.inbox_dirs())
    zotero_on = finders.zotero_dir() is not None
    try:
        zstatus = finders.zotero_status(con) if zotero_on else None
    except Exception as e:                       # Zotero's database unreadable right now: say so, don't break the page
        zstatus = {"error": f"{e.__class__.__name__}: {e}"}
    zstate = finders.zotero_states_by_doi(zstatus)
    from . import publisher
    keys = publisher.available()
    everything = {k: True for k in keys}
    api_rows = [r for r in rows if r["doi"]]
    api_ids = [r["id"] for r in api_rows if publisher.untried(r["doi"], r["api_tried"], keys)]
    api_cover = {k: sum(1 for r in api_rows if k in publisher.untried(r["doi"], r["api_tried"], everything)) for k in keys}
    api_tried = sum(1 for r in rows if r["api_at"])
    n_zotero_unsent = sum(1 for r in rows if r["doi"] and not r["zotero_at"])
    mine = [r for r in pilemod.listing(con, "all") if (r["note"] or "").startswith("your copy")]
    ready = [r["id"] for r in pilemod.listing(con, "downloaded")]
    unchecked = [r["id"] for r in priority.rank(con, pilemod.listing(con, "suggested", None, q, focus))]
    manual = con.execute("SELECT slug, title FROM papers WHERE added_via = 'manual' ORDER BY added_at DESC").fetchall()
    inbox = [(str(d).replace(str(DATA.parent) + "/", ""), own) for d, own in finders.inbox_dirs()]
    return render_template("page.html", tab="byhand", rows=rows, mine=mine, ready=ready, unchecked=unchecked,
                                  manual=manual, q=q or "", focus=focus, cited2=cited2, n_priority=n_priority,
                                  order=order, sensor=sensor, sensors=list(priority.SENSORS), high=priority.HIGH,
                                  browser=browser, n_unopened=n_unopened, imp_rank=imp_rank, n_imp_unopened=n_imp_unopened,
                                  imp_min=finders.IMPORTANT_MIN_PRIORITY, retry=retry, downloads_on=downloads_on,
                                  zotero_on=zotero_on, n_zotero_unsent=n_zotero_unsent, zstatus=zstatus,
                                  zstates=finders.ZOTERO_STATES, zstate=zstate, n_pub_unopened=n_pub_unopened,
                                  keys=keys, api_ids=api_ids, api_cover=api_cover, api_tried=api_tried,
                                  inbox=inbox,
                                  has_proxy=bool(os.environ.get("LIBRARY_PROXY")), titles={}, f={}, json=json)


@app.post("/byhand/open")
def byhand_open():
    """Open a batch of free copies as tabs in your own browser (sites that refuse the tool still serve browsers)."""
    from . import db as dbmod, finders
    ids = [int(x) for x in request.form.getlist("pile") if x.isdigit()][:50]
    if not ids:
        return jsonify(error="nothing to open"), 400
    opened = finders.open_in_browser(dbmod.connect(), ids)
    return jsonify(opened=[i for i, _ in opened])


@app.post("/byhand/publisher")
def byhand_publisher():
    """Open a batch of publisher pages as tabs in your own browser, for papers with no free copy."""
    from . import db as dbmod, finders
    ids = [int(x) for x in request.form.getlist("pile") if x.isdigit()][:30]
    if not ids:
        return jsonify(error="nothing to open"), 400
    opened = finders.open_publisher_pages(dbmod.connect(), ids)
    return jsonify(opened=[i for i, _ in opened])


@app.post("/byhand/zotero")
def byhand_zotero():
    """Note that these papers' DOIs were copied for Zotero, so the next batch starts after them."""
    from . import db as dbmod
    ids = [int(x) for x in request.form.getlist("pile") if x.isdigit()]
    if not ids:
        return jsonify(error="nothing to mark"), 400
    con = dbmod.connect()
    with con:
        con.execute(f"UPDATE pile SET zotero_at = datetime('now') WHERE id IN ({','.join('?' * len(ids))})", ids)
    return jsonify(marked=len(ids))


@app.get("/publisher/elsevier")
def publisher_elsevier():
    """Whether the Elsevier key can fetch full text from this network right now."""
    from . import publisher
    if not publisher.available()["elsevier"]:
        return jsonify(ok=False, message="no ELSEVIER_API_KEY in .env")
    ok, why = publisher.elsevier_access()
    return jsonify(ok=ok, message=why)


@app.post("/inbox/zotero")
def inbox_zotero():
    """Turn reading your Zotero library (a copy of its database, and its PDFs; read only) on or off."""
    from . import finders
    on = request.form.get("on") == "1"
    if on and not (finders.DEFAULT_ZOTERO / "zotero.sqlite").exists():
        return jsonify(error="Zotero's data folder wasn't found at ~/Zotero. Install Zotero and open it once "
                             "(or, if you moved its data folder, set ZOTERO_DIR in .env)."), 400
    finders.set_zotero_dir(str(finders.DEFAULT_ZOTERO) if on else None)
    return jsonify(on=on)


@app.post("/inbox/downloads")
def inbox_downloads():
    """Turn checking ~/Downloads (read only) on or off."""
    from . import finders
    on = request.form.get("on") == "1"
    if on and not (Path.home() / "Downloads").is_dir():
        return jsonify(error="there's no Downloads folder in your home folder"), 400
    finders.set_inbox_dir(str(Path.home() / "Downloads") if on else None)
    return jsonify(on=on)


@app.post("/pile/upload")
def pile_upload():
    """Your own copies. With a pile id: that item's PDF. Without: the files go to data/inbox and the
    inbox job matches them to the pile (or adds them as new papers)."""
    from . import db as dbmod, finders
    import tempfile
    from pathlib import Path
    files = [f for f in request.files.getlist("pdf") if f and f.filename]
    if not files:
        return jsonify(error="choose a PDF first"), 400
    pid = request.form.get("pile", "")
    if pid.isdigit():
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "upload.pdf"
            files[0].save(path)
            try:
                stored = finders.attach(dbmod.connect(), int(pid), path, f"uploaded: {files[0].filename[:80]}", move=True)
            except ValueError as e:
                return jsonify(error=str(e)), 400
        return jsonify(stored=stored)
    finders.INBOX.mkdir(parents=True, exist_ok=True)
    saved = []
    for f in files:
        name = re.sub(r"[^\w.\- ()]+", "_", Path(f.filename).name)[:150] or "upload.pdf"
        if not name.lower().endswith(".pdf"):
            continue
        dest = finders.INBOX / name
        f.save(dest)
        if not finders.is_pdf(dest):
            dest.unlink()
            continue
        saved.append(name)
    if not saved:
        return jsonify(error="none of those files is a PDF"), 400
    return jsonify(saved=saved)


@app.route("/pilepdf/<path:name>")
def pilepdf(name):
    target = (DATA / name).resolve()
    ok = any(base in target.parents for base in ((DATA / "pile").resolve(), (DATA / "refs").resolve()))
    if not ok or not target.is_file():
        abort(404)
    return send_from_directory(target.parent, target.name)


@app.route("/refpdf/<path:name>")
def refpdf(name):
    base = (DATA / "refs").resolve()
    target = (DATA / name).resolve()
    if base not in target.parents or not target.is_file():
        abort(404)
    return send_from_directory(target.parent, target.name)


# ------------------------------------------------------------------ citation graph

def _words(s):
    return {w for w in re.findall(r"[a-z0-9]+", (s or "").lower()) if len(w) > 3}


def graph_data(con, min_shared: int = 2) -> dict:
    """Nodes: the papers, plus works cited by at least `min_shared` of them.
    Links: paper -> paper when one cites the other (matched by DOI or title), paper -> shared work."""
    papers = con.execute("SELECT p.*, (SELECT count(*) FROM examples e WHERE e.paper_id = p.id) n_ex, "
                         "(SELECT count(*) FROM refs r WHERE r.paper_id = p.id) n_refs FROM papers p").fetchall()
    by_id = {p["id"]: p for p in papers}
    by_doi = {p["doi"].lower(): p for p in papers if p["doi"]}
    title_words = {p["id"]: _words(p["title"]) for p in papers}
    refs = con.execute("SELECT * FROM refs").fetchall()

    cites, groups = set(), defaultdict(lambda: {"citers": set(), "title": None, "doi": None, "year": None})
    for r in refs:
        target = by_doi.get((r["doi"] or "").lower())
        if not target:  # match by title: nearly all of a paper's title words appear in the reference
            rw = _words(r["text"])
            for pid, tw in title_words.items():
                if tw and len(tw & rw) / len(tw) >= 0.85:
                    target = by_id[pid]
                    break
        if target and target["id"] != r["paper_id"]:
            cites.add((r["paper_id"], target["id"]))
            continue
        key = (r["doi"] or "").lower() or " ".join(sorted(_words(r["title"])))
        if not key:
            continue
        g = groups[key]
        g["citers"].add(r["paper_id"])
        g["title"] = g["title"] or r["title"] or r["text"][:120]
        g["doi"] = g["doi"] or r["doi"]
        g["year"] = g["year"] or r["year"]

    nodes = [{"id": f"p{p['id']}", "kind": "paper", "label": p["title"], "year": p["year"], "slug": p["slug"],
              "examples": p["n_ex"], "refs": p["n_refs"], "added": p["added_via"], "extracted": p["extracted"]}
             for p in papers]
    links = [{"source": f"p{a}", "target": f"p{b}", "kind": "cites"} for a, b in sorted(cites)]
    shared = 0
    for i, (key, g) in enumerate(sorted(groups.items(), key=lambda kv: -len(kv[1]["citers"]))):
        if len(g["citers"]) < min_shared:
            continue
        shared += 1
        nid = f"w{i}"
        nodes.append({"id": nid, "kind": "work", "label": g["title"], "year": g["year"], "doi": g["doi"],
                      "cited_by": len(g["citers"])})
        links += [{"source": f"p{pid}", "target": nid, "kind": "shared"} for pid in sorted(g["citers"])]
    return {"nodes": nodes, "links": links,
            "stats": {"papers": len(papers), "citations_between_papers": len(cites), "shared_works": shared,
                      "references": len(refs)}}


@app.route("/graph")
def graph():
    return render_template("page.html", tab="graph", f={}, min_shared=request.args.get("min", "2"))


@app.route("/graph.json")
def graph_json():
    try:
        m = max(2, int(request.args.get("min", 2)))
    except ValueError:
        m = 2
    return jsonify(graph_data(db(), m))


# ------------------------------------------------------------------ background jobs
# The GUI can start reference lookups and downloads. They run one at a time in a worker thread
# (so there's never more than one writer), and the page polls /jobs/<id> for progress.

JOBS: dict[str, dict] = {}
# Jobs of different kinds run at the same time (each has its own database connection; SQLite lets writers take
# turns, and every job saves one item at a time). Two jobs of the same kind take turns: two extractions would
# fight over LM Studio or the API rate limit, two lookups over the same references.
JOB_GROUPS = {"find": "references", "download": "references", "add": "references",
              "scan": "suggestions", "pile_fetch": "suggestions", "pile_add": "suggestions", "inbox": "suggestions", "tidy": "suggestions", "pile_api": "apis", "zotero_sync": "suggestions", "equipment": "equipment", "vision": "vision", "audio": "audio", "accuracy": "accuracy", "issues": "vision", "datasets": "datasets", "relevance": "relevance", "causelinks": "causes", "causegroups": "causes", "causalpass": "causes", "causalcheck": "causes", "consequences": "causes", "adjacent": "adjacent", "adjacent_run": "adjacent", "adjacent_fetch": "adjacent", "adjgraph": "adjgraph", "backup": "backup", "authors": "authors", "triage": "triage",
              "extract": "extraction", "crosscheck": "extraction", "batch_collect": "extraction", "ocr": "extraction",
              "similar_embed": "similar"}
GROUP_LOCKS = {g: threading.Lock() for g in set(JOB_GROUPS.values())}
JOB_LOCK = threading.Lock()      # for any action without a group
JOB_DIR = DATA / "jobs"          # every job's record and full log, kept after restarts (the Jobs tab)
JOB_LOG_MAX = 20000


def _save_job(job):
    try:
        JOB_DIR.mkdir(parents=True, exist_ok=True)
        tmp = JOB_DIR / f"{job['id']}.json.tmp"
        tmp.write_text(json.dumps({k: job.get(k) for k in ("id", "action", "label", "backend", "status", "current",
                                                          "started", "finished", "n", "log", "stop")}))
        tmp.replace(JOB_DIR / f"{job['id']}.json")
    except OSError:
        pass


def _job_history(limit: int = 40) -> list[dict]:
    """Finished jobs, newest first: those from this run (in memory) and earlier ones (from data/jobs)."""
    seen, out = set(), []
    for job in sorted(JOBS.values(), key=lambda j: j["started"], reverse=True):
        seen.add(job["id"]); out.append(job)
    if JOB_DIR.exists():
        for f in sorted(JOB_DIR.glob("*.json"), key=lambda f: f.stat().st_mtime, reverse=True)[: limit * 2]:
            try:
                j = json.loads(f.read_text())
            except (OSError, json.JSONDecodeError):
                continue
            if j["id"] not in seen:
                if j.get("status") in ("queued", "running"):   # the explorer was restarted while it ran
                    j["status"] = "interrupted"
                seen.add(j["id"]); out.append(j)
    return sorted(out, key=lambda j: j.get("started") or 0, reverse=True)[:limit]
JOB_ACTIONS = {"find": "Find references online", "download": "Download free PDFs", "add": "Add references as papers",
               "extract": "Extract defect details with Claude", "batch_collect": "Collect batch results", "scan": "Check every reference for WAAM topics",
               "pile_fetch": "Find and download free PDFs", "pile_add": "Add to the database",
               "inbox": "Match PDFs in the inbox", "ocr": "Read scanned pages (OCR)",
               "tidy": "Tidy the list: merge duplicates", "pile_api": "Get PDFs through publisher APIs",
               "zotero_sync": "Bring the database up to date with Zotero", "equipment": "Read papers for equipment",
               "vision": "Read in-situ vision papers for their cameras",
               "audio": "Read acoustic papers for their microphones and sensors",
               "accuracy": "Read papers for the accuracy of their detection methods",
               "issues": "Group the reported camera and microphone issues into categories",
               "datasets": "Read machine-learning papers for their training data",
               "relevance": "Sort papers: which are WAAM defect papers",
               "causelinks": "Break causes into cause-and-effect links",
               "causegroups": "Group cause names by meaning (rebuild the cause web's groups)",
               "causalpass": "Read papers for the cause-and-effect relations they state",
               "causalcheck": "Check the cause-and-effect relations against the papers' text",
               "consequences": "Read papers for what their defects result in",
               "adjacent": "Look up an adjacent field on the web",
               "adjacent_run": "Run saved adjacent-field searches",
               "adjacent_fetch": "Download free copies of adjacent-field items",
               "adjgraph": "Group the adjacent-field methods and defects by meaning (rebuild the graph's groups)",
               "backup": "Back up the database and papers", "authors": "Look up authors and universities",
               "triage": "Quick check: which papers are worth extracting",
               "crosscheck": "Second opinion: another model checks extractions",
               "similar_embed": "Embed papers' passages for finding similar passages"}


def _wait_for_local(job, log):
    """Jobs that switch the model loaded in LM Studio (second opinions, the research agent on a local model) wait
    for other local-model jobs to finish."""
    said = False
    while not job.get("stop"):
        busy = [o for o in JOBS.values() if o is not job and o["status"] == "running" and o.get("backend") == "lmstudio"]
        if not busy:
            return
        if not said:
            log(f"Waiting for “{busy[0]['label']}” to finish: this job may switch the model loaded in LM Studio")
            said = True
        time.sleep(10)


def _run_job(job):
    from . import db as dbmod, refs
    from .vocab import Vocab

    def log(msg):
        job["log"].append(msg)
        if len(job["log"]) > JOB_LOG_MAX:
            job["log"] = job["log"][-JOB_LOG_MAX:]
        if len(job["log"]) % 25 == 0:
            _save_job(job)                     # so a crash still leaves most of the log

    with GROUP_LOCKS.get(JOB_GROUPS.get(job["action"]), JOB_LOCK):
        job["status"] = "running"
        job["running_since"] = time.time()
        _save_job(job)
        try:
            con = dbmod.connect()
            dbmod.init(con, Vocab.load())
            if job["action"] == "extract":
                from . import extract
                if job.get("backend") == "claude-batch":
                    from . import batches
                    batches.submit(con, job["slugs"], Vocab.load(), log=log)
                else:
                    extract.extract_many(con, job["slugs"], Vocab.load(), log=log, backend=job.get("backend", "claude"),
                                         progress=lambda d, n: job.__setitem__("current", f"{d} of {n} papers done"),
                                         should_stop=lambda: job.get("stop"))
                job["slugs"] = []
            if job["action"] == "crosscheck":
                from . import crosscheck
                prm = job["params"]
                crosscheck.run(con, job["slugs"], Vocab.load(), prm["mode"], prm["model"], judge=prm.get("judge") or None,
                               log=log, progress=lambda d, n: job.__setitem__("current", f"{d} of {n} steps done"),
                               should_stop=lambda: job.get("stop"), wait_for_others=lambda lg: _wait_for_local(job, lg),
                               parallel=prm.get("parallel") or 1, context=prm.get("context") or None)
                job["slugs"] = []
            if job["action"] == "equipment":
                from . import equipment
                if job.get("backend") == "claude-batch":
                    equipment.submit_batch(con, job["slugs"], Vocab.load(), log=log)
                else:
                    equipment.extract_many(con, job["slugs"], Vocab.load(), log=log, backend=job.get("backend", "claude"),
                                           progress=lambda d, n: job.__setitem__("current", f"{d} of {n} papers read"),
                                           should_stop=lambda: job.get("stop"))
                job["slugs"] = []
            if job["action"] == "vision":
                from . import vision
                vision.extract_many(con, job["slugs"], Vocab.load(), log=log, backend=job.get("backend", "claude"),
                                    model_id=job.get("model"),
                                    progress=lambda d, n: job.__setitem__("current", f"{d} of {n} papers read"),
                                    should_stop=lambda: job.get("stop"))
                job["slugs"] = []
            if job["action"] == "audio":
                from . import audio
                audio.extract_many(con, job["slugs"], Vocab.load(), log=log, backend=job.get("backend", "claude"),
                                   model_id=job.get("model"),
                                   progress=lambda d, n: job.__setitem__("current", f"{d} of {n} papers read"),
                                   should_stop=lambda: job.get("stop"))
                job["slugs"] = []
            if job["action"] == "datasets":
                from . import datasets
                datasets.extract_many(con, job["slugs"], Vocab.load(), log=log, backend=job.get("backend", "claude"),
                                      model_id=job.get("model"),
                                      progress=lambda d, n: job.__setitem__("current", f"{d} of {n} papers read"),
                                      should_stop=lambda: job.get("stop"))
                job["slugs"] = []
            if job["action"] == "causelinks":
                from . import causes
                st = causes.run(con, log=log, model_id=job.get("model"), backend=job.get("backend", "claude"),
                                progress=lambda d, n: job.__setitem__("current", f"{d} of {n} causes split"),
                                should_stop=lambda: job.get("stop"))
                from . import causegraph
                if (st["done"] or st["reused"]) and causegraph.VENV_PYTHON.exists():
                    job["current"] = "grouping cause names"
                    causegraph.build(con, log=log)            # new names join the groups straight away
            if job["action"] == "causalpass":
                from . import causal, causegraph
                st = causal.extract_many(con, job["slugs"], Vocab.load(), log=log, backend=job.get("backend", "claude"),
                                         model_id=job.get("model"),
                                         progress=lambda d, n: job.__setitem__("current", f"{d} of {n} papers read"),
                                         should_stop=lambda: job.get("stop"))
                job["slugs"] = []
                if st["done"] and causegraph.VENV_PYTHON.exists():
                    job["current"] = "grouping cause names"
                    causegraph.build(con, log=log)            # the new names join the groups and get names
            if job["action"] == "adjacent_run":
                from . import adjacent
                p = job.get("params") or {}
                if job.get("backend") == "lmstudio":
                    _wait_for_local(job, log)
                prog = lambda d, n: job.__setitem__("current", f"{d} of {n} searches run")
                if p.get("explore"):
                    adjacent.explore(con, budget=p.get("budget"), log=log, should_stop=lambda: job.get("stop"), progress=prog)
                else:
                    adjacent.run_searches(con, ids=p.get("ids") or None, budget=p.get("budget"), log=log,
                                          should_stop=lambda: job.get("stop"), progress=prog)
                _adjacent_copies(con, job, log)
                _adjacent_regroup(con, job, log)
            if job["action"] == "adjacent_fetch":
                from . import adjacent_fetch
                p = job.get("params") or {}
                ids = p.get("ids") or adjacent_fetch.pending(con, retry=bool(p.get("retry")))
                adjacent_fetch.fetch(con, ids, log=log, should_stop=lambda: job.get("stop"),
                                     progress=lambda d, n: job.__setitem__("current", f"{d} of {n} items looked for"))
            if job["action"] == "adjacent":
                from . import adjacent
                p = job.get("params") or {}
                from . import adjlocal
                model = p.get("model") or adjacent.DEFAULT_MODEL
                if job.get("backend") == "lmstudio":
                    _wait_for_local(job, log)
                job["current"] = "searching the web"
                with adjlocal.holding(model, log):
                    adjacent.lookup(con, p.get("topic", ""), p.get("field", "Other"), p.get("kind", "any"),
                                    p.get("n", 8), model, log=log)
                _adjacent_copies(con, job, log)
                _adjacent_regroup(con, job, log)
            if job["action"] == "consequences":
                from . import consequences
                consequences.extract_many(con, job["slugs"], Vocab.load(), log=log, backend=job.get("backend", "claude"),
                                          model_id=job.get("model"),
                                          progress=lambda d, n: job.__setitem__("current", f"{d} of {n} papers read"),
                                          should_stop=lambda: job.get("stop"))
                job["slugs"] = []
            if job["action"] == "causalcheck":
                from . import causal_support
                causal_support.run(con, log=log, progress=lambda d, n: job.__setitem__("current", f"{d} of {n} relations checked"),
                                   should_stop=lambda: job.get("stop"))
            if job["action"] == "similar_embed":
                from . import similar
                similar.embed_papers(job["slugs"], log=log, should_stop=lambda: job.get("stop"),
                                     progress=lambda d, n: job.__setitem__("current", f"{d} of {n} papers embedded"))
                job["slugs"] = []
            if job["action"] == "adjgraph":
                from . import adjgraph
                job["current"] = "grouping method and defect names"
                adjgraph.build(con, log=log)
            if job["action"] == "causegroups":
                from . import causegraph
                job["current"] = "grouping cause names"
                causegraph.build(con, log=log)
            if job["action"] == "relevance":
                from . import relevance
                relevance.extract_many(con, job["slugs"], log=log, backend=job.get("backend", "claude"),
                                       model_id=job.get("model"),
                                       progress=lambda d, n: job.__setitem__("current", f"{d} of {n} papers sorted"),
                                       should_stop=lambda: job.get("stop"))
                job["slugs"] = []
            if job["action"] == "issues":
                from . import issues
                job["current"] = "grouping issues"
                issues.group(con, log=log)
            if job["action"] == "accuracy":
                from . import accuracy
                accuracy.extract_many(con, job["slugs"], Vocab.load(), log=log, backend=job.get("backend", "claude"),
                                      model_id=job.get("model"),
                                      progress=lambda d, n: job.__setitem__("current", f"{d} of {n} papers read"),
                                      should_stop=lambda: job.get("stop"))
                job["slugs"] = []
            if job["action"] == "triage":
                from . import triage
                triage.run(con, job["slugs"], Vocab.load(), log=log, backend=job.get("backend", "claude"),
                           progress=lambda d, n: job.__setitem__("current", f"{d} of {n} papers checked"),
                           should_stop=lambda: job.get("stop"))
                job["slugs"] = []
            if job["action"] == "authors":
                from . import authors
                authors.lookup(con, authors.to_do(con), log=log,
                               progress=lambda d, n: job.__setitem__("current", f"{d} of {n} papers looked up"),
                               should_stop=lambda: job.get("stop"))
                job["slugs"] = []
            if job["action"] == "backup":
                from . import backup, finders
                b = job["backup"]
                finders.set_env("BACKUP_DIR", b["dest"])      # remembered for next time
                backup.run(con, b["dest"], set(b["sections"]), as_zip=b["zip"], log=log,
                           progress=lambda d, n: job.__setitem__("current", f"{d / 1e9:.2f} of {n / 1e9:.2f} GB copied"),
                           should_stop=lambda: job.get("stop"))
                job["slugs"] = []
            if job["action"] == "ocr":
                from . import ocr
                for i, slug in enumerate(job["slugs"], start=1):
                    job["current"] = f"{i}/{len(job['slugs'])}: {slug}"
                    ocr.reread_paper(con, slug, log=log)
                job["slugs"] = []
            if job["action"] == "batch_collect":
                from . import batches
                job["current"] = "saving and checking replies"
                batches.collect(con, Vocab.load(), log=log)
            if job["action"] in ("scan", "pile_fetch", "pile_add", "inbox", "tidy", "pile_api", "zotero_sync"):
                from . import pile as pilemod
                if job["action"] == "zotero_sync":
                    from . import finders
                    job["current"] = "reading Zotero"
                    finders.sync_zotero(con, log=log)
                elif job["action"] == "pile_api":
                    from . import publisher
                    publisher.fetch(con, job["pile"], log=log,
                                    progress=lambda d, n: job.__setitem__("current", f"{d} of {n} tried"),
                                    should_stop=lambda: job.get("stop"))
                elif job["action"] == "tidy":
                    job["current"] = "looking for duplicates"
                elif job["action"] == "inbox":
                    from . import finders
                    job["current"] = "reading first pages"
                    finders.match_inbox(con, log=log)
                elif job["action"] == "scan":
                    job["current"] = "checking titles"
                    pilemod.scan_references(con, log=log)
                elif job["action"] == "pile_fetch":
                    pilemod.fetch(con, job["pile"], log=log,
                                  progress=lambda d, n: job.__setitem__("current", f"{d} of {n} checked"),
                                  should_stop=lambda: job.get("stop"))
                else:
                    pilemod.add_papers(con, job["pile"], log=log)
                # after any change to the list: merge duplicates, and take off papers already in the database
                job["current"] = "tidying the list"
                pilemod.tidy(con, log=log)
                job["slugs"] = []
            if job["action"] == "add":
                for i, ref_id in enumerate(job["refs"], start=1):
                    job["current"] = f"{i}/{len(job['refs'])}"
                    refs.add_as_paper(con, ref_id, log=log)
                job["slugs"] = []
            for i, slug in enumerate(job["slugs"], start=1):
                job["current"] = f"{i}/{len(job['slugs'])}: {slug}"
                has = con.execute("SELECT count(*) FROM refs r JOIN papers p ON p.id = r.paper_id WHERE p.slug = ?",
                                  (slug,)).fetchone()[0]
                if not has and job["action"] != "extract":
                    for s, n, d in refs.extract(con, slug):
                        log(f"{s[:40]}: parsed {n} references ({d} with a printed DOI)")
                if job["action"] == "download":
                    refs.download(con, slug, log=log)
            if job["action"] == "find" and job["slugs"]:
                # all the papers' references in one go, several at a time
                refs.resolve(con, slugs=job["slugs"], log=log,
                             progress=lambda d, n: job.__setitem__("current", f"{d:,} of {n:,} references looked up"),
                             should_stop=lambda: job.get("stop"))
            job["status"] = "done"
        except Exception as e:  # show the error in the GUI rather than dying silently
            job["status"] = "error"
            log(f"ERROR: {e!r}")
        if job.get("stop") and job["status"] == "done":
            job["status"] = "stopped"
        job["finished"] = time.time()
        _save_job(job)


@app.post("/jobs")
def start_job():
    action = request.form.get("action")
    slugs = [s for s in request.form.getlist("slug") if re.fullmatch(r"[a-z0-9-]+", s)]
    ref_ids = [int(x) for x in request.form.getlist("ref") if x.isdigit()]
    pile_ids = [int(x) for x in request.form.getlist("pile") if x.isdigit()]
    needs = {"add": ref_ids, "pile_fetch": pile_ids, "pile_add": pile_ids, "pile_api": pile_ids, "zotero_sync": [True], "issues": [True], "causelinks": [True], "causegroups": [True], "causalcheck": [True], "adjacent": [True], "adjacent_run": [True], "adjacent_fetch": [True], "adjgraph": [True], "backup": [True], "authors": [True], "scan": [True], "inbox": [True],
             "batch_collect": [True], "tidy": [True], "similar_embed": [True]}.get(action, slugs)
    if action not in JOB_ACTIONS or not needs:
        return jsonify(error="choose at least one " + ("reference" if action == "add" else "paper")), 400
    backend = request.form.get("backend", "claude")
    if backend not in ("claude", "lmstudio", "claude-batch"):
        return jsonify(error="unknown backend"), 400
    if action == "triage":
        label = {"claude": "Quick check with Claude Haiku", "lmstudio": "Quick check with the local LLM"}.get(backend)
    elif action == "vision":
        if backend == "claude-batch":
            return jsonify(error="the camera pass doesn't use the Batch API"), 400
        from . import vision
        label = ("Read papers for their cameras (" + vision.MODELS.get(request.form.get("model"), vision.model()) + ")"
                 if backend == "claude" else "Read papers for their cameras (local LLM)")
    elif action == "audio":
        if backend == "claude-batch":
            return jsonify(error="the microphone pass doesn't use the Batch API"), 400
        from . import vision
        label = ("Read papers for their microphones (" + vision.MODELS.get(request.form.get("model"), vision.model()) + ")"
                 if backend == "claude" else "Read papers for their microphones (local LLM)")
    elif action == "accuracy":
        if backend == "claude-batch":
            return jsonify(error="the accuracy pass doesn't use the Batch API"), 400
        from . import vision
        label = ("Read papers for the accuracy of their methods (" + vision.MODELS.get(request.form.get("model"), vision.model()) + ")"
                 if backend == "claude" else "Read papers for the accuracy of their methods (local LLM)")
    elif action == "datasets":
        if backend == "claude-batch":
            return jsonify(error="the dataset pass doesn't use the Batch API"), 400
        from . import vision
        label = ("Read papers for their training data (" + vision.MODELS.get(request.form.get("model"), vision.model()) + ")"
                 if backend == "claude" else "Read papers for their training data (local LLM)")
    elif action == "adjacent_fetch":
        n_ids = len([x for x in request.form.getlist("item") if x.isdigit()])
        label = (f"Download free copies of {n_ids} adjacent-field item(s)" if n_ids else
                 "Try again for adjacent-field items with no copy" if request.form.get("retry") == "1" else
                 "Download free copies of new adjacent-field items")
    elif action == "adjacent_run":
        n_ids = len([x for x in request.form.getlist("search") if x.isdigit()])
        label = ("Research agent: exploring new topics" if request.form.get("explore") == "1" else
                 f"Run {n_ids} saved adjacent-field search(es)" if n_ids else "Run the due adjacent-field searches")
        from . import adjacent, adjlocal
        if adjlocal.is_local(adjacent.load_settings()["model"]):
            backend = "lmstudio"
            label += f" ({adjlocal.label(adjacent.load_settings()['model'])})"
    elif action == "adjacent":
        from . import adjacent
        topic = (request.form.get("topic") or "").strip()
        if not topic:
            return jsonify(error="type a topic to look up"), 400
        label = f"Adjacent fields: “{topic[:60]}” in {request.form.get('field') or 'Other'}"
        from . import adjlocal
        if adjlocal.is_local(request.form.get("model")):
            backend = "lmstudio"
            label += f" ({adjlocal.label(request.form['model'])})"
    elif action == "relevance":
        if backend == "claude-batch":
            return jsonify(error="the relevance pass doesn't use the Batch API"), 400
        from . import vision
        label = ("Sort papers by relevance (" + vision.MODELS.get(request.form.get("model"), vision.model()) + ")"
                 if backend == "claude" else "Sort papers by relevance (local LLM)")
    elif action == "equipment":
        label = {"claude": "Read papers for equipment (Claude)", "lmstudio": "Read papers for equipment (local LLM)",
                 "claude-batch": "Submit an equipment batch to the Claude Batch API"}[backend]
    elif action == "crosscheck":
        from . import crosscheck
        mode, model, judge = (request.form.get("mode"), (request.form.get("model") or "").strip(),
                              (request.form.get("judge") or "").strip() if request.form.get("mode") == "blind" else "")
        if mode not in (*crosscheck.MODES, "judge") or not model:
            return jsonify(error="choose how to check and which model checks"), 400
        if judge and judge == model:
            return jsonify(error="the judge should be a different model from the second reader"), 400
        backend = "claude" if crosscheck.is_claude(model) and (not judge or crosscheck.is_claude(judge)) else "lmstudio"
        label = (f"Second opinion: {model} judges the blind answers again" if mode == "judge" else
                 f"Second opinion by {model}: " + ("checks the first answer" if mode == "check" else "extracts blind, then compares")
                 + (f"; judged by {judge}" if judge else ""))
        n_at_once = request.form.get("parallel") or "1"
        if not n_at_once.isdigit() or not 1 <= int(n_at_once) <= crosscheck.MAX_PARALLEL:
            return jsonify(error=f"papers at once should be 1 to {crosscheck.MAX_PARALLEL}"), 400
        ctx = request.form.get("context") or ""
        if ctx and (not ctx.isdigit() or int(ctx) not in crosscheck.CONTEXTS):
            return jsonify(error="unknown context length"), 400
        if int(n_at_once) > 1 and len(slugs or []) > 1:
            label += f" ({min(int(n_at_once), len(slugs))} at a time)"
    else:
        label = None
    label = label or (JOB_ACTIONS[action] if action != "extract" else {
        "claude": "Extract defect details with Claude", "lmstudio": "Extract defect details with a local LLM",
        "claude-batch": "Submit to the Claude Batch API"}[backend])
    job = {"id": uuid.uuid4().hex[:8], "action": action, "label": label, "backend": backend, "slugs": slugs, "refs": ref_ids, "pile": pile_ids,
           "n": len(slugs or ref_ids or pile_ids),
           "status": "queued", "log": [], "current": "", "started": time.time(), "finished": None,
           "model": request.form.get("model") or None,
           "params": {"topic": (request.form.get("topic") or "").strip()[:300], "field": request.form.get("field"),
                      "kind": request.form.get("kind") or "any", "n": int(request.form.get("count") or 8)
                      if (request.form.get("count") or "8").isdigit() else 8, "model": request.form.get("model")}
           if action == "adjacent" else
           {"ids": [int(x) for x in request.form.getlist("search") if x.isdigit()], "budget": None,
            "explore": request.form.get("explore") == "1"}
           if action == "adjacent_run" else
           {"ids": [int(x) for x in request.form.getlist("item") if x.isdigit()], "retry": request.form.get("retry") == "1"}
           if action == "adjacent_fetch" else None}
    if action == "crosscheck":
        job["params"] = {"mode": request.form.get("mode"), "model": request.form.get("model").strip(),
                         "judge": (request.form.get("judge") or "").strip() if request.form.get("mode") == "blind" else "",
                         "parallel": int(request.form.get("parallel") or 1),
                         "context": int(request.form.get("context") or 0) or None}
    if action == "similar_embed":
        from . import similar
        n = request.form.get("count") or ""
        if not slugs and not (n.isdigit() and int(n) > 0):
            return jsonify(error="say how many papers to embed"), 400
        with dbmod_connect_ro() as con:
            icon = similar.connect()
            picked = similar.to_embed(con, icon, n=None if slugs else int(n), slugs=slugs or None)
            icon.close()
        if not picked:
            return jsonify(error="those papers are already embedded" if slugs else
                           "every paper with text is already embedded"), 400
        job.update(slugs=picked, n=len(picked), label=f"Embed {len(picked)} paper{'' if len(picked) == 1 else 's'} "
                                                       f"for similar passages ({similar.MODEL.split('/')[-1]})")
    if action == "backup":
        dest = (request.form.get("dest") or "").strip()
        if not dest:
            return jsonify(error="choose where to save the backup first"), 400
        job["backup"] = {"dest": dest, "sections": request.form.getlist("section"), "zip": request.form.get("zip") == "1"}
    JOBS[job["id"]] = job
    _save_job(job)
    threading.Thread(target=_run_job, args=(job,), daemon=True).start()
    return jsonify(id=job["id"])


def start_internal_job(action: str, label: str, params: dict | None = None, backend: str = "claude") -> dict:
    """Start a job from the explorer itself (no request), the same way the pages do, so it shows on the Jobs tab."""
    job = {"id": uuid.uuid4().hex[:8], "action": action, "label": label, "backend": backend, "slugs": [], "refs": [],
           "pile": [], "n": 0, "status": "queued", "log": [], "current": "", "started": time.time(), "finished": None,
           "model": None, "params": params}
    JOBS[job["id"]] = job
    _save_job(job)
    threading.Thread(target=_run_job, args=(job,), daemon=True).start()
    return job


def _adjacent_regroup(con, job: dict, log) -> None:
    """After a lookup or a run of searches: put the new method and defect names into the graph's groups (local and
    quick; naming the new groups with Claude Haiku costs a fraction of a cent)."""
    from . import adjgraph
    try:
        if adjgraph.load("method") and adjgraph.stale(con):
            job["current"] = "regrouping the graph"
            adjgraph.build(con, log=log)
    except Exception as e:                       # the graph can wait; the items are saved
        log(f"Regrouping the graph failed ({e!r}); use Rebuild groups on the graph.")


def _adjacent_copies(con, job: dict, log) -> None:
    """After a lookup or a run of searches: download free copies of the new items, if that's switched on."""
    from . import adjacent, adjacent_fetch
    if not adjacent.load_settings().get("download") or job.get("stop"):
        return
    ids = adjacent_fetch.pending(con)
    if ids:
        job["current"] = "downloading free copies"
        adjacent_fetch.fetch(con, ids, log=log, should_stop=lambda: job.get("stop"),
                             progress=lambda d, n: job.__setitem__("current", f"{d} of {n} items looked for"))


def _adjacent_tick() -> str | None:
    """One check of the automatic runner: start a run of the due saved searches if automatic searching is on, none
    is running, and today's spending is under the daily limit. Returns the job id it started, if any."""
    from . import adjacent, db as dbmod
    st = adjacent.load_settings()
    if not st["auto"]:
        return None
    if any(j["action"] in ("adjacent", "adjacent_run") and j["status"] in ("queued", "running") for j in JOBS.values()):
        return None
    from . import adjlocal
    backend = "lmstudio" if adjlocal.is_local(st["model"]) else "claude"
    if backend == "lmstudio" and any(j.get("backend") == "lmstudio" and j["status"] in ("queued", "running")
                                     for j in JOBS.values()):
        return None                                # another job is using LM Studio: try again next time
    con = dbmod.connect()
    try:
        left = st["daily_budget"] - adjacent.spent_today(con)
        if left <= 0:
            return None
        due = adjacent.due_searches(con)
    finally:
        con.close()
    if due:
        return start_internal_job("adjacent_run", "Automatic run of the due adjacent-field searches",
                                  {"ids": None, "budget": st["daily_budget"]}, backend)["id"]
    if st.get("explore"):                          # nothing due: explore new topics that follow the direction
        return start_internal_job("adjacent_run", "Research agent: exploring new topics",
                                  {"explore": True, "budget": st["daily_budget"]}, backend)["id"]
    return None


def start_adjacent_scheduler(every_s: int = 1800, first_s: int = 120) -> None:
    """While the explorer runs: check for due saved searches two minutes after starting, then every half hour."""
    def loop():
        time.sleep(first_s)
        while True:
            try:
                _adjacent_tick()
            except Exception as e:                 # never let the checker die quietly
                print(f"adjacent scheduler: {e!r}")
            time.sleep(every_s)
    threading.Thread(target=loop, daemon=True, name="adjacent-scheduler").start()


@app.route("/extract/estimate", methods=["GET", "POST"])
def extract_estimate():
    """POST too: a thousand paper ids don't fit in a web address."""
    from . import extract
    slugs = [s for s in request.values.getlist("slug") if re.fullmatch(r"[a-z0-9-]+", s)]
    tokens, cost = extract.estimate(slugs) if slugs else (0, 0.0)
    if request.values.get("backend") == "lmstudio":
        from . import localllm
        extract.load_dotenv()
        st = localllm.status()
        model = localllm.pick_model(st) if st["reachable"] else None
        too_long = []
        if model:
            for s in slugs:
                from . import localprompt, drafts
                from .vocab import Vocab
                system = localprompt.augment(drafts.build_prompt(Vocab.load(), "x"), s)
                ok, need = localllm.fits(model, len(extract.paper_text(s)) + len(system))
                if not ok:
                    too_long.append(s)
        return jsonify(backend="lmstudio", papers=len(slugs), tokens=tokens, reachable=st["reachable"],
                       model=model["id"] if model else None, context=model.get("context") if model else None,
                       too_long=len(too_long), available=st["available"], url=localllm.base_url())
    import os
    extract.load_dotenv()
    if request.values.get("backend") == "claude-batch":
        from . import batches
        already = len(set(slugs) & batches.pending_slugs())
        return jsonify(backend="claude-batch", papers=len(slugs) - already, already=already, tokens=tokens,
                       cost=round(cost / 2, 2), full_cost=round(cost, 2), model=extract.MODEL,
                       credentials=extract.has_credentials())
    return jsonify(backend="claude", papers=len(slugs), tokens=tokens, cost=round(cost, 2), model=extract.MODEL,
                   workers=int(os.environ.get("EXTRACT_WORKERS", extract.WORKERS)),
                   credentials=extract.has_credentials())


@app.route("/equipment/estimate", methods=["GET", "POST"])
def equipment_estimate():
    from . import batches, equipment, extract
    slugs = [s for s in request.values.getlist("slug") if re.fullmatch(r"[a-z0-9-]+", s)]
    backend = request.values.get("backend", "claude")
    tokens, cost = equipment.estimate(slugs) if slugs else (0, 0.0)
    if backend == "lmstudio":
        from . import localllm
        extract.load_dotenv()
        st = localllm.status()
        m = localllm.pick_model(st) if st["reachable"] else None
        return jsonify(backend="lmstudio", papers=len(slugs), reachable=st["reachable"], model=m["id"] if m else None,
                       url=localllm.base_url())
    waiting = {s for r in batches.open_batches() if r.get("kind") == "equipment" for s in r["papers"].values()}
    already = len(set(slugs) & waiting) if backend == "claude-batch" else 0
    return jsonify(backend=backend, papers=len(slugs) - already, already=already, tokens=tokens,
                   cost=round(cost / 2 if backend == "claude-batch" else cost, 2), model=equipment.model(),
                   credentials=extract.has_credentials())


@app.route("/vision/estimate", methods=["POST"])
@app.route("/audio/estimate", methods=["POST"])
@app.route("/accuracy/estimate", methods=["POST"])
@app.route("/datasets/estimate", methods=["POST"])
def vision_estimate():
    """Cost of the camera, microphone or accuracy pass (the same model and about the same size of request)."""
    from . import extract, vision
    slugs = [s for s in request.values.getlist("slug") if re.fullmatch(r"[a-z0-9-]+", s)]
    backend = request.values.get("backend", "claude")
    if backend == "lmstudio":
        from . import localllm
        extract.load_dotenv()
        st = localllm.status()
        m = localllm.pick_model(st) if st["reachable"] else None
        return jsonify(backend="lmstudio", papers=len(slugs), reachable=st["reachable"], model=m["id"] if m else None,
                       url=localllm.base_url())
    mid = request.values.get("model") if request.values.get("model") in vision.MODELS else vision.model()
    tokens, cost = vision.estimate(slugs, mid) if slugs else (0, 0.0)
    return jsonify(backend="claude", papers=len(slugs), tokens=tokens, cost=round(cost, 2),
                   model=vision.MODELS.get(mid, mid), credentials=extract.has_credentials())


CAM_SORTS = {"year": "p.year", "fps": "v.fps", "distance": "v.distance_mm", "resolution": "v.width_px * v.height_px",
             "exposure": "v.exposure_ms", "angle": "v.view_angle_deg"}


def camera_rows(con, f: dict, sort: str = "year", desc: bool = True, nobeam: bool = False) -> list:
    where, params = ["p.wire_beam = 0" if nobeam else "1"], []
    for k in ("mounting", "camera_type", "analysis", "use", "illumination"):
        if f.get(k):
            where.append(f"v.{k} = ?"); params.append(f[k])
    if f.get("verified"):
        where.append("v.status = 'verified'")
    if f.get("q"):
        where.append("(v.manufacturer LIKE ? OR v.model LIKE ? OR v.role LIKE ? OR v.method LIKE ? OR p.title LIKE ?)")
        params += [f"%{f['q']}%"] * 5
    col = CAM_SORTS.get(sort, "p.year")
    return con.execute(
        f"SELECT v.*, p.slug, p.title, p.year FROM vision_cameras v JOIN papers p ON p.id = v.paper_id "
        f"WHERE {' AND '.join(where)} ORDER BY {col} IS NULL, {col} {'DESC' if desc else 'ASC'}, p.slug, v.position",
        params).fetchall()


@app.route("/cameras")
def cameras_view():
    """Every in-situ camera found by the camera pass, one row per camera, to compare set-ups across papers."""
    from statistics import median
    from . import vision
    con = db()
    f = {k: (request.args.get(k) or "").strip() for k in ("mounting", "camera_type", "analysis", "use", "illumination", "verified", "q")}
    sort = request.args.get("sort", "year")
    sort = sort if sort in CAM_SORTS else "year"
    desc = request.args.get("desc", "1") == "1"
    nb = beam_excluded()
    rows = camera_rows(con, f, sort, desc, nb)
    allrows = con.execute("SELECT v.* FROM vision_cameras v JOIN papers p ON p.id = v.paper_id"
                          + (" WHERE p.wire_beam = 0" if nb else "")).fetchall()
    cands = vision.candidates(con)
    todo = vision.to_do(con)

    def spread(key, unit=""):
        vals = sorted(r[key] for r in allrows if r[key] is not None)
        if not vals:
            return None
        fmt = lambda x: f"{x:g}{unit}"
        return {"n": len(vals), "median": fmt(median(vals)), "lo": fmt(vals[0]), "hi": fmt(vals[-1])}

    def tally(key):
        from collections import Counter
        return Counter(r[key] or "not stated" for r in allrows).most_common()
    res = sorted((r["width_px"] * r["height_px"], f"{r['width_px']} × {r['height_px']}") for r in allrows
                 if r["width_px"] and r["height_px"])
    glance = {"fps": spread("fps", " fps"), "distance": spread("distance_mm", " mm"), "angle": spread("view_angle_deg", "°"),
              "exposure": spread("exposure_ms", " ms"),
              "resolution": {"n": len(res), "median": res[len(res) // 2][1], "lo": res[0][1], "hi": res[-1][1]} if res else None}
    tallies = {k: tally(k) for k in ("mounting", "camera_type", "illumination", "analysis", "use", "view_position")}
    done = con.execute("SELECT count(*) FROM papers WHERE vision_on IS NOT NULL").fetchone()[0]
    return render_template("page.html", tab="cameras", rows=rows, f=f, keep={k: v for k, v in f.items() if v}, sort=sort, desc=desc, n_all=len(allrows),
                                  n_cands=len(cands), done=done, vtodo=todo, glance=glance, tallies=tallies,
                                  iss=issue_view(con, "vision", nb),
                                  vmodels=vision.MODELS, vdefault=vision.model(), mountings=vision.MOUNTINGS,
                                  camtypes=vision.CAMERA_TYPES, analyses=vision.ANALYSES, uses=vision.USES,
                                  illuminations=vision.ILLUMINATIONS, json=json,
                                  n_verified=sum(r["status"] == "verified" for r in allrows),
                                  n_papers=len({r["paper_id"] for r in allrows}))


@app.route("/cameras.csv")
def cameras_csv():
    """The camera table as a spreadsheet (the same filters as the page)."""
    import csv
    import io
    from . import vision
    con = db()
    f = {k: (request.args.get(k) or "").strip() for k in ("mounting", "camera_type", "analysis", "use", "illumination", "verified", "q")}
    rows = camera_rows(con, f, nobeam=beam_excluded())
    cols = ["year", "title", "slug"] + vision.COLUMNS + vision.LISTS + ["status", "problems"]
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(cols)
    for r in rows:
        w.writerow(["; ".join(json.loads(r[c] or "[]")) if c in vision.LISTS else r[c] for c in cols])
    return Response(buf.getvalue(), mimetype="text/csv",
                    headers={"Content-Disposition": "attachment; filename=in-situ-cameras.csv"})


MIC_SORTS = {"year": "p.year", "freq": "a.freq_high_hz", "rate": "a.sample_rate_hz", "distance": "a.distance_mm",
             "angle": "a.angle_deg"}
MIC_FILTERS = ("sensor_kind", "placement", "timing", "analysis", "use", "verified", "q")


def issue_view(con, kind: str, nobeam: bool) -> dict:
    """The reported issues of one kind (vision | audio), grouped: a table and a pie, coloured per category."""
    from . import issues
    sm = issues.summary(con, kind, nobeam)
    cols = {c: f"var(--pie-{i + 1})" for i, c in enumerate(issues.CATEGORIES[kind])}
    sm["pie"] = pie([(g["category"], g["n"]) for g in sm["table"]], colours=cols)
    sm["colour"] = {c: cols.get(c, "var(--pie-rest)") for c in sm["order"]}
    sm["kind"] = kind
    return sm


DS_FILTERS = ("availability", "kind", "origin", "host", "q", "verified")


def dataset_rows(con, f: dict, nobeam: bool = False) -> list[dict]:
    """Every dataset found, public ones first (then on request, not shared, not stated), newest papers first."""
    where, params = ["p.wire_beam = 0" if nobeam else "1"], []
    for k in ("availability", "kind", "origin", "host"):
        if f.get(k):
            where.append(f"d.{k} = ?"); params.append(f[k])
    if f.get("verified"):
        where.append("d.status = 'verified'")
    if f.get("q"):
        where.append("(d.name LIKE ? OR d.description LIKE ? OR p.title LIKE ? OR d.links LIKE ?)")
        params += [f"%{f['q']}%"] * 4
    order = "CASE d.availability WHEN 'public link' THEN 0 WHEN 'on request' THEN 1 WHEN 'not shared' THEN 2 ELSE 3 END"
    rows = con.execute(f"SELECT d.*, p.slug, p.title, p.year FROM dataset_entries d JOIN papers p ON p.id = d.paper_id "
                       f"WHERE {' AND '.join(where)} ORDER BY {order}, p.year DESC, p.slug, d.position", params).fetchall()
    return [dict(r) | {"links_list": json.loads(r["links"] or "[]"), "code_list": json.loads(r["code_links"] or "[]")}
            for r in rows]


@app.route("/datasets")
def datasets_view():
    """The training data of the machine-learning papers: what it is, and whether (and where) it's published."""
    from collections import Counter
    from . import datasets, vision
    con = db()
    nb = beam_excluded()
    f = {k: (request.args.get(k) or "").strip() for k in DS_FILTERS}
    rows = dataset_rows(con, f, nb)
    allrows = dataset_rows(con, {}, nb)
    cands = datasets.candidates(con)
    done = datasets.done(con)
    read = con.execute("SELECT count(*), sum(uses_learning) FROM papers WHERE datasets_on IS NOT NULL"
                       + (" AND wire_beam = 0" if nb else "")).fetchone()
    # per paper: how it shares its own data (the best it does), or that it only used others' public data
    rank = {a: i for i, a in enumerate(datasets.AVAILABILITY)}
    own: dict[str, str] = {}
    papers_with = set()
    for r in allrows:
        papers_with.add(r["slug"])
        if r["origin"] != "a public dataset by others":
            a = r["availability"] or "not stated"
            if r["slug"] not in own or rank.get(a, 9) < rank.get(own[r["slug"]], 9):
                own[r["slug"]] = a
    share = Counter(own.values())
    others_only = len(papers_with - set(own))
    parts = [(a, share.get(a, 0)) for a in datasets.AVAILABILITY] + [("only used others' public data", others_only)]
    cols = {"public link": "var(--pie-3)", "on request": "var(--pie-4)", "not shared": "var(--pie-2)",
            "not stated": "var(--pie-rest)", "only used others' public data": "var(--pie-1)"}
    links = [l for r in allrows for l in r["links_list"]]
    summary = {"pie": pie(parts, colours=cols), "colours": cols, "parts": parts, "papers": len(papers_with),
               "hosts": Counter(r["host"] for r in allrows if r["availability"] == "public link").most_common(),
               "kinds": Counter(r["kind"] for r in allrows).most_common(),
               "links": Counter(l.get("status") or "not checked" for l in links).most_common(),
               "public": sum(1 for r in allrows if r["availability"] == "public link")}
    return render_template("page.html", tab="datasets", rows=rows, f=f, keep={k: v for k, v in f.items() if v},
                           n_all=len(allrows), n_cands=len(cands), done=sum(s in done for s in cands),
                           dtodo=[s for s in cands if s not in done], read=read, sm=summary,
                           availabilities=datasets.AVAILABILITY, kinds=datasets.KINDS, origins=datasets.ORIGINS,
                           hosts=datasets.HOSTS, vmodels=vision.MODELS, vdefault=vision.model(), json=json,
                           n_verified=sum(r["status"] == "verified" for r in allrows))


@app.route("/causes")
def causes_view():
    """The cause web: defects and their causes as a directed network, with a live grouping slider."""
    from . import causegraph, causes
    con = db()
    n_causes, n_kept = con.execute("SELECT (SELECT count(*) FROM facts WHERE kind = 'cause'), "
                                   "(SELECT count(*) FROM cause_decomp WHERE kept = 1)").fetchone()
    todo = len(causes.to_do(con))
    tree = causegraph.load()
    from . import causal
    cands = causal.candidates(con)
    rdone = causal.done(con)
    n_rel = con.execute("SELECT count(*) FROM causal_relations").fetchone()[0]
    support = [(r[0] or "not checked yet", r[1]) for r in con.execute(
        "SELECT support, count(*) FROM causal_relations GROUP BY support ORDER BY support IS NULL, "
        "CASE support WHEN 'supported' THEN 0 WHEN 'partly' THEN 1 ELSE 2 END")]
    n_unchecked = sum(n for v, n in support if v == "not checked yet")
    from . import consequences as cq
    cdone = cq.done(con)
    n_cons = con.execute("SELECT count(*) FROM consequence_items").fetchone()[0]
    return render_template("page.html", tab="causes", f={}, n_causes=n_causes, n_kept=n_kept, ctodo=todo,
                           has_tree=bool(tree), has_venv=causegraph.VENV_PYTHON.exists(), rtotal=len(cands),
                           rdone=sum(s in rdone for s in cands), rtodo=[s for s in cands if s not in rdone], n_rel=n_rel,
                           support=support, n_unchecked=n_unchecked, cdone=sum(s in cdone for s in cands),
                           ctodo_c=[s for s in cands if s not in cdone], n_cons=n_cons)


@app.route("/causal/estimate", methods=["POST"])
def causal_estimate():
    from . import causal, extract, vision
    slugs = [s for s in request.values.getlist("slug") if re.fullmatch(r"[a-z0-9-]+", s)]
    tokens, cost = causal.estimate(slugs, "claude-haiku-5-5") if slugs else (0, 0.0)
    return jsonify(papers=len(slugs), tokens=tokens, cost=round(cost, 2), model=vision.MODELS["claude-haiku-5-5"],
                   credentials=extract.has_credentials())


@app.route("/causes/data.json")
def causes_data():
    from . import causegraph
    return jsonify(causegraph.web_data(db()))


@app.post("/causes/fix")
def causes_fix():
    """Add or remove a grouping fix in vocab/causes.yaml: names that always share a group ("together") or never do
    ("apart"). The page then rebuilds the groups (the causegroups job)."""
    from . import causegraph
    kind = request.form.get("kind")
    names = request.form.getlist("name")
    if kind not in ("together", "apart") or len(set(names)) < 2:
        return jsonify(error="give two or more different names and together or apart"), 400
    return jsonify(fixes=causegraph.save_fix(kind, names, remove=request.form.get("remove") == "1"))


@app.route("/causes/evidence")
def causes_evidence():
    from . import causegraph
    ids = [int(x) for x in request.args.getlist("fact") if x.isdigit()][:200]
    return jsonify(causegraph.evidence(db(), ids))


ADJ_FILTERS = ("field", "kind", "q", "lookup", "hidden", "copy")


def adjacent_rows(con, f: dict) -> list[dict]:
    where, params = ["1"], []
    if not f.get("hidden"):
        where.append("a.status <> 'hidden'")
    for k in ("field", "kind"):
        if f.get(k):
            where.append(f"a.{k} = ?"); params.append(f[k])
    if f.get("copy") == "1":
        where.append("a.file_status IN ('pdf', 'page')")
    if (f.get("lookup") or "").isdigit():
        where.append("a.lookup_id = ?"); params.append(int(f["lookup"]))
    if f.get("q"):
        where.append("(a.title LIKE ? OR a.summary LIKE ? OR a.relevance LIKE ? OR a.tags LIKE ? OR a.notes LIKE ? "
                     "OR l.topic LIKE ?)"); params += [f"%{f['q']}%"] * 6
    rows = con.execute("SELECT a.*, l.topic AS topic FROM adjacent_items a LEFT JOIN adjacent_lookups l ON l.id = a.lookup_id "
                       f"WHERE {' AND '.join(where)} ORDER BY a.id DESC", params).fetchall()
    return [dict(r) | {"tags_d": json.loads(r["tags"] or "{}"), "evidence_l": json.loads(r["evidence"] or "[]")} for r in rows]


@app.route("/adjacent")
def adjacent_view():
    """Research adjacent fields: material from fields next to WAAM defect detection, kept apart from the database."""
    from collections import Counter
    from . import adjacent, extract
    con = db()
    f = {k: (request.args.get(k) or "").strip() for k in ADJ_FILTERS}
    rows = adjacent_rows(con, f)
    allrows = adjacent_rows(con, {})
    lookups = con.execute("SELECT * FROM adjacent_lookups ORDER BY id DESC LIMIT 30").fetchall()
    spent = con.execute("SELECT coalesce(sum(cost_usd), 0), count(*) FROM adjacent_lookups").fetchone()
    searches = sorted((dict(r) for r in con.execute("SELECT * FROM adjacent_searches")), key=adjacent.least_explored)
    active = [s["id"] for s in searches if s["active"]]
    from . import adjlocal
    agent_model = adjacent.load_settings()["model"]
    all_cost = sum(adjacent.estimate(s["count"] or 8, agent_model) for s in searches if s["active"])
    due = {s["id"] for s in adjacent.due_searches(con)}
    due_cost = sum(adjacent.estimate(s["count"] or 8, agent_model) for s in searches if s["id"] in due)
    copies = Counter(r["file_status"] or "untried" for r in allrows)
    return render_template("page.html", tab="adjacent", copies=copies, rows=rows, n_all=len(allrows), f=f,
                           searches=searches, due=due, due_cost=due_cost, active_ids=active, all_cost=all_cost,
                           settings=adjacent.load_settings(), agent_running=len(agent_jobs()),
                           today_spent=adjacent.spent_today(con), every_days=adjacent.EVERY_DAYS,
                           one_cost=adjacent.estimate(8, agent_model), agent_model=agent_model,
                           agent_label=adjacent.model_label(agent_model), agent_local=adjlocal.is_local(agent_model),
                           local_models=adjlocal.on_disk(), web_source=adjlocal.web_source(),
                           brave_month=adjlocal.brave_this_month(), max_parallel=adjacent.MAX_PARALLEL,
                           lm_slots=adjlocal.parallel_slots(agent_model) if adjlocal.is_local(agent_model) else None,
                           keep={k: v for k, v in f.items() if v}, fields=adjacent.FIELDS, field_help=adjacent.FIELD_HELP,
                           kinds=adjacent.KINDS, amodels=adjacent.MODELS, by_field=Counter(r["field"] for r in allrows),
                           by_kind=Counter(r["kind"] for r in allrows), lookups=lookups, spent=spent,
                           has_key=extract.has_credentials(), json=json)


@app.route("/adjacent/graph")
def adjacent_graph():
    """Detection methods → defects in the fields next to WAAM, with what WAAM papers haven't tried (the gaps)."""
    from . import adjgraph, causegraph
    con = db()
    return render_template("page.html", tab="adjgraph", has_tree=adjgraph.load("method") is not None,
                           has_venv=causegraph.VENV_PYTHON.exists(), n_items=len(adjgraph.items(con)),
                           n_stale=adjgraph.stale(con) if adjgraph.load("method") else 0)


@app.route("/adjacent/explore")
def adjacent_explore():
    """The Explore map: start blank, add your own nodes, expand them with the embedding model, find connections."""
    from . import causegraph, explore
    con = db()
    maps = [dict(r) for r in con.execute("SELECT id, name, updated_on FROM adjacent_maps ORDER BY updated_on DESC, id DESC")]
    st = explore.status(con)
    if not st["ready"] and causegraph.VENV_PYTHON.exists():
        from . import db as dbmod
        explore.prepare_async(dbmod.connect)
    from . import adjacent
    return render_template("page.html", tab="adjexplore", maps=maps, has_venv=causegraph.VENV_PYTHON.exists(),
                           fields=adjacent.FIELDS, field_help=adjacent.FIELD_HELP)


@app.route("/adjacent/explore/status")
def adjacent_explore_status():
    from . import explore
    return jsonify(explore.status(db()))


def _explore_json() -> dict:
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        abort(400)
    return data


def _explore_nodes(nodes) -> list[dict]:
    out = []
    for n in nodes or []:
        if isinstance(n, dict) and isinstance(n.get("key"), str):
            out.append({"key": n["key"][:300], "text": str(n.get("text") or n.get("label") or "")[:2000]})
    return out[:400]


@app.post("/adjacent/explore/expand")
def adjacent_explore_expand():
    from . import explore
    d = _explore_json()
    node = _explore_nodes([d.get("node")])
    if not node:
        return jsonify(error="no node to expand"), 400
    k = max(1, min(int(d.get("k") or 6), 20))
    subs = [s for s in d.get("subs") or [] if isinstance(s, str)] or None
    try:
        found = explore.expand(db(), node[0], _explore_nodes(d.get("on_map")), k=k, what=d.get("what") or "both", subs=subs)
    except RuntimeError as e:
        return jsonify(error=str(e)), 500
    return jsonify(found=found)


@app.post("/adjacent/explore/connect")
def adjacent_explore_connect():
    from . import explore
    d = _explore_json()
    edges = [e[:2] for e in d.get("edges") or [] if isinstance(e, list) and len(e) >= 2]
    try:
        links = explore.connect(db(), _explore_nodes(d.get("nodes")), edges, float(d.get("min_strength") or 0.999))
    except RuntimeError as e:
        return jsonify(error=str(e)), 500
    return jsonify(links=links)


@app.route("/adjacent/explore/node")
def adjacent_explore_node():
    from . import explore
    return jsonify(explore.details(db(), request.args.get("key", "")))


@app.route("/adjacent/explore/researched")
def adjacent_explore_researched():
    from . import explore
    after = request.args.get("after", "0")
    return jsonify(explore.researched(db(), request.args.get("topic", ""), int(after) if after.isdigit() else 0))


@app.route("/adjacent/explore/search")
def adjacent_explore_search():
    from . import explore
    return jsonify(results=explore.search(db(), request.args.get("q", "")))


@app.post("/adjacent/explore/maps")
def adjacent_explore_new_map():
    import datetime
    from . import db as dbmod
    name = (request.form.get("name") or "").strip()[:120] or "Untitled map"
    now = datetime.datetime.now().isoformat(timespec="seconds")
    con = dbmod.connect()
    with con:
        mid = con.execute("INSERT INTO adjacent_maps (name, created_on, updated_on) VALUES (?, ?, ?)", (name, now, now)).lastrowid
    return jsonify(id=mid, name=name)


@app.route("/adjacent/explore/maps/<int:mid>", methods=["GET", "POST"])
def adjacent_explore_map(mid: int):
    import datetime
    from . import db as dbmod
    con = dbmod.connect() if request.method == "POST" else db()
    row = con.execute("SELECT * FROM adjacent_maps WHERE id = ?", (mid,)).fetchone()
    if not row:
        return jsonify(error="no such map"), 404
    if request.method == "GET":
        return jsonify(id=row["id"], name=row["name"], data=json.loads(row["data"]))
    d = _explore_json()
    now = datetime.datetime.now().isoformat(timespec="seconds")
    with con:
        if d.get("delete"):
            con.execute("DELETE FROM adjacent_maps WHERE id = ?", (mid,))
            return jsonify(ok=True)
        if isinstance(d.get("name"), str) and d["name"].strip():
            con.execute("UPDATE adjacent_maps SET name = ?, updated_on = ? WHERE id = ?", (d["name"].strip()[:120], now, mid))
        if isinstance(d.get("data"), dict):
            data = {"nodes": d["data"].get("nodes") or [], "edges": d["data"].get("edges") or []}
            text = json.dumps(data, ensure_ascii=False)
            if len(text) > 5_000_000:
                return jsonify(error="the map is too big to save"), 400
            con.execute("UPDATE adjacent_maps SET data = ?, updated_on = ? WHERE id = ?", (text, now, mid))
    return jsonify(ok=True, saved=now)


@app.route("/adjacent/graph/data.json")
def adjacent_graph_data():
    from . import adjgraph
    return jsonify(adjgraph.web_data(db()))


@app.post("/adjacent/graph/fix")
def adjacent_graph_fix():
    """Add or remove a grouping fix for the graph (vocab/adjacent_graph.yaml); the page then rebuilds the groups."""
    from . import adjgraph
    try:
        fixes = adjgraph.save_fix(request.form.get("tree", ""), request.form.get("kind", ""), request.form.getlist("name"),
                                  remove=request.form.get("remove") == "1")
    except ValueError as e:
        return jsonify(error=str(e)), 400
    return jsonify(fixes=fixes)


@app.route("/adjacent/file/<int:item_id>")
def adjacent_file(item_id: int):
    """The downloaded copy of an adjacent-field item (only files under data/adjacent/files)."""
    from . import adjacent_fetch
    row = db().execute("SELECT file FROM adjacent_items WHERE id = ?", (item_id,)).fetchone()
    if not row or not row["file"]:
        abort(404)
    want = request.args.get("as")
    target = (DATA / row["file"]).resolve()
    if want == "text":
        target = target.with_suffix(".txt")
    if adjacent_fetch.FILES.resolve() not in target.parents or not target.exists():
        abort(404)
    return send_from_directory(target.parent, target.name)


def _adjacent_url(item_id: int) -> str:
    with dbmod_connect_ro() as con:
        row = con.execute("SELECT url FROM adjacent_items WHERE id = ?", (item_id,)).fetchone()
    if not row or not re.match(r"https?://", row["url"] or ""):
        abort(404)
    return row["url"]


@app.route("/adjacent/<int:item_id>/frame-check")
def adjacent_frame_check(item_id: int):
    """Does the item's site let itself be shown inside another page? (snapshot.frame_policy: headers only)"""
    from . import snapshot
    return jsonify(snapshot.frame_policy(_adjacent_url(item_id)))


@app.route("/adjacent/<int:item_id>/snapshot")
def adjacent_snapshot(item_id: int):
    """The item's page as a script-free snapshot, fetched once (snapshot.py), for showing and marking in a frame."""
    from . import snapshot
    path, why = snapshot.snapshot(item_id, _adjacent_url(item_id))
    if not path:
        body = ('<!doctype html><meta charset="utf-8"><body id="snapfail" style="font:14px system-ui;padding:24px;'
                'color:#5d6672">No snapshot: ' + why.replace("<", "&lt;") + '</body>')
        r = Response(body, status=502, mimetype="text/html")
    else:
        r = Response(path.read_text(encoding="utf-8"), mimetype="text/html")
    r.headers["Content-Security-Policy"] = snapshot.SNAPSHOT_CSP
    r.headers["X-Content-Type-Options"] = "nosniff"
    r.headers["Referrer-Policy"] = "no-referrer"
    return r


@app.route("/adjacent/estimate")
def adjacent_estimate():
    from . import adjacent, extract
    model = request.args.get("model") if request.args.get("model") in adjacent.MODELS else adjacent.DEFAULT_MODEL
    n = int(request.args.get("count")) if (request.args.get("count") or "").isdigit() else 8
    return jsonify(cost=round(adjacent.estimate(n, model), 2), model=adjacent.MODELS[model],
                   searches=adjacent.MAX_SEARCHES, credentials=extract.has_credentials())


@app.post("/adjacent/add")
def adjacent_add():
    from . import adjacent, db as dbmod
    year = request.form.get("year") or ""
    try:
        adjacent.add_by_hand(dbmod.connect(), request.form.get("title", ""), request.form.get("url", ""),
                             request.form.get("kind", ""), request.form.get("field", ""),
                             int(year) if year.isdigit() else None, request.form.get("notes", ""))
    except ValueError as e:
        return jsonify(error=str(e)), 400
    return jsonify(ok=True)


@app.post("/adjacent/<int:item_id>/update")
def adjacent_update(item_id: int):
    """Hide or show an item, or save your notes on it."""
    from . import db as dbmod
    con = dbmod.connect()
    row = con.execute("SELECT status, problems FROM adjacent_items WHERE id = ?", (item_id,)).fetchone()
    if not row:
        return jsonify(error="no such item"), 404
    with con:
        if "notes" in request.form:
            con.execute("UPDATE adjacent_items SET notes = ? WHERE id = ?", ((request.form["notes"] or "").strip() or None, item_id))
        if request.form.get("rating") in ("1", "0", "-1"):
            con.execute("UPDATE adjacent_items SET rating = ? WHERE id = ?", (int(request.form["rating"]) or None, item_id))
        if request.form.get("hide") in ("1", "0"):
            status = "hidden" if request.form["hide"] == "1" else ("flagged" if row["problems"] else "verified")
            con.execute("UPDATE adjacent_items SET status = ? WHERE id = ?", (status, item_id))
    return jsonify(ok=True)


@app.post("/adjacent/searches")
def adjacent_search_save():
    from . import adjacent, db as dbmod
    try:
        sid = adjacent.save_search(dbmod.connect(), request.form.get("topic", ""), request.form.get("field", "Other"),
                                   request.form.get("kind", "any"), int(request.form.get("count") or 8),
                                   request.form.get("model") or adjacent.DEFAULT_MODEL,
                                   int(request.form.get("every_days") or 7), request.form.get("origin") or "by hand")
    except ValueError as e:
        return jsonify(error=str(e)), 400
    return jsonify(id=sid)


@app.post("/adjacent/searches/<int:sid>")
def adjacent_search_update(sid: int):
    from . import adjacent, db as dbmod
    con = dbmod.connect()
    if not con.execute("SELECT 1 FROM adjacent_searches WHERE id = ?", (sid,)).fetchone():
        return jsonify(error="no such search"), 404
    with con:
        if request.form.get("delete") == "1":
            con.execute("DELETE FROM adjacent_searches WHERE id = ?", (sid,))     # its items and lookups stay
            return jsonify(ok=True)
        if request.form.get("active") in ("0", "1"):
            con.execute("UPDATE adjacent_searches SET active = ? WHERE id = ?", (int(request.form["active"]), sid))
        if (request.form.get("every_days") or "").isdigit() and int(request.form["every_days"]) in adjacent.EVERY_DAYS:
            con.execute("UPDATE adjacent_searches SET every_days = ? WHERE id = ?", (int(request.form["every_days"]), sid))
    return jsonify(ok=True)


AGENT_ACTIONS = ("adjacent_run",)


def agent_jobs() -> list:
    """Research agent runs (automatic, or started from its buttons) queued or running now."""
    return [j for j in JOBS.values() if j["action"] in AGENT_ACTIONS and j["status"] in ("queued", "running")]


@app.post("/adjacent/agent")
def adjacent_agent():
    """The big on/off switch. Off also asks any agent run in progress to stop (what it found so far is kept)."""
    from . import adjacent
    on = request.form.get("on") == "1"
    stopped = 0
    if not on:
        for j in agent_jobs():
            if not j.get("stop"):
                j["stop"] = True
                stopped += 1
    st = adjacent.save_settings(auto=on)
    return jsonify(auto=st["auto"], stopped=stopped)


@app.post("/adjacent/settings")
def adjacent_settings():
    from . import adjacent
    budget = request.form.get("daily_budget")
    try:
        budget = float(budget) if budget not in (None, "") else None
    except ValueError:
        return jsonify(error="the daily limit must be a number"), 400
    changes = {"daily_budget": budget}
    for k in ("auto", "explore", "download"):
        if k in request.form:
            changes[k] = request.form.get(k) == "1"
    if (request.form.get("topics_per_cycle") or "").isdigit():
        changes["topics_per_cycle"] = int(request.form["topics_per_cycle"])
    if "direction" in request.form:
        changes["direction"] = request.form["direction"]
    if request.form.get("model"):
        changes["model"] = request.form["model"]
    if (request.form.get("parallel") or "").isdigit():
        changes["parallel"] = int(request.form["parallel"])
    from . import finders
    key = (request.form.get("brave_key") or "").strip()
    if key:
        if not re.fullmatch(r"[A-Za-z0-9_\-]{10,200}", key):
            return jsonify(error="that doesn't look like a Brave API key"), 400
        finders.set_env("BRAVE_API_KEY", key)              # kept in .env with the other keys, never shown again
    elif request.form.get("brave_remove") == "1":
        finders.set_env("BRAVE_API_KEY", None)
    try:
        return jsonify(adjacent.save_settings(**changes))
    except ValueError as e:
        return jsonify(error=str(e)), 400


@app.post("/adjacent/suggest")
def adjacent_suggest():
    from . import adjacent, adjlocal, db as dbmod, extract
    if not adjlocal.is_local(adjacent.load_settings()["model"]) and not extract.has_credentials():
        return jsonify(error="Suggestions use the Claude API, and no API key is set up yet (ANTHROPIC_API_KEY in .env)."), 400
    per = int(request.form.get("per_field") or 3)
    topics = adjacent.suggest_topics(dbmod.connect(), request.form.getlist("field"), max(1, min(per, 6)), log=lambda *_: None)
    return jsonify(topics=topics)


@app.route("/adjacent.csv")
def adjacent_csv():
    import csv
    import io
    con = db()
    f = {k: (request.args.get(k) or "").strip() for k in ADJ_FILTERS}
    cols = ["field", "kind", "title", "url", "year", "source", "summary", "relevance", "methods", "defects", "materials",
            "processes", "notes", "topic", "status", "added_by", "added_on"]
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(cols)
    for r in adjacent_rows(con, f):
        w.writerow([", ".join(r["tags_d"].get(c) or []) if c in ("methods", "defects", "materials", "processes") else r.get(c)
                    for c in cols])
    return Response(buf.getvalue(), mimetype="text/csv",
                    headers={"Content-Disposition": "attachment; filename=adjacent-fields.csv"})


@app.route("/relevance/estimate", methods=["POST"])
def relevance_estimate():
    from . import extract, relevance, vision
    slugs = [s for s in request.values.getlist("slug") if re.fullmatch(r"[a-z0-9-]+", s)]
    if request.values.get("backend") == "lmstudio":
        from . import localllm
        extract.load_dotenv()
        st = localllm.status()
        m = localllm.pick_model(st) if st["reachable"] else None
        return jsonify(backend="lmstudio", papers=len(slugs), reachable=st["reachable"], model=m["id"] if m else None,
                       url=localllm.base_url())
    mid = request.values.get("model") if request.values.get("model") in vision.MODELS else vision.model()
    tokens, cost = relevance.estimate(slugs, mid) if slugs else (0, 0.0)
    return jsonify(backend="claude", papers=len(slugs), tokens=tokens, cost=round(cost, 2),
                   model=vision.MODELS.get(mid, mid), credentials=extract.has_credentials())


REL_FILTERS = ("level", "process", "defects", "kind", "monitoring", "q")
REL_PER_PAGE = 200
REL_COLOURS = {"WAAM defect paper": "var(--pie-1)", "related": "var(--pie-4)", "not relevant": "var(--pie-rest)"}


def relevance_rows(con, f: dict) -> list[dict]:
    """Every sorted paper (with its level and how many defect examples it has), filtered."""
    from . import relevance
    where, params = ["1"], []
    for k in ("process", "defects", "kind"):
        if f.get(k):
            where.append(f"r.{k} = ?"); params.append(f[k])
    if f.get("monitoring"):
        where.append("r.monitoring = 1")
    if f.get("q"):
        where.append("(p.title LIKE ? OR r.topic LIKE ?)"); params += [f"%{f['q']}%"] * 2
    rows = con.execute(
        "SELECT r.*, p.slug, p.title, p.year, (SELECT count(*) FROM examples e WHERE e.paper_id = p.id) AS n_examples "
        f"FROM relevance r JOIN papers p ON p.id = r.paper_id WHERE {' AND '.join(where)} "
        "ORDER BY p.year DESC, p.title", params).fetchall()
    out = [dict(r) | {"level": relevance.level(r["process"], r["defects"])} for r in rows]
    return [r for r in out if not f.get("level") or r["level"] == f["level"]]


REL_STEP = 50
NOT_SORTED = "not sorted yet"


def relevance_frames(con, step: int = REL_STEP) -> list[dict]:
    """The relevance split after every `step` papers, in the order they were added to the database (and the whole
    database last): [{n, date, counts: [per level..., not sorted]}]. Dates are local to this computer."""
    from . import relevance
    rows = con.execute("SELECT p.added_at, r.process, r.defects, r.paper_id IS NOT NULL AS sorted FROM papers p "
                       "LEFT JOIN relevance r ON r.paper_id = p.id ORDER BY p.added_at, p.id").fetchall()
    keys = relevance.LEVELS + [NOT_SORTED]
    counts, frames = dict.fromkeys(keys, 0), []
    for i, r in enumerate(rows, start=1):
        counts[relevance.level(r["process"], r["defects"]) if r["sorted"] else NOT_SORTED] += 1
        if i % step == 0 or i == len(rows):
            when = datetime.datetime.fromisoformat(r["added_at"]).replace(tzinfo=datetime.timezone.utc).astimezone()
            frames.append({"n": i, "date": f"{when.day} {when:%b}", "counts": [counts[k] for k in keys]})
    return frames


@app.route("/relevance")
def relevance_view():
    """Which papers in the database are WAAM defect papers, and what the rest are about."""
    from collections import Counter
    from . import relevance, vision
    con = db()
    f = {k: (request.args.get(k) or "").strip() for k in REL_FILTERS}
    allrows = relevance_rows(con, {})
    rows = relevance_rows(con, f) if any(f.values()) else allrows
    total = con.execute("SELECT count(*) FROM papers").fetchone()[0]
    bad = relevance.unreadable(con)
    todo = relevance.to_do(con)
    levels = Counter(r["level"] for r in allrows)
    parts = [(lv, levels.get(lv, 0)) for lv in relevance.LEVELS]
    grid = Counter((r["process"], r["defects"]) for r in allrows)
    top = [r for r in allrows if r["level"] == "WAAM defect paper"]
    with_ex = Counter(r["level"] for r in allrows if r["n_examples"])
    sm = {"pie": pie(parts, colours=REL_COLOURS), "parts": parts, "colours": REL_COLOURS, "n": len(allrows),
          "top": len(top), "pct": 100 * len(top) / len(allrows) if allrows else 0,
          "grid": [(pr, [grid.get((pr, d), 0) for d in relevance.DEFECTS]) for pr in relevance.PROCESSES],
          "top_kinds": Counter(r["kind"] for r in top).most_common(),
          "top_monitoring": sum(1 for r in top if r["monitoring"]),
          "with_examples": [(lv, with_ex.get(lv, 0), levels.get(lv, 0)) for lv in relevance.LEVELS],
          "flagged": sum(1 for r in allrows if r["status"] == "flagged"),
          "frames": relevance_frames(con), "frame_keys": relevance.LEVELS + [NOT_SORTED], "step": REL_STEP}
    pages = max(1, -(-len(rows) // REL_PER_PAGE))
    page = min(max(1, request.args.get("page", 1, type=int)), pages)
    return render_template("page.html", tab="relevance", rows=rows[(page - 1) * REL_PER_PAGE: page * REL_PER_PAGE],
                           n_rows=len(rows), page=page, pages=pages, first=(page - 1) * REL_PER_PAGE + 1,
                           f=f, keep={k: v for k, v in f.items() if v}, total=total, n_bad=len(bad), rtodo=todo, sm=sm,
                           level_of=relevance.level, levels=relevance.LEVELS, processes=relevance.PROCESSES,
                           defects=relevance.DEFECTS, kinds=relevance.KINDS, vmodels=vision.MODELS,
                           vdefault=vision.model(), json=json)


@app.route("/relevance.csv")
def relevance_csv():
    """The sorted papers as a spreadsheet (the same filters as the page)."""
    import csv
    import io
    con = db()
    f = {k: (request.args.get(k) or "").strip() for k in REL_FILTERS}
    rows = relevance_rows(con, f)
    cols = ["year", "title", "slug", "level", "process", "defects", "kind", "monitoring", "topic", "reason",
            "n_examples", "status", "read_by", "read_on"]
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(cols)
    for r in rows:
        w.writerow([r.get(c) for c in cols])
    return Response(buf.getvalue(), mimetype="text/csv",
                    headers={"Content-Disposition": "attachment; filename=paper-relevance.csv"})


@app.route("/datasets.csv")
def datasets_csv():
    """The dataset table as a spreadsheet (the same filters as the page)."""
    import csv
    import io
    from . import datasets
    con = db()
    f = {k: (request.args.get(k) or "").strip() for k in DS_FILTERS}
    rows = dataset_rows(con, f, beam_excluded())
    cols = ["year", "title", "slug"] + datasets.COLUMNS + ["links", "link_status", "code_links", "status", "problems"]
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(cols)
    for r in rows:
        extra = {"links": " ".join(l["url"] for l in r["links_list"]),
                 "link_status": " ".join(l.get("status") or "" for l in r["links_list"]),
                 "code_links": " ".join(c["url"] for c in r["code_list"])}
        w.writerow([extra.get(c, r.get(c)) for c in cols])
    return Response(buf.getvalue(), mimetype="text/csv",
                    headers={"Content-Disposition": "attachment; filename=training-datasets.csv"})


def hz(x) -> str:
    """20 -> "20 Hz", 48000 -> "48 kHz", 1200000 -> "1.2 MHz"."""
    if x is None:
        return ""
    for f, unit in ((1e6, "MHz"), (1e3, "kHz")):
        if abs(x) >= f:
            return f"{x / f:g} {unit}"
    return f"{x:g} Hz"


def mic_rows(con, f: dict, sort: str = "year", desc: bool = True, nobeam: bool = False) -> list:
    where, params = ["p.wire_beam = 0" if nobeam else "1"], []
    for k in ("sensor_kind", "placement", "timing", "analysis", "use"):
        if f.get(k):
            where.append(f"a.{k} = ?"); params.append(f[k])
    if f.get("verified"):
        where.append("a.status = 'verified'")
    if f.get("q"):
        where.append("(a.manufacturer LIKE ? OR a.model LIKE ? OR a.role LIKE ? OR a.method LIKE ? OR a.issues LIKE ? "
                     "OR a.daq LIKE ? OR p.title LIKE ?)")
        params += [f"%{f['q']}%"] * 7
    col = MIC_SORTS.get(sort, "p.year")
    return con.execute(
        f"SELECT a.*, p.slug, p.title, p.year FROM audio_sensors a JOIN papers p ON p.id = a.paper_id "
        f"WHERE {' AND '.join(where)} ORDER BY {col} IS NULL, {col} {'DESC' if desc else 'ASC'}, p.slug, a.position",
        params).fetchall()


@app.route("/microphones")
def microphones_view():
    """Every microphone, acoustic emission sensor and accelerometer found by the microphone pass, one row each."""
    from collections import Counter
    from statistics import median
    from . import audio, vision
    con = db()
    f = {k: (request.args.get(k) or "").strip() for k in MIC_FILTERS}
    sort = request.args.get("sort", "year")
    sort = sort if sort in MIC_SORTS else "year"
    desc = request.args.get("desc", "1") == "1"
    nb = beam_excluded()
    rows = mic_rows(con, f, sort, desc, nb)
    allrows = con.execute("SELECT a.* FROM audio_sensors a JOIN papers p ON p.id = a.paper_id"
                          + (" WHERE p.wire_beam = 0" if nb else "")).fetchall()
    cands = audio.candidates(con)
    done = audio.done(con)
    extra = [s for s in audio.mentions(con) if s not in done]

    def spread(key, fmt):
        vals = sorted(r[key] for r in allrows if r[key] is not None)
        if not vals:
            return None
        return {"n": len(vals), "median": fmt(median(vals)), "lo": fmt(vals[0]), "hi": fmt(vals[-1])}

    glance = {"low": spread("freq_low_hz", hz), "high": spread("freq_high_hz", hz), "rate": spread("sample_rate_hz", hz),
              "distance": spread("distance_mm", lambda x: f"{x:g} mm"), "angle": spread("angle_deg", lambda x: f"{x:g}°"),
              "sensitivity": spread("sensitivity_mv_pa", lambda x: f"{x:g} mV/Pa")}
    tallies = {k: Counter(r[k] or "not stated" for r in allrows).most_common()
               for k in ("sensor_kind", "placement", "timing", "relative_position", "analysis", "use")}
    tallies["domains"] = Counter(d for r in allrows for d in json.loads(r["domains"] or "[]")).most_common()
    issues = [(r, json.loads(r["issues"] or "[]")) for r in con.execute(
        "SELECT a.issues, a.sensor_kind, p.slug, p.title FROM audio_sensors a JOIN papers p ON p.id = a.paper_id "
        "WHERE a.issues IS NOT NULL AND a.issues <> '[]'" + (" AND p.wire_beam = 0" if nb else "")
        + " ORDER BY p.title, a.position")]
    return render_template("page.html", tab="microphones", rows=rows, f=f, keep={k: v for k, v in f.items() if v},
                                  sort=sort, desc=desc, n_all=len(allrows), n_cands=len(cands),
                                  done=sum(s in done for s in cands), n_done=len(done),
                                  mtodo=[s for s in cands if s not in done], extra=extra, glance=glance, tallies=tallies,
                                  issues=issues, iss=issue_view(con, "audio", nb), vmodels=vision.MODELS, vdefault=vision.model(),
                                  placements=audio.PLACEMENTS, kinds=audio.SENSOR_KINDS, timings=audio.TIMINGS,
                                  analyses=audio.ANALYSES, uses=audio.USES, json=json, hz=hz,
                                  n_verified=sum(r["status"] == "verified" for r in allrows),
                                  n_papers=len({r["paper_id"] for r in allrows}),
                                  n_issues=sum(len(i) for _, i in issues))


@app.route("/microphones.csv")
def microphones_csv():
    """The microphone table as a spreadsheet (the same filters as the page)."""
    import csv
    import io
    from . import audio
    con = db()
    f = {k: (request.args.get(k) or "").strip() for k in MIC_FILTERS}
    rows = mic_rows(con, f, nobeam=beam_excluded())
    cols = ["year", "title", "slug"] + audio.COLUMNS + audio.LISTS + ["status", "problems"]
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(cols)
    for r in rows:
        w.writerow(["; ".join(json.loads(r[c] or "[]")) if c in audio.LISTS else r[c] for c in cols])
    return Response(buf.getvalue(), mimetype="text/csv",
                    headers={"Content-Disposition": "attachment; filename=acoustic-sensors.csv"})


ACC_SORTS = {"year": "p.year", "accuracy": "r.accuracy", "precision": "r.precision", "recall": "r.recall", "f1": "r.f1"}
ACC_FILTERS = ("group", "timing", "role", "evaluated_on", "headline", "verified", "q")
TIMING_LABELS = {"in_situ": "in situ", "ex_situ": "ex situ (between layers or after the build)",
                 "between_layers": "between layers", "post_print": "after the build"}


def accuracy_rows(con, f: dict, sort: str = "year", desc: bool = True, nobeam: bool = False) -> list[dict]:
    """Each reported result with its paper and the detection examples it covers (defects, sensors, when)."""
    from .groups import Groups
    G = Groups.load()
    where, params = ["p.wire_beam = 0" if nobeam else "1"], []
    for k in ("role", "evaluated_on"):
        if f.get(k):
            where.append(f"r.{k} = ?"); params.append(f[k])
    if f.get("headline"):
        where.append("r.role <> 'baseline or comparison'")
    if f.get("verified"):
        where.append("r.status = 'verified'")
    if f.get("q"):
        where.append("(r.method LIKE ? OR r.model LIKE ? OR r.task LIKE ? OR r.target LIKE ? OR p.title LIKE ?)")
        params += [f"%{f['q']}%"] * 5
    col = ACC_SORTS.get(sort, "p.year")
    rows = con.execute(
        "SELECT r.*, p.slug, p.title, p.year FROM accuracy_results r JOIN papers p ON p.id = r.paper_id "
        f"WHERE {' AND '.join(where)} ORDER BY {col} IS NULL, {col} {'DESC' if desc else 'ASC'}, p.slug, r.position",
        params).fetchall()
    facts = {}
    for d in con.execute(
            "SELECT e.paper_id, f.fact_key, f.timing, f.text, d.name defect, s.name sensor, s.category "
            "FROM facts f JOIN examples e ON e.id = f.example_id JOIN terms d ON d.id = e.defect_id "
            "JOIN terms s ON s.id = f.sensor_id WHERE f.kind = 'detection' AND e.paper_id IN "
            "(SELECT DISTINCT paper_id FROM accuracy_results)"):
        facts[(d["paper_id"], d["fact_key"])] = d
    out = []
    for r in rows:
        x = dict(r)
        keys = json.loads(r["fact_keys"] or "null") or ([r["fact_key"]] if r["fact_key"] else [])
        dets = [facts[(r["paper_id"], k)] for k in keys if (r["paper_id"], k) in facts]
        uniq = lambda xs: list(dict.fromkeys(x for x in xs if x))
        x["defects"] = uniq(d["defect"] for d in dets)
        x["sensors"] = uniq(d["sensor"] for d in dets)
        x["timings"] = uniq(d["timing"] for d in dets)
        x["groups"] = uniq(G.of("sensor", d["sensor"], d["category"]) for d in dets)
        x["dgroups"] = uniq(G.of("defect", d["defect"]) for d in dets)          # as on the Defect × sensor matrix
        x["group"] = x["groups"][0] if x["groups"] else None
        x["timing"] = x["timings"][0] if x["timings"] else None
        x["signals"] = uniq(d["text"] for d in dets if d["text"] not in (None, "null"))
        if f.get("group") and f["group"] not in x["groups"]:
            continue
        if f.get("timing") == "ex_situ":
            if not {"between_layers", "post_print"} & set(x["timings"]):
                continue
        elif f.get("timing") and f["timing"] not in x["timings"]:
            continue
        out.append(x)
    return out


@app.route("/accuracy")
def accuracy_view():
    """The accuracy each paper reports for its detection methods, one row per method and evaluation."""
    from collections import Counter
    from statistics import median
    from . import accuracy, vision
    from .groups import Groups
    con = db()
    f = {k: (request.args.get(k) or "").strip() for k in ACC_FILTERS}
    sort = request.args.get("sort", "year")
    sort = sort if sort in ACC_SORTS else "year"
    desc = request.args.get("desc", "1") == "1"
    nb = beam_excluded()
    rows = accuracy_rows(con, f, sort, desc, nb)
    allrows = accuracy_rows(con, {}, nobeam=nb)
    cands = accuracy.candidates(con)
    done = accuracy.done(con)
    head = [r for r in allrows if r["role"] != "baseline or comparison"]

    def spread(rs, key):
        vals = sorted(r[key] for r in rs if r[key] is not None)
        return {"n": len(vals), "median": f"{median(vals):.3g}%", "lo": f"{vals[0]:g}%", "hi": f"{vals[-1]:g}%"} if vals else None
    order = Groups.load().order["sensor"]
    groups = sorted({r["group"] or "not tied to a detection" for r in head},
                    key=lambda g: (order.index(g) if g in order else len(order), g))
    by_group = [(g, len([r for r in head if (r["group"] or "not tied to a detection") == g]),
                 spread([r for r in head if (r["group"] or "not tied to a detection") == g], "accuracy"),
                 spread([r for r in head if (r["group"] or "not tied to a detection") == g], "f1")) for g in groups]
    by_timing = [(TIMING_LABELS.get(t, t or "not tied to a detection"), spread([r for r in head if r["timing"] == t], "accuracy"))
                 for t in ("in_situ", "between_layers", "post_print", None)]
    tallies = {"evaluated_on": Counter(r["evaluated_on"] for r in head).most_common(),
               "role": Counter(r["role"] for r in allrows).most_common(),
               "metric": Counter(m["metric"] for r in head for m in json.loads(r["metrics"] or "[]")).most_common()}
    caveats = [(r, json.loads(r["caveats"] or "[]")) for r in allrows if json.loads(r["caveats"] or "[]")]
    chart = [{k: r[k] for k in ("slug", "title", "year", "model", "method", "task", "target", "evaluated_on", "status",
                                "groups", "dgroups", "defects", "sensors", "timings", "accuracy", "f1", "precision", "recall")}
             for r in rows if r["role"] != "baseline or comparison"
             and any(r[k] is not None for k in ("accuracy", "f1", "precision", "recall"))]

    def colour_order(key, n=8):
        """The n defects (or sensors) in most papers, from every result, so the colours don't change with filters."""
        per_paper = {}
        for r in head:
            if any(r[k] is not None for k in ("accuracy", "f1", "precision", "recall")):
                per_paper.setdefault(r["slug"], set()).update(r[key])
        return [k for k, _ in Counter(x for xs in per_paper.values() for x in xs).most_common(n)]
    chart_colours = {"defects": colour_order("defects"), "sensors": colour_order("sensors")}
    G = Groups.load()
    chart_dgroups = {"order": G.order["defect"], "of": {d: G.of("defect", d) for r in chart for d in r["defects"]}}
    return render_template("page.html", tab="accuracy", rows=rows, f=f, keep={k: v for k, v in f.items() if v},
                                  sort=sort, desc=desc, n_all=len(allrows), n_head=len(head), n_cands=len(cands),
                                  done=sum(s in done for s in cands), atodo=[s for s in cands if s not in done],
                                  by_group=by_group, by_timing=by_timing, tallies=tallies, caveats=caveats, chart=chart, chart_colours=chart_colours, chart_dgroups=chart_dgroups,
                                  groups=Groups.load().order["sensor"], timings=TIMING_LABELS, roles=accuracy.ROLES,
                                  evaluations=accuracy.EVALUATIONS, vmodels=vision.MODELS, vdefault=vision.model(),
                                  json=json, n_verified=sum(r["status"] == "verified" for r in allrows),
                                  n_papers=len({r["paper_id"] for r in allrows}),
                                  n_empty=len(done) - len({r["paper_id"] for r in allrows}),
                                  shortcols=list(accuracy.SHORT))


@app.route("/accuracy.csv")
def accuracy_csv():
    """The accuracy table as a spreadsheet (the same filters as the page)."""
    import csv
    import io
    from . import accuracy
    con = db()
    f = {k: (request.args.get(k) or "").strip() for k in ACC_FILTERS}
    rows = accuracy_rows(con, f, nobeam=beam_excluded())
    cols = ["year", "title", "slug", "defects", "sensors", "groups", "timings"] + accuracy.COLUMNS + ["other_metrics", "caveats", "status", "problems"]
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(cols)
    for r in rows:
        other = "; ".join(f"{m['name'] or m['metric']}: {m['printed']}" for m in json.loads(r["metrics"] or "[]")
                          if m["metric"] not in accuracy.SHORT)
        w.writerow([other if c == "other_metrics" else "; ".join(json.loads(r[c] or "[]")) if c == "caveats"
                    else "; ".join(r[c]) if isinstance(r.get(c), list) else r.get(c) for c in cols])
    return Response(buf.getvalue(), mimetype="text/csv",
                    headers={"Content-Disposition": "attachment; filename=detection-accuracy.csv"})


@app.route("/triage/estimate", methods=["POST"])
def triage_estimate():
    from . import extract, triage
    slugs = [s for s in request.values.getlist("slug") if re.fullmatch(r"[a-z0-9-]+", s)]
    tokens, cost = triage.estimate(slugs) if slugs else (0, 0.0)
    return jsonify(papers=len(slugs), tokens=tokens, cost=round(cost, 3), model=triage.model(),
                   credentials=extract.has_credentials())


@app.route("/equipment")
def equipment_view():
    """Every piece of equipment found, grouped by kind, then by make and model, with the papers that used it."""
    from . import equipment
    from .verify import compact
    con = db()
    f = {k: (request.args.get(k) or "").strip() for k in ("category", "q", "named", "verified")}
    view = request.args.get("view", "kind")
    view = view if view in ("kind", "type", "list") else "kind"
    sort = request.args.get("sort", "kind")
    sort = sort if sort in ("kind", "type", "make", "model", "papers") else "kind"
    desc = request.args.get("desc") == "1"
    sql = ("SELECT e.*, p.slug, p.title, p.year, s.name sensor FROM equipment e JOIN papers p ON p.id = e.paper_id "
           "LEFT JOIN terms s ON s.id = e.sensor_id WHERE 1")
    params = []
    if f["category"]:
        sql += " AND e.category = ?"; params.append(f["category"])
    if f["q"]:
        sql += " AND (e.what LIKE ? OR e.manufacturer LIKE ? OR e.model LIKE ? OR e.details LIKE ?)"; params += [f"%{f['q']}%"] * 4
    if f["named"]:
        sql += " AND e.model IS NOT NULL"
    if f["verified"]:
        sql += " AND e.status = 'verified'"
    if beam_excluded():
        sql += " AND p.wire_beam = 0"
    rows = con.execute(sql, params).fetchall()
    from collections import Counter
    # the same make or model spelled differently is one group ("FLIR" / "Flir", "TPS 4000" / "TransPuls Synergic 4000")
    maker_n = Counter(equipment.brand_key(r["maker"]) for r in rows if r["maker"])
    known = {k for k, n in maker_n.items() if n >= 2 and len(k) >= 3}
    spell = {}                                    # brand key -> its spellings, so each make shows its most common one
    for r in rows:
        if r["maker"]:
            spell.setdefault(equipment.brand_key(r["maker"]), Counter())[r["maker"]] += 1
    groups = {}
    for r in rows:
        maker, model = equipment.split_brand(r["maker"], r["model"], known)
        bk = equipment.brand_key(maker)
        mk = equipment.model_key(bk, model)
        key = (r["category"], bk, mk, "" if mk else (r["type"] or r["what"]).lower())
        g = groups.setdefault(key, {"category": r["category"], "maker": maker, "model": model,
                                    "makers": Counter(), "models": Counter(),
                                    "whats": {}, "uses": [], "papers": set(), "verified": 0})
        if maker:
            g["makers"][maker] += 1
        if model:
            g["models"][model] += 1
        g["whats"][r["what"]] = g["whats"].get(r["what"], 0) + 1
        if r["type"]:
            g.setdefault("types", {})[r["type"]] = g.setdefault("types", {}).get(r["type"], 0) + 1
        g["uses"].append(r)
        g["papers"].add(r["slug"])
        g["verified"] += r["status"] == "verified"
    by_cat = {}
    for g in groups.values():
        # shown as the spelling most papers use (for a make: across all its models)
        g["maker"] = spell[equipment.brand_key(g["makers"].most_common(1)[0][0])].most_common(1)[0][0] if g["makers"] else None
        g["model"] = g["models"].most_common(1)[0][0] if g["models"] else None
        g["spellings"] = [m for m in g["models"] if m != g["model"]] + [m for m in g["makers"] if m != g["maker"]]
        g["what"] = max(g["whats"], key=g["whats"].get)
        # the standard type the model picked (so "CMT power source" and "GMAW welding machine" meet)
        g["type"] = max(g["types"], key=g["types"].get) if g.get("types") else g["what"].capitalize()
        g["label"] = equipment.CATEGORIES.get(g["category"], g["category"])
        by_cat.setdefault(g["category"], []).append(g)
    cat_order = {k: i for i, k in enumerate(equipment.CATEGORIES)}
    # by type: types in kind order, each with its makes and models
    by_type = {}
    for g in groups.values():
        by_type.setdefault((cat_order.get(g["category"], 99), g["type"].lower()), []).append(g)
    types = []
    for (_, _), gs in sorted(by_type.items()):
        gs.sort(key=lambda g: (g["model"] is None, -len(g["papers"]), (g["maker"] or "~").lower()))
        # pies: papers per make, and per model (a paper using two makes counts for each)
        brands, models = Counter(), Counter()
        for g in gs:
            brands[g["maker"] or "make not named"] += len(g["papers"])
            models[(f"{g['maker']} {g['model']}" if g["maker"] and not g["model"].lower().startswith(g["maker"].lower())
                    else g["model"]) if g["model"] else "model not named"] += len(g["papers"])
        types.append({"type": gs[0]["type"], "label": gs[0]["label"], "groups": gs,
                      "papers": len(set().union(*(g["papers"] for g in gs))),
                      "brand_pie": pie(list(brands.items()), r=70), "model_pie": pie(list(models.items()), r=70),
                      "unnamed": {"brand": brands.get("make not named", 0), "model": models.get("model not named", 0)}})
    # the flat list, sorted by the column picked
    keys = {"kind": lambda g: (cat_order.get(g["category"], 99), g["type"].lower(), (g["maker"] or "~").lower()),
            "type": lambda g: (g["type"].lower(), (g["maker"] or "~").lower(), g["model"] or ""),
            "make": lambda g: ((g["maker"] or "~").lower(), g["model"] or "", g["type"].lower()),
            "model": lambda g: (g["model"] is None, (g["model"] or "").lower(), (g["maker"] or "").lower()),
            "papers": lambda g: (-len(g["papers"]), g["type"].lower())}
    flat = sorted(groups.values(), key=keys[sort], reverse=desc)
    for c in by_cat.values():
        c.sort(key=lambda g: (g["model"] is None, -len(g["papers"]), (g["maker"] or "~").lower(), g["what"]))
    cats = [(k, label, by_cat[k]) for k, label in equipment.CATEGORIES.items() if k in by_cat]
    total = con.execute("SELECT count(*) FROM papers").fetchone()[0]
    done = con.execute("SELECT count(*) FROM papers WHERE equipment_on IS NOT NULL").fetchone()[0]
    eq_todo = [r[0] for r in con.execute("SELECT slug FROM papers WHERE equipment_on IS NULL ORDER BY slug")]
    eq = "equipment e JOIN papers p ON p.id = e.paper_id" + (" AND p.wire_beam = 0" if beam_excluded() else "")
    counts = {r[0]: r[1] for r in con.execute(f"SELECT e.category, count(*) FROM {eq} GROUP BY e.category")}
    named = con.execute(f"SELECT count(*) FROM {eq} WHERE e.model IS NOT NULL").fetchone()[0]
    n_all = con.execute(f"SELECT count(*) FROM {eq}").fetchone()[0]
    return render_template("page.html", tab="equipment", cats=cats, f=f, total=total, done=done, eq_todo=eq_todo,
                                  counts=counts, labels=equipment.CATEGORIES, n_rows=len(rows), named=named,
                                  n_all=n_all, eq_model=equipment.model(), json=json, view=view, sort=sort,
                                  desc=desc, types=types, flat=flat)


@app.route("/authors")
def authors_view():
    """Which universities and authors the papers come from."""
    from . import authors as au
    con = db()
    f = {k: (request.args.get(k) or "").strip() for k in ("type", "country", "examples", "since")}
    if "type" not in request.args:
        f["type"] = "education"                    # universities, unless another kind is picked
    if f["type"] == "all":
        f["type"] = ""
    show_all = request.args.get("all") == "1"
    inst_id, author_id = request.args.get("inst"), request.args.get("author")
    detail = None
    if inst_id:
        i = con.execute("SELECT * FROM institutions WHERE id = ?", (inst_id,)).fetchone()
        if i:
            detail = {"kind": "inst", "row": i, "papers": au.papers_of(con, institution=inst_id),
                      "people": au.authors_at(con, inst_id)}
    elif author_id:
        a = con.execute("SELECT * FROM authors WHERE id = ?", (author_id,)).fetchone()
        if a:
            places = con.execute(
                "SELECT i.id, i.name, i.country, count(DISTINCT x.paper_id) n FROM paper_authors pa JOIN "
                "paper_author_institutions x ON x.paper_id = pa.paper_id AND x.position = pa.position JOIN institutions i "
                "ON i.id = x.institution_id WHERE pa.author_id = ? GROUP BY i.id ORDER BY n DESC", (author_id,)).fetchall()
            detail = {"kind": "author", "row": a, "papers": au.papers_of(con, author=author_id), "places": places}
    stats = {"papers": con.execute("SELECT count(*) FROM papers").fetchone()[0],
             "with": con.execute("SELECT count(DISTINCT paper_id) FROM paper_authors").fetchone()[0],
             "authors": con.execute("SELECT count(*) FROM authors").fetchone()[0],
             "insts": con.execute("SELECT count(*) FROM institutions").fetchone()[0],
             "no_doi": con.execute("SELECT count(*) FROM papers WHERE doi IS NULL").fetchone()[0],
             "todo": len(au.to_do(con))}
    limit = None if show_all else 40
    insts = au.top_institutions(con, f, limit)
    people = au.top_authors(con, f, limit)
    ctry = au.countries(con, {k: v for k, v in f.items() if k in ("examples", "since")})
    return render_template("page.html", tab="authors", f=f, insts=insts, people=people, ctry=ctry, stats=stats,
                                  detail=detail, show_all=show_all, types=au.TYPES, country=au.country,
                                  top_i=max([r["papers"] for r in insts] or [1]), top_a=max([r["papers"] for r in people] or [1]))


@app.route("/backup")
def backup_view():
    from . import backup
    con = db()
    sizes = {k: backup.size_of(con, {k}) for k, *_ in backup.SECTIONS}
    core = backup.size_of(con, set())
    return render_template("page.html", tab="backup", sections=backup.SECTIONS, sizes=sizes, core=core,
                                  dest=backup.default_folder(), history=backup.history()[:10], f={})


@app.post("/backup/choose")
def backup_choose():
    """Open the macOS folder picker (the explorer runs on this Mac) and return the folder chosen."""
    from . import backup
    path = backup.choose_folder()
    if not path:
        return jsonify(cancelled=True)
    import shutil
    return jsonify(path=path, free=shutil.disk_usage(path).free)


@app.post("/jobs/<job_id>/stop")
def stop_job(job_id):
    """Ask a running job to stop: reference lookups, free-copy checks and extractions (Claude or local) listen.
    What's finished is kept; items already being worked on finish and are kept too."""
    job = JOBS.get(job_id) or abort(404)
    job["stop"] = True
    return jsonify(ok=True)


@app.get("/batches/status")
def batches_status():
    """How far the open batches have got (asks the API; changes nothing)."""
    from . import batches
    msgs = []
    return jsonify(batches=batches.status(log=msgs.append), errors=msgs)


@app.post("/batches/<batch_id>/cancel")
def batches_cancel(batch_id):
    from . import batches
    msgs = []
    ok = batches.cancel(batch_id, log=msgs.append)
    return jsonify(ok=ok, message=" ".join(msgs))


@app.get("/jobs/active")
def jobs_active():
    """Running and queued jobs, and the ones that finished in the last minute, for the bar under the menu."""
    now = time.time()
    def waiting_for(j):
        if j["status"] != "queued":
            return ""
        g = JOB_GROUPS.get(j["action"])
        ahead = [o for o in JOBS.values() if o["status"] == "running" and JOB_GROUPS.get(o["action"]) == g]
        return f"waits for: {ahead[0]['label']}" if ahead else ""

    out = [{"id": j["id"], "label": j["label"], "status": j["status"], "current": j["current"] or waiting_for(j), "n": j.get("n"),
            "stoppable": not j.get("stop") and (j["action"] in ("pile_fetch", "find", "pile_api") or (j["action"] in ("extract", "equipment", "triage", "vision", "audio", "accuracy", "datasets", "relevance", "causelinks", "causalpass", "causalcheck", "consequences", "adjacent_run", "adjacent_fetch", "crosscheck", "similar_embed") and j.get("backend") != "claude-batch") or j["action"] in ("backup", "authors")),
            "last": (j["log"] or [""])[-1][:200], "finished": j.get("finished")}
           for j in sorted(JOBS.values(), key=lambda j: j["started"])
           if j["status"] in ("queued", "running") or (j.get("finished") and now - j["finished"] < 60)]
    return jsonify(jobs=out, running=sum(j["status"] in ("queued", "running") for j in out))


@app.get("/jobs")
def jobs_view():
    return render_template("page.html", tab="jobs", history=_job_history(), now=time.time(), f={}, json=json)


@app.get("/jobs/<job_id>")
def job_status(job_id):
    job = JOBS.get(job_id)
    if not job:
        f = JOB_DIR / f"{job_id}.json"
        if not (re.fullmatch(r"[0-9a-f]{8}", job_id) and f.exists()):
            abort(404)
        job = json.loads(f.read_text()) | {"refs": [], "slugs": [], "pile": []}
        if job["status"] in ("queued", "running"):
            job["status"] = "interrupted"
    if request.args.get("full"):
        return jsonify({k: job.get(k) for k in ("id", "label", "status", "current", "started", "finished", "n")} | {"log": job["log"]})
    return jsonify({k: job.get(k, []) for k in ("id", "label", "status", "current", "slugs", "refs", "pile")}
                   | {"log": job["log"][-12:], "stoppable": not job.get("stop") and (job["action"] in ("pile_fetch", "find", "pile_api") or (
                       job["action"] in ("extract", "equipment", "triage", "vision", "audio", "accuracy", "datasets", "relevance", "causelinks", "causalpass", "causalcheck", "consequences", "adjacent_run", "adjacent_fetch", "crosscheck", "similar_embed") and job.get("backend") != "claude-batch") or job["action"] in ("backup", "authors"))})


@app.route("/pdf/<path:name>")
def pdf(name):
    if not (PDF_DIR / name).is_file():
        abort(404)
    return send_from_directory(PDF_DIR, name)


PAGE = r"""
<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Paper Defects Explorer</title>
<style>
:root{--pie-1:#2a78d6;--pie-2:#eb6834;--pie-3:#1baf7a;--pie-4:#eda100;--pie-5:#e87ba4;--pie-6:#008300;--pie-7:#6250d6;--pie-8:#e34948;--pie-rest:#9aa1ab;--bg:#f6f7f9;--panel:#fff;--ink:#1b1f24;--muted:#5d6672;--line:#e2e5ea;--accent:#2f6fde;--accent-soft:#e6eefc;
--ok:#1f8a4c;--ok-soft:#e3f4ea;--warn:#a86400;--warn-soft:#fbf0dc;--bad:#b42318;--bad-soft:#fde7e5;--chip:#eef0f3}
@media (prefers-color-scheme:dark){:root{--pie-1:#3987e5;--pie-2:#d95926;--pie-3:#199e70;--pie-4:#c98500;--pie-5:#d55181;--pie-6:#0ca30c;--pie-7:#9085e9;--pie-8:#e66767;--pie-rest:#6b737e;--bg:#121417;--panel:#1b1e23;--ink:#e7eaee;--muted:#9aa3ad;--line:#2c3138;--accent:#7aa7ff;
--accent-soft:#1f2b44;--ok:#5cc98c;--ok-soft:#173225;--warn:#e0a54a;--warn-soft:#3a2c14;--bad:#ff8a80;--bad-soft:#3d1c1a;--chip:#262a31}}
*{box-sizing:border-box} body{margin:0;font:14px/1.45 -apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif;background:var(--bg);color:var(--ink)}
a{color:var(--accent);text-decoration:none} a:hover{text-decoration:underline}
header{display:flex;align-items:center;gap:24px;padding:14px 24px;background:var(--panel);border-bottom:1px solid var(--line);position:sticky;top:0;z-index:5}
header h1{font-size:16px;margin:0;font-weight:650;white-space:nowrap} nav{display:flex;flex-wrap:wrap;gap:2px}
nav a{padding:6px 9px;border-radius:8px;color:var(--muted);font-weight:550;white-space:nowrap}
nav a.on{background:var(--accent-soft);color:var(--accent)}
.wrap{display:grid;grid-template-columns:220px minmax(0,1fr);gap:16px;padding:16px 20px;max-width:1400px;margin:0 auto}
.wrap.full{grid-template-columns:minmax(0,1fr)}
aside{background:var(--panel);border:1px solid var(--line);border-radius:12px;padding:12px 14px;align-self:start;position:sticky;top:64px;max-height:calc(100vh - 80px);overflow:auto}
aside label{display:block;font-size:11px;font-weight:600;color:var(--muted);margin:9px 0 3px;text-transform:uppercase;letter-spacing:.03em}
aside select,aside input[type=text]{width:100%;padding:7px 8px;border:1px solid var(--line);border-radius:8px;background:var(--bg);color:var(--ink);font:inherit}
aside .row{display:flex;gap:8px;margin-top:16px} button,.btn{padding:7px 12px;border-radius:8px;border:1px solid var(--accent);background:var(--accent);color:#fff;font:inherit;cursor:pointer}
.btn.ghost{background:transparent;color:var(--accent)}
.count{color:var(--muted);margin:0 0 12px}
.card{background:var(--panel);border:1px solid var(--line);border-radius:12px;padding:16px 18px;margin-bottom:14px}
.card h2{font-size:16px;margin:0 0 2px} .card .sub{color:var(--muted);font-size:13px}
.chips{display:flex;flex-wrap:wrap;gap:6px;margin:10px 0}
.chip{background:var(--chip);border-radius:999px;padding:2px 10px;font-size:12px}
.b{border-radius:999px;padding:2px 9px;font-size:11.5px;font-weight:600;white-space:nowrap}
.b.ok{background:var(--ok-soft);color:var(--ok)} .b.warn{background:var(--warn-soft);color:var(--warn)} .b.bad{background:var(--bad-soft);color:var(--bad)}
.b.info{background:var(--accent-soft);color:var(--accent)} .b.mute{background:var(--chip);color:var(--muted)}
table{width:100%;border-collapse:collapse;font-size:13px} th{text-align:left;color:var(--muted);font-weight:600;font-size:12px;border-bottom:1px solid var(--line);padding:6px 8px}
td{border-bottom:1px solid var(--line);padding:7px 8px;vertical-align:top;overflow-wrap:anywhere}
details{margin-top:10px} summary{cursor:pointer;color:var(--accent);font-weight:550}
.fact{margin:10px 0 0;padding-left:12px;border-left:3px solid var(--line)}
.fact .k{font-size:11px;text-transform:uppercase;color:var(--muted);letter-spacing:.04em}
blockquote{margin:4px 0;padding:6px 10px;background:var(--bg);border-radius:6px;font-style:italic;color:var(--ink)}
.note{font-size:12px;color:var(--muted)}
.matrix{overflow:auto;background:var(--panel);border:1px solid var(--line);border-radius:12px;padding:12px}
.matrix th.v{writing-mode:vertical-rl;transform:rotate(180deg);height:220px;white-space:nowrap;vertical-align:bottom;text-align:left;padding:8px 4px}
.matrix th.v .cat{display:block}
.matrix td.c{text-align:center;min-width:34px;font-weight:600} .matrix td.c a{display:block;color:var(--ink)}
.empty{color:var(--line)}
.actions{display:flex;flex-wrap:wrap;gap:8px;align-items:center;margin-bottom:12px}
button.ghost{background:transparent;color:var(--accent)}
a.mini.on{background:var(--accent);color:#fff}
a.mini{display:inline-block;padding:1px 8px;border:1px solid var(--accent);border-radius:999px;font-size:12px}
.cat{font-size:10px;color:var(--muted)}
.tabs{display:flex;gap:6px;margin-bottom:12px} .tabs a{padding:5px 10px;border-radius:8px;border:1px solid var(--line);color:var(--muted)}
.tabs a.on{border-color:var(--accent);color:var(--accent);background:var(--accent-soft)}
td .b{display:inline-block}
.b.has-tip,th.has-tip,aside label.has-tip{cursor:help}
.gloss td:first-child{white-space:nowrap;font-weight:600;width:1%;padding-right:18px} .gloss tr.hide{display:none}
.flow{margin:0;padding-left:20px} .flow li{margin:3px 0}
header nav{flex:1} .helplink{padding:6px 10px;border-radius:8px;color:var(--muted);font-weight:550;border:1px solid var(--line)}
.helplink.on{background:var(--accent-soft);color:var(--accent);border-color:var(--accent)}
.count-pill.run{background:var(--warn)}
#jobbar{max-width:1400px;margin:10px auto 0;padding:0 20px;display:grid;gap:6px}
#jobbar .jb{display:flex;flex-wrap:wrap;gap:10px;align-items:center;background:var(--panel);border:1px solid var(--line);border-left:4px solid var(--accent);border-radius:10px;padding:8px 12px;font-size:13px}
#jobbar .jb.done{border-left-color:var(--ok)} #jobbar .jb.error,#jobbar .jb.interrupted{border-left-color:var(--bad)}
#jobbar .jb .last{color:var(--muted);flex:1;min-width:200px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.joblog{max-height:420px;overflow:auto;font-size:11.5px;background:var(--bg);padding:8px;border-radius:6px;white-space:pre-wrap;margin:8px 0 0}
.count-pill{display:inline-block;min-width:18px;padding:0 6px;border-radius:999px;background:var(--accent);color:#fff;font-size:11px;line-height:17px;text-align:center}
.stepbar{display:flex;flex-wrap:wrap;gap:6px;align-items:center;max-width:1400px;margin:12px auto 0;padding:0 20px;font-size:13px}
.stepbar a{padding:4px 10px;border-radius:999px;color:var(--muted);border:1px solid var(--line)}
.stepbar a:first-child{border:0;padding-left:0;margin-right:6px}
.stepbar a.on{background:var(--accent);color:#fff;border-color:var(--accent)}
.sn{display:inline-block;margin-right:5px;font-weight:700}
.steps{display:grid;gap:12px;max-width:980px}
.step{display:grid;grid-template-columns:42px minmax(0,1fr);gap:14px;align-items:start}
.step .n{width:34px;height:34px;border-radius:50%;display:grid;place-items:center;font-weight:700;background:var(--accent-soft);color:var(--accent)}
.step.done .n{background:var(--ok-soft);color:var(--ok)}
.step h2{margin:2px 0 4px} .step p{margin:0 0 10px;color:var(--muted)} .step .big{font-size:22px;font-weight:700;color:var(--ink)}
.step .actions{margin:0}
@media (max-width:680px){.step{grid-template-columns:1fr}.step .n{display:none}}
#gm th.dg,#gm th.sg{cursor:pointer;user-select:none}
#gm th.dg{white-space:nowrap;font-weight:600}
#gm th.dm{white-space:nowrap;font-weight:400;padding-left:22px;color:var(--muted)}
#gm th.sg{background:color-mix(in srgb, var(--accent) 8%, transparent)}
#gm td.sg{border-left:1px solid var(--line)}
#gm tr.dgrow th, #gm tr.dgrow td{border-top:1px solid var(--line)}
#gm .tw{display:inline-block;width:1em;color:var(--accent)}
#gm td.dpct{text-align:right;font-size:12px;font-weight:600;color:var(--accent);padding:4px 8px 4px 2px;white-space:nowrap}
#gm td.dpct.mem{font-weight:400;color:var(--muted)}
.pies{display:flex;flex-wrap:wrap;gap:14px;margin-top:14px}
.pie{flex:1 1 380px;min-width:0} .pie h3{margin:0 0 4px}
.piebody{display:flex;flex-wrap:wrap;gap:16px;align-items:flex-start}
.pie svg{flex:none;max-width:100%} .pie path{stroke:var(--panel);stroke-width:2;stroke-linejoin:round}
.pie text{font-size:11px;font-weight:700;fill:var(--ink);stroke:var(--panel);stroke-width:3px;paint-order:stroke;text-anchor:middle;dominant-baseline:central;pointer-events:none}
.pie table.legend{border-collapse:collapse;font-size:13px} .pie .legend td{padding:2px 6px;border:0}
.pie .legend td:nth-child(n+2){text-align:right;font-variant-numeric:tabular-nums;color:var(--muted)}
.pie .legend tr.sub td{font-size:12px;color:var(--muted)} .pie .legend tr.sub td:first-child{padding-left:26px}
.pie .sw{display:inline-block;width:12px;height:12px;border-radius:3px;margin-right:8px;vertical-align:-1px}
.glance{display:flex;flex-wrap:wrap;gap:18px;align-items:flex-start} .glance table{width:auto;font-size:13px}
.glance td.num{text-align:right;font-variant-numeric:tabular-nums}
.camtable{overflow:auto} .camtable table{font-size:13px;min-width:1700px} .camtable td{vertical-align:top} .camtable td.nw{white-space:nowrap}
.camtable td:first-child{min-width:240px} .camtable td:nth-child(2){min-width:150px}
.camtable td:nth-child(5),.camtable td:nth-child(8),.camtable td:nth-child(9),.camtable td:nth-child(10){min-width:130px} .camtable td:nth-child(7){min-width:110px} .camtable td:nth-child(12){min-width:200px}
.mictable td:nth-child(2){min-width:170px} .mictable td:nth-child(5){min-width:150px} .mictable td:nth-child(8){min-width:200px}
.mictable td:nth-child(9){min-width:200px} .mictable td:nth-child(12){min-width:220px} .mictable td:nth-child(10),.mictable td:nth-child(11){min-width:120px}
.seg{display:inline-flex;align-items:center;gap:4px;margin-right:12px} .seg button{padding:4px 10px;border:1px solid var(--line);border-radius:8px;background:var(--bg);color:var(--muted);font:inherit;font-size:13px;cursor:pointer}
.seg button.on{background:var(--accent-soft);color:var(--accent);border-color:transparent;font-weight:600}
.acclegend{display:flex;align-items:center;gap:6px;flex-wrap:wrap} .acclegend .sw{display:inline-block;width:14px;height:10px;border-radius:0 4px 4px 0;background:var(--c,var(--pie-1));margin-left:8px}
.acclegend .sw.weak,.accbar.weak i{background:repeating-linear-gradient(135deg,var(--c) 0 2px,transparent 2px 5px);box-shadow:inset 0 0 0 1px var(--c)}
.acclegend .key{white-space:nowrap;display:inline-flex;align-items:center;gap:5px} .acclegend .sw.med{width:2px;height:12px;border-radius:0;background:var(--ink)}
#accchart{position:relative}
.accaxis,.accrow{display:grid;grid-template-columns:minmax(140px,300px) minmax(0,1fr) 64px;gap:10px;align-items:center}
.accaxis .ticks{position:relative;height:16px;font-size:11px;color:var(--muted)} .accaxis .ticks span{position:absolute;transform:translateX(-50%)}
.accaxis .ticks span:first-child{transform:none} .accaxis .ticks span:last-child{transform:translateX(-100%)}
.acccat{margin:0 0 4px;font-size:13px}
.accsec{display:grid;grid-template-columns:minmax(0,1fr) 220px;gap:20px;align-items:start;margin-top:12px;padding-top:10px;border-top:1px solid var(--line)}
.accsec.top{margin-top:0;padding-top:0;border-top:0}
.accpie{font-size:12px;position:sticky;top:110px} .accpie svg{display:block;width:120px;height:120px;margin:6px 0}
.accpie .slice{stroke:var(--panel);stroke-width:2;stroke-linejoin:round} .accpie .slice:hover{opacity:.85}
.pielegend{width:100%;font-size:12px} .pielegend td{padding:1px 4px 1px 0;border:0;vertical-align:top} .pielegend td.num{text-align:right;font-variant-numeric:tabular-nums;white-space:nowrap}
.pielegend .sw{display:inline-block;width:10px;height:10px;border-radius:2px;background:var(--c);margin-right:6px;vertical-align:-1px}
@media (max-width:900px){.accsec{grid-template-columns:minmax(0,1fr)} .accsec.top .pie-head{display:none} .accpie{position:static;display:grid;grid-template-columns:120px minmax(0,1fr);gap:4px 14px;align-items:start} .accpie>.note{grid-column:1 / -1} .accpie svg{margin:0}}
.accrow{padding:2px 0;color:var(--ink);text-decoration:none;border-radius:6px} .accrow:hover{background:var(--bg)}
.acclab{font-size:12px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.acctrack{position:relative;height:18px;background:repeating-linear-gradient(90deg,var(--line) 0 1px,transparent 1px 25%) 0 0/calc(100% - 1px) 100% no-repeat,linear-gradient(90deg,transparent calc(100% - 1px),var(--line) 0)}
.accbar{position:absolute;left:0;top:3px;height:12px;display:flex;flex-direction:column;gap:1px} .accbar i{flex:1;min-height:2px;background:var(--c);border-radius:0 4px 4px 0}
.accmed{position:absolute;top:1px;width:2px;height:16px;margin-left:-1px;background:var(--ink);opacity:.55}
.accval{font-size:12px;font-variant-numeric:tabular-nums;text-align:right}
.acctip{position:absolute;z-index:10;max-width:340px;padding:8px 10px;background:var(--panel);border:1px solid var(--line);border-radius:8px;box-shadow:0 4px 16px rgba(0,0,0,.15);font-size:12px;pointer-events:none}
.acctip b{display:block;margin-bottom:4px}
@media (max-width:600px){.accaxis,.accrow{grid-template-columns:minmax(0,1fr) 56px;row-gap:0} .acclab{grid-column:1 / -1}
.accaxis>span:first-child{display:none}}
.issuepie{display:flex;gap:24px;align-items:flex-start;flex-wrap:wrap} .issuepie svg{flex:none}
.relhero{display:flex;align-items:baseline;gap:12px;margin:0 0 12px;flex-wrap:wrap} .relhero .big{font-size:40px;font-weight:700;line-height:1;font-variant-numeric:tabular-nums}
.adjform{display:grid;gap:10px} .adjform form{display:grid;gap:8px}
.adjform input[type=text],.adjform input[type=url],.adjform select,.adjform textarea,.adjfilters select,.adjfilters input[type=text]{padding:6px 8px;border:1px solid var(--line);border-radius:8px;background:var(--bg);color:var(--ink);font:inherit;min-width:0}
#adjtopic{width:100%;font-size:1.02rem;padding:9px 10px}
.adjrow{display:flex;flex-wrap:wrap;gap:8px;align-items:center}
.adjgrid{display:grid;grid-template-columns:repeat(auto-fit,minmax(180px,1fr));gap:8px;margin-top:8px} .adjgrid textarea{grid-column:1/-1}
.adjglance{display:flex;flex-wrap:wrap;gap:12px 28px;align-items:flex-start}
.adjchips{display:flex;flex-wrap:wrap;gap:6px;margin-top:4px} .adjchips.small{margin:6px 0 2px}
.adjchips .chip{display:inline-flex;gap:6px;align-items:center;padding:2px 9px;color:var(--ink);text-decoration:none;border:1px solid transparent}
.adjchips .chip.on{border-color:var(--accent);color:var(--accent)} .adjchips .chip b{font-variant-numeric:tabular-nums}
.adjchips .chip.t-methods{background:var(--accent-soft);color:var(--accent)} .adjchips .chip.t-defects{background:var(--warn-soft);color:var(--warn)}
.adjlist{display:grid;gap:10px}
.adjitem{display:grid;gap:6px} .adjitem h3{margin:0;font-size:1.02rem;line-height:1.35} .adjitem p{margin:0;max-width:85ch}
.adjitem.hidden-item{opacity:.6}
.adjhead{display:flex;flex-wrap:wrap;gap:6px 10px;align-items:center}
.adjwhy{color:var(--ink)} .adjfoot details{display:inline} .adjfoot .q{color:var(--muted);margin:4px 0 0}
.adjnotes{display:flex;gap:10px;align-items:flex-start} .adjnotes textarea{flex:1;min-width:0;padding:5px 7px;border:1px solid var(--line);border-radius:8px;background:var(--bg);color:var(--ink);font:inherit;font-size:13px;resize:vertical}
.adjnotes textarea.saved{border-color:var(--ok)}
.adjpower{display:flex;flex-wrap:wrap;align-items:center;gap:10px 16px;padding:14px 16px;margin:0 0 14px;border-radius:12px;border:1px solid var(--line)}
.adjpower.on{background:var(--ok-soft)} .adjpower.off{background:var(--chip)}
.adjpowerbtn{font-size:1.15em;font-weight:600;padding:14px 26px;border-radius:12px;min-width:min(100%,19em)}
.adjpower.on .adjpowerbtn{background:#b42318;border-color:#b42318;color:#fff} .adjpower.off .adjpowerbtn{background:#1f7a44;border-color:#1f7a44;color:#fff}
.adjpower span{flex:1 1 18em}
.adjagent{display:grid;gap:10px} .adjagent form{display:grid;gap:8px}
.adjagenthead{display:flex;flex-wrap:wrap;gap:8px 12px;align-items:center} .adjagenthead .note{margin-left:auto}
.adjagent textarea,.adjagent select,.adjnum,.adjsearches select{padding:5px 7px;border:1px solid var(--line);border-radius:8px;background:var(--bg);color:var(--ink);font:inherit;min-width:0}
.adjagent textarea{width:100%;box-sizing:border-box;resize:vertical} .adjnum{width:5.5em;margin-left:4px}
.adjtog{display:inline-flex;gap:6px;align-items:center;font-size:13px}
.adjagent details>summary{cursor:pointer;padding:4px 0}
.adjsearches tr.off td{opacity:.55} .adjsearches select{font-size:12px;padding:2px 4px}
.adjsuglist{display:grid;gap:6px;margin-top:8px} .adjsug{display:flex;flex-wrap:wrap;gap:6px 12px;align-items:center;padding:8px 10px;border:1px solid var(--line);border-radius:8px}
.adjsug>div{flex:1 1 280px;min-width:0}
.adjcopy{margin:0} .adjcopy b{font-weight:600}
.adjrate{display:inline-flex;gap:10px;white-space:nowrap} .adjrate .linkbtn.on{color:var(--accent);font-weight:600}
.adjlookups{font-size:13px;width:100%} .adjlookups td,.adjlookups th{padding:5px 10px;text-align:left;border-bottom:1px solid var(--line)} .adjlookups .num{font-variant-numeric:tabular-nums;white-space:nowrap}
.xcform{display:flex;flex-wrap:wrap;gap:10px;align-items:flex-end}
.xcform label{display:flex;flex-direction:column;gap:3px;font-size:12px;color:var(--muted)}
.xcform select,.xcform input{padding:6px 8px;border:1px solid var(--line);border-radius:8px;background:var(--bg);color:var(--ink);font:inherit;font-size:14px;max-width:340px}
.xcform input{width:80px}
.adjswitch{display:inline-flex;border:1px solid var(--line);border-radius:8px;overflow:hidden;margin:0 0 10px}
.adjswitch a{padding:5px 14px;color:var(--ink);text-decoration:none;background:var(--bg)} .adjswitch a+a{border-left:1px solid var(--line)} .adjswitch a.on{background:var(--accent);color:#fff}
.cwkey.awdash{background:repeating-linear-gradient(90deg,var(--c) 0 6px,transparent 6px 9px)}
.awdot{display:inline-block;width:10px;height:10px;border-radius:50%;vertical-align:-1px}
.cwlegend.awcols{grid-template-columns:1fr 1fr} .cwlegend.awcols .cwcol:first-child{text-align:right;padding-right:22%} .cwlegend.awcols .cwcol:last-child{text-align:left;padding-left:22%}
#awsvg{width:100%;height:calc(100vh - 250px);min-height:460px;display:block;cursor:grab}
#awsvg text{font-size:11px;fill:var(--ink);paint-order:stroke;stroke:var(--panel);stroke-width:3px;pointer-events:none}
#awsvg .cnt{font-size:9px;font-weight:700;fill:var(--panel);stroke:none;text-anchor:middle;dominant-baseline:central}
.exbar{gap:10px 18px} .exmaps,.exconn{display:flex;gap:8px;align-items:center;flex-wrap:wrap}
.exaddwrap{position:relative;display:flex;gap:6px;flex:1 1 320px;min-width:0} .exaddwrap input{flex:1;min-width:0}
.exsug{position:absolute;top:calc(100% + 4px);left:0;right:60px;z-index:30;display:flex;flex-direction:column;background:var(--panel);border-radius:10px;box-shadow:0 6px 18px rgba(0,0,0,.15)}
.exsug:empty{display:none} .exsug button{text-align:left;border:0;border-bottom:1px solid var(--line);background:none;color:var(--ink);font:inherit;font-size:13px;padding:6px 10px;cursor:pointer}
.exsug button:hover{background:var(--accent-soft)}
.exsw{display:inline-block;width:9px;height:9px;border-radius:50%;margin-right:5px;vertical-align:0}
#exsvg{width:100%;height:calc(100vh - 230px);min-height:480px;display:block;cursor:grab}
#exsvg text{font-size:11px;fill:var(--ink);paint-order:stroke;stroke:var(--panel);stroke-width:3px;pointer-events:none}
.exempty{position:absolute;top:45%;left:0;right:0;text-align:center;padding:0 20px;pointer-events:none}
.extoast{position:absolute;top:10px;left:50%;transform:translateX(-50%);background:var(--ink);color:var(--panel);padding:6px 12px;border-radius:8px;font-size:13px;pointer-events:none}
.exexpand,.exrow{display:flex;gap:6px;flex-wrap:wrap;align-items:center;margin:8px 0}
.exexpand select,.exrow input,.cwpanel textarea{padding:5px 7px;border:1px solid var(--line);border-radius:8px;background:var(--bg);color:var(--ink);font:inherit;min-width:0}
.exrow input{flex:1} .cwpanel textarea{width:100%;box-sizing:border-box;resize:vertical} .exremove{margin-left:auto;color:var(--bad)}
.exresearch{border-top:1px solid var(--line);margin:8px 0;padding-top:6px} .exresearch>summary{cursor:pointer;padding:2px 0}
.exresearch input[type=text]{width:100%;box-sizing:border-box;padding:5px 7px;border:1px solid var(--line);border-radius:8px;background:var(--bg);color:var(--ink);font:inherit;margin:6px 0}
.exresearch select{padding:5px 7px;border:1px solid var(--line);border-radius:8px;background:var(--bg);color:var(--ink);font:inherit;min-width:0;max-width:100%}
.exbusy{background:var(--accent-soft);color:var(--accent);border-radius:8px;padding:6px 8px;margin:6px 0}
.exlinks,.exrefs{padding-left:16px} .exrefs li{margin:4px 0}
.awrefs{border-top:1px solid var(--line);padding:6px 0;margin:6px 0} .awrefs>summary{cursor:pointer;padding:2px 0}
.awst{display:inline-block;font-size:11px;padding:1px 7px;border-radius:9px;white-space:nowrap}
.awst.gap{background:var(--warn-soft);color:var(--pie-2)} .awst.post{background:var(--warn-soft);color:var(--warn)}
.awst.done,.awst.waam{background:var(--chip);color:var(--muted)}
.cwkey{display:inline-block;width:18px;height:3px;border-radius:2px;background:var(--c);vertical-align:middle}
.cwkey.dash{background:repeating-linear-gradient(90deg,var(--muted) 0 4px,transparent 4px 7px)}
.cwdrop{position:relative} .cwdrop>summary{list-style:none;cursor:pointer;padding:6px 26px 6px 8px;border:1px solid var(--line);border-radius:8px;background:var(--bg);color:var(--ink);position:relative;white-space:nowrap}
.cwdrop>summary::-webkit-details-marker{display:none} .cwdrop>summary::after{content:'▾';position:absolute;right:9px;top:6px;color:var(--muted)}
.cwdroplist{position:absolute;z-index:30;top:calc(100% + 4px);left:0;min-width:260px;max-height:60vh;overflow:auto;background:var(--panel);border:1px solid var(--line);border-radius:10px;padding:10px 12px;box-shadow:0 6px 18px rgba(0,0,0,.15)}
.cwdroplist label{display:flex;gap:8px;align-items:center;padding:3px 0;cursor:pointer} .cwdroplist label .note{margin-left:auto;font-variant-numeric:tabular-nums}
.cwdropbtns{margin-bottom:6px}
.cwseg{display:flex;border:1px solid var(--line);border-radius:8px;overflow:hidden;margin:8px 0 4px}
.cwseg button{flex:1;border:0;background:var(--bg);color:var(--ink);font:inherit;font-size:12px;padding:5px 6px;cursor:pointer}
.cwseg button+button{border-left:1px solid var(--line)} .cwseg button.on{background:var(--accent);color:#fff}
.cwmodes{display:inline-flex;border:1px solid var(--line);border-radius:8px;overflow:hidden}
.cwmodes button{border:0;background:var(--bg);color:var(--ink);font:inherit;padding:6px 10px;cursor:pointer}
.cwmodes button+button{border-left:1px solid var(--line)} .cwmodes button.on{background:var(--accent);color:#fff}
.cwdlegend{position:absolute;top:8px;left:10px;right:10px;display:flex;flex-wrap:wrap;gap:4px 14px;pointer-events:none}
.cwdlegend .sw{display:inline-block;width:10px;height:10px;border-radius:50%;margin-right:5px;vertical-align:-1px}
.cwchart [hidden],.cwcontrols [hidden],.cwside [hidden]{display:none!important}
.cwcontrols{display:flex;flex-wrap:wrap;gap:10px 16px;align-items:center}
.cwcontrols select,.cwcontrols input[type=text]{padding:6px 8px;border:1px solid var(--line);border-radius:8px;background:var(--bg);color:var(--ink);font:inherit}
.cwslider{display:flex;align-items:center;gap:8px} .cwslider input{width:200px} .cwslider.small input{width:110px} .cwslider b{font-variant-numeric:tabular-nums}
.cwfocus{display:flex;gap:6px;align-items:center} .cwfocus input{width:210px}
.cwbody{display:grid;grid-template-columns:minmax(0,1fr) 340px;gap:12px;align-items:start}
.cwchart{padding:0;position:relative;overflow:hidden} #cwsvg{width:100%;height:calc(100vh - 250px);min-height:460px;display:block;cursor:grab}
.cwlegend{position:absolute;top:8px;left:0;right:0;display:grid;grid-template-columns:repeat(5,1fr);pointer-events:none;text-align:center}
.cwcol{font-size:11px;text-transform:uppercase;letter-spacing:.04em;color:var(--muted)}
.cwhint{position:absolute;left:10px;bottom:8px;background:var(--panel);padding:2px 6px;border-radius:6px}
.cwtip{position:absolute;pointer-events:none;background:var(--panel);border:1px solid var(--line);border-radius:8px;padding:6px 8px;max-width:300px;box-shadow:0 2px 8px rgba(0,0,0,.12)}
.cwside{display:flex;flex-direction:column;gap:12px} .cwfixes{font-size:13px} .cwfixes li{margin:3px 0}
.cwpanel{max-height:calc(100vh - 320px);min-height:400px;overflow:auto;font-size:13px}
.cwpanel .split{border:0;background:none;color:var(--muted);cursor:pointer;padding:0 4px;font:inherit} .cwpanel .split:hover{color:var(--bad)}
.cwmerge{display:flex;gap:6px;margin:6px 0 10px} .cwmerge input{flex:1;min-width:0;padding:5px 7px;border:1px solid var(--line);border-radius:8px;background:var(--bg);color:var(--ink);font:inherit}
.cwbusy{background:var(--accent-soft);color:var(--accent);border-radius:8px;padding:6px 8px;margin-bottom:8px} .cwpanel h3{margin:0 0 4px;font-size:15px}
.cwpanel ul{margin:4px 0 10px;padding-left:16px} .cwpanel li{margin:2px 0} .cwpanel .q{margin:4px 0 0;color:var(--muted)}
.cwpanel .ev{border-top:1px solid var(--line);padding:8px 0} .cwpanel .chain{font-size:12px;margin-top:3px}
.cwpanel button.linkbtn{text-align:left}
#cwsvg text{font-size:11px;fill:var(--ink);paint-order:stroke;stroke:var(--panel);stroke-width:3px;pointer-events:none}
#cwsvg .cnt{font-size:9px;font-weight:700;fill:var(--panel);stroke:none;text-anchor:middle;dominant-baseline:central}
@media (max-width:900px){.cwbody{grid-template-columns:minmax(0,1fr)} .cwpanel{max-height:none;min-height:0} .cwlegend{display:none}}
.relanim{display:flex;gap:24px;align-items:flex-start;flex-wrap:wrap} .relanim>svg{flex:none}
.relanim text{font-size:11px;text-anchor:middle;dominant-baseline:middle;fill:var(--ink);paint-order:stroke;stroke:var(--panel);stroke-width:3px}
.relanimside{flex:1;min-width:260px;max-width:520px} .relframe{display:flex;align-items:baseline;gap:10px;flex-wrap:wrap;margin-bottom:8px}
.relframe .big{font-size:32px;font-weight:700;line-height:1;font-variant-numeric:tabular-nums;min-width:2.6ch}
.relanimlegend{min-width:0;flex:none;margin-bottom:8px} .relcontrols{display:flex;align-items:center;gap:10px;margin:4px 0 8px}
.relcontrols input[type=range]{flex:1;min-width:120px} .relcontrols .note{font-variant-numeric:tabular-nums;white-space:nowrap}
.relspark{width:100%;height:70px;display:block} .relsparknote{margin-top:2px}
.relgrid td a{color:inherit;text-decoration:none} .relgrid td a:hover{text-decoration:underline} .relgrid .sw{display:inline-block;width:10px;height:10px;border-radius:2px;margin-right:6px}
.issuepie text{font-size:11px;text-anchor:middle;dominant-baseline:middle;fill:var(--ink);paint-order:stroke;stroke:var(--panel);stroke-width:3px}
.issuetable{flex:1;min-width:300px} .issuetable td{vertical-align:top} .issuetable td.num{text-align:right;font-variant-numeric:tabular-nums;white-space:nowrap}
.issuetable .sw{display:inline-block;width:10px;height:10px;border-radius:2px;margin-right:6px} .issuetable ul{margin:4px 0;padding-left:18px}
.pager{display:flex;flex-wrap:wrap;gap:8px;align-items:center;margin:0 0 12px;font-size:13px}
.pager a,.pager b{padding:3px 8px;border:1px solid var(--line);border-radius:6px} .pager b{background:var(--accent-soft);color:var(--accent);border-color:transparent}
.eqsec table td:nth-child(1),.eqsec table td:nth-child(2){min-width:110px}
.eqpies{display:flex;flex-wrap:wrap;gap:16px;margin:10px 0}
.eqpie{flex:1 1 320px;min-width:0;border:1px solid var(--line);border-radius:10px;padding:8px 12px} .eqpie h3{font-size:13px;margin:0 0 4px}
.eqpiebody{display:flex;gap:14px;align-items:flex-start} .eqpiebody svg{flex:none}
.eqpiebody text{font-size:10px;text-anchor:middle;dominant-baseline:middle;fill:var(--ink);paint-order:stroke;stroke:var(--panel);stroke-width:3px}
.eqpiebody>div{min-width:0;flex:1} .eqpiebody .legend{font-size:12px;width:100%} .eqpiebody .legend td{padding:1px 6px 1px 0;border:0}
.eqpiebody .legend td.num{text-align:right;font-variant-numeric:tabular-nums;white-space:nowrap;width:1%}
.eqpiebody details{margin-top:4px} .eqpiebody details table{max-height:260px;overflow:auto;display:block}
.eqpiebody .legend .sw{display:inline-block;width:10px;height:10px;border-radius:2px;margin-right:6px} .eqpiebody .legend tr.sub td{color:var(--muted);padding-left:16px;font-size:11px}
.beamsw{flex-basis:100%;margin:0 0 4px} .beamsw .b{margin-right:4px}
td.prio{text-align:center;font-variant-numeric:tabular-nums;cursor:help} .why{margin-top:3px;display:flex;flex-wrap:wrap;gap:4px} .why .b{font-size:11px}
.dstable table{min-width:1300px} .dstable td:first-child{min-width:240px} .dstable td:nth-child(2){min-width:200px} .dstable td:nth-child(5){min-width:260px;word-break:break-all}
.acctable table{min-width:1500px} .acctable td:nth-child(2){min-width:150px} .acctable td:nth-child(3){min-width:200px}
.acctable td:nth-child(4){min-width:180px} .acctable td:nth-child(9),.acctable td:nth-child(10){min-width:150px} .acctable td:nth-child(11){min-width:180px}
#gm tr.pct td{text-align:center;font-size:12px;font-weight:600;color:var(--accent);padding:4px 2px;white-space:nowrap}
#gm tr.pct td.mem{font-weight:400;color:var(--muted)}
#gm tr.pct th.corner{vertical-align:middle;font-size:12px}
#gm th.corner{font-weight:400;text-align:left;vertical-align:bottom;max-width:180px;white-space:normal}
.drop{border:2px dashed var(--line);border-radius:12px;padding:18px;text-align:center;color:var(--muted);background:var(--panel);
 position:sticky;top:58px;z-index:4;margin-bottom:14px;transition:background .15s,border-color .15s;
 box-shadow:0 -14px 0 var(--bg)}
.drop b{color:var(--ink);font-size:15px} .drop.over{border-color:var(--accent);background:var(--accent-soft);color:var(--accent)}
.drop.busy{border-style:solid;border-color:var(--accent)}
tr.over td{background:var(--accent-soft)} tr.done td{opacity:.55} tr.done td.st{opacity:1}
.linkbtn{background:none;border:0;padding:0;color:var(--accent);font:inherit;cursor:pointer}
/* Clipboard tab (static/clips.js) */
.clsave{display:grid;gap:8px} .clsave textarea{width:100%;box-sizing:border-box;min-height:54px;padding:10px 12px;border:1px solid var(--line);border-radius:10px;background:var(--bg);color:var(--ink);font:inherit;font-size:14px;resize:vertical}
.clsave textarea:focus,.clin:focus{outline:2px solid var(--accent);outline-offset:1px}
.clin{padding:6px 10px;border:1px solid var(--line);border-radius:8px;background:var(--panel);color:var(--ink);font:inherit;font-size:13px;min-width:0}
.clrow{display:flex;flex-wrap:wrap;gap:8px 12px;align-items:center}
.cltools{display:flex;flex-wrap:wrap;gap:8px 12px;align-items:center;margin:0 0 8px}
.clcloud{display:flex;flex-wrap:wrap;gap:5px;margin:0 0 12px}
.clcloud button{border:1px solid var(--line);background:var(--panel);color:var(--ink);border-radius:999px;padding:2px 9px;font:inherit;font-size:12px;cursor:pointer}
.clcloud button .n{color:var(--muted);margin-left:4px} .clcloud button[aria-pressed=true]{background:var(--accent);border-color:var(--accent);color:var(--panel)} .clcloud button[aria-pressed=true] .n{color:inherit}
.clitem{padding:12px 14px;border:1px solid var(--line);border-radius:12px;background:var(--panel);margin-bottom:8px}
.clitem.new{border-color:var(--accent);box-shadow:0 0 0 3px var(--accent-soft)}
.clhead{display:flex;gap:10px;align-items:baseline} .clhead a.t{font-weight:600;font-size:14px;overflow-wrap:anywhere} .clhead .when{margin-left:auto;white-space:nowrap}
.clurl{font-size:12px;color:var(--muted);overflow-wrap:anywhere;margin-top:2px}
.cldesc{font-size:12.5px;color:var(--muted);margin:6px 0 0;display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden}
.clwhy{font-size:12.5px;margin:6px 0 0} .clnote{font-size:13px;margin:6px 0 0;padding:5px 8px;background:var(--bg);border-radius:6px;cursor:text}
.cltags{display:flex;flex-wrap:wrap;gap:5px;align-items:center;margin-top:8px}
.cltag{display:inline-flex;align-items:center;gap:3px;padding:2px 4px 2px 9px;border-radius:999px;font-size:12px;border:1px solid transparent}
.cltag.vocab{background:var(--chip);color:var(--ink)} .cltag.claude{background:var(--accent-soft);color:var(--accent)} .cltag.you{background:var(--ok-soft);color:var(--ok)}
.cltag button{border:0;background:none;color:inherit;cursor:pointer;font-size:13px;padding:0 3px;opacity:.7} .cltag button:hover{opacity:1}
.cladd{width:110px;padding:2px 8px;border:1px dashed var(--line);border-radius:999px;background:none;color:var(--ink);font:inherit;font-size:12px}
.clacts{display:flex;flex-wrap:wrap;gap:4px 14px;margin-top:8px;font-size:12.5px}
.clbusy{color:var(--muted);font-size:12.5px} .clbusy::before{content:"";display:inline-block;width:10px;height:10px;margin-right:6px;border:2px solid currentColor;border-right-color:transparent;border-radius:50%;animation:ukspin .7s linear infinite;vertical-align:-1px}
/* Charts tab (static/charts.js): hairline chrome, text in ink tokens, marks in the validated --pie palette */
.cgguide{border-collapse:collapse;font-size:13px;width:100%} .cgguide th,.cgguide td{text-align:left;padding:5px 8px;border-bottom:1px solid var(--line)} .cgguide th{font-size:12px;color:var(--muted)}
.cgsources{margin:0;padding-left:18px;line-height:1.55} .cgsources li{margin:4px 0}
.cgsec{margin:18px 0 6px;scroll-margin-top:170px} .cgsec h2{font-size:18px;margin:0 0 2px} .cgsec>.note{margin:0 0 10px}
.cggrid{display:grid;grid-template-columns:repeat(auto-fill,minmax(min(100%,480px),1fr));grid-auto-flow:row dense;gap:12px;align-items:start}
.cgcard{margin:0;min-width:0} .cgcard.wide{grid-column:1/-1} .cghead{display:flex;gap:8px;align-items:baseline;flex-wrap:wrap}
.cghead h3{margin:0;font-size:14.5px} .cghead .cgtab{margin-left:auto} .cgq{margin:2px 0 0;font-size:13px} .cggood{margin:2px 0 10px}
.cgplot{position:relative;min-width:0;overflow-x:auto} .cgplot svg{display:block;max-width:100%;height:auto;overflow:visible}
.cg svg text{font:11px system-ui,-apple-system,"Segoe UI",sans-serif;fill:var(--muted)} .cg svg text.ink{fill:var(--ink)} .cg svg text.b{font-weight:600}
.cg .grid line{stroke:var(--line);stroke-width:1} .cg .axis path,.cg .axis line{stroke:var(--line)} .cg .axis text{font-variant-numeric:tabular-nums}
.cglegend{display:flex;flex-wrap:wrap;gap:4px 14px;font-size:12px;color:var(--muted);margin:0 0 8px} .cglegend i{display:inline-block;width:10px;height:10px;border-radius:3px;margin-right:5px;vertical-align:-1px}
.cgctl{display:flex;flex-wrap:wrap;gap:8px;align-items:center;margin:0 0 8px;font-size:12.5px}
.cgctl button{border:1px solid var(--line);background:var(--panel);color:var(--muted);border-radius:7px;padding:3px 9px;font:inherit;cursor:pointer} .cgctl button[aria-pressed=true]{background:var(--accent-soft);color:var(--accent);border-color:var(--accent)}
.cgtip{position:fixed;z-index:80;pointer-events:none;max-width:300px;padding:7px 10px;border:1px solid var(--line);border-radius:8px;background:var(--panel);color:var(--ink);font-size:12px;line-height:1.4;box-shadow:0 6px 18px rgba(0,0,0,.18)}
.cgtip b{display:block;margin-bottom:2px} .cgtip .k{color:var(--muted)}
.cgtable{width:100%;border-collapse:collapse;font-size:12px} .cgtable th,.cgtable td{padding:3px 6px;border-bottom:1px solid var(--line);text-align:left} .cgtable td.num,.cgtable th.num{text-align:right;font-variant-numeric:tabular-nums}
.cgtablewrap{max-height:300px;overflow:auto;border:1px solid var(--line);border-radius:8px;margin-top:8px}
.cg .dim{opacity:.12} .cg .hot{opacity:1}
/* UI kit tab (static/uikit.js): a preview theme of its own, so light and dark can be compared side by side */
.uk[data-theme=light]{--pie-1:#2a78d6;--pie-2:#eb6834;--pie-3:#1baf7a;--pie-4:#eda100;--pie-5:#e87ba4;--pie-6:#008300;--pie-7:#6250d6;--pie-8:#e34948;--pie-rest:#9aa1ab;--bg:#f6f7f9;--panel:#fff;--ink:#1b1f24;--muted:#5d6672;--line:#e2e5ea;--accent:#2f6fde;--accent-soft:#e6eefc;--ok:#1f8a4c;--ok-soft:#e3f4ea;--warn:#a86400;--warn-soft:#fbf0dc;--bad:#b42318;--bad-soft:#fde7e5;--chip:#eef0f3;color-scheme:light}
.uk[data-theme=dark]{--pie-1:#3987e5;--pie-2:#d95926;--pie-3:#199e70;--pie-4:#c98500;--pie-5:#d55181;--pie-6:#0ca30c;--pie-7:#9085e9;--pie-8:#e66767;--pie-rest:#6b737e;--bg:#121417;--panel:#1b1e23;--ink:#e7eaee;--muted:#9aa3ad;--line:#2c3138;--accent:#7aa7ff;--accent-soft:#1f2b44;--ok:#5cc98c;--ok-soft:#173225;--warn:#e0a54a;--warn-soft:#3a2c14;--bad:#ff8a80;--bad-soft:#3d1c1a;--chip:#262a31;color-scheme:dark}
.uk{color:var(--ink)} .uk[data-theme]{background:var(--bg);padding:14px;border-radius:14px;border:1px solid var(--line)}
.uktools{display:flex;flex-wrap:wrap;gap:8px 16px;align-items:center;margin:0 0 12px}
.uktools input[type=search]{padding:6px 10px;border:1px solid var(--line);border-radius:8px;background:var(--panel);color:var(--ink);font:inherit;min-width:min(100%,240px)}
.uktools .ukjump{display:flex;flex-wrap:wrap;gap:4px 10px;font-size:12.5px}
.uksec{margin:0 0 22px} .uksech{font-size:18px;margin:6px 0 2px} .uksec>.note{margin:0 0 10px}
.ukgrid{display:grid;grid-template-columns:repeat(auto-fill,minmax(min(100%,380px),1fr));grid-auto-flow:row dense;gap:12px;align-items:start}
.ukcard{margin:0;min-width:0;scroll-margin-top:170px} .uksec{scroll-margin-top:170px} .ukcard.wide{grid-column:1/-1} .ukname{margin:0;font-size:14.5px} .ukgood{margin:3px 0 12px}
.uk.compact .card{padding:10px 12px} .uk.compact .ukgood{margin-bottom:8px} .uk.compact .ukgrid{gap:8px}
.uk.compact .uktable td,.uk.compact .uktable th{padding:3px 6px} .uk.compact .ukbtn,.uk.compact .ukin{padding:4px 9px}
.ukrow{display:flex;flex-wrap:wrap;gap:8px;align-items:center} .ukrow+.ukrow{margin-top:10px} .ukstack>*+*{margin-top:10px}
.ukout{margin-top:8px;min-height:1.3em}
/* buttons and fields */
.ukbtn{display:inline-flex;gap:6px;align-items:center;padding:7px 12px;border-radius:8px;border:1px solid var(--accent);background:var(--accent);color:#fff;font:inherit;font-size:13px;cursor:pointer;line-height:1.2}
.uk[data-theme=dark] .ukbtn.pri,.ukbtn.pri{color:var(--panel)} .ukbtn.sec{background:transparent;color:var(--accent)} .ukbtn.quiet{background:transparent;border-color:var(--line);color:var(--ink)}
.ukbtn.danger{background:var(--bad);border-color:var(--bad);color:var(--panel)} .ukbtn.link{background:none;border-color:transparent;color:var(--accent);padding-left:2px;padding-right:2px}
.ukbtn:disabled{opacity:.45;cursor:not-allowed} .ukbtn.icon{padding:6px 8px} .ukbtn:focus-visible,.ukin:focus-visible{outline:2px solid var(--accent);outline-offset:2px}
.ukgroup{display:inline-flex} .ukgroup .ukbtn{border-radius:0} .ukgroup .ukbtn:first-child{border-radius:8px 0 0 8px} .ukgroup .ukbtn:last-child{border-radius:0 8px 8px 0} .ukgroup .ukbtn+.ukbtn{border-left-width:0}
.ukspin{width:12px;height:12px;border:2px solid currentColor;border-right-color:transparent;border-radius:50%;animation:ukspin .7s linear infinite}
@keyframes ukspin{to{transform:rotate(360deg)}}
.ukin{padding:6px 10px;border:1px solid var(--line);border-radius:8px;background:var(--panel);color:var(--ink);font:inherit;font-size:13px;min-width:0}
.ukin.err{border-color:var(--bad)} .ukfield{display:grid;gap:4px} .ukfield>span{font-size:12.5px;font-weight:600} .ukfield .note.err{color:var(--bad)}
.ukaffix{display:flex;align-items:stretch} .ukaffix .ukin{flex:1} .ukaffix .ukpre{display:flex;align-items:center;padding:0 9px;border:1px solid var(--line);border-right:0;border-radius:8px 0 0 8px;background:var(--chip);color:var(--muted);font-size:13px} .ukaffix .ukpre+.ukin{border-radius:0 8px 8px 0}
.uksearch{position:relative;display:flex} .uksearch .ukin{flex:1;padding-right:28px} .uksearch button{position:absolute;right:4px;top:50%;transform:translateY(-50%);border:0;background:none;color:var(--muted);cursor:pointer;font-size:15px}
.ukswitch{display:inline-flex;gap:8px;align-items:center;cursor:pointer;font-size:13px} .ukswitch button{width:36px;height:20px;border-radius:999px;border:0;background:var(--line);position:relative;cursor:pointer;padding:0}
.ukswitch button::after{content:"";position:absolute;top:2px;left:2px;width:16px;height:16px;border-radius:50%;background:#fff;transition:left .15s} .ukswitch button[aria-checked=true]{background:var(--accent)} .ukswitch button[aria-checked=true]::after{left:18px}
.ukseg{display:inline-flex;padding:2px;border-radius:9px;background:var(--chip);gap:2px} .ukseg button{border:0;background:none;color:var(--muted);padding:5px 11px;border-radius:7px;font:inherit;font-size:12.5px;cursor:pointer}
.ukseg button[aria-pressed=true]{background:var(--panel);color:var(--ink);box-shadow:0 1px 2px rgba(0,0,0,.15)}
.uktags{display:flex;flex-wrap:wrap;gap:5px;align-items:center;padding:5px;border:1px solid var(--line);border-radius:8px;background:var(--panel);position:relative}
.uktags input{border:0;outline:0;background:none;color:var(--ink);font:inherit;font-size:13px;flex:1;min-width:120px;padding:3px}
.uktag{display:inline-flex;gap:4px;align-items:center;padding:2px 4px 2px 9px;border-radius:999px;background:var(--accent-soft);color:var(--accent);font-size:12px}
.uktag button{border:0;background:none;color:inherit;cursor:pointer;font-size:13px;padding:0 3px}
.ukmenu{position:absolute;z-index:20;min-width:180px;max-height:240px;overflow:auto;margin-top:4px;padding:4px;border:1px solid var(--line);border-radius:10px;background:var(--panel);box-shadow:0 8px 24px rgba(0,0,0,.18)}
.ukmenu button,.ukmenu label{display:flex;gap:8px;align-items:center;width:100%;padding:6px 8px;border:0;border-radius:6px;background:none;color:var(--ink);font:inherit;font-size:13px;text-align:left;cursor:pointer}
.ukmenu button:hover,.ukmenu button.on,.ukmenu label:hover{background:var(--chip)} .ukmenu hr{border:0;border-top:1px solid var(--line);margin:4px 0} .ukmenu .n{margin-left:auto;color:var(--muted);font-size:11.5px}
.ukrel{position:relative;display:inline-block}
.ukrange{position:relative;height:28px} .ukrange input{position:absolute;inset:0;width:100%;pointer-events:none;background:none;-webkit-appearance:none;appearance:none;margin:0}
.ukrange input::-webkit-slider-thumb{pointer-events:auto;-webkit-appearance:none;width:16px;height:16px;border-radius:50%;background:var(--accent);border:2px solid var(--panel);cursor:pointer}
.ukrange input::-moz-range-thumb{pointer-events:auto;width:14px;height:14px;border-radius:50%;background:var(--accent);border:2px solid var(--panel);cursor:pointer}
.ukrange .track{position:absolute;left:0;right:0;top:12px;height:4px;border-radius:2px;background:var(--line)} .ukrange .fill{position:absolute;top:12px;height:4px;border-radius:2px;background:var(--accent)}
.ukslider{width:100%;accent-color:var(--accent)}
/* navigation */
.uktabs{display:flex;gap:2px;border-bottom:1px solid var(--line)} .uktabs button{border:0;border-bottom:2px solid transparent;background:none;color:var(--muted);padding:7px 12px;font:inherit;font-size:13px;cursor:pointer;margin-bottom:-1px}
.uktabs button[aria-selected=true]{color:var(--ink);border-bottom-color:var(--accent);font-weight:600} .uktabpanel{padding:10px 2px;font-size:13px}
.uknav{display:grid;gap:1px;font-size:13px} .uknav .grp{display:flex;align-items:center;gap:6px;border:0;background:none;color:var(--muted);font:inherit;font-size:11px;text-transform:uppercase;letter-spacing:.06em;font-weight:600;padding:8px 8px 4px;cursor:pointer;text-align:left}
.uknav a{display:flex;align-items:center;gap:8px;padding:6px 10px;border-radius:8px;color:var(--ink);text-decoration:none} .uknav a:hover{background:var(--chip)} .uknav a.on{background:var(--accent-soft);color:var(--accent);font-weight:600}
.uknav a .n{margin-left:auto;font-size:11px;color:var(--muted)} .uknav .ico{width:16px;text-align:center;opacity:.8}
.ukcrumbs{display:flex;flex-wrap:wrap;gap:6px;align-items:center;font-size:13px} .ukcrumbs span[aria-current]{color:var(--muted)}
.ukstep{display:flex;gap:0;align-items:flex-start;margin-bottom:10px} .ukstep li{list-style:none;flex:1;text-align:center;position:relative;font-size:11.5px;color:var(--muted)}
.ukstep li::before{content:"";position:absolute;top:12px;left:-50%;width:100%;height:2px;background:var(--line);z-index:0} .ukstep li:first-child::before{display:none} .ukstep li.done::before,.ukstep li.cur::before{background:var(--accent)}
.ukstep .dot{position:relative;z-index:1;display:grid;place-items:center;width:26px;height:26px;margin:0 auto 4px;border-radius:50%;border:2px solid var(--line);background:var(--panel);font-weight:600;font-size:12px}
.ukstep li.done .dot{background:var(--accent);border-color:var(--accent);color:var(--panel)} .ukstep li.cur .dot{border-color:var(--accent);color:var(--accent)} .ukstep li.cur{color:var(--ink);font-weight:600}
.ukacc details{border:1px solid var(--line);border-radius:8px;padding:0 10px;margin-bottom:6px} .ukacc summary{cursor:pointer;padding:8px 0;font-size:13px;font-weight:600} .ukacc details p{margin:0 0 10px;font-size:13px}
.ukmd{display:grid;grid-template-columns:minmax(0,2fr) minmax(0,3fr);border:1px solid var(--line);border-radius:10px;overflow:hidden;min-height:220px}
.ukmd .list{border-right:1px solid var(--line);overflow:auto;max-height:260px} .ukmd .list button{display:block;width:100%;text-align:left;padding:8px 10px;border:0;border-bottom:1px solid var(--line);background:none;color:var(--ink);font:inherit;font-size:12.5px;cursor:pointer}
.ukmd .list button[aria-current=true]{background:var(--accent-soft)} .ukmd .detail{padding:12px;font-size:13px;overflow:auto}
dialog.ukpal{width:min(560px,92vw);padding:0;border:1px solid var(--line);border-radius:14px;background:var(--panel);color:var(--ink);top:12vh;margin:0 auto;box-shadow:0 20px 50px rgba(0,0,0,.35)}
dialog.ukpal::backdrop,dialog.ukmodal::backdrop,dialog.ukdrawer::backdrop{background:rgba(10,12,16,.45)}
.ukpal input{width:100%;box-sizing:border-box;padding:14px 16px;border:0;border-bottom:1px solid var(--line);background:none;color:var(--ink);font:inherit;font-size:15px;outline:0}
.ukpal ul{list-style:none;margin:0;padding:6px;max-height:320px;overflow:auto} .ukpal li{display:flex;gap:8px;padding:7px 10px;border-radius:8px;font-size:13px;cursor:pointer} .ukpal li.on{background:var(--accent-soft)} .ukpal li .k{margin-left:auto;color:var(--muted);font-size:11.5px}
kbd{display:inline-block;padding:1px 5px;border:1px solid var(--line);border-bottom-width:2px;border-radius:5px;font:11px ui-monospace,monospace;background:var(--chip)}
/* data */
.uktiles{display:grid;grid-template-columns:repeat(auto-fill,minmax(130px,1fr));gap:8px} .uktile{padding:10px 12px;border:1px solid var(--line);border-radius:10px;background:var(--bg)}
.uktile .v{font-size:22px;font-weight:700;margin:2px 0} .uktile .l{font-size:11.5px;color:var(--muted)} .uktile svg{display:block;margin-top:4px}
.uktable{width:100%;border-collapse:collapse;font-size:12.5px} .uktable th,.uktable td{padding:6px 8px;border-bottom:1px solid var(--line);text-align:left;vertical-align:top}
.uktable th{position:sticky;top:0;background:var(--panel);font-weight:600;white-space:nowrap} .uktable th button{border:0;background:none;color:inherit;font:inherit;cursor:pointer;padding:0}
.uktable td.num,.uktable th.num{text-align:right;font-variant-numeric:tabular-nums} .uktable tr.sel td{background:var(--accent-soft)} .uktablewrap{max-height:340px;overflow:auto;border:1px solid var(--line);border-radius:10px}
.ukbulk{display:flex;gap:8px;align-items:center;padding:6px 10px;border-radius:8px;background:var(--accent-soft);color:var(--accent);font-size:12.5px}
.ukpager{display:flex;gap:6px;align-items:center;justify-content:flex-end;font-size:12.5px;margin-top:8px}
.ukcards{display:grid;grid-template-columns:repeat(auto-fill,minmax(160px,1fr));gap:8px} .ukpc{display:flex;flex-direction:column;gap:6px;padding:10px;border:1px solid var(--line);border-radius:10px;background:var(--bg);font-size:12.5px}
.ukpc .t{font-weight:600;display:-webkit-box;-webkit-line-clamp:3;-webkit-box-orient:vertical;overflow:hidden} .ukpc .meta{display:flex;gap:6px;flex-wrap:wrap;align-items:center;margin-top:auto}
.ukbar{height:6px;border-radius:3px;background:var(--line);overflow:hidden} .ukbar>i{display:block;height:100%;background:var(--accent);border-radius:3px}
.ukbar.ind>i{width:35%;animation:ukind 1.2s ease-in-out infinite} @keyframes ukind{0%{transform:translateX(-100%)}100%{transform:translateX(300%)}}
.ukbar.seg{display:flex;gap:2px;background:none} .ukbar.seg>i{border-radius:2px}
.ukdotst{display:inline-block;width:8px;height:8px;border-radius:50%;margin-right:5px;vertical-align:middle} .ukdotst.run{background:var(--accent);animation:ukpulse 1.2s infinite} .ukdotst.done{background:var(--ok)} .ukdotst.err{background:var(--bad)} .ukdotst.stop{background:var(--muted)}
@keyframes ukpulse{50%{opacity:.35}}
.ukbars{display:grid;gap:5px;font-size:12.5px} .ukbars .r{display:grid;grid-template-columns:minmax(0,140px) 1fr 44px;gap:8px;align-items:center} .ukbars .r span:first-child{overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.ukheat{border-collapse:collapse;font-size:11.5px} .ukheat td,.ukheat th{padding:0;text-align:center} .ukheat th{font-weight:500;color:var(--muted);padding:2px 4px} .ukheat th.row{text-align:right;white-space:nowrap}
.ukheat th.col{height:96px;vertical-align:bottom;white-space:nowrap} .ukheat th.col span{display:inline-block;transform:rotate(-50deg);transform-origin:left bottom;width:18px;text-align:left;margin-left:18px}
.ukheat td div{width:38px;height:30px;margin:1px;border-radius:4px;display:grid;place-items:center;font-variant-numeric:tabular-nums}
.ukquote{border-left:3px solid var(--accent);padding:6px 10px;margin:6px 0 0;background:var(--bg);border-radius:0 8px 8px 0;font-size:13px}
.ukquote .src{display:flex;gap:6px;align-items:center;margin-top:5px;font-size:11.5px;color:var(--muted)}
.ukfact{padding:8px 0;border-bottom:1px solid var(--line)} .ukfact:last-child{border-bottom:0} .ukfact .claim{font-size:13px}
.ukkv{display:grid;grid-template-columns:max-content 1fr;gap:5px 14px;font-size:13px;margin:0} .ukkv dt{color:var(--muted)} .ukkv dd{margin:0;min-width:0;overflow-wrap:anywhere}
.uktl{list-style:none;margin:0;padding:0 0 0 14px;border-left:2px solid var(--line);font-size:12.5px} .uktl li{position:relative;padding:0 0 10px 6px} .uktl li .ukdotst{position:absolute;left:-20px;top:4px;margin:0;box-shadow:0 0 0 3px var(--panel)}
.uktree{list-style:none;margin:0;padding:0;font-size:13px} .uktree ul{list-style:none;margin:0;padding-left:20px} .uktree button.tw{border:0;background:none;color:var(--ink);font:inherit;cursor:pointer;padding:3px 4px;display:flex;gap:5px;align-items:center;width:100%;text-align:left;border-radius:6px}
.uktree button.tw:hover{background:var(--chip)} .uktree li.leaf{padding:3px 4px 3px 24px;color:var(--muted)} .uktree .n{margin-left:auto;color:var(--muted);font-size:11.5px}
.ukempty{text-align:center;padding:22px 10px;border:1.5px dashed var(--line);border-radius:12px;color:var(--muted);font-size:13px} .ukempty svg{display:block;margin:0 auto 6px} .ukempty b{display:block;color:var(--ink);margin-bottom:2px}
.ukskel{height:12px;border-radius:6px;background:linear-gradient(90deg,var(--chip) 0%,var(--line) 50%,var(--chip) 100%);background-size:200% 100%;animation:ukshim 1.2s linear infinite;margin:8px 0}
@keyframes ukshim{to{background-position:-200% 0}}
/* feedback and overlays */
.ukalert{display:flex;gap:10px;align-items:flex-start;padding:9px 12px;border-radius:10px;font-size:13px;border:1px solid} .ukalert+.ukalert{margin-top:6px} .ukalert .i{font-weight:700}
.ukalert.info{background:var(--accent-soft);border-color:var(--accent);color:var(--ink)} .ukalert.ok{background:var(--ok-soft);border-color:var(--ok)} .ukalert.warn{background:var(--warn-soft);border-color:var(--warn)} .ukalert.bad{background:var(--bad-soft);border-color:var(--bad)}
.ukalert .x{margin-left:auto;border:0;background:none;color:var(--muted);cursor:pointer}
.uktoasts{position:fixed;right:16px;bottom:16px;z-index:60;display:grid;gap:8px;width:min(340px,calc(100vw - 32px))}
.uktoast{display:flex;gap:10px;align-items:center;padding:10px 12px;border-radius:10px;background:var(--ink);color:var(--panel);font-size:13px;box-shadow:0 8px 24px rgba(0,0,0,.25);animation:ukin .2s ease}
.uktoast button{margin-left:auto;border:0;background:none;color:inherit;font:inherit;font-weight:700;cursor:pointer;text-decoration:underline}
@keyframes ukin{from{opacity:0;transform:translateY(8px)}}
dialog.ukmodal{width:min(440px,92vw);border:1px solid var(--line);border-radius:14px;background:var(--panel);color:var(--ink);padding:18px 20px;box-shadow:0 20px 50px rgba(0,0,0,.35)}
dialog.ukmodal h3{margin:0 0 6px} dialog.ukmodal .ukrow{justify-content:flex-end;margin-top:14px}
dialog.ukdrawer{margin:0 0 0 auto;height:100vh;max-height:100vh;width:min(420px,92vw);border:0;border-left:1px solid var(--line);background:var(--panel);color:var(--ink);padding:18px;animation:ukslide .2s ease}
@keyframes ukslide{from{transform:translateX(40px);opacity:.4}}
[data-tip]{position:relative} [data-tip]:hover::after,[data-tip]:focus-visible::after{content:attr(data-tip);position:absolute;bottom:calc(100% + 6px);left:50%;transform:translateX(-50%);padding:5px 8px;border-radius:6px;background:var(--ink);color:var(--panel);font-size:11.5px;white-space:nowrap;z-index:30;pointer-events:none}
.ukpop{position:absolute;z-index:25;width:250px;padding:10px 12px;border:1px solid var(--line);border-radius:10px;background:var(--panel);box-shadow:0 8px 24px rgba(0,0,0,.2);font-size:12.5px;margin-top:6px}
.uktray{border:1px solid var(--line);border-radius:12px;background:var(--panel);box-shadow:0 6px 18px rgba(0,0,0,.12);font-size:12.5px;overflow:hidden}
.uktray .h{display:flex;align-items:center;gap:8px;padding:8px 10px;background:var(--bg);border-bottom:1px solid var(--line);font-weight:600} .uktray .h button{margin-left:auto}
.uktray .j{padding:8px 10px;border-bottom:1px solid var(--line)} .uktray .j:last-child{border-bottom:0} .uktray .j .ukbar{margin-top:5px}
/* embedded content */
.ukembed{display:grid;grid-template-columns:minmax(0,1fr) 260px;gap:12px} .ukembed.two{grid-template-columns:repeat(2,minmax(0,1fr))}
.ukview{height:560px;overflow:auto;border:1px solid var(--line);border-radius:10px;background:#525659;padding:12px;position:relative}
.ukpage{position:relative;margin:0 auto;background:#fff;box-shadow:0 2px 8px rgba(0,0,0,.4)} .ukpage canvas{display:block}
.ukpage .textLayer{position:absolute;inset:0;overflow:hidden;line-height:1;text-align:initial;opacity:1;-webkit-text-size-adjust:none;text-size-adjust:none;forced-color-adjust:none;transform-origin:0 0;z-index:2}
.ukpage .textLayer :is(span,br){color:transparent;position:absolute;white-space:pre;cursor:text;transform-origin:0% 0%}
.ukpage .textLayer span.markedContent{top:0;height:0} .ukpage .textLayer ::selection{background:rgba(47,111,222,.35)}
.ukpage .textLayer span.hlq{background:rgba(255,200,0,.45);border-radius:2px} .ukpage .textLayer span.hlm{background:rgba(80,200,120,.45);border-radius:2px}
.ukpage .textLayer span.hlnow{outline:2px solid rgba(255,140,0,.9)}
.ukhls{list-style:none;margin:0;padding:0;display:grid;gap:6px;font-size:12.5px;max-height:470px;overflow:auto} .ukhls li{padding:7px 9px;border:1px solid var(--line);border-radius:8px;background:var(--bg)} .ukhls .q{margin:4px 0;font-style:italic}
.ukframe{width:100%;height:480px;border:1px solid var(--line);border-radius:10px;background:#fff}
.ukreader{height:480px;overflow:auto;border:1px solid var(--line);border-radius:10px;background:var(--panel);padding:12px 16px;font-size:13.5px;line-height:1.6}
.ukreader p{margin:0 0 10px} .uksent{cursor:pointer;border-radius:3px} .uksent:hover{background:var(--chip)} .uksent.on{background:rgba(255,200,0,.4);color:inherit}
@media (max-width:820px){.ukembed,.ukembed.two,.ukmd{grid-template-columns:1fr} .ukmd .list{border-right:0;border-bottom:1px solid var(--line)}}
/* Drag and drop tab (static/dragdrop.js) */
.ddways{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,320px),1fr));gap:12px 22px;margin-top:6px} .ddways p{margin:6px 0 0}
.ddgrid{display:grid;grid-template-columns:repeat(auto-fill,minmax(min(100%,460px),1fr));gap:14px;align-items:start} .ddgrid .card{margin:0;min-width:0}
.ddhead{display:flex;gap:8px;align-items:center;flex-wrap:wrap} .ddhead h2{margin:0;font-size:15px} .ddhead .ddreset{margin-left:auto}
.ddhow{margin:4px 0 10px} .ddout{margin-top:8px;min-height:1.3em}
.dditem{display:flex;gap:8px;align-items:center;padding:7px 10px;margin:4px 0;border:1px solid var(--line);border-radius:8px;background:var(--bg);font-size:13px;cursor:grab;user-select:none;-webkit-user-select:none}
.dditem:active{cursor:grabbing} .dditem .n{margin-left:auto;color:var(--muted);font-size:11.5px;white-space:nowrap}
.dditem:focus-visible{outline:2px solid var(--accent);outline-offset:1px}
.ddtitle{min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap} .ddrank{color:var(--muted);min-width:1.5em} .ddgrip{color:var(--muted);letter-spacing:-2px}
.dddragging{opacity:.35}
.ddover{background:var(--accent-soft)!important;border-color:var(--accent)!important}
.ddmarker{height:3px;margin:-1.5px 0;border-radius:2px;background:var(--accent);pointer-events:none}
.ddchip{display:inline-flex;margin:3px;padding:4px 10px;border:1px solid var(--line);border-radius:999px;background:var(--chip);font-size:12.5px;cursor:grab;user-select:none;-webkit-user-select:none}
.ddchip.ok{background:var(--ok-soft);border-color:var(--ok);color:var(--ok)} .ddchip.bad{background:var(--bad-soft);border-color:var(--bad);color:var(--bad)}
.ddpool{min-height:44px;padding:6px;border:1.5px dashed transparent;border-radius:10px;background:var(--bg)}
.ddbins{display:grid;grid-template-columns:repeat(auto-fill,minmax(130px,1fr));gap:8px;margin-top:8px}
.ddbin{min-height:64px;padding:6px;border:1.5px dashed var(--line);border-radius:10px} .ddbin h3,.ddcol h3{margin:2px 4px 6px;font-size:12px;font-weight:600;color:var(--muted)}
.ddcols{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:8px} .ddcols.two{grid-template-columns:repeat(2,minmax(0,1fr))}
.ddcol{min-height:140px;padding:6px;border:1.5px dashed transparent;border-radius:10px;background:var(--bg)} .ddcol .dditem{background:var(--panel)}
.ddsel{outline:2px solid var(--accent);background:var(--accent-soft)!important}
.ddghost{position:absolute;top:-1000px;left:-1000px;padding:6px 12px;border-radius:999px;background:var(--accent);color:#fff;font-weight:600;font-size:13px}
.ddcanvas{position:relative;height:260px;border-radius:10px;background:var(--bg);overflow:hidden;touch-action:none;margin-top:6px}
.ddcanvas.grid{background-image:linear-gradient(var(--line) 1px,transparent 1px),linear-gradient(90deg,var(--line) 1px,transparent 1px);background-size:20px 20px}
.ddnote{position:absolute;padding:6px 10px;border-radius:6px;color:#1b1f24;font-size:12.5px;cursor:grab;user-select:none;-webkit-user-select:none;touch-action:none;box-shadow:0 1px 3px rgba(0,0,0,.18)}
.ddnote.lift{cursor:grabbing;box-shadow:0 8px 20px rgba(0,0,0,.28);transform:rotate(-1.5deg)}
.ddconnect{position:relative;display:grid;grid-template-columns:minmax(0,1fr) minmax(0,1fr);gap:56px}
.ddconnect svg{position:absolute;inset:0;width:100%;height:100%;overflow:visible;pointer-events:none} .ddconnect .dditem{cursor:default}
.ddconnect path.hit{pointer-events:stroke;cursor:pointer} .ddconnect path.hit:hover + path,.ddconnect path.vis:hover{stroke:var(--bad)}
.dddot{flex:none;width:12px;height:12px;margin-left:auto;border-radius:50%;background:var(--accent);cursor:crosshair;touch-action:none}
.ddtarget .dddot{margin:0;background:var(--pie-2);cursor:default}
.ddsmooth{position:relative} .ddsmooth .dditem{touch-action:none}
.ddlifted{position:fixed;z-index:50;margin:0;pointer-events:none;background:var(--panel)!important;box-shadow:0 10px 24px rgba(0,0,0,.25)}
.ddph{margin:4px 0;border:1.5px dashed var(--accent);border-radius:8px;background:var(--accent-soft)}
.dddrop{padding:18px;border:2px dashed var(--line);border-radius:12px;text-align:center;color:var(--muted)} .dddrop b{color:var(--ink)}
.ddfiles{margin-top:8px;border-collapse:collapse;width:100%} .ddfiles td,.ddfiles th{padding:3px 6px;font-size:12.5px;text-align:left;vertical-align:top}
.ddinspect{overflow-x:auto} .ddinspect td{word-break:break-all}
.ddtree .ddfh{display:flex;gap:6px;align-items:center;padding:5px 8px;border:1px solid transparent;border-radius:8px;font-size:13px;font-weight:600;cursor:pointer;user-select:none}
.ddtree .ddfh .n{margin-left:auto;color:var(--muted);font-weight:400;font-size:11.5px}
.ddtree ul{list-style:none;min-height:12px;margin:0 0 4px 18px;padding:2px 0} .ddtree .collapsed>ul{display:none}
.ddrow{display:flex;gap:10px;align-items:center;margin-top:8px}
.ddtrash{flex:1;display:flex;gap:10px;align-items:center;padding:10px 14px;border:2px dashed var(--line);border-radius:10px} .ddtrash .icon{font-size:20px}
.ddbrush svg{display:block;width:100%;height:auto;touch-action:none;user-select:none;-webkit-user-select:none;cursor:crosshair}
.ddbar{fill:var(--pie-1);opacity:.4} .ddbar.on{opacity:1} .ddaxis{font-size:11px;fill:var(--muted)}
.ddselrect{fill:var(--accent);fill-opacity:.12;stroke:var(--accent);cursor:move} .ddhandle{fill:var(--accent);cursor:ew-resize}
.ddsplit{display:flex;height:190px;border:1px solid var(--line);border-radius:10px;overflow:hidden}
.ddpane{min-width:0;padding:10px;overflow:auto;font-size:13px} .ddpane ul{margin:6px 0 0;padding-left:18px}
.dddiv{flex:none;width:8px;background:var(--line);cursor:col-resize;touch-action:none} .dddiv:hover,.dddiv:focus-visible{background:var(--accent);outline:none}
@media (max-width:680px){.wrap{grid-template-columns:1fr;padding:16px}aside{position:static;max-height:none}header{flex-wrap:wrap;gap:8px;padding:12px 16px}
 table,tbody,tr,td{display:block}tr:first-child{display:none}td{border:0;padding:2px 0}tr{border-bottom:1px solid var(--line);padding:6px 0}}
table.pielegend{display:table} table.pielegend tr{display:table-row;border:0;padding:0} table.pielegend td{display:table-cell;padding:1px 4px 1px 0}
</style></head><body>
{% macro issuecard(iss, what) %}<div class="card" id="issues"><h2>Issues the papers report</h2>
<p class="note" style="margin:2px 0 10px">Problems or limitations the authors state with their {{ what }}, grouped into categories by similarity
(Claude Haiku puts each issue in one of a fixed set). {{ iss.total }} issue{{ '' if iss.total==1 else 's' }} from {{ iss.papers }} paper{{ '' if iss.papers==1 else 's' }}.
{% if iss.waiting %}<b>{{ iss.waiting }} not grouped yet.</b> <button class="linkbtn" onclick="runJob('issues', [])">Group them now</button> (a fraction of a cent).{% endif %}</p>
{% if iss.total %}<div class="piebody issuepie"><svg viewBox="-96 -96 192 192" width="192" height="192" role="img" aria-label="Issues by category">
{% for sl in iss.pie.slices %}<path d="{{ sl.d }}" fill="{{ sl.colour }}" stroke="var(--panel)" stroke-width="2"><title>{{ sl.name }}: {{ sl.n }} issues ({{ '%.0f'|format(sl.pct) }}%)</title></path>{% endfor %}
{% for sl in iss.pie.slices if sl.label %}<text x="{{ '%.1f'|format(sl.lx) }}" y="{{ '%.1f'|format(sl.ly) }}">{{ '%.0f'|format(sl.pct) }}%</text>{% endfor %}</svg>
<table class="issuetable"><tr><th>Category</th><th>Issues</th><th>Papers</th><th>Share</th></tr>
{% for g in iss.table %}<tr><td><span class="sw" style="background:{{ iss.colour[g.category] }}"></span><b>{{ g.category }}</b>
<details><summary class="note">{{ g.description }} · see the {{ g.n }}</summary><ul class="note">{% for r in g['items']|sort(attribute='issue') %}<li>{{ r.issue }}
<span class="cat">· <a href="{{ url_for('paper', slug=r.slug) }}">{{ r.title[:60] }}{% if r.title|length > 60 %}…{% endif %}</a>{% if r.sensor %}, {{ r.sensor }}{% endif %}</span></li>{% endfor %}</ul></details></td>
<td class="num">{{ g.n }}</td><td class="num">{{ g.n_papers }}</td><td class="num">{{ '%.0f'|format(100 * g.n / iss.total) }}%</td></tr>{% endfor %}</table></div>{% endif %}
</div>{% endmacro %}
{% macro beamswitch() %}<div class="beamsw note">{% if beam_excluded %}<span class="b warn">wire-laser / EB left out</span>
{{ n_beam }} paper{{ '' if n_beam==1 else 's' }} on wire-fed laser or electron-beam AM are not counted on this page or the other analysis pages.
<a href="{{ url_for('wirebeam_set', mode='include') }}">Include them</a>{% else %}Includes {{ n_beam }} <span class="b mute">wire-laser / EB</span>
paper{{ '' if n_beam==1 else 's' }} (wire melted by a laser or electron beam, not an arc).
<a href="{{ url_for('wirebeam_set', mode='exclude') }}">Leave them out</a> on every analysis page{% endif %}</div>{% endmacro %}
<header><h1>Paper Defects Explorer</h1>
<nav><a href="{{ url_for('examples') }}" class="{{ 'on' if tab=='examples' }}">Examples</a>
<a href="{{ url_for('matrix_view') }}" class="{{ 'on' if tab=='matrix' }}">Defect × sensor</a>
<a href="{{ url_for('equipment_view') }}" class="{{ 'on' if tab=='equipment' }}">Equipment</a>
<a href="{{ url_for('cameras_view') }}" class="{{ 'on' if tab=='cameras' }}">Cameras</a>
<a href="{{ url_for('microphones_view') }}" class="{{ 'on' if tab=='microphones' }}">Microphones</a>
<a href="{{ url_for('accuracy_view') }}" class="{{ 'on' if tab=='accuracy' }}">Accuracy</a>
<a href="{{ url_for('datasets_view') }}" class="{{ 'on' if tab=='datasets' }}">Datasets</a>
<a href="{{ url_for('relevance_view') }}" class="{{ 'on' if tab=='relevance' }}">Relevance</a>
<a href="{{ url_for('causes_view') }}" class="{{ 'on' if tab=='causes' }}">Cause web</a>
<a href="{{ url_for('adjacent_view') }}" class="{{ 'on' if tab in ('adjacent', 'adjgraph', 'adjexplore') }}">Adjacent fields</a>
<a href="{{ url_for('authors_view') }}" class="{{ 'on' if tab=='authors' }}">Authors</a>
<a href="{{ url_for('papers') }}" class="{{ 'on' if tab in ('papers','paper') }}">Papers</a>
<a href="{{ url_for('crosscheck_view') }}" class="{{ 'on' if tab in ('crosscheck', 'crosscheckpaper') }}">Second opinion</a>
<a href="{{ url_for('similar_view') }}" class="{{ 'on' if tab in ('similar', 'similarread') }}">Similar passages</a>
<a href="{{ url_for('graph') }}" class="{{ 'on' if tab=='graph' }}">Citation graph</a>
<a href="{{ url_for('dragdrop_view') }}" class="{{ 'on' if tab=='dragdrop' }}">Drag and drop</a>
<a href="{{ url_for('uikit_view') }}" class="{{ 'on' if tab=='uikit' }}">UI kit</a>
<a href="{{ url_for('charts_view') }}" class="{{ 'on' if tab=='charts' }}">Charts</a>
<a href="{{ url_for('clips_view') }}" class="{{ 'on' if tab=='clips' }}">Clipboard</a>
<a href="{{ url_for('workflow_view') }}" class="{{ 'on' if tab in ('workflow','pile','candidates','byhand','search') }}">Add papers{% if todo %} <span class="count-pill">{{ todo }}</span>{% endif %}</a>
<a href="{{ url_for('jobs_view') }}" class="{{ 'on' if tab=='jobs' }}">Jobs <span class="count-pill run" id="jobspill" style="display:none"></span></a></nav>
<a class="helplink {{ 'on' if tab=='backup' }}" href="{{ url_for('backup_view') }}" title="Copy the database and papers to a folder you choose" style="margin-right:6px">Backup</a>
<a class="helplink {{ 'on' if tab=='help' }}" href="{{ url_for('help_view') }}" title="What every page, button and label means">Help</a></header>
<div id="jobbar"></div>
{% set step = {'search': 1, 'pile': 2, 'candidates': 2, 'byhand': 3}.get(tab) %}
{% if tab == 'pile' and request.args.get('status') == 'downloaded' %}{% set step = 4 %}{% endif %}
{% if step %}<div class="stepbar"><a href="{{ url_for('workflow_view') }}">← Add papers</a>
{% for n, label, href in [(1, 'Find', url_for('search_view')), (2, 'Free copies', url_for('pile_view')), (3, 'By hand', url_for('byhand_view')),
                          (4, 'Add', url_for('pile_view', status='downloaded')), (5, 'Extract', url_for('workflow_view') ~ '#step5')] %}
<a href="{{ href }}" class="{{ 'on' if step == n }}"><span class="sn">{{ n }}</span>{{ label }}</a>{% endfor %}</div>{% endif %}

{% macro support_badge(s) -%}
{%- if s == 'supported' %}<span class="b ok">supported</span>
{%- elif s == 'partial' %}<span class="b warn">partly supported</span>
{%- elif s == 'unsupported' %}<span class="b bad">unsupported</span>
{%- elif s == 'suspect' %}<span class="b warn">suspect</span>
{%- else %}<span class="b mute">not judged</span>{% endif -%}
{%- endmacro %}

{% macro eq_uses(g) -%}
<details><summary class="note">{% if g.verified == g.uses|length %}<span class="b ok">checked</span>{% elif g.verified %}<span class="b warn">partly checked</span>{% else %}<span class="b warn">flagged</span>{% endif %} papers and quotes</summary>
{% for u in g.uses %}<div class="note" style="margin:6px 0"><a href="{{ url_for('paper', slug=u.slug) }}">{{ u.title }}</a> ({{ u.year or '' }})
{% if u.used_for %} · {{ u.used_for }}{% endif %}{% if u.details %} · {{ u.details }}{% endif %}
{% if u.status != 'verified' %} · <span class="b warn">{{ u.problems }}</span>{% endif %}
{% for q in json.loads(u.evidence or '[]') %}<div>“{{ q.quote }}” <span class="cat">p. {{ q.found_page or q.page }}</span></div>{% endfor %}</div>{% endfor %}
</details>
{%- endmacro %}

{% if tab == 'examples' %}
<div class="wrap">
<aside><form method="get">
  <label>Search</label><input type="text" name="q" value="{{ f.q }}" placeholder="paper, mechanism, grade…">
  <label>Defect group</label><select name="dgroup" onchange="this.form.submit()"><option value="">Any</option>
  {% for g, ds in opts.defect_groups %}<option value="{{ g }}" {{ 'selected' if f.dgroup==g }}>{{ g }} ({{ ds|length }})</option>{% endfor %}</select>
  <label>Defect</label><select name="defect" onchange="this.form.submit()"><option value="">Any</option>
  {% for g, ds in opts.defect_groups %}<optgroup label="{{ g }}">{% for o in ds %}<option {{ 'selected' if f.defect==o }}>{{ o }}</option>{% endfor %}</optgroup>{% endfor %}</select>
  {% for key, label in [('material','Material'),('process','Process')] %}
  <label>{{ label }}</label><select name="{{ key }}" onchange="this.form.submit()"><option value="">Any</option>
  {% for o in opts[key] %}<option {{ 'selected' if f[key]==o }}>{{ o }}</option>{% endfor %}</select>{% endfor %}
  <label>Sensor group</label><select name="sgroup" onchange="this.form.submit()"><option value="">Any</option>
  {% for g, ss in opts.sensor_groups %}<option value="{{ g }}" {{ 'selected' if f.sgroup==g }}>{{ g }} ({{ ss|length }})</option>{% endfor %}</select>
  <label>Detected by sensor</label><select name="sensor" onchange="this.form.submit()"><option value="">Any</option>
  {% for g, ss in opts.sensor_groups %}<optgroup label="{{ g }}">{% for o in ss %}<option {{ 'selected' if f.sensor==o }}>{{ o }}</option>{% endfor %}</optgroup>{% endfor %}</select>
  {% if f.category %}<input type="hidden" name="category" value="{{ f.category }}"><p class="note">Sensor type: {{ f.category }}</p>{% endif %}
  <label>Detected when</label><select name="timing" onchange="this.form.submit()"><option value="">Any time</option>
  {% for k,v in timings.items() %}<option value="{{ k }}" {{ 'selected' if f.timing==k }}>{{ v }}</option>{% endfor %}</select>
  <label>Origin</label><select name="origin" onchange="this.form.submit()"><option value="">Any</option>
  {% for o in ['natural','induced','unclear'] %}<option {{ 'selected' if f.origin==o }}>{{ o }}</option>{% endfor %}</select>
  <label><input type="checkbox" name="verified" value="1" {{ 'checked' if f.verified }} onchange="this.form.submit()"> Verified only</label>
  <div class="row"><button type="submit">Search</button>{% if active %}<a class="btn ghost" href="{{ url_for('examples') }}">Clear</a>{% endif %}</div>
</form></aside>
<main>
{% macro pager() %}{% if pages > 1 %}<div class="pager">{% if page > 1 %}<a href="{{ url_for('examples', page=page-1, **keep) }}">← Previous</a>{% endif %}
{% for n in range(1, pages + 1) %}{% if n == 1 or n == pages or (n - page)|abs <= 2 %}{% if n == page %}<b>{{ n }}</b>{% else %}<a href="{{ url_for('examples', page=n, **keep) }}">{{ n }}</a>{% endif %}
{% elif n == page - 3 or n == page + 3 %}<span class="note">…</span>{% endif %}{% endfor %}
{% if page < pages %}<a href="{{ url_for('examples', page=page+1, **keep) }}">Next →</a>{% endif %}</div>{% endif %}{% endmacro %}
<p class="count">{{ n_rows }} defect example{{ '' if n_rows==1 else 's' }}{% if active %} matching your filters{% endif %}{% if pages > 1 %}, showing {{ first }}–{{ first + rows|length - 1 }}{% endif %}</p>
{{ pager() }}
{% for r in rows %}{% set fx = facts[r.example_id] %}
<div class="card">
  <div style="display:flex;justify-content:space-between;gap:12px;align-items:start">
    <div><h2>{{ r.defect }}{% if r.mechanism %} <span class="sub">— {{ r.mechanism }}</span>{% endif %}</h2>
    <div class="sub">{{ r.paper }} ({{ r.year }}){% if r.doi %} · <a href="https://doi.org/{{ r.doi }}" target="_blank">DOI</a>{% endif %}
    · <span title="{{ r.extractor }}{% if r.extracted_on %}, {{ r.extracted_on }}{% endif %}">extracted by {{ xlabel(r.extractor)[1] }}</span>
    · <a class="mini" href="{{ url_for('paper', slug=r.slug) }}">References</a></div></div>
    <div style="display:flex;gap:6px">{% if r.status=='verified' %}<span class="b ok">verified</span>{% else %}<span class="b bad">flagged</span>{% endif %}
    <span class="b {{ 'info' if r.origin=='natural' else 'mute' }}">{{ r.origin }}</span></div>
  </div>
  <div class="chips">
    {% if r.material %}<span class="chip">{{ r.material }}</span>{% endif %}
    {% if r.material_detail %}<span class="chip">{{ r.material_detail }}</span>{% endif %}
    {% if r.process %}<span class="chip">{{ r.process }}</span>{% endif %}
    {% if r.shielding_gas %}<span class="chip">Gas: {{ r.shielding_gas }}</span>{% endif %}
  </div>
  {% if fx.detection %}
  <table><tr><th>Sensor</th><th>When</th><th>Result</th><th>Signal</th><th>Evidence</th></tr>
  {% for d in fx.detection %}<tr>
    <td>{{ d.f.sensor }}{% if d.f.purpose=='characterisation' %} <span class="b mute">characterisation</span>{% endif %}</td>
    <td>{{ timings.get(d.f.timing, d.f.timing) }}</td>
    <td>{% if d.f.result=='detected' %}<span class="b ok">detected</span>{% elif d.f.result=='partial' %}<span class="b warn">partial</span>{% else %}<span class="b bad">missed</span>{% endif %}</td>
    <td>{{ d.f.text }}</td><td>{{ support_badge(d.f.support) }}</td></tr>{% endfor %}
  </table>{% endif %}
  <details><summary>Evidence ({{ fx.values()|map('length')|sum }} facts)</summary>
  {% for kind, label in [('defect','Defect'),('cause','Cause'),('detection','Detection'),('mitigation','Mitigation')] %}
    {% for item in fx[kind] %}<div class="fact">
      <div class="k">{{ label }}{% if kind=='detection' %} · {{ item.f.sensor }}{% endif %}{% if kind=='mitigation' %} · {{ 'tested' if item.f.tested else 'suggested' }}{% endif %} &nbsp;{{ support_badge(item.f.support) }}</div>
      <div>{{ item.f.text }}</div>
      {% for e in item.evidence %}<blockquote>“{{ e.quote }}”
        <span class="note">— <a href="{{ url_for('pdf', name=r.pdf_file) }}#page={{ e.page }}" target="_blank">p{{ e.page }}</a>
        {% if e.result=='found' %}<span class="b ok">quote found</span>{% elif e.result=='wrong_page' %}<span class="b warn">found on p{{ e.found_page }}</span>{% else %}<span class="b bad">quote not found</span>{% endif %}</span></blockquote>{% endfor %}
      {% if item.f.support_note %}<div class="note">Judge: {{ item.f.support_note }}</div>{% endif %}
    </div>{% endfor %}
  {% endfor %}
  {% if r.check_notes %}<div class="fact"><div class="k">Why flagged</div><div class="note">{{ r.check_notes }}</div></div>{% endif %}
  </details>
</div>
{% else %}<div class="card">No examples match. <a href="{{ url_for('examples') }}">Clear filters</a></div>{% endfor %}
{{ pager() }}
</main></div>

{% elif tab == 'matrix' %}
<div class="wrap full"><main>
<p class="count">Number of defect examples where each sensor detected the defect (unsupported claims left out){% if material %}, in <b>{{ material }}</b> only{% endif %}.
Defects and sensors are grouped: click a group (<b>▸</b>) to unfold it. A group's number counts each example once. Click a number to see the examples.</p>
{{ beamswitch() }}
<div class="actions" style="justify-content:space-between">
<div class="tabs" style="margin:0"><a href="{{ url_for('matrix_view', material=material or None) }}" class="{{ 'on' if not timing }}">Any time</a>
{% for k,v in timings.items() %}<a href="{{ url_for('matrix_view', timing=k, material=material or None) }}" class="{{ 'on' if timing==k }}">{{ v }}</a>{% endfor %}</div>
<div class="actions" style="margin:0">
<button class="ghost" onclick="gmAll(true)" title="Unfold every defect and sensor group">Unfold all</button>
<button class="ghost" onclick="gmAll(false)" title="Fold every group back up">Fold all</button>
<form method="get" class="actions" style="margin:0">{% if timing %}<input type="hidden" name="timing" value="{{ timing }}">{% endif %}
<label class="note" for="matmat">Material</label>
<select id="matmat" name="material" onchange="this.form.submit()" style="padding:6px 8px;border:1px solid var(--line);border-radius:8px;background:var(--bg);color:var(--ink);font:inherit">
<option value="">All materials</option>
{% for mm in materials %}<option value="{{ mm.material }}" {{ 'selected' if material==mm.material }}>{{ mm.material }} ({{ mm.n }})</option>{% endfor %}</select>
{% if material %}<a class="mini" href="{{ url_for('matrix_view', timing=timing or None) }}">Clear</a>{% endif %}</form></div></div>
{% if not m.dgroups %}<div class="card">No detections{% if material %} for {{ material }}{% endif %}{% if timing %} at this timing{% endif %}.</div>{% else %}
<div class="matrix"><table id="gm">
<tr class="pct"><th class="corner note" colspan="2" title="An example found by sensors in two groups counts in both, so these can add up to more than 100%">% of the {{ m.total }} examples in this view</th>
{% for g, ss in m.sgroups %}<td class="sg" data-sg="{{ g }}">{{ pct(m.shares.get(('S', g), 0)) }}</td>
{% for s in ss %}<td class="mem" data-sg="{{ g }}" hidden>{{ pct(m.shares.get(('s', s), 0)) }}</td>{% endfor %}{% endfor %}</tr>
<tr><th class="corner note" colspan="2">{{ m.n_defects }} defects in {{ m.dgroups|length }} groups ↓ · {{ m.n_sensors }} sensors in {{ m.sgroups|length }} groups →</th>
{% for g, ss in m.sgroups %}<th class="v sg" data-sg="{{ g }}" onclick='gmCol({{ g|tojson }})' title="{{ ss|join(', ') }}"><span class="tw">▸</span> {{ g }} <span class="cat">{{ ss|length }}</span></th>
{% for s in ss %}<th class="v mem" data-sg="{{ g }}" hidden>{{ s }} <span class="cat">{{ m.cat[s] }}</span></th>{% endfor %}{% endfor %}</tr>
{% for dg, ds in m.dgroups %}
<tr class="dgrow" data-dg="{{ dg }}"><th class="dg" onclick='gmRow({{ dg|tojson }})' title="{{ ds|join(', ') }}"><span class="tw">▸</span> {{ dg }} <span class="cat">{{ ds|length }}</span></th><td class="dpct">{{ pct(m.shares.get(('D', dg), 0)) }}</td>
{% for g, ss in m.sgroups %}{% set n, shade = cell('D', dg, 'S', g) %}
<td class="c sg" data-sg="{{ g }}" {% if n %}style="background:color-mix(in srgb, var(--accent) {{ shade }}%, transparent)"{% endif %}>{% if n %}<a href="{{ url_for('examples', dgroup=dg, sgroup=g, timing=timing or None, material=material or None) }}"><b>{{ n }}</b></a>{% else %}<span class="empty">·</span>{% endif %}</td>
{% for s in ss %}{% set n, shade = cell('D', dg, 's', s) %}
<td class="c mem" data-sg="{{ g }}" hidden {% if n %}style="background:color-mix(in srgb, var(--accent) {{ shade }}%, transparent)"{% endif %}>{% if n %}<a href="{{ url_for('examples', dgroup=dg, sensor=s, timing=timing or None, material=material or None) }}"><b>{{ n }}</b></a>{% else %}<span class="empty">·</span>{% endif %}</td>{% endfor %}{% endfor %}</tr>
{% for d in ds %}<tr class="mem" data-dg="{{ dg }}" hidden><th class="dm">{{ d }}</th><td class="dpct mem">{{ pct(m.shares.get(('d', d), 0)) }}</td>
{% for g, ss in m.sgroups %}{% set n, shade = cell('d', d, 'S', g) %}
<td class="c sg" data-sg="{{ g }}" {% if n %}style="background:color-mix(in srgb, var(--accent) {{ shade }}%, transparent)"{% endif %}>{% if n %}<a href="{{ url_for('examples', defect=d, sgroup=g, timing=timing or None, material=material or None) }}">{{ n }}</a>{% else %}<span class="empty">·</span>{% endif %}</td>
{% for s in ss %}{% set n, shade = cell('d', d, 's', s) %}
<td class="c mem" data-sg="{{ g }}" hidden {% if n %}style="background:color-mix(in srgb, var(--accent) {{ shade }}%, transparent)"{% endif %}>{% if n %}<a href="{{ url_for('examples', defect=d, sensor=s, timing=timing or None, material=material or None) }}">{{ n }}</a>{% else %}<span class="empty">·</span>{% endif %}</td>{% endfor %}{% endfor %}</tr>{% endfor %}
{% endfor %}
</table></div>
<div class="pies">
{% for key, title, what in [('defect', 'Defect groups', 'examples'), ('sensor', 'Sensor groups', 'detections')] %}{% set pc = m.pies[key] %}
<div class="card pie"><h3>{{ title }}</h3>
<p class="note">{% if key == 'defect' %}Share of the {{ pc.total }} examples in this view (each example is of one defect).{% else %}Share of the {{ pc.total }} detections in this view: an example found by sensors in two groups counts once in each, so these are a little different from the percentages above the columns.{% endif %}</p>
<div class="piebody"><svg viewBox="-96 -96 192 192" width="192" height="192" role="img" aria-label="{{ title }} pie chart">
{% for sl in pc.slices %}<path d="{{ sl.d }}" fill="{{ sl.colour }}"><title>{{ sl.name }}: {{ sl.n }} {{ what }} ({{ pct(sl.pct) }})</title></path>{% endfor %}
{% for sl in pc.slices if sl.label %}<text x="{{ '%.1f'|format(sl.lx) }}" y="{{ '%.1f'|format(sl.ly) }}">{{ pct(sl.pct) }}</text>{% endfor %}</svg>
<table class="legend">{% for sl in pc.slices %}<tr><td><span class="sw" style="background:{{ sl.colour }}"></span>{{ sl.name }}</td><td>{{ sl.n }}</td><td>{{ pct(sl.pct) }}</td></tr>
{% if loop.last and pc.rest %}{% for nm, n, x in pc.rest %}<tr class="sub"><td>{{ nm }}</td><td>{{ n }}</td><td>{{ pct(x) }}</td></tr>{% endfor %}{% endif %}{% endfor %}</table></div></div>
{% endfor %}</div>
{% if m.unfiled.defect or m.unfiled.sensor %}<details class="card"><summary class="note">Not in a group yet ({{ m.unfiled.defect|length }} defect{{ '' if m.unfiled.defect|length==1 else 's' }},
{{ m.unfiled.sensor|length }} sensor{{ '' if m.unfiled.sensor|length==1 else 's' }}): shown under Other. Add them to <code>vocab/groups.yaml</code>.</summary>
<p class="note">{% if m.unfiled.defect %}Defects: {{ m.unfiled.defect|join(', ') }}.{% endif %}
{% if m.unfiled.sensor %}Sensors: {{ m.unfiled.sensor|join(', ') }}.{% endif %}</p></details>{% endif %}
{% endif %}
<script>
const GM_KEY='defectsMatrixOpen';
function gmState(){try{return JSON.parse(localStorage.getItem(GM_KEY))||{d:[],s:[]};}catch(_){return {d:[],s:[]};}}
function gmSave(st){try{localStorage.setItem(GM_KEY, JSON.stringify(st));}catch(_){}}
function gmApply(){
  const st=gmState(), d=new Set(st.d), s=new Set(st.s);
  document.querySelectorAll('#gm tr.mem').forEach(tr=>tr.hidden=!d.has(tr.dataset.dg));
  document.querySelectorAll('#gm .mem[data-sg]').forEach(c=>c.hidden=!s.has(c.dataset.sg));
  document.querySelectorAll('#gm tr.dgrow').forEach(tr=>tr.querySelector('.tw').textContent=d.has(tr.dataset.dg)?'▾':'▸');
  document.querySelectorAll('#gm th.sg').forEach(th=>th.querySelector('.tw').textContent=s.has(th.dataset.sg)?'▾':'▸');
}
function gmToggle(kind, name){
  const st=gmState(), i=st[kind].indexOf(name);
  if(i<0) st[kind].push(name); else st[kind].splice(i,1);
  gmSave(st); gmApply();
}
function gmRow(name){gmToggle('d', name);}
function gmCol(name){gmToggle('s', name);}
function gmAll(open){
  gmSave(open?{d:[...document.querySelectorAll('#gm tr.dgrow')].map(r=>r.dataset.dg), s:[...document.querySelectorAll('#gm th.sg')].map(h=>h.dataset.sg)}:{d:[],s:[]});
  gmApply();
}
if(document.getElementById('gm')) gmApply();
</script>
</main></div>

{% elif tab == 'cameras' %}
<div class="wrap full"><main>
<p class="count">The cameras used to watch the process in situ, read from each paper in a separate pass (it doesn't touch
the defect extraction), so set-ups can be compared across papers. Only papers with an in-situ detection by a camera
(the Vision group in Defect × sensor) are read; thermal cameras are left out. Every camera is backed by quotes, and
its make, model and every number must be printed in the paper; <span class="b warn">flagged</span> means one wasn't, so check it.</p>
<div class="card" style="display:flex;flex-wrap:wrap;gap:10px;align-items:center">
{{ beamswitch() }}<span><b>{{ done }} of {{ n_cands }}</b> in-situ vision papers read · {{ n_all }} camera{{ '' if n_all==1 else 's' }} in {{ n_papers }} paper{{ '' if n_papers==1 else 's' }}, {{ n_verified }} checked.</span>
{% if vtodo %}<button onclick='runJob("vision", {{ vtodo|tojson }})'>Read the {{ vtodo|length }} remaining paper{{ '' if vtodo|length==1 else 's' }}</button>{% endif %}
<select id="visbackend" title="Which model reads the papers" style="padding:6px 8px;border:1px solid var(--line);border-radius:8px;background:var(--bg);color:var(--ink);font:inherit">
{% for mid, label in vmodels.items() %}<option value="claude:{{ mid }}" {{ 'selected' if mid==vdefault }}>{{ label }} (Claude API)</option>{% endfor %}
<option value="lmstudio:">Local LLM (LM Studio)</option></select>
{% if vtodo %}<span class="note">You'll see the estimated cost before anything is sent.</span>{% endif %}
{% if n_all %}<span style="flex:1"></span><a class="mini" href="{{ url_for('cameras_csv', **keep) }}">Download as CSV</a>{% endif %}</div>
{% if n_all %}
<div class="card"><h2>At a glance</h2><div class="glance">
<table><tr><th>Setting</th><th>Given for</th><th>Median</th><th>Range</th></tr>
{% for key, label in [('resolution', 'Resolution (pixels)'), ('fps', 'Frame rate'), ('distance', 'Distance'), ('angle', 'Viewing angle'), ('exposure', 'Exposure')] %}{% set g = glance[key] %}
<tr><td>{{ label }}</td>{% if g %}<td>{{ g.n }} of {{ n_all }}</td><td><b>{{ g.median }}</b></td><td class="note">{{ g.lo }} to {{ g.hi }}</td>{% else %}<td colspan="3" class="note">not given</td>{% endif %}</tr>{% endfor %}</table>
{% for key, label in [('mounting', 'Mounting'), ('view_position', 'Position'), ('camera_type', 'Camera'), ('illumination', 'Lighting'), ('analysis', 'Analysis'), ('use', 'Used for')] %}
<table><tr><th colspan="2">{{ label }}</th></tr>{% for v, n in tallies[key] %}<tr><td>{{ v }}</td><td class="num">{{ n }}</td></tr>{% endfor %}</table>{% endfor %}
</div></div>{% endif %}
{% if n_all %}{{ issuecard(iss, 'cameras') }}{% endif %}
<form method="get" class="actions"><input type="hidden" name="sort" value="{{ sort }}"><input type="hidden" name="desc" value="{{ '1' if desc else '0' }}">
{% for name, opts, all in [('mounting', mountings.keys(), 'Any mounting'), ('camera_type', camtypes, 'Any camera'), ('illumination', illuminations, 'Any lighting'), ('analysis', analyses, 'Any analysis'), ('use', uses, 'Any use')] %}
<select name="{{ name }}" onchange="this.form.submit()" style="padding:6px 8px;border:1px solid var(--line);border-radius:8px;background:var(--bg);color:var(--ink);font:inherit"><option value="">{{ all }}</option>
{% for o in opts %}<option value="{{ o }}" {{ 'selected' if f[name]==o }}>{{ o }}</option>{% endfor %}</select>{% endfor %}
<input type="text" name="q" value="{{ f.q }}" placeholder="search: Xiris, CNN, paper title…" style="padding:6px 8px;border:1px solid var(--line);border-radius:8px;background:var(--bg);color:var(--ink);font:inherit">
<label class="note"><input type="checkbox" name="verified" value="1" {{ 'checked' if f.verified }} onchange="this.form.submit()"> checked only</label>
<button class="ghost">Filter</button>{% if f.values()|select|list %}<a class="mini" href="{{ url_for('cameras_view') }}">Clear</a>{% endif %}</form>
{% if not rows %}<div class="card">{% if n_all %}Nothing matches.{% else %}No cameras read yet: use the button above, or try one paper first from its page.{% endif %}</div>{% else %}
<div class="card camtable"><table>
<tr>{% macro sh(col, label) %}<a href="{{ url_for('cameras_view', sort=col, desc='0' if sort==col and desc else '1', **keep) }}">{{ label }}{% if sort==col %} {{ '▼' if desc else '▲' }}{% endif %}</a>{% endmacro %}
<th>{{ sh('year', 'Paper') }}</th><th>Camera</th><th>{{ sh('resolution', 'Resolution') }}</th><th>{{ sh('fps', 'Frame rate') }}</th>
<th>Mounting</th><th>{{ sh('distance', 'Distance') }}</th><th>{{ sh('angle', 'View') }}</th><th>Optics</th><th>Lighting</th>
<th>{{ sh('exposure', 'Exposure') }}</th><th>Images of</th><th>Analysis</th><th>Defects</th><th></th></tr>
{% for c in rows %}{% set fl = json.loads(c.filters or '[]') %}<tr>
<td><a href="{{ url_for('paper', slug=c.slug) }}">{{ c.title[:70] }}{% if c.title|length > 70 %}…{% endif %}</a> <span class="cat">{{ c.year or '' }}</span>{% if c.role %}<div class="note">{{ c.role }}</div>{% endif %}</td>
<td><b>{% if c.maker and c.model and c.model.lower().startswith(c.maker.lower()) %}{{ c.model }}{% else %}{{ ((c.maker or '') ~ ' ' ~ (c.model or ''))|trim or 'not named' }}{% endif %}</b><div class="note">{{ c.camera_type }}{% if c.sensor_type or c.colour %} · {{ [c.sensor_type, c.colour]|select|join(', ') }}{% endif %}</div></td>
<td class="nw">{% if c.width_px %}{{ c.width_px }} × {{ c.height_px }}{% else %}<span class="empty">·</span>{% endif %}</td>
<td class="nw">{% if c.fps is not none %}{{ '%g'|format(c.fps) }} fps{% else %}<span class="empty">·</span>{% endif %}</td>
<td><span class="b {{ 'info' if c.mounting=='tool head' else 'mute' }}">{{ c.mounting }}</span>{% if c.mounting_detail %}<div class="note">{{ c.mounting_detail }}</div>{% endif %}</td>
<td class="nw">{% if c.distance_mm is not none %}{{ '%g'|format(c.distance_mm) }} mm{% if c.distance_to %}<div class="note">to {{ c.distance_to }}</div>{% endif %}{% else %}<span class="empty">·</span>{% endif %}</td>
<td>{{ c.view_position }}{% if c.view_angle_deg is not none %}, {{ '%g'|format(c.view_angle_deg) }}°{% endif %}</td>
<td class="note">{% if c.lens %}{{ c.lens }}{% if c.focal_length_mm is not none %} ({{ '%g'|format(c.focal_length_mm) }} mm){% endif %}<br>{% elif c.focal_length_mm is not none %}{{ '%g'|format(c.focal_length_mm) }} mm lens<br>{% endif %}{{ fl|join('; ') }}</td>
<td class="note">{{ c.illumination }}{% if c.illumination_detail %}: {{ c.illumination_detail }}{% endif %}</td>
<td class="note">{% if c.exposure_ms is not none %}{{ '%g'|format(c.exposure_ms) }} ms{% endif %}{% if c.triggering %}<div>{{ c.triggering }}</div>{% endif %}</td>
<td class="note">{{ json.loads(c.imaged or '[]')|join(', ') }}</td>
<td class="note">{{ c.analysis }}{% if c.method %}: {{ c.method }}{% endif %} · <b>{{ c.use }}</b>{% if c.dataset_images %}<div>{{ c.dataset_images }} images{% if c.dataset_classes %}, {{ c.dataset_classes }} classes{% endif %}</div>{% endif %}</td>
<td class="note">{{ json.loads(c.defects or '[]')|join(', ') }}</td>
<td><details><summary class="note">{% if c.status == 'verified' %}<span class="b ok">checked</span>{% else %}<span class="b warn">flagged</span>{% endif %} quotes</summary>
{% if c.problems %}<div class="note"><span class="b warn">{{ c.problems }}</span></div>{% endif %}
{% for k in ['resolution_printed', 'frame_rate_printed', 'distance_printed', 'view_angle_printed', 'exposure_printed', 'focal_length_printed'] %}{% if c[k] %}<div class="note">{{ k.replace('_printed', '').replace('_', ' ') }} as printed: “{{ c[k] }}”</div>{% endif %}{% endfor %}
{% if c.field_of_view or c.spatial_resolution %}<div class="note">{{ [c.field_of_view, c.spatial_resolution]|select|join(' · ') }}</div>{% endif %}
{% for q in json.loads(c.evidence or '[]') %}<div class="note" style="margin-top:4px">“{{ q.quote }}” <span class="cat">p. {{ q.found_page or q.page }}{% if q.result == 'not_found' %} · not found{% endif %}</span></div>{% endfor %}
</details></td></tr>{% endfor %}</table></div>{% endif %}
</main></div>

{% elif tab == 'microphones' %}
<div class="wrap full"><main>
<p class="count">The microphones, contact acoustic emission (AE) sensors and accelerometers the authors used, read from
each paper in a separate pass (it doesn't touch the defect extraction), so acoustic set-ups can be compared across
papers. Papers with a detection by an Acoustic-group sensor in Defect × sensor are read, in situ or after the build.
Every sensor is backed by quotes, and its make, model, every number and every frequency band must be printed in the
paper; <span class="b warn">flagged</span> means one wasn't, so check it.</p>
<div class="card" style="display:flex;flex-wrap:wrap;gap:10px;align-items:center">
{{ beamswitch() }}<span><b>{{ done }} of {{ n_cands }}</b> acoustic papers read · {{ n_all }} sensor{{ '' if n_all==1 else 's' }} in {{ n_papers }} paper{{ '' if n_papers==1 else 's' }}, {{ n_verified }} checked.</span>
{% if mtodo %}<button onclick='runJob("audio", {{ mtodo|tojson }})'>Read the {{ mtodo|length }} remaining paper{{ '' if mtodo|length==1 else 's' }}</button>{% endif %}
<select id="audbackend" title="Which model reads the papers" style="padding:6px 8px;border:1px solid var(--line);border-radius:8px;background:var(--bg);color:var(--ink);font:inherit">
{% for mid, label in vmodels.items() %}<option value="claude:{{ mid }}" {{ 'selected' if mid==vdefault }}>{{ label }} (Claude API)</option>{% endfor %}
<option value="lmstudio:">Local LLM (LM Studio)</option></select>
{% if mtodo or extra %}<span class="note">You'll see the estimated cost before anything is sent.</span>{% endif %}
{% if n_all %}<span style="flex:1"></span><a class="mini" href="{{ url_for('microphones_csv', **keep) }}">Download as CSV</a>{% endif %}
{% if extra %}<details style="flex-basis:100%"><summary class="note">{{ extra|length }} more paper{{ '' if extra|length==1 else 's' }} mention microphones or acoustic emission at least 5 times but have no acoustic detection in the database yet (reviews left out)</summary>
<div class="note" style="margin:6px 0">Some haven't been through the defect extraction yet; others only discuss acoustic sensing. Papers with no acoustic sensor of their own come back with none.</div>
<button class="ghost" onclick='runJob("audio", {{ extra|tojson }})'>Read these {{ extra|length }} too</button>
<ul class="note">{% for s in extra %}<li><a href="{{ url_for('paper', slug=s) }}">{{ s }}</a></li>{% endfor %}</ul></details>{% endif %}</div>
{% if n_all %}
<div class="card"><h2>At a glance</h2><div class="glance">
<table><tr><th>Setting</th><th>Given for</th><th>Median</th><th>Range</th></tr>
{% for key, label in [('high', 'Frequency range, top'), ('low', 'Frequency range, bottom'), ('rate', 'Sample rate'), ('distance', 'Distance'), ('angle', 'Angle'), ('sensitivity', 'Sensitivity')] %}{% set g = glance[key] %}
<tr><td>{{ label }}</td>{% if g %}<td>{{ g.n }} of {{ n_all }}</td><td><b>{{ g.median }}</b></td><td class="note">{{ g.lo }} to {{ g.hi }}</td>{% else %}<td colspan="3" class="note">not given</td>{% endif %}</tr>{% endfor %}</table>
{% for key, label in [('sensor_kind', 'Sensor'), ('placement', 'Placement'), ('timing', 'When'), ('relative_position', 'Position'), ('domains', 'Signal analysed as'), ('analysis', 'Analysis'), ('use', 'Used for')] %}
<table><tr><th colspan="2">{{ label }}</th></tr>{% for v, n in tallies[key] %}<tr><td>{{ v }}</td><td class="num">{{ n }}</td></tr>{% endfor %}</table>{% endfor %}
</div>

</div>{% endif %}
{% if n_all %}{{ issuecard(iss, 'microphones and acoustic sensors') }}{% endif %}
<form method="get" class="actions"><input type="hidden" name="sort" value="{{ sort }}"><input type="hidden" name="desc" value="{{ '1' if desc else '0' }}">
{% for name, opts, all in [('sensor_kind', kinds, 'Any sensor'), ('placement', placements.keys(), 'Any placement'), ('timing', timings, 'In situ or after'), ('analysis', analyses, 'Any analysis'), ('use', uses, 'Any use')] %}
<select name="{{ name }}" onchange="this.form.submit()" style="padding:6px 8px;border:1px solid var(--line);border-radius:8px;background:var(--bg);color:var(--ink);font:inherit"><option value="">{{ all }}</option>
{% for o in opts %}<option value="{{ o }}" {{ 'selected' if f[name]==o }}>{{ o }}</option>{% endfor %}</select>{% endfor %}
<input type="text" name="q" value="{{ f.q }}" placeholder="search: Shure, NI 9234, noise, CNN…" style="padding:6px 8px;border:1px solid var(--line);border-radius:8px;background:var(--bg);color:var(--ink);font:inherit">
<label class="note"><input type="checkbox" name="verified" value="1" {{ 'checked' if f.verified }} onchange="this.form.submit()"> checked only</label>
<button class="ghost">Filter</button>{% if f.values()|select|list %}<a class="mini" href="{{ url_for('microphones_view') }}">Clear</a>{% endif %}</form>
{% if not rows %}<div class="card">{% if n_all %}Nothing matches.{% else %}No acoustic sensors read yet: use the button above, or try one paper first from its page.{% endif %}</div>{% else %}
<div class="card camtable mictable"><table>
<tr>{% macro sh(col, label) %}<a href="{{ url_for('microphones_view', sort=col, desc='0' if sort==col and desc else '1', **keep) }}">{{ label }}{% if sort==col %} {{ '▼' if desc else '▲' }}{% endif %}</a>{% endmacro %}
<th>{{ sh('year', 'Paper') }}</th><th>Sensor</th><th>{{ sh('freq', 'Frequency range') }}</th><th>{{ sh('rate', 'Sample rate') }}</th>
<th>Placement</th><th>{{ sh('distance', 'Distance') }}</th><th>{{ sh('angle', 'Position') }}</th><th>Acquisition</th>
<th>Analysis</th><th>Useful bands</th><th>Defects</th><th>Issues</th><th></th></tr>
{% for c in rows %}<tr>
<td><a href="{{ url_for('paper', slug=c.slug) }}">{{ c.title[:70] }}{% if c.title|length > 70 %}…{% endif %}</a> <span class="cat">{{ c.year or '' }}</span>{% if c.role %}<div class="note">{{ c.role }}</div>{% endif %}</td>
<td><b>{% if c.maker and c.model and c.model.lower().startswith(c.maker.lower()) %}{{ c.model }}{% else %}{{ ((c.maker or '') ~ ' ' ~ (c.model or ''))|trim or 'not named' }}{% endif %}</b>
<div class="note">{{ c.sensor_kind }}{% if c.directivity and c.directivity != 'not stated' %} · {{ c.directivity }}{% endif %}</div>
<div><span class="b {{ 'info' if c.timing=='in situ' else 'mute' }}">{{ c.timing }}</span></div></td>
<td class="nw">{% if c.freq_low_hz is not none or c.freq_high_hz is not none %}{{ hz(c.freq_low_hz) or '?' }} to {{ hz(c.freq_high_hz) or '?' }}{% else %}<span class="empty">·</span>{% endif %}</td>
<td class="nw">{% if c.sample_rate_hz is not none %}{{ hz(c.sample_rate_hz) }}{% if c.bit_depth %}<div class="note">{{ c.bit_depth }}-bit</div>{% endif %}{% else %}<span class="empty">·</span>{% endif %}</td>
<td><span class="b {{ 'info' if c.placement=='tool head' else 'mute' }}">{{ c.placement }}</span>{% if c.placement_detail %}<div class="note">{{ c.placement_detail }}</div>{% endif %}{% if c.coupling %}<div class="note">coupling: {{ c.coupling }}</div>{% endif %}</td>
<td class="nw">{% if c.distance_mm is not none %}{{ '%g'|format(c.distance_mm) }} mm{% if c.distance_to %}<div class="note">to {{ c.distance_to }}</div>{% endif %}{% else %}<span class="empty">·</span>{% endif %}</td>
<td>{{ c.relative_position }}{% if c.angle_deg is not none %}, {{ '%g'|format(c.angle_deg) }}°{% endif %}</td>
<td class="note">{% for label, v in [('DAQ', c.daq), ('amplifier', c.amplifier), ('gain', c.gain_printed), ('sensitivity', c.sensitivity_printed), ('filter', c.filtering), ('sync', c.synchronisation), ('noise', c.noise_handling)] %}{% if v %}<div>{{ label }}: {{ v }}</div>{% endif %}{% endfor %}</td>
<td class="note">{{ json.loads(c.domains or '[]')|join(', ') }}{% if c.method %}<div>{{ c.method }}</div>{% endif %}<div>{{ c.analysis }} · <b>{{ c.use }}</b></div>{% set fw = json.loads(c.fused_with or '[]') %}{% if fw %}<div>with {{ fw|join(', ') }}</div>{% endif %}{% if c.dataset_samples %}<div>{{ c.dataset_samples }} samples{% if c.dataset_classes %}, {{ c.dataset_classes }} classes{% endif %}</div>{% endif %}</td>
<td class="note">{{ json.loads(c.useful_bands or '[]')|join('; ') }}</td>
<td class="note">{{ json.loads(c.defects or '[]')|join(', ') }}</td>
<td class="note">{% set iss = json.loads(c.issues or '[]') %}{% if iss %}<ul style="margin:0;padding-left:16px">{% for i in iss %}<li>{{ i }}</li>{% endfor %}</ul>{% endif %}</td>
<td><details><summary class="note">{% if c.status == 'verified' %}<span class="b ok">checked</span>{% else %}<span class="b warn">flagged</span>{% endif %} quotes</summary>
{% if c.problems %}<div class="note"><span class="b warn">{{ c.problems }}</span></div>{% endif %}
{% for k in ['frequency_range_printed', 'sample_rate_printed', 'distance_printed', 'angle_printed', 'sensitivity_printed', 'gain_printed'] %}{% if c[k] %}<div class="note">{{ k.replace('_printed', '').replace('_', ' ') }} as printed: “{{ c[k] }}”</div>{% endif %}{% endfor %}
{% for q in json.loads(c.evidence or '[]') %}<div class="note" style="margin-top:4px">“{{ q.quote }}” <span class="cat">p. {{ q.found_page or q.page }}{% if q.result == 'not_found' %} · not found{% endif %}</span></div>{% endfor %}
</details></td></tr>{% endfor %}</table></div>{% endif %}
</main></div>

{% elif tab == 'accuracy' %}
<div class="wrap full"><main>
<p class="count">How well each paper's own detection methods performed, as the paper reports it (accuracy, precision,
recall, F1, AUC, mAP, IoU, error), read in a separate pass (it doesn't touch the defect extraction). Each result is
tied to one of the paper's detection examples, so it shows its defect and sensor. Papers with a detection example
that use accuracy-type words at least 3 times are read. Every result is backed by quotes and every figure must be
printed in the paper; <span class="b warn">flagged</span> means one wasn't, so check it. Figures from different
papers are on different data and tasks, so compare them with care.</p>
<div class="card" style="display:flex;flex-wrap:wrap;gap:10px;align-items:center">
{{ beamswitch() }}<span><b>{{ done }} of {{ n_cands }}</b> papers read · {{ n_all }} result{{ '' if n_all==1 else 's' }} in {{ n_papers }} paper{{ '' if n_papers==1 else 's' }}, {{ n_verified }} checked{% if n_empty > 0 %} · {{ n_empty }} read with no figures{% endif %}.</span>
{% if atodo %}<button onclick='runJob("accuracy", {{ atodo|tojson }})'>Read the {{ atodo|length }} remaining paper{{ '' if atodo|length==1 else 's' }}</button>{% endif %}
<select id="accbackend" title="Which model reads the papers" style="padding:6px 8px;border:1px solid var(--line);border-radius:8px;background:var(--bg);color:var(--ink);font:inherit">
{% for mid, label in vmodels.items() %}<option value="claude:{{ mid }}" {{ 'selected' if mid==vdefault }}>{{ label }} (Claude API)</option>{% endfor %}
<option value="lmstudio:">Local LLM (LM Studio)</option></select>
{% if atodo %}<span class="note">You'll see the estimated cost before anything is sent.</span>{% endif %}
{% if n_all %}<span style="flex:1"></span><a class="mini" href="{{ url_for('accuracy_csv', **keep) }}">Download as CSV</a>{% endif %}</div>
{% if n_all %}
<div class="card"><h2>At a glance</h2>
<p class="note" style="margin-top:0">The proposed or only method in each paper ({{ n_head }} results; baselines left out).</p>
<div class="glance">
<table><tr><th>Sensor group</th><th>Results</th><th>Accuracy: median</th><th>range</th><th>F1: median</th></tr>
{% for g, n, a, f1 in by_group %}<tr><td><a href="{{ url_for('accuracy_view', group=g, headline='1') }}">{{ g }}</a></td><td class="num">{{ n }}</td>
{% if a %}<td><b>{{ a.median }}</b> <span class="note">({{ a.n }})</span></td><td class="note">{{ a.lo }} to {{ a.hi }}</td>{% else %}<td class="note" colspan="2">no accuracy given</td>{% endif %}
<td>{% if f1 %}{{ f1.median }} <span class="note">({{ f1.n }})</span>{% else %}<span class="empty">·</span>{% endif %}</td></tr>{% endfor %}</table>
<table><tr><th>When</th><th>Accuracy: median</th><th>range</th></tr>
{% for t, a in by_timing %}{% if a %}<tr><td>{{ t }}</td><td><b>{{ a.median }}</b> <span class="note">({{ a.n }})</span></td><td class="note">{{ a.lo }} to {{ a.hi }}</td></tr>{% endif %}{% endfor %}</table>
{% for key, label in [('evaluated_on', 'Evaluated on'), ('metric', 'Figures given'), ('role', 'Role (all results)')] %}
<table><tr><th colspan="2">{{ label }}</th></tr>{% for v, n in tallies[key] %}<tr><td>{{ v }}</td><td class="num">{{ n }}</td></tr>{% endfor %}</table>{% endfor %}
</div>
{% if caveats %}<details style="margin-top:10px"><summary><b>Caveats the authors state</b> <span class="note">{{ caveats|length }} result{{ '' if caveats|length==1 else 's' }}</span></summary>
<table style="font-size:13px;margin-top:6px">{% for r, items in caveats %}<tr><td style="min-width:260px"><a href="{{ url_for('paper', slug=r.slug) }}">{{ r.title[:80] }}{% if r.title|length > 80 %}…{% endif %}</a><div class="note">{{ r.model or r.method }}</div></td>
<td><ul style="margin:0;padding-left:18px">{% for i in items %}<li>{{ i }}</li>{% endfor %}</ul></td></tr>{% endfor %}</table></details>{% endif %}
</div>{% endif %}
{% if chart %}
<div class="card" id="accchart"><h2>Reported figure for each paper</h2>
<p class="note" style="margin:2px 0 10px">One bar per paper: the best overall figure its proposed (or only) method reports, within the filters below.
A paper covering several sensor or defect groups appears under each; defect groups are those of the Defect × sensor matrix. Papers measure on their own data, so read across bars with care.</p>
<div class="actions" style="margin-bottom:10px">
<span class="seg" role="group" aria-label="Group by"><span class="note">Group by</span>
<button type="button" data-by="group" class="on">Sensor group</button><button type="button" data-by="defect">Defect group</button></span>
<span class="seg" role="group" aria-label="Figure"><span class="note">Figure</span>
{% for k, label in [('accuracy', 'Accuracy'), ('f1', 'F1'), ('precision', 'Precision'), ('recall', 'Recall')] %}<button type="button" data-metric="{{ k }}" class="{{ 'on' if k=='accuracy' }}">{{ label }}</button>{% endfor %}</span>
<span class="seg" role="group" aria-label="Monitoring"><span class="note">Monitoring</span>
{% for k, label, tip in [('all', 'All', 'every result'), ('in', 'In situ', 'detected while the metal is being deposited'), ('ex', 'Ex situ', 'detected between layers or after the build')] %}<button type="button" data-when="{{ k }}" class="{{ 'on' if k=='all' }}" title="{{ tip }}">{{ label }}</button>{% endfor %}</span>
<span class="acclegend note"><span class="key"><i class="sw" style="--c:var(--muted)"></i> test set, cross-validation, validation or new builds</span> <span class="key"><i class="sw weak" style="--c:var(--muted)"></i> training data or not stated</span> <span class="key"><i class="sw med"></i> median of the group</span></span>
</div>
<div class="acclegend note" id="acckey" style="margin:-2px 0 10px"></div>
<div class="accsec top"><div class="accaxis"><span></span><div class="ticks"><span style="left:0">0%</span><span style="left:25%">25%</span><span style="left:50%">50%</span><span style="left:75%">75%</span><span style="left:100%">100%</span></div><span></span></div><div class="pie-head note"></div></div>
<div id="accbars"></div>
<div id="acctip" class="acctip" role="tooltip" hidden></div>
</div>
<script>
(function(){
  const ACC = {{ chart|tojson }};
  const COL = {{ chart_colours|tojson }};
  const DG = {{ chart_dgroups|tojson }};
  const colourOf = (kind, name) => { const i = COL[kind].indexOf(name); return i < 0 ? 'var(--pie-rest)' : 'var(--pie-' + (i + 1) + ')'; };
  const bandsOf = (kind, names) => {          // one band per colour, in the fixed colour order, "other" last, at most 4
    const idx = [...new Set(names.map(n => COL[kind].indexOf(n)).map(i => i < 0 ? 99 : i))].sort((a, b) => a - b).slice(0, 4);
    return idx.map(i => i === 99 ? 'var(--pie-rest)' : 'var(--pie-' + (i + 1) + ')');
  };
  const NONE = 'not tied to a detection example';
  let by = 'group', metric = 'accuracy', when = 'all';
  const EX = ['between_layers', 'post_print'];
  const inWhen = r => when === 'all' || (when === 'in' ? r.timings.includes('in_situ') : r.timings.some(t => EX.includes(t)));
  const weak = e => e === 'training set' || e === 'not stated';
  const fmt = v => (Math.round(v * 100) / 100) + '%';
  const el = (tag, cls, text) => { const e = document.createElement(tag); if (cls) e.className = cls; if (text != null) e.textContent = text; return e; };
  function draw(){
    const cats = new Map();
    for (const r of ACC){
      const v = r[metric]; if (v == null || !inWhen(r)) continue;
      const keys = (by === 'group' ? r.groups : r.dgroups);
      for (const k of (keys.length ? keys : [NONE])){
        if (!cats.has(k)) cats.set(k, new Map());
        const m = cats.get(k), cur = m.get(r.slug), overall = !r.target || r.target === 'overall';
        if (!cur || (overall && !cur.overall) || (overall === cur.overall && v > cur.v)) m.set(r.slug, {v, overall, r});
      }
    }
    const list = [...cats.entries()].map(([k, m]) => [k, [...m.values()].sort((a, b) => b.v - a.v)])
      .sort((a, b) => (a[0] === NONE) - (b[0] === NONE)
            || (by === 'defect' ? DG.order.indexOf(a[0]) - DG.order.indexOf(b[0]) : b[1].length - a[1].length)
            || a[0].localeCompare(b[0]));
    const kind = by === 'group' ? 'defects' : 'sensors', shown = new Set();
    const box = document.getElementById('accbars'); box.replaceChildren();
    if (!list.length){ box.append(el('p', 'note', 'No paper reports this figure ' + (when === 'in' ? 'for in-situ monitoring ' : when === 'ex' ? 'for ex-situ monitoring ' : '') + 'within the filters.')); document.getElementById('acckey').replaceChildren(); return; }
    for (const [cat, items] of list){
      const vals = items.map(i => i.v).sort((a, b) => a - b), n = vals.length;
      const med = n % 2 ? vals[(n - 1) / 2] : (vals[n / 2 - 1] + vals[n / 2]) / 2;
      const sec = el('div', 'accsec'), col = el('div'); sec.append(col);
      const head = el('div', 'acccat');
      head.append(el('b', null, cat), el('span', 'note', ' ' + n + ' paper' + (n === 1 ? '' : 's') + ' · median ' + fmt(med)));
      if (by === 'defect' && cat !== NONE){
        const ds = [...new Set(items.flatMap(i => i.r.defects).filter(d => DG.of[d] === cat))].sort();
        head.append(el('div', 'note', ds.join(', ')));
      }
      col.append(head);
      for (const it of items){
        const r = it.r, row = el('a', 'accrow'); row.href = '/paper/' + r.slug;
        row.setAttribute('aria-label', r.title + ': ' + fmt(it.v));
        const lab = el('span', 'acclab', r.title); lab.append(el('span', 'cat', ' ' + (r.year || '')));
        const track = el('span', 'acctrack'), bar = el('span', 'accbar' + (weak(r.evaluated_on) ? ' weak' : ''));
        bar.style.width = Math.max(0, Math.min(100, it.v)) + '%';
        const names = r[kind].length ? r[kind] : ['(none)'];
        for (const c of bandsOf(kind, names)){ const b = el('i'); b.style.setProperty('--c', c); bar.append(b); }
        names.forEach(n => shown.add(COL[kind].includes(n) ? n : null));
        const tick = el('i', 'accmed'); tick.style.left = med + '%';
        track.append(bar, tick);
        row.append(lab, track, el('span', 'accval', fmt(it.v) + (it.overall ? '' : '*')));
        row.addEventListener('mouseenter', e => tip(e, it, cat));
        row.addEventListener('mousemove', move);
        row.addEventListener('mouseleave', () => { document.getElementById('acctip').hidden = true; });
        col.append(row);
      }
      if (cat !== NONE) sec.append(pie(kind, items, cat));
      box.append(sec);
    }
    const key = document.getElementById('acckey'); key.replaceChildren(el('b', null, 'Colour: ' + (kind === 'defects' ? 'defect detected' : 'sensor used')));
    const item = (c, n) => { const k = el('span', 'key'), s = el('i', 'sw'); s.style.setProperty('--c', c); k.append(s, document.createTextNode(n)); key.append(k); };
    for (const n of COL[kind]) if (shown.has(n)) item(colourOf(kind, n), n);
    if (shown.has(null)) item('var(--pie-rest)', kind === 'defects' ? 'other defects' : 'other sensors');
  }
  function pie(kind, items, cat){
    // how many of the section's papers use each sensor (or detect each defect); a paper counts once per name
    const counts = new Map(), rest = new Set();
    for (const it of items) for (const n of new Set(it.r[kind].map(n => COL[kind].includes(n) ? n : null)))
      counts.set(n, (counts.get(n) || 0) + 1);
    for (const it of items) for (const n of it.r[kind]) if (!COL[kind].includes(n)) rest.add(n);
    const parts = [...counts.entries()].sort((a, b) => (a[0] === null) - (b[0] === null) || b[1] - a[1]);
    const total = parts.reduce((t, p) => t + p[1], 0), other = kind === 'defects' ? 'other defects' : 'other sensors';
    const box = el('div', 'accpie');
    box.append(el('div', 'note', (kind === 'defects' ? 'Defects detected' : 'Sensors used') + ' in ' + cat));
    const NS = 'http://www.w3.org/2000/svg', svg = document.createElementNS(NS, 'svg');
    svg.setAttribute('viewBox', '0 0 120 120'); svg.setAttribute('role', 'img');
    svg.setAttribute('aria-label', parts.map(([n, c]) => (n || other) + ' ' + c).join(', '));
    let a0 = -Math.PI / 2;
    for (const [n, c] of parts){
      const a1 = a0 + 2 * Math.PI * c / total, colour = n ? colourOf(kind, n) : 'var(--pie-rest)';
      let shape;
      if (parts.length === 1){ shape = document.createElementNS(NS, 'circle'); shape.setAttribute('cx', 60); shape.setAttribute('cy', 60); shape.setAttribute('r', 56); }
      else {
        const p = a => [60 + 56 * Math.cos(a), 60 + 56 * Math.sin(a)].map(v => v.toFixed(2)).join(' ');
        shape = document.createElementNS(NS, 'path');
        shape.setAttribute('d', 'M60 60 L' + p(a0) + ' A56 56 0 ' + (a1 - a0 > Math.PI ? 1 : 0) + ' 1 ' + p(a1) + ' Z');
      }
      shape.setAttribute('class', 'slice'); shape.style.fill = colour;
      const pct = Math.round(100 * c / total);
      shape.addEventListener('mouseenter', e => { const t = document.getElementById('acctip'); t.replaceChildren(el('b', null, n || other),
        el('div', null, c + ' of ' + total + ' (' + pct + '%) in ' + cat));
        if (!n) t.append(el('div', 'note', [...rest].sort().join(', ')));
        t.hidden = false; move(e); });
      shape.addEventListener('mousemove', move);
      shape.addEventListener('mouseleave', () => { document.getElementById('acctip').hidden = true; });
      svg.append(shape); a0 = a1;
    }
    box.append(svg);
    const tbl = el('table', 'pielegend');
    for (const [n, c] of parts){
      const tr = el('tr'), sw = el('i', 'sw'); sw.style.setProperty('--c', n ? colourOf(kind, n) : 'var(--pie-rest)');
      const td = el('td'); td.append(sw, document.createTextNode(n || other)); if (!n) td.title = [...rest].sort().join(', ');
      tr.append(td, el('td', 'num', String(c)), el('td', 'num note', Math.round(100 * c / total) + '%')); tbl.append(tr);
    }
    box.append(tbl);
    return box;
  }
  function tip(e, it, cat){
    const r = it.r, t = document.getElementById('acctip'); t.replaceChildren();
    t.append(el('b', null, r.title));
    const lines = [[(r.model || r.method || 'method not named'), ''], [metric.toUpperCase() === 'F1' ? 'F1' : metric[0].toUpperCase() + metric.slice(1), fmt(it.v) + (it.overall ? '' : ' (class: ' + r.target + ')')],
                   ['Task', r.task || ''], ['Evaluated on', r.evaluated_on], ['Defects', r.defects.join(', ')],
                   ['Sensors', r.sensors.join(', ')], ['Group', cat]];
    for (const [k, v] of lines){ if (!v && k !== lines[0][0]) continue; const d = el('div'); if (v){ d.append(el('span', 'note', k + ' '), document.createTextNode(v)); } else d.textContent = k; t.append(d); }
    if (r.status === 'flagged') t.append(el('div', 'note', 'flagged: check the quotes'));
    t.hidden = false; move(e);
  }
  function move(e){
    const t = document.getElementById('acctip'), c = document.getElementById('accchart').getBoundingClientRect();
    let x = e.clientX - c.left + 14, y = e.clientY - c.top + 14;
    if (x + t.offsetWidth > c.width - 8) x = e.clientX - c.left - t.offsetWidth - 14;
    t.style.left = Math.max(4, x) + 'px'; t.style.top = y + 'px';
  }
  document.querySelectorAll('#accchart [data-by]').forEach(b => b.onclick = () => { by = b.dataset.by; document.querySelectorAll('#accchart [data-by]').forEach(x => x.classList.toggle('on', x === b)); draw(); });
  document.querySelectorAll('#accchart [data-metric]').forEach(b => b.onclick = () => { metric = b.dataset.metric; document.querySelectorAll('#accchart [data-metric]').forEach(x => x.classList.toggle('on', x === b)); draw(); });
  document.querySelectorAll('#accchart [data-when]').forEach(b => b.onclick = () => { when = b.dataset.when; document.querySelectorAll('#accchart [data-when]').forEach(x => x.classList.toggle('on', x === b)); draw(); });
  draw();
})();
</script>
<p class="note" style="margin:-6px 0 14px">* a per-class figure: the paper gives no overall one.</p>
{% endif %}
<form method="get" class="actions"><input type="hidden" name="sort" value="{{ sort }}"><input type="hidden" name="desc" value="{{ '1' if desc else '0' }}">
{% for name, opts, all in [('group', groups, 'Any sensor group'), ('timing', timings.keys(), 'Any time'), ('role', roles, 'Any role'), ('evaluated_on', evaluations, 'Any evaluation')] %}
<select name="{{ name }}" onchange="this.form.submit()" style="padding:6px 8px;border:1px solid var(--line);border-radius:8px;background:var(--bg);color:var(--ink);font:inherit"><option value="">{{ all }}</option>
{% for o in opts %}<option value="{{ o }}" {{ 'selected' if f[name]==o }}>{{ timings[o] if name=='timing' else o }}</option>{% endfor %}</select>{% endfor %}
<input type="text" name="q" value="{{ f.q }}" placeholder="search: YOLO, porosity, CNN…" style="padding:6px 8px;border:1px solid var(--line);border-radius:8px;background:var(--bg);color:var(--ink);font:inherit">
<label class="note"><input type="checkbox" name="headline" value="1" {{ 'checked' if f.headline }} onchange="this.form.submit()"> no baselines</label>
<label class="note"><input type="checkbox" name="verified" value="1" {{ 'checked' if f.verified }} onchange="this.form.submit()"> checked only</label>
<button class="ghost">Filter</button>{% if f.values()|select|list %}<a class="mini" href="{{ url_for('accuracy_view') }}">Clear</a>{% endif %}</form>
{% if not rows %}<div class="card">{% if n_all %}Nothing matches.{% else %}No results read yet: use the button above, or try one paper first from its page.{% endif %}</div>{% else %}
<div class="card camtable acctable"><table>
<tr>{% macro sh(col, label) %}<a href="{{ url_for('accuracy_view', sort=col, desc='0' if sort==col and desc else '1', **keep) }}">{{ label }}{% if sort==col %} {{ '▼' if desc else '▲' }}{% endif %}</a>{% endmacro %}
<th>{{ sh('year', 'Paper') }}</th><th>Detects</th><th>Method</th><th>Task</th><th>{{ sh('accuracy', 'Accuracy') }}</th><th>{{ sh('precision', 'Precision') }}</th>
<th>{{ sh('recall', 'Recall') }}</th><th>{{ sh('f1', 'F1') }}</th><th>Other figures</th><th>Evaluated on</th><th>Caveats</th><th></th></tr>
{% for c in rows %}{% set ms = json.loads(c.metrics or '[]') %}<tr>
<td><a href="{{ url_for('paper', slug=c.slug) }}">{{ c.title[:70] }}{% if c.title|length > 70 %}…{% endif %}</a> <span class="cat">{{ c.year or '' }}</span></td>
<td>{% if c.defects %}<b>{{ c.defects|join(', ') }}</b><div class="note">{{ c.sensors|join(', ') }}</div><div>{% for t in c.timings %}<span class="b {{ 'info' if t=='in_situ' else 'mute' }}">{{ timings.get(t, t) }}</span> {% endfor %}</div>{% else %}<span class="note">not tied to a detection example</span>{% endif %}</td>
<td><b>{{ c.model or '' }}</b><div class="note">{{ c.method or '' }}</div><div><span class="b {{ 'mute' if c.role=='baseline or comparison' else 'ok' }}">{{ c.role }}</span></div></td>
<td class="note">{{ c.task or '' }}{% if c.target and c.target != 'overall' %}<div>class: <b>{{ c.target }}</b></div>{% endif %}</td>
{% for k in ['accuracy', 'precision', 'recall', 'f1'] %}<td class="nw">{% if c[k] is not none %}<b>{{ '%g'|format(c[k]) }}%</b>{% else %}<span class="empty">·</span>{% endif %}</td>{% endfor %}
<td class="note">{% for m in ms if m.metric not in ['accuracy', 'precision', 'recall (sensitivity, detection rate)', 'F1 score'] %}<div>{{ m.name or m.metric }}: {{ m.printed }}</div>{% endfor %}</td>
<td class="note">{{ c.evaluated_on }}{% if c.dataset %}<div>{{ c.dataset }}</div>{% endif %}</td>
<td class="note">{% set cv = json.loads(c.caveats or '[]') %}{% if cv %}<ul style="margin:0;padding-left:16px">{% for i in cv %}<li>{{ i }}</li>{% endfor %}</ul>{% endif %}</td>
<td><details><summary class="note">{% if c.status == 'verified' %}<span class="b ok">checked</span>{% else %}<span class="b warn">flagged</span>{% endif %} quotes</summary>
{% if c.problems %}<div class="note"><span class="b warn">{{ c.problems }}</span></div>{% endif %}
{% for m in ms %}<div class="note">{{ m.name or m.metric }} as printed: “{{ m.printed }}”</div>{% endfor %}
{% for sg in c.signals %}<div class="note">Detection example: {{ sg }}</div>{% endfor %}
{% for q in json.loads(c.evidence or '[]') %}<div class="note" style="margin-top:4px">“{{ q.quote }}” <span class="cat">p. {{ q.found_page or q.page }}{% if q.result == 'not_found' %} · not found{% endif %}</span></div>{% endfor %}
</details></td></tr>{% endfor %}</table></div>{% endif %}
</main></div>

{% elif tab == 'datasets' %}
<div class="wrap full"><main>
<p class="count">The data the machine-learning papers trained or tested on, and whether it has been published, read from each
paper in a separate pass (it doesn't touch the defect extraction). Papers that use neural networks or other learning methods
are read, and data papers that publish datasets. Every dataset is backed by quotes, every link must be printed in the paper
(links in the reference list count), and each link is opened once to see if it still works;
<span class="b warn">flagged</span> means a quote, link or number wasn't found in the paper, so check it.</p>
<div class="card" style="display:flex;flex-wrap:wrap;gap:10px;align-items:center">
{{ beamswitch() }}<span><b>{{ done }} of {{ n_cands }}</b> papers read{% if read[0] %} · {{ read[1] or 0 }} train or test a model{% endif %} · {{ n_all }} dataset{{ '' if n_all==1 else 's' }}, <b>{{ sm.public }} with a public link</b>, {{ n_verified }} checked.</span>
{% if dtodo %}<button onclick='runJob("datasets", {{ dtodo|tojson }})'>Read the {{ dtodo|length }} remaining paper{{ '' if dtodo|length==1 else 's' }}</button>{% endif %}
<select id="datbackend" title="Which model reads the papers" style="padding:6px 8px;border:1px solid var(--line);border-radius:8px;background:var(--bg);color:var(--ink);font:inherit">
{% for mid, label in vmodels.items() %}<option value="claude:{{ mid }}" {{ 'selected' if mid==vdefault }}>{{ label }} (Claude API)</option>{% endfor %}
<option value="lmstudio:">Local LLM (LM Studio)</option></select>
{% if dtodo %}<span class="note">You'll see the estimated cost before anything is sent.</span>{% endif %}
{% if n_all %}<span style="flex:1"></span><a class="mini" href="{{ url_for('datasets_csv', **keep) }}">Download as CSV</a>{% endif %}</div>
{% if n_all %}
<div class="card"><h2>At a glance</h2>
<div class="piebody issuepie"><div><p class="note" style="margin:0 0 4px">How the {{ sm.papers }} papers with a dataset share their own data</p>
<svg viewBox="-96 -96 192 192" width="192" height="192" role="img" aria-label="How papers share their data">
{% for sl in sm.pie.slices %}<path d="{{ sl.d }}" fill="{{ sl.colour }}" stroke="var(--panel)" stroke-width="2"><title>{{ sl.name }}: {{ sl.n }} papers ({{ '%.0f'|format(sl.pct) }}%)</title></path>{% endfor %}
{% for sl in sm.pie.slices if sl.label %}<text x="{{ '%.1f'|format(sl.lx) }}" y="{{ '%.1f'|format(sl.ly) }}">{{ '%.0f'|format(sl.pct) }}%</text>{% endfor %}</svg></div>
<div class="glance">
<table class="issuetable" style="min-width:240px"><tr><th>Own data</th><th>Papers</th></tr>{% for a, n in sm.parts %}<tr><td><span class="sw" style="background:{{ sm.colours[a] }}"></span>{{ a }}</td><td class="num">{{ n }}</td></tr>{% endfor %}</table>
<table><tr><th colspan="2">Published on</th></tr>{% for h, n in sm.hosts %}<tr><td>{{ h }}</td><td class="num">{{ n }}</td></tr>{% else %}<tr><td class="note" colspan="2">none yet</td></tr>{% endfor %}</table>
<table><tr><th colspan="2">Kind of data</th></tr>{% for k, n in sm.kinds %}<tr><td>{{ k }}</td><td class="num">{{ n }}</td></tr>{% endfor %}</table>
<table><tr><th colspan="2">Links</th></tr>{% for k, n in sm.links %}<tr><td>{{ k }}</td><td class="num">{{ n }}</td></tr>{% else %}<tr><td class="note" colspan="2">none yet</td></tr>{% endfor %}</table>
</div></div></div>{% endif %}
<form method="get" class="actions">
{% for name, opts, all in [('availability', availabilities, 'Any availability'), ('kind', kinds, 'Any kind'), ('origin', origins, 'Own or others'), ('host', hosts, 'Any host')] %}
<select name="{{ name }}" onchange="this.form.submit()" style="padding:6px 8px;border:1px solid var(--line);border-radius:8px;background:var(--bg);color:var(--ink);font:inherit"><option value="">{{ all }}</option>
{% for o in opts %}<option value="{{ o }}" {{ 'selected' if f[name]==o }}>{{ o }}</option>{% endfor %}</select>{% endfor %}
<input type="text" name="q" value="{{ f.q }}" placeholder="search: melt pool, Zenodo, paper title…" style="padding:6px 8px;border:1px solid var(--line);border-radius:8px;background:var(--bg);color:var(--ink);font:inherit">
<label class="note"><input type="checkbox" name="verified" value="1" {{ 'checked' if f.verified }} onchange="this.form.submit()"> checked only</label>
<button class="ghost">Filter</button>{% if f.values()|select|list %}<a class="mini" href="{{ url_for('datasets_view') }}">Clear</a>{% endif %}</form>
{% if not rows %}<div class="card">{% if n_all %}Nothing matches.{% else %}No datasets read yet: use the button above, or try one paper first from its page.{% endif %}</div>{% else %}
<div class="card camtable dstable"><table>
<tr><th>Dataset</th><th>Paper</th><th>Kind and size</th><th>Availability</th><th>Links</th><th>Code</th><th></th></tr>
{% for d in rows %}<tr>
<td><b>{{ d.name or 'unnamed' }}</b><div class="note">{{ d.description or '' }}</div><div class="note">{{ d.origin }}</div></td>
<td><a href="{{ url_for('paper', slug=d.slug) }}">{{ d.title[:80] }}{% if d.title|length > 80 %}…{% endif %}</a> <span class="cat">{{ d.year or '' }}</span></td>
<td class="note">{{ d.kind }}{% if d.size %}<div><b>{{ d.size }}</b></div>{% endif %}</td>
<td><span class="b {{ 'ok' if d.availability == 'public link' else 'info' if d.availability == 'on request' else 'warn' if d.availability == 'not shared' else 'mute' }}">{{ d.availability }}</span>{% if d.host and d.host != 'none' %}<div class="note">{{ d.host }}</div>{% endif %}</td>
<td>{% for l in d.links_list %}<div><a href="{{ l.url }}" target="_blank" rel="noopener">{{ l.url|replace('https://', '') }}</a>
<span class="b {{ 'ok' if l.status == 'works' else 'bad' if l.status == 'broken' else 'mute' }}" title="{{ 'opened fine' if l.status == 'works' else 'page not found (404) or no such site' if l.status == 'broken' else 'the site refused or timed out: open it yourself' }}">{{ l.status or 'not checked' }}</span></div>{% else %}<span class="empty">·</span>{% endfor %}</td>
<td class="note">{% for c in d.code_list %}<div><a href="{{ c.url }}" target="_blank" rel="noopener">{{ c.url|replace('https://', '') }}</a></div>{% endfor %}</td>
<td><details><summary class="note">{% if d.status == 'verified' %}<span class="b ok">checked</span>{% else %}<span class="b warn">flagged</span>{% endif %} quotes</summary>
{% if d.problems %}<div class="note"><span class="b warn">{{ d.problems }}</span></div>{% endif %}
{% if d.statement %}<div class="note" style="margin-top:4px"><b>Data statement:</b> “{{ d.statement }}”</div>{% endif %}
{% for q in json.loads(d.evidence or '[]') %}<div class="note" style="margin-top:4px">“{{ q.quote }}” <span class="cat">p. {{ q.found_page or q.page }}{% if q.result == 'not_found' %} · not found{% endif %}</span></div>{% endfor %}
</details></td></tr>{% endfor %}</table></div>{% endif %}
</main></div>

{% elif tab == 'relevance' %}
<div class="wrap full"><main>
<p class="count">Which papers in the database are WAAM defect papers, read in a separate pass (it doesn't change anything
else). Claude reads the start of each paper (title, abstract, introduction) and its conclusions and says which process it
is about and how central defects are; detecting, monitoring or preventing defects counts as defects. The level comes from
those two answers: <span class="b ok">WAAM defect paper</span> = WAAM with defects a main subject;
<span class="b info">related</span> = WAAM that only mentions defects, or arc welding or wire-laser / EB AM with defects a
main subject; <span class="b mute">not relevant</span> = the rest. Each answer is backed by a quote;
<span class="b warn">flagged</span> means no quote was found in the paper.</p>
<div class="card" style="display:flex;flex-wrap:wrap;gap:10px;align-items:center">
<span><b>{{ sm.n }} of {{ total }}</b> papers sorted{% if n_bad %} · {{ n_bad }} have no readable text{% endif %}{% if sm.flagged %} · {{ sm.flagged }} flagged{% endif %}.</span>
{% if rtodo %}<button onclick='runJob("relevance", {{ rtodo|tojson }})'>Sort the {{ rtodo|length }} remaining paper{{ '' if rtodo|length==1 else 's' }}</button>{% endif %}
<select id="relbackend" title="Which model reads the papers" style="padding:6px 8px;border:1px solid var(--line);border-radius:8px;background:var(--bg);color:var(--ink);font:inherit">
{% for mid, label in vmodels.items() %}<option value="claude:{{ mid }}" {{ 'selected' if mid==vdefault }}>{{ label }} (Claude API)</option>{% endfor %}
<option value="lmstudio:">Local LLM (LM Studio)</option></select>
{% if rtodo %}<span class="note">You'll see the estimated cost before anything is sent.</span>{% endif %}
{% if sm.n %}<span style="flex:1"></span><a class="mini" href="{{ url_for('relevance_csv', **keep) }}">Download as CSV</a>{% endif %}</div>
{% if sm.n %}
<div class="card"><h2>At a glance</h2>
<div class="relhero"><span class="big">{{ '%.0f'|format(sm.pct) }}%</span><span>of the {{ sm.n }} papers sorted{% if sm.n < total %} so far{% endif %} are
<b>WAAM defect papers</b> ({{ sm.top }}){% if sm.n < total %}; {{ total - sm.n }} of the {{ total }} in the database aren't sorted yet{% endif %}.</span></div>
<div class="piebody issuepie"><div><svg viewBox="-96 -96 192 192" width="192" height="192" role="img" aria-label="Papers by relevance">
{% for sl in sm.pie.slices %}<path d="{{ sl.d }}" fill="{{ sl.colour }}" stroke="var(--panel)" stroke-width="2"><title>{{ sl.name }}: {{ sl.n }} papers ({{ '%.0f'|format(sl.pct) }}%)</title></path>{% endfor %}
{% for sl in sm.pie.slices if sl.label %}<text x="{{ '%.1f'|format(sl.lx) }}" y="{{ '%.1f'|format(sl.ly) }}">{{ '%.0f'|format(sl.pct) }}%</text>{% endfor %}</svg></div>
<div class="glance">
<table class="issuetable" style="min-width:240px"><tr><th>Level</th><th>Papers</th><th></th></tr>{% for lv, n in sm.parts %}<tr><td><span class="sw" style="background:{{ sm.colours[lv] }}"></span><a href="{{ url_for('relevance_view', level=lv) }}">{{ lv }}</a></td><td class="num">{{ n }}</td><td class="num note">{{ '%.0f'|format(100 * n / sm.n) }}%</td></tr>{% endfor %}</table>
<table class="relgrid"><tr><th>Process</th>{% for d in defects %}<th>defects {{ d }}</th>{% endfor %}<th>Total</th></tr>
{% for pr, ns in sm.grid %}<tr><td>{{ pr }}</td>{% for d in defects %}{% set lv = level_of(pr, d) %}<td class="num"><a href="{{ url_for('relevance_view', process=pr, defects=d) }}" title="{{ lv }}"><span class="sw" style="background:{{ sm.colours[lv] }}"></span>{{ ns[loop.index0] }}</a></td>{% endfor %}<td class="num">{{ ns|sum }}</td></tr>{% endfor %}</table>
<table><tr><th colspan="2">The WAAM defect papers</th></tr>{% for k, n in sm.top_kinds %}<tr><td>{{ k }}</td><td class="num">{{ n }}</td></tr>{% endfor %}
<tr><td>sense or monitor the process</td><td class="num">{{ sm.top_monitoring }}</td></tr></table>
<table><tr><th colspan="2">With defect examples extracted</th></tr>{% for lv, n, of in sm.with_examples %}<tr><td>{{ lv }}</td><td class="num">{{ n }} of {{ of }}</td></tr>{% endfor %}</table>
</div></div></div>
{% if sm.frames|length > 1 %}<div class="card"><h2>As papers were added</h2>
<p class="note" style="margin:0 0 10px">The same split after every {{ sm.step }} papers, in the order they went into the database. Press play, or drag the slider.</p>
<div class="relanim" id="relanim">
<svg viewBox="-96 -96 192 192" width="192" height="192" role="img" aria-label="Relevance of the papers added so far">
<g id="relslices"></g><g id="rellabels"></g></svg>
<div class="relanimside">
<div class="relframe"><span class="big" id="relpct"></span><span id="relcaption"></span></div>
<table class="issuetable relanimlegend" id="rellegend"></table>
<div class="relcontrols"><button type="button" class="ghost" id="relplay">▶ Play</button>
<input type="range" id="relslider" min="0" max="{{ sm.frames|length - 1 }}" value="{{ sm.frames|length - 1 }}" aria-label="Papers added">
<span class="note" id="relstep"></span></div>
<svg class="relspark" id="relspark" viewBox="0 0 400 70" preserveAspectRatio="none" role="img" aria-label="Share of WAAM defect papers as papers were added"></svg>
<div class="note relsparknote" id="relsparknote"></div>
</div></div></div>
<script>
(function(){
  const F = {{ sm.frames|tojson }}, KEYS = {{ sm.frame_keys|tojson }};
  const COL = Object.assign({{ sm.colours|tojson }}, {"not sorted yet": "var(--line)"});
  const R = 90, still = window.matchMedia('(prefers-reduced-motion: reduce)').matches;
  const $ = id => document.getElementById(id), NS = 'http://www.w3.org/2000/svg';
  const slices = $('relslices'), labels = $('rellabels'), slider = $('relslider'), play = $('relplay');
  const shown = KEYS.filter(k => k !== 'not sorted yet' || F.some(f => f.counts[KEYS.indexOf(k)]));
  const paths = {}, texts = {}, cells = {};
  shown.forEach(k => {
    const p = document.createElementNS(NS, 'path'); p.setAttribute('fill', COL[k]); p.setAttribute('stroke', 'var(--panel)');
    p.setAttribute('stroke-width', '2'); p.appendChild(document.createElementNS(NS, 'title')); slices.appendChild(p); paths[k] = p;
    const t = document.createElementNS(NS, 'text'); labels.appendChild(t); texts[k] = t;
    const tr = document.createElement('tr'); tr.innerHTML = '<td><span class="sw" style="background:' + COL[k] + '"></span>' + k +
      '</td><td class="num"></td><td class="num note"></td>'; $('rellegend').appendChild(tr); cells[k] = tr.children;
  });
  // the % line: one point per frame, a marker on the current one
  const pts = F.map((f, i) => [F.length > 1 ? 4 + 392 * i / (F.length - 1) : 200, f.counts[0] / f.n]);
  const hi = Math.max(...pts.map(p => p[1])) * 1.1 || 1, y = v => 64 - 58 * v / hi;
  $('relspark').innerHTML = '<line x1="0" x2="400" y1="64" y2="64" stroke="var(--line)" vector-effect="non-scaling-stroke"/>' +
    '<polyline fill="none" stroke="' + COL['WAAM defect paper'] + '" stroke-width="2" vector-effect="non-scaling-stroke" points="' +
    pts.map(p => p[0].toFixed(1) + ',' + y(p[1]).toFixed(1)).join(' ') + '"/>' +
    '<line id="relmark" y1="0" y2="70" stroke="var(--muted)" stroke-dasharray="3 3" vector-effect="non-scaling-stroke"/>';
  const pc = v => Math.round(100 * v) + '%', top = pts.reduce((m, p, i) => p[1] > pts[m][1] ? i : m, 0);
  $('relsparknote').textContent = 'Share of WAAM defect papers: ' + pc(pts[0][1]) + ' of the first ' + F[0].n + ', ' +
    (top ? 'highest ' + pc(pts[top][1]) + ' (first ' + F[top].n.toLocaleString() + '), ' : '') + 'then ' + pc(pts[pts.length - 1][1]) + ' of all ' + F[F.length - 1].n.toLocaleString() + '.';
  function draw(counts, i){                       // counts may be in between two frames while animating
    const total = shown.reduce((a, k) => a + counts[KEYS.indexOf(k)], 0) || 1;
    let a = -Math.PI / 2;
    shown.forEach(k => {
      const n = counts[KEYS.indexOf(k)], fr = n / total, b = a + 2 * Math.PI * fr, mid = (a + b) / 2;
      paths[k].setAttribute('d', fr >= 0.9999 ? `M ${-R} 0 A ${R} ${R} 0 1 1 ${R} 0 A ${R} ${R} 0 1 1 ${-R} 0 Z` : fr <= 0 ? '' :
        `M 0 0 L ${(R * Math.cos(a)).toFixed(2)} ${(R * Math.sin(a)).toFixed(2)} A ${R} ${R} 0 ${b - a > Math.PI ? 1 : 0} 1 ${(R * Math.cos(b)).toFixed(2)} ${(R * Math.sin(b)).toFixed(2)} Z`);
      texts[k].setAttribute('x', (0.66 * R * Math.cos(mid)).toFixed(1)); texts[k].setAttribute('y', (0.66 * R * Math.sin(mid)).toFixed(1));
      texts[k].textContent = fr >= 0.06 ? Math.round(100 * fr) + '%' : '';
      a = b;
    });
    const f = F[i];
    shown.forEach(k => { const n = f.counts[KEYS.indexOf(k)];
      cells[k][1].textContent = n; cells[k][2].textContent = Math.round(100 * n / f.n) + '%';
      paths[k].firstChild.textContent = k + ': ' + n + ' of ' + f.n + ' papers'; });
    $('relpct').textContent = Math.round(100 * f.counts[0] / f.n) + '%';
    $('relcaption').innerHTML = 'of the first <b>' + f.n.toLocaleString() + '</b> papers (added by ' + f.date + ') are WAAM defect papers (' + f.counts[0] + ')';
    $('relstep').textContent = (i + 1) + ' of ' + F.length;
    const m = $('relmark'); m.setAttribute('x1', pts[i][0]); m.setAttribute('x2', pts[i][0]);
  }
  let cur = F.length - 1, timer = null, raf = null;
  function go(i, tween){
    const from = F[cur].counts, to = F[i].counts; cur = i; slider.value = i;
    cancelAnimationFrame(raf);
    if (!tween || still) { draw(to, i); return; }
    const t0 = performance.now(), dur = 260;
    const step = now => { const t = Math.min(1, (now - t0) / dur), e = t * (2 - t);
      draw(from.map((v, j) => v + (to[j] - v) * e), i); if (t < 1) raf = requestAnimationFrame(step); };
    raf = requestAnimationFrame(step);
  }
  function stop(){ clearInterval(timer); timer = null; play.textContent = '▶ Play'; }
  play.onclick = () => {
    if (timer) { stop(); return; }
    if (cur >= F.length - 1) go(0, false);
    play.textContent = '❚❚ Pause';
    timer = setInterval(() => { if (cur >= F.length - 1) { stop(); return; } go(cur + 1, true); }, still ? 600 : 400);
  };
  slider.oninput = () => { stop(); go(+slider.value, false); };
  draw(F[cur].counts, cur);
})();
</script>
</div>{% endif %}
{% else %}</div></div></div>{% endif %}
<form method="get" class="actions">
{% for name, opts, all in [('level', levels, 'Any level'), ('process', processes, 'Any process'), ('defects', defects, 'Defects: any'), ('kind', kinds, 'Any kind')] %}
<select name="{{ name }}" onchange="this.form.submit()" style="padding:6px 8px;border:1px solid var(--line);border-radius:8px;background:var(--bg);color:var(--ink);font:inherit"><option value="">{{ all }}</option>
{% for o in opts %}<option value="{{ o }}" {{ 'selected' if f[name]==o }}>{{ 'defects ' + o if name == 'defects' else o }}</option>{% endfor %}</select>{% endfor %}
<input type="text" name="q" value="{{ f.q }}" placeholder="search: porosity, CMT, paper title…" style="padding:6px 8px;border:1px solid var(--line);border-radius:8px;background:var(--bg);color:var(--ink);font:inherit">
<label class="note"><input type="checkbox" name="monitoring" value="1" {{ 'checked' if f.monitoring }} onchange="this.form.submit()"> sense or monitor only</label>
<button class="ghost">Filter</button>{% if f.values()|select|list %}<a class="mini" href="{{ url_for('relevance_view') }}">Clear</a>{% endif %}</form>
{% if not rows %}<div class="card">{% if sm.n %}Nothing matches.{% else %}No papers sorted yet: use the button above, or try one paper first from its page.{% endif %}</div>{% else %}
<p class="count">{{ n_rows }} paper{{ '' if n_rows==1 else 's' }}{% if pages > 1 %}, showing {{ first }}–{{ first + rows|length - 1 }}{% endif %}</p>
<div class="card camtable"><table>
<tr><th>Paper</th><th>Level</th><th>Process</th><th>Defects</th><th>Kind</th><th>Examples</th><th></th></tr>
{% for r in rows %}<tr>
<td><a href="{{ url_for('paper', slug=r.slug) }}">{{ r.title[:90] }}{% if r.title|length > 90 %}…{% endif %}</a> <span class="cat">{{ r.year or '' }}</span>{% if r.topic %}<div class="note">{{ r.topic }}</div>{% endif %}</td>
<td><span class="b {{ 'ok' if r.level == 'WAAM defect paper' else 'info' if r.level == 'related' else 'mute' }}">{{ r.level }}</span></td>
<td class="note">{{ r.process }}{% if r.monitoring %}<div>senses / monitors</div>{% endif %}</td>
<td class="note">{{ r.defects }}</td><td class="note">{{ r.kind }}</td>
<td class="num">{{ r.n_examples or '' }}</td>
<td><details><summary class="note">{% if r.status == 'verified' %}<span class="b ok">checked</span>{% else %}<span class="b warn">flagged</span>{% endif %} why</summary>
{% if r.reason %}<div class="note">{{ r.reason }}</div>{% endif %}
{% for q in json.loads(r.evidence or '[]') %}<div class="note" style="margin-top:4px">“{{ q.quote }}” <span class="cat">p. {{ q.found_page or q.page }}{% if q.result == 'not_found' %} · not found{% endif %}</span></div>{% endfor %}
<div class="note cat">{{ r.read_by }}, {{ r.read_on }}</div></details></td></tr>{% endfor %}</table></div>
{% if pages > 1 %}<div class="pager">{% if page > 1 %}<a href="{{ url_for('relevance_view', page=page-1, **keep) }}">← Previous</a>{% endif %}
{% for n in range(1, pages + 1) %}{% if n == page %}<b>{{ n }}</b>{% else %}<a href="{{ url_for('relevance_view', page=n, **keep) }}">{{ n }}</a>{% endif %}{% endfor %}
{% if page < pages %}<a href="{{ url_for('relevance_view', page=page+1, **keep) }}">Next →</a>{% endif %}</div>{% endif %}{% endif %}
</main></div>

{% elif tab == 'causes' %}
<div class="wrap full"><main>
<p class="count">Defects and their causes as a network, read from the causes found in the papers ({{ n_kept }} of {{ n_causes }}
causes, each split into links such as <i>travel speed → droplet transfer frequency → lack of fusion</i>). An arrow means
"leads to"; its colour says which way: <span class="cwkey" style="--c:var(--pie-8)"></span> more of it,
<span class="cwkey" style="--c:var(--pie-1)"></span> less of it, <span class="cwkey" style="--c:var(--muted)"></span> its
presence. Names that mean nearly the same are grouped by the <b>grouping</b> slider: drag it right to merge more. A ringed
node holds several names (the number inside). Click a node or an arrow for its names, papers and quotes.
<b>Defect → defect</b> shows only the defects, with an arrow where one leads to another; tick <b>where it ends up</b> to
line them up left to right and see their final forms.</p>
<div class="card note">{% if rtotal %}<b>Full-paper reading:</b> {{ rdone }} of {{ rtotal }} WAAM defect papers read for the cause-and-effect relations they state ({{ n_rel }} relation{{ '' if n_rel==1 else 's' }}).
{% if rtodo %}<button class="linkbtn" onclick="cwRead({{ rtodo|tojson }})">Read the {{ rtodo|length }} remaining</button>{% endif %}
<br><b>Consequences</b> (what the defects result in for the part): {{ cdone }} of {{ rtotal }} WAAM defect papers read, {{ n_cons }} consequence{{ '' if n_cons==1 else 's' }}.
{% if ctodo_c %}<button class="linkbtn" onclick="cwConseq({{ ctodo_c|tojson }})">Read the {{ ctodo_c|length }} remaining</button>{% endif %}
{% if n_rel %}<br><b>Support check</b> (Claude Haiku re-reads each relation against the paper's text):
{% for v, n in support %}{{ n }} {{ v }}{{ ', ' if not loop.last }}{% endfor %}.
{% if n_unchecked %}<button class="linkbtn" onclick="cwJob('causalcheck', 'Check {{ n_unchecked }} relation(s) against the text around their quotes with Claude Haiku? About $0.01 per 100.')">Check the {{ n_unchecked }} not checked yet</button>{% endif %}{% endif %}{% else %}Sort the papers on the Relevance tab first: the full-paper reading covers the WAAM defect papers.{% endif %}</div>
{% if ctodo or not has_tree %}<div class="card note">{% if ctodo %}{{ ctodo }} cause{{ '' if ctodo==1 else 's' }} not split into links yet.
<button class="linkbtn" onclick="cwJob('causelinks', 'Split the {{ ctodo }} new cause(s) into links with Claude Haiku? It costs about a cent per 300 causes, and the groups are rebuilt afterwards.')">Split them now</button>{% endif %}
{% if not has_tree %} The groups haven't been built yet. {% if has_venv %}<button class="linkbtn" onclick="cwJob('causegroups')">Build them now</button>{% else %}The grouping environment (.venv-embed) is missing.{% endif %}{% endif %}</div>{% endif %}
<div class="card cwcontrols">
<span class="cwmodes" role="group" aria-label="View"><button type="button" data-cwmode="causes">Causes → defects</button><button type="button" data-cwmode="defects">Defect → defect</button></span>
<label class="cwslider" id="cwdistwrap"><span>Grouping <b id="cwdistv"></b></span><input type="range" id="cwdist" min="0" max="0.35" step="0.005" aria-label="Grouping distance"><span class="note" id="cwgroups"></span></label>
<label class="cwslider small"><span>Links with at least <b id="cwminv"></b></span><input type="range" id="cwmin" min="1" max="12" step="1" aria-label="Minimum papers per link"></label>
<select id="cwsource" title="Where the cause-and-effect links come from"><option value="all">From the defect examples and the full-paper reading</option><option value="ex">From the defect examples only</option><option value="read">From the full-paper reading only</option><option value="own">Full-paper reading, the authors' own results only</option></select>
<details class="cwdrop" id="cwmatdrop"><summary id="cwmatsum" title="Which materials count">All materials</summary>
<div class="cwdroplist"><div class="note cwdropbtns">Show links from papers on: <button type="button" class="linkbtn" id="cwmatall">all</button> · <button type="button" class="linkbtn" id="cwmatnone">none</button></div>
<div id="cwmatlist"></div><p class="note" style="margin:6px 0 0">A defect example's cause counts for its example's material; a link from the full-paper reading counts for the materials of that paper's examples.</p></div></details>
<select id="cwlevel" title="Which papers count"><option value="0">WAAM defect papers only</option><option value="1">WAAM defect and related papers</option><option value="3">All papers</option></select>
<label class="note"><input type="checkbox" id="cwdgroups"> group defects</label>
<label class="note" hidden title="Lay the defects out left to right, ending in the final forms: defects that lead to no other"><input type="checkbox" id="cwends"> where it ends up</label>
<label class="note"><input type="checkbox" id="cwgrounded"> paper's own words only</label>
<label class="note" title="Leave out full-paper-reading links that the support check found the paper doesn't support"><input type="checkbox" id="cwunsup" checked> leave out unsupported</label>
<label class="note" title="Show what the defects result in for the part (fatigue, strength, ductility, failure, rejection)"><input type="checkbox" id="cwconseq" checked> consequences</label>
<label class="note"><input type="checkbox" id="cwbeam"> leave out wire-laser / EB</label>
<span class="cwfocus"><input type="text" id="cwfind" list="cwnames" placeholder="focus on: porosity, heat input…" aria-label="Focus on a node">
<datalist id="cwnames"></datalist>
<select id="cwsteps" title="How many steps around the focus"><option value="1">1 step</option><option value="2" selected>2 steps</option><option value="3">3 steps</option></select>
<button type="button" class="ghost" id="cwclear" hidden>Clear focus</button></span>
<span class="note" id="cwstats"></span></div>
<div class="cwbody"><div class="card cwchart"><svg id="cwsvg" role="img" aria-label="Cause web"></svg>
<div class="cwlegend note" id="cwcols"><span class="cwcol">process parameters</span><span class="cwcol">conditions and materials</span><span class="cwcol">mechanisms</span><span class="cwcol">defects</span><span class="cwcol">consequences</span></div>
<div class="cwdlegend note" id="cwdlegend" hidden></div>
<div id="cwtip" class="cwtip note" hidden></div>
<div class="cwhint note">Drag to move · scroll to zoom (more names appear) · double-click to fit · click for details</div></div>
<aside class="cwside"><div class="card cwpanel" id="cwpanel"><p class="note">Click a node or an arrow to see what it groups, the papers behind it and their quotes.</p></div>
<details class="card cwfixes" id="cwfixes"><summary><b>Your grouping fixes</b> <span class="note" id="cwfixcount"></span></summary>
<p class="note">Made with the merge and split buttons in a node's panel, and kept in <code>vocab/causes.yaml</code> (you can edit it, then rebuild).</p>
<div id="cwfixlist"></div><button type="button" class="ghost" id="cwrebuild">Rebuild groups</button> <span class="note" id="cwbuildmsg"></span></details></aside></div>
</main></div>
<script src="https://cdn.jsdelivr.net/npm/d3@7.9.0/dist/d3.min.js"></script>
<script>window.CW_BEAM = {{ 'true' if beam_excluded else 'false' }};
function cwJob(action, msg){ if(msg && !confirm(msg)) return; runJob(action, []); }
async function cwConseq(slugs){
  const q=new URLSearchParams(); slugs.forEach(s=>q.append('slug',s));
  const e=await (await fetch('/causal/estimate',{method:'POST',body:q})).json();
  if(!e.credentials){alert('This uses the Claude API, and no API key is set up yet (ANTHROPIC_API_KEY in .env).');return;}
  if(!confirm('Send '+e.papers+' paper'+(e.papers==1?'':'s')+' (~'+e.tokens.toLocaleString()+' tokens) to '+e.model+' to list what their defects result in (fatigue, strength, failure, rejection)?\nEstimated cost: about $'+e.cost.toFixed(2)+'.\n\nEvery consequence is checked: its quotes must be printed in the paper.')) return;
  const body=new URLSearchParams({action:'consequences', backend:'claude', model:'claude-haiku-5-5'}); slugs.forEach(s=>body.append('slug',s));
  const j=await (await fetch('/jobs',{method:'POST',body})).json(); if(j.error){alert(j.error);return;}
  seenRunning.add(j.id); poll();
}
async function cwRead(slugs){
  const q=new URLSearchParams(); slugs.forEach(s=>q.append('slug',s));
  const e=await (await fetch('/causal/estimate',{method:'POST',body:q})).json();
  if(!e.credentials){alert('This uses the Claude API, and no API key is set up yet (ANTHROPIC_API_KEY in .env).');return;}
  if(!confirm('Send '+e.papers+' paper'+(e.papers==1?'':'s')+' (~'+e.tokens.toLocaleString()+' tokens) to '+e.model+' to list the cause-and-effect relations they state about defects?\nEstimated cost: about $'+e.cost.toFixed(2)+'.\n\nEvery relation is checked: its quotes must be printed in the paper. The groups are rebuilt afterwards.')) return;
  const body=new URLSearchParams({action:'causalpass', backend:'claude', model:'claude-haiku-5-5'}); slugs.forEach(s=>body.append('slug',s));
  const j=await (await fetch('/jobs',{method:'POST',body})).json(); if(j.error){alert(j.error);return;}
  seenRunning.add(j.id); poll();
}</script>
<script src="{{ static_url('causeweb.js') }}"></script>

{% elif tab == 'adjexplore' %}
<div class="wrap full"><main>
<div class="adjswitch"><a href="{{ url_for('adjacent_view') }}">List</a><a href="{{ url_for('adjacent_graph') }}">Graph</a><a class="on" href="{{ url_for('adjacent_explore') }}">Explore</a></div>
<p class="count">A map you build yourself. Add an idea, then <b>expand</b> it: the embedding model (the same small local one
as the Cause web) finds the closest topics (methods, defects, materials, processes) and references (adjacent items and
the papers in your database) and adds them around it. <b>Find connections</b> joins nodes already on the map that are
close in meaning, or where an item is tagged with a topic. Maps are saved as you go; nothing in the databases changes.</p>
{% if not has_venv %}<div class="card note">The embedding environment (.venv-embed) is missing, so expanding won't work.</div>{% endif %}
<div class="card note" id="exready" hidden></div>
<div class="card cwcontrols exbar">
<span class="exmaps"><select id="exmap" aria-label="Map"></select><button type="button" class="ghost" id="exnew">New map</button>
<button type="button" class="linkbtn" id="exrename">rename</button><button type="button" class="linkbtn" id="exdelete">delete</button></span>
<span class="exaddwrap"><input type="text" id="exadd" placeholder="add a node: an idea, method, defect, title…" aria-label="Add a node" autocomplete="off">
<button type="button" id="exaddbtn">Add</button><div id="exsug" class="exsug"></div></span>
<span class="exconn"><button type="button" class="ghost" id="exconnect">Find connections</button>
<select id="exstrength" aria-label="How close counts as connected" title="How close in meaning two nodes must be, compared with random pairs of the same kinds">
<option value="0.99">loose (top 1%)</option><option value="0.995">medium (top 0.5%)</option><option value="0.999">close (top 0.1%)</option><option value="0.9995">very close (top 0.05%)</option><option value="0.9999">closest (top 0.01%)</option></select>
<label class="note"><input type="checkbox" id="exauto"> check automatically</label></span>
<span class="note" id="exstats"></span><span class="note" id="exsaved"></span></div>
<div class="cwbody"><div class="card cwchart"><svg id="exsvg" role="img" aria-label="Explore map"></svg>
<div class="exempty note" id="exempty">The map is empty. Add a node above to start: try an idea like “sensing residual stress between layers”.</div>
<div id="extip" class="cwtip note" hidden></div><div id="extoast" class="extoast" hidden></div>
<div class="cwhint note">Drag to move · scroll to zoom · double-click empty space to fit · double-click a node to expand it</div></div>
<aside class="cwside"><div class="card cwpanel" id="expanel"></div></aside></div>
</main></div>
<script>window.EX_MAPS = {{ maps|tojson }}; window.EX_FIELDS = {{ fields|tojson }}; window.EX_FIELD_HELP = {{ field_help|tojson }};</script>
<script src="https://cdn.jsdelivr.net/npm/d3@7.9.0/dist/d3.min.js"></script>
<script src="{{ static_url('adjexplore.js') }}"></script>

{% elif tab == 'adjgraph' %}
<div class="wrap full"><main>
<div class="adjswitch"><a href="{{ url_for('adjacent_view') }}">List</a><a class="on" href="{{ url_for('adjacent_graph') }}">Graph</a><a href="{{ url_for('adjacent_explore') }}">Explore</a></div>
<p class="count">Detection methods (left) and the defects they're used on (right), from the tags on the {{ n_items }}
adjacent-field items: a line joins a method and a defect that appear on the same item. Names that mean nearly the same
are grouped by the <b>grouping</b> slider, as on the Cause web. Each line is checked against the WAAM papers in your
database: <span class="cwkey" style="--c:var(--pie-2)"></span> <b>gap</b>, no WAAM paper uses that method on that defect;
<span class="cwkey awdash" style="--c:var(--pie-4)"></span> WAAM papers use it <b>only after the build</b>;
<span class="cwkey" style="--c:var(--muted)"></span> WAAM papers already use it during the build.
Methods are <span class="awdot" style="background:var(--pie-7)"></span> purple when no WAAM paper uses them at all,
<span class="awdot" style="background:var(--pie-1)"></span> blue when some do. The paper database is only read here.</p>
{% if not has_tree or n_stale %}<div class="card note">{% if not has_tree %}The groups haven't been built yet.
{% if has_venv %}<button class="linkbtn" onclick="runJob('adjgraph', [])">Build them now</button> (local, about 10 seconds; Claude Haiku names the groups for a few cents){% else %}The grouping environment (.venv-embed) is missing.{% endif %}
{% else %}{{ n_stale }} new name{{ '' if n_stale==1 else 's' }} since the last grouping stand on their own until the groups are rebuilt
(this happens after each lookup). <button class="linkbtn" onclick="runJob('adjgraph', [])">Rebuild now</button>{% endif %}</div>{% endif %}
<div class="card cwcontrols">
<label class="cwslider"><span>Grouping <b id="awdistv"></b></span><input type="range" id="awdist" min="0" max="0.35" step="0.005" aria-label="Grouping distance"><span class="note" id="awgroups"></span></label>
<label class="cwslider small"><span>Links with at least <b id="awminv"></b></span><input type="range" id="awmin" min="1" max="10" step="1" aria-label="Minimum items per link"></label>
<select id="awshow" aria-label="Which links"><option value="all">All links</option><option value="gp">Gaps and after-the-build only</option><option value="g">Gaps only</option></select>
<details class="cwdrop" id="awfielddrop"><summary id="awfieldsum">All fields</summary>
<div class="cwdroplist"><div class="note cwdropbtns">Items from: <button type="button" class="linkbtn" id="awfieldall">all</button> · <button type="button" class="linkbtn" id="awfieldnone">none</button></div><div id="awfieldlist"></div></div></details>
<select id="awkind" aria-label="Kind of item"></select>
<label class="note" title="Also draw, dashed, what WAAM papers in the database do that no adjacent item shows (only with All links)"><input type="checkbox" id="awwaam"> WAAM-only links</label>
<span class="cwfocus"><input type="text" id="awfind" list="awallnames" placeholder="focus on: residual stress, eddy current…" aria-label="Focus on a node">
<datalist id="awallnames"></datalist><datalist id="awmethodnames"></datalist><datalist id="awdefectnames"></datalist>
<button type="button" class="ghost" id="awclear" hidden>Clear focus</button></span>
<span class="note" id="awstats"></span></div>
<div class="cwbody"><div class="card cwchart"><svg id="awsvg" role="img" aria-label="Detection methods and the defects they find, with the gaps in WAAM"></svg>
<div class="cwlegend awcols note"><span class="cwcol">detection methods</span><span class="cwcol">defects</span></div>
<div id="awtip" class="cwtip note" hidden></div>
<div class="cwhint note">Drag to move · scroll to zoom (more names appear) · double-click to fit · click for details</div></div>
<aside class="cwside"><div class="card cwpanel" id="awpanel"><p class="note">Loading…</p></div>
<details class="card cwfixes"><summary><b>Your grouping fixes</b> <span class="note" id="awfixcount"></span></summary>
<p class="note">Made with the merge and split buttons in a node's panel, and kept in <code>vocab/adjacent_graph.yaml</code> (you can edit it, then rebuild).
Tags spelled like one of the database's own aliases (for example “ae sensor”) take that method's name automatically.</p>
<div id="awfixlist"></div><button type="button" class="ghost" id="awrebuild">Rebuild groups</button> <span class="note" id="awbuildmsg"></span></details></aside></div>
</main></div>
<script src="https://cdn.jsdelivr.net/npm/d3@7.9.0/dist/d3.min.js"></script>
<script src="{{ static_url('adjweb.js') }}"></script>

{% elif tab == 'adjacent' %}
<div class="wrap full"><main>
<div class="adjpower {{ 'on' if settings.auto else 'off' }}">
<button type="button" class="adjpowerbtn" onclick="adjPower({{ '0' if settings.auto else '1' }})">{{ 'Turn the research agent off' if settings.auto else 'Turn the research agent on' }}</button>
<span>{% if settings.auto %}<b>The research agent is on.</b> It wakes every 30 minutes and runs due searches{{ ' and explores new topics' if settings.explore }}.{% else %}<b>The research agent is off.</b> Nothing runs on its own; the buttons below still run searches when you press them.{% endif %}
{% if agent_running %}<br>{{ agent_running }} run{{ '' if agent_running == 1 else 's' }} in progress{{ ': turning it off stops ' ~ ('it' if agent_running == 1 else 'them') ~ ' too' if settings.auto }}.{% endif %}</span>
</div>
<div class="adjswitch"><a class="on" href="{{ url_for('adjacent_view') }}">List</a><a href="{{ url_for('adjacent_graph') }}">Graph</a><a href="{{ url_for('adjacent_explore') }}">Explore</a></div>
<p class="count">Material from fields next to WAAM defect detection: other metal AM, inspection of conventional parts,
welding, standards, patents and news. It is kept apart from the paper database: nothing here appears on, or is counted
by, any other page, because these items don't carry the database's tags (defect examples, checked quotes, relevance).
A lookup asks Claude to search the web for a topic in one field and lists what it finds; every link is checked against
the links its search actually returned (<span class="b warn">flagged</span> if not).</p>
<div class="card adjform">
<h2 style="margin:0">Look something up</h2>
<form id="adjlook" onsubmit="adjLookup(event)">
<input type="text" id="adjtopic" name="topic" required placeholder="e.g. acoustic emission for crack detection during laser DED" aria-label="Topic">
<div class="adjrow">
<select name="field" id="adjfield" aria-label="Field">{% for fl in fields %}<option value="{{ fl }}" title="{{ field_help[fl] }}">{{ fl }}</option>{% endfor %}</select>
<select name="kind" aria-label="Kind of item"><option value="any">Any kind</option>{% for k in kinds %}<option value="{{ k }}">{{ k|capitalize }}s</option>{% endfor %}</select>
<select name="count" aria-label="How many items"><option value="5">5 items</option><option value="8" selected>8 items</option><option value="12">12 items</option></select>
<select name="model" aria-label="Model"><optgroup label="Claude (searches the web itself)">{% for mid, label in amodels.items() %}<option value="{{ mid }}" {{ 'selected' if mid == agent_model }}>{{ label }}{{ ' (cheaper)' if 'haiku' in mid else ' (more thorough)' }}</option>{% endfor %}</optgroup>
{% if local_models %}<optgroup label="Local, free (OpenAlex + {{ web_source }} search)">{% for mm in local_models %}<option value="{{ mm.id }}" {{ 'selected' if mm.id == agent_model }}>{{ mm.id.split('/')[-1] }} ({{ mm.gb }} GB{{ ', loaded' if mm.loaded }})</option>{% endfor %}</optgroup>{% endif %}</select>
<select name="every_days" aria-label="Repeat"><option value="">Just once</option>{% for d in every_days %}<option value="{{ d }}">Save, repeat {{ 'daily' if d==1 else 'every %d days'|format(d) }}</option>{% endfor %}</select>
<button type="submit">Look it up</button></div>
<p class="note" id="adjfieldhelp"></p>
{% if not has_key %}<p class="note"><span class="b warn">No Claude API key</span> Lookups need ANTHROPIC_API_KEY in .env.</p>{% endif %}
</form>
<details class="adjhand"><summary class="note">Add one by hand</summary>
<form id="adjadd" onsubmit="adjAdd(event)" class="adjgrid">
<input type="text" name="title" required placeholder="Title" aria-label="Title">
<input type="url" name="url" placeholder="Link (https://…)" aria-label="Link">
<select name="kind" aria-label="Kind">{% for k in kinds %}<option value="{{ k }}">{{ k }}</option>{% endfor %}</select>
<select name="field" aria-label="Field">{% for fl in fields %}<option value="{{ fl }}">{{ fl }}</option>{% endfor %}</select>
<input type="text" name="year" inputmode="numeric" placeholder="Year" aria-label="Year">
<textarea name="notes" rows="2" placeholder="Notes: why it's relevant" aria-label="Notes"></textarea>
<button type="submit" class="ghost">Add</button></form></details>
</div>

<div class="card adjagent" id="agent">
<div class="adjagenthead"><h2 style="margin:0">Research agent</h2>
<span class="b {{ 'ok' if settings.auto else 'mute' }}">{{ 'on' if settings.auto else 'off' }}</span>
<span class="note num">Spent today ${{ '%.2f'|format(today_spent) }} of ${{ '%.2f'|format(settings.daily_budget) }}</span></div>
<p class="note">While the explorer is running and the agent is on, it wakes every 30 minutes. It first runs any saved
search that is due. When none are due and exploring is on, it asks {{ agent_label }} for new topics that follow your
research direction, saves them as searches (marked <span class="b mute">agent</span>) and runs them. It stops for the
day at the daily limit. Marking items <b>useful</b> or <b>not useful</b> steers the next topics.</p>
<form id="adjsettings" onsubmit="adjSettings(event)">
<div class="adjrow">
<label class="adjtog"><input type="checkbox" name="auto" {{ 'checked' if settings.auto }}> Agent on (runs due searches)</label>
<label class="adjtog"><input type="checkbox" name="explore" {{ 'checked' if settings.explore }}> Explore new topics when nothing is due</label>
<label class="adjtog" title="Open-access PDFs, or the text of news and web pages, saved to data/adjacent/files. Free: no API cost."><input type="checkbox" name="download" {{ 'checked' if settings.download }}> Download free copies of what it finds</label>
<label class="note">Daily limit $<input type="number" name="daily_budget" step="0.25" min="0" max="50" value="{{ settings.daily_budget }}" class="adjnum" aria-label="Daily limit in dollars"></label>
<label class="note">New topics each time <select name="topics_per_cycle" aria-label="New topics each time">{% for k in range(1, 11) %}<option {{ 'selected' if settings.topics_per_cycle==k }}>{{ k }}</option>{% endfor %}</select></label>
<label class="note">Model <select name="model" aria-label="Research agent model"><optgroup label="Claude: searches the web itself, costs money">{% for mid, label in amodels.items() %}<option value="{{ mid }}" {{ 'selected' if settings.model == mid }}>{{ label }}</option>{% endfor %}</optgroup>
{% if local_models %}<optgroup label="Local in LM Studio: free, the tool searches OpenAlex + {{ web_source }}">{% for mm in local_models %}<option value="{{ mm.id }}" {{ 'selected' if settings.model == mm.id }}>{{ mm.id.split('/')[-1] }} ({{ mm.gb }} GB{{ ', loaded' if mm.loaded }})</option>{% endfor %}</optgroup>{% endif %}</select></label>
<label class="note" title="Saved searches that run side by side. Least explored still start first; the next starts when one finishes.">Searches at once <select name="parallel" aria-label="Searches at once">{% for k in range(1, max_parallel + 1) %}<option {{ 'selected' if (settings.parallel or 1) == k }}>{{ k }}</option>{% endfor %}</select></label>
{% if lm_slots %}<span class="note">LM Studio answers {{ lm_slots }} at once for this model{{ '; more wait their turn' if (settings.parallel or 1) > lm_slots }}</span>{% endif %}</div>
{% if agent_local %}<p class="note">On a local model the agent costs nothing in API fees (the daily limit doesn't come into it). For each search it has the
model write queries, searches OpenAlex for papers and {{ web_source }} for patents, standards and news, then has the model pick and write up
the best results; links always come from the searches. A run loads the model in LM Studio (unloading others) and puts back what was
loaded before; it waits while another job is using LM Studio. Expect a minute or two per search.</p>{% endif %}
<div class="adjrow"><label class="note">Brave Search API key (web search for local models)
<input type="password" name="brave_key" autocomplete="off" placeholder="{{ 'saved in .env; type a new one to replace it' if web_source == 'Brave' else 'paste the key from api-dashboard.search.brave.com' }}" style="min-width:24em" aria-label="Brave Search API key"></label>
{% if web_source == 'Brave' %}<span class="b ok">Brave in use</span> <span class="note">{{ brave_month }} Brave quer{{ 'y' if brave_month == 1 else 'ies' }} this month, 2–3 per local search</span>
<label class="note"><input type="checkbox" name="brave_remove" value="1"> remove the key</label>
{% else %}<span class="note">Without a key the local agent tries DuckDuckGo, which often turns automated searches away (then only OpenAlex papers come back).</span>{% endif %}</div>
<label class="note" for="adjdir">Research direction: what you're after right now. Left empty, the agent follows the project summary
(cracking, residual stress, temperature history, critical pores).</label>
<textarea id="adjdir" name="direction" rows="3" placeholder="e.g. Look for ways to sense residual stress in steel walls between layers: magnetic Barkhausen noise, magnetic memory, ultrasound at high temperature. Prefer patents and industrial reports over reviews.">{{ settings.direction }}</textarea>
<div class="adjrow"><button type="submit">Save</button><span class="note" id="adjsaved"></span><span style="flex:1"></span>
<button type="button" class="ghost" onclick="adjRun(null)" {{ 'disabled' if not due }}>Run the {{ due|length }} due search{{ '' if due|length==1 else 'es' }} now{% if due %} ({{ 'free, local' if agent_local else 'about $%.2f'|format(due_cost) }}){% endif %}</button>
<button type="button" class="ghost" onclick="adjRunAll()" {{ 'disabled' if not active_ids }}>Search all {{ active_ids|length }} topics now{% if active_ids %} ({{ 'free, local' if agent_local else 'about $%.2f'|format(all_cost) }}){% endif %}</button>
<button type="button" class="ghost" onclick="adjExplore()">Explore once now</button></div>
</form>
{% if searches %}<details {{ 'open' if searches|length <= 12 }}><summary><b>Saved searches</b> <span class="note">{{ searches|length }}, {{ due|length }} due · least explored first (fewest runs, then fewest items, then longest since the last run)</span></summary>
<div style="overflow-x:auto"><table class="adjlookups adjsearches"><tr><th>On</th><th>Topic</th><th>Field</th><th>Repeats</th><th>Last run</th><th>Runs</th><th>Items</th><th></th></tr>
{% for s in searches %}<tr class="{{ 'off' if not s.active }}">
<td><input type="checkbox" aria-label="Active" {{ 'checked' if s.active }} onchange="adjSearch({{ s.id }}, {active: this.checked ? '1' : '0'})"></td>
<td>{{ s.topic }} {% if s.origin == 'agent' %}<span class="b mute">agent</span>{% elif s.origin == 'suggested' %}<span class="b mute">suggested</span>{% endif %}{% if s.id in due %} <span class="b info">due</span>{% endif %}</td>
<td>{{ s.field }}{% if s.kind and s.kind != 'any' %} · {{ s.kind }}s{% endif %}</td>
<td><select aria-label="Repeat" onchange="adjSearch({{ s.id }}, {every_days: this.value})">{% for d in every_days %}<option value="{{ d }}" {{ 'selected' if s.every_days==d }}>{{ 'daily' if d==1 else 'every %d days'|format(d) }}</option>{% endfor %}</select></td>
<td class="num">{{ s.last_run or 'never' }}</td><td class="num">{{ s.runs or 0 }}</td><td class="num">{{ s.added_total or 0 }}</td>
<td class="num"><button type="button" class="linkbtn" onclick="adjRun({{ s.id }})">run now</button> · <button type="button" class="linkbtn" onclick="adjSearch({{ s.id }}, {delete: '1'}, true)">delete</button></td></tr>{% endfor %}</table></div>
<p class="note">Deleting a search keeps the items it found.</p></details>{% endif %}
<details id="adjsuggest"><summary><b>Suggest topics</b> <span class="note">{{ agent_label }} proposes searches that follow your direction, {{ 'free' if agent_local else 'about $0.01' }}</span></summary>
<div class="adjrow" style="margin-top:8px">{% for fl in fields %}<label class="adjtog"><input type="checkbox" name="sfield" value="{{ fl }}" checked> {{ fl }}</label>{% endfor %}
<button type="button" class="ghost" onclick="adjSuggest(this)">Suggest</button></div>
<div id="adjsuggestions" class="adjsuglist"></div></details>
</div>
{% if n_all %}<div class="card adjglance">
<div><span class="note">By field</span><div class="adjchips">{% for fl in fields if by_field[fl] %}<a class="chip{{ ' on' if f.field==fl }}" href="{{ url_for('adjacent_view', field=fl) }}">{{ fl }} <b>{{ by_field[fl] }}</b></a>{% endfor %}</div></div>
<div><span class="note">By kind</span><div class="adjchips">{% for k in kinds if by_kind[k] %}<a class="chip{{ ' on' if f.kind==k }}" href="{{ url_for('adjacent_view', kind=k) }}">{{ k }} <b>{{ by_kind[k] }}</b></a>{% endfor %}</div></div>
<div class="note">{{ n_all }} item{{ '' if n_all==1 else 's' }} · {{ spent[1] }} lookup{{ '' if spent[1]==1 else 's' }}, ${{ '%.2f'|format(spent[0]) }} in all</div>
<div><span class="note">Copies</span><div class="adjchips"><a class="chip{{ ' on' if f.copy }}" href="{{ url_for('adjacent_view', copy=1) }}">PDF <b>{{ copies.pdf or 0 }}</b></a>
<span class="chip">page text <b>{{ copies.page or 0 }}</b></span><span class="chip">no free copy <b>{{ copies.none or 0 }}</b></span>
{% if copies.failed %}<span class="chip">failed <b>{{ copies.failed }}</b></span>{% endif %}{% if copies.untried %}<span class="chip">not tried <b>{{ copies.untried }}</b></span>{% endif %}</div>
<div class="adjrow" style="margin-top:6px">{% if copies.untried %}<button type="button" class="ghost" onclick="adjFetch({})">Download free copies ({{ copies.untried }})</button>{% endif %}
{% if copies.failed %}<button type="button" class="linkbtn" onclick="adjFetch({retry: '1'})">try the {{ copies.failed }} failed again</button>{% endif %}</div></div></div>{% endif %}
<form method="get" class="actions adjfilters">
<select name="field" onchange="this.form.submit()"><option value="">Any field</option>{% for fl in fields %}<option value="{{ fl }}" {{ 'selected' if f.field==fl }}>{{ fl }}</option>{% endfor %}</select>
<select name="kind" onchange="this.form.submit()"><option value="">Any kind</option>{% for k in kinds %}<option value="{{ k }}" {{ 'selected' if f.kind==k }}>{{ k }}</option>{% endfor %}</select>
<input type="text" name="q" value="{{ f.q }}" placeholder="search: eddy current, ISO, crack…">
{% if f.lookup %}<input type="hidden" name="lookup" value="{{ f.lookup }}">{% endif %}
<label class="note"><input type="checkbox" name="copy" value="1" {{ 'checked' if f.copy }} onchange="this.form.submit()"> with a copy</label>
<label class="note"><input type="checkbox" name="hidden" value="1" {{ 'checked' if f.hidden }} onchange="this.form.submit()"> show hidden</label>
<button class="ghost">Filter</button>{% if keep %}<a class="mini" href="{{ url_for('adjacent_view') }}">Clear</a>{% endif %}
{% if n_all %}<span style="flex:1"></span><a class="mini" href="{{ url_for('adjacent_csv', **keep) }}">Download as CSV</a>{% endif %}</form>
{% if not rows %}<div class="card note">{% if n_all %}Nothing matches.{% else %}Nothing here yet. Look up a topic above, or add an item by hand.{% endif %}</div>{% endif %}
<div class="adjlist">{% for r in rows %}
<article class="card adjitem{{ ' hidden-item' if r.status=='hidden' }}" id="adj{{ r.id }}">
<div class="adjhead"><span class="b info">{{ r.kind }}</span><span class="b mute">{{ r.field }}</span>{% if r.year %}<span class="note num">{{ r.year }}</span>{% endif %}{% if r.source %}<span class="note">{{ r.source }}</span>{% endif %}
{% if r.status=='flagged' %}<span class="b warn" title="{{ r.problems }}">flagged</span>{% endif %}{% if r.status=='hidden' %}<span class="b mute">hidden</span>{% endif %}</div>
<h3>{% if r.url %}<a href="{{ r.url }}" target="_blank" rel="noopener">{{ r.title }}</a>{% else %}{{ r.title }}{% endif %}</h3>
{% if r.summary %}<p>{{ r.summary }}</p>{% endif %}
{% if r.relevance %}<p class="adjwhy"><b>For WAAM detection:</b> {{ r.relevance }}</p>{% endif %}
{% if r.file_status in ('pdf', 'page') %}<p class="adjcopy note">{% if r.file_status == 'pdf' %}<a href="{{ url_for('adjacent_file', item_id=r.id) }}" target="_blank" rel="noopener"><b>PDF</b></a>{% if r.file_pages %} · {{ r.file_pages }} pages{% endif %} · <a href="{{ url_for('adjacent_file', item_id=r.id, **{'as': 'text'}) }}" target="_blank" rel="noopener">text</a>{% else %}<a href="{{ url_for('adjacent_file', item_id=r.id) }}" target="_blank" rel="noopener"><b>Saved page text</b></a>{% endif %} <span title="{{ r.file_note }}">· saved {{ r.file_on }}</span></p>
{% elif r.file_status %}<p class="adjcopy note" title="{{ r.file_note }}">{{ 'No free copy found' if r.file_status == 'none' else 'Download failed' }} <button type="button" class="linkbtn" onclick="adjFetch({item: {{ r.id }}})">try again</button></p>{% endif %}
{% set tg = r.tags_d %}{% if tg.methods or tg.defects or tg.materials or tg.processes %}<div class="adjchips small">
{% for k, lab in [('methods','method'),('defects','defect'),('materials','material'),('processes','process')] %}{% for x in tg[k] or [] %}<span class="chip t-{{ k }}" title="{{ lab }}">{{ x }}</span>{% endfor %}{% endfor %}</div>{% endif %}
<div class="adjfoot note">{% if r.topic %}From the lookup <a href="{{ url_for('adjacent_view', lookup=r.lookup_id) }}">“{{ r.topic }}”</a>{% else %}Added {{ r.added_by }}{% endif %} · {{ r.added_on }}
{% if r.evidence_l %}<details><summary>what the search cited</summary>{% for e in r.evidence_l %}<p class="q">“{{ e }}”</p>{% endfor %}</details>{% endif %}</div>
<div class="adjnotes"><textarea rows="1" placeholder="Your notes" aria-label="Notes" onchange="adjUpdate({{ r.id }}, {notes: this.value}, this)">{{ r.notes or '' }}</textarea>
<span class="adjrate" role="group" aria-label="Steer the agent">
<button type="button" class="linkbtn{{ ' on' if r.rating==1 }}" aria-pressed="{{ 'true' if r.rating==1 else 'false' }}" onclick="adjUpdate({{ r.id }}, {rating: '{{ 0 if r.rating==1 else 1 }}'}, null, true)">useful</button>
<button type="button" class="linkbtn{{ ' on' if r.rating==-1 }}" aria-pressed="{{ 'true' if r.rating==-1 else 'false' }}" onclick="adjUpdate({{ r.id }}, {rating: '{{ 0 if r.rating==-1 else -1 }}'}, null, true)">not useful</button>
<button type="button" class="linkbtn" onclick="adjUpdate({{ r.id }}, {hide: '{{ 0 if r.status=='hidden' else 1 }}'}, null, true)">{{ 'show again' if r.status=='hidden' else 'hide' }}</button></span></div>
</article>{% endfor %}</div>
{% if lookups %}<div class="card"><h2>Lookups</h2><div style="overflow-x:auto"><table class="adjlookups"><tr><th>Date</th><th>Topic</th><th>Field</th><th>Model</th><th>Searches</th><th>Items</th><th>Cost</th><th></th></tr>
{% for l in lookups %}<tr><td class="num">{{ l.run_on }}</td><td><a href="{{ url_for('adjacent_view', lookup=l.id) }}">{{ l.topic }}</a></td><td>{{ l.field }}</td><td>{{ amodels.get(l.model, l.model) }}</td><td class="num">{{ l.searches }}</td><td class="num">{{ l.added }}</td><td class="num">${{ '%.3f'|format(l.cost_usd or 0) }}</td>
<td>{% if l.search_id %}<span class="note">saved search</span>{% else %}<button type="button" class="linkbtn" onclick='adjSaveSearch({{ {"topic": l.topic, "field": l.field, "kind": l.kind or "any", "model": l.model, "every_days": 7}|tojson }}, null)'>repeat weekly</button>{% endif %}</td></tr>{% endfor %}</table></div></div>{% endif %}
</main></div>
<script>
const ADJ_HELP = {{ field_help|tojson }};
function adjHelp(){ const s=document.getElementById('adjfield'); document.getElementById('adjfieldhelp').textContent = 'Searches ' + ADJ_HELP[s.value] + '.'; }
document.getElementById('adjfield').addEventListener('change', adjHelp); adjHelp();
async function adjLookup(ev){
  ev.preventDefault();
  const fd = new FormData(ev.target);
  const q = new URLSearchParams({model: fd.get('model'), count: fd.get('count')});
  const e = await (await fetch('/adjacent/estimate?' + q)).json();
  if(!e.credentials){ alert('Lookups use the Claude API, and no API key is set up yet (ANTHROPIC_API_KEY in .env).'); return; }
  if(!confirm('Look up “' + fd.get('topic') + '” in ' + fd.get('field') + ' with ' + e.model + '?\nIt runs up to ' + e.searches +
              ' web searches. Estimated cost: about $' + e.cost.toFixed(2) + '.\n\nResults go to this tab only; the rest of the site is not changed.')) return;
  if (fd.get('every_days')) {             // save it as a repeating search, then run it now under that search
    const s = await (await fetch('/adjacent/searches', {method: 'POST', body: new URLSearchParams(fd)})).json();
    if (s.error) { alert(s.error); return; }
    return adjStart({search: s.id}, true);
  }
  const body = new URLSearchParams({action: 'adjacent', backend: 'claude'});
  for (const [k, v] of fd.entries()) body.append(k, v);
  const j = await (await fetch('/jobs', {method: 'POST', body})).json();
  if (j.error) { alert(j.error); return; }
  seenRunning.add(j.id); poll();
}
async function adjStart(extra, reload){
  const body = new URLSearchParams({action: 'adjacent_run', backend: 'claude'});
  for (const [k, v] of Object.entries(extra)) body.append(k, v);
  const j = await (await fetch('/jobs', {method: 'POST', body})).json();
  if (j.error) { alert(j.error); return; }
  seenRunning.add(j.id); poll();
  if (reload) setTimeout(() => location.reload(), 600);
}
async function adjFetch(extra){
  const body = new URLSearchParams({action: 'adjacent_fetch', backend: 'claude'});
  for (const [k, v] of Object.entries(extra)) body.append(k, v);
  const j = await (await fetch('/jobs', {method: 'POST', body})).json();
  if (j.error) { alert(j.error); return; }
  seenRunning.add(j.id); poll();
}
async function adjPower(on){
  const r = await (await fetch('/adjacent/agent', {method: 'POST', body: new URLSearchParams({on})})).json();
  if (r.error) { alert(r.error); return; }
  location.reload();
}
async function adjSettings(ev){
  ev.preventDefault();
  const f = ev.target, body = new URLSearchParams({auto: f.auto.checked ? '1' : '0', explore: f.explore.checked ? '1' : '0',
    download: f.download.checked ? '1' : '0',
    daily_budget: f.daily_budget.value, topics_per_cycle: f.topics_per_cycle.value, direction: f.direction.value,
    model: f.model.value, parallel: f.parallel.value, brave_key: f.brave_key.value.trim(), brave_remove: f.brave_remove && f.brave_remove.checked ? '1' : '0'});
  const r = await (await fetch('/adjacent/settings', {method: 'POST', body})).json();
  if (r.error) { alert(r.error); return; }
  location.reload();
}
function adjRun(id){
  const cost = {{ (('Free with ' ~ agent_label ~ '.') if agent_local else '')|tojson }};
  const msg = id ? 'Run this saved search now? ' + (cost || 'About $' + ({{ one_cost|tojson }}).toFixed(2) + ' with {{ agent_label }}.')
                 : 'Run the {{ due|length }} due search(es) now? ' + (cost || 'About ${{ '%.2f'|format(due_cost) }} in all.');
  if (!confirm(msg + '\nResults go to this tab only.')) return;
  adjStart(id ? {search: id} : {});
}
function adjRunAll(){
  const ids = {{ (active_ids or [])|tojson }};
  if (!ids.length) return;
  const how = {{ (('Free with ' ~ agent_label ~ ', about a minute or two a search. ') if agent_local
                  else ('About $%.2f with %s, with no daily limit. '|format(all_cost or 0, agent_label)))|tojson }};
  if (!confirm('Search all ' + ids.length + ' switched-on topics now, least explored first?\n' + how +
               'You can stop it from the Jobs tab. Results go to this tab only.')) return;
  const body = new URLSearchParams({action: 'adjacent_run', backend: 'claude'});
  ids.forEach(id => body.append('search', id));
  fetch('/jobs', {method: 'POST', body}).then(r => r.json()).then(j => {
    if (j.error) { alert(j.error); return; }
    seenRunning.add(j.id); poll();
  });
}
function adjExplore(){
  const n = {{ settings.topics_per_cycle|tojson }}, c = n * {{ one_cost|tojson }} + ({{ 0 if agent_local else 0.01 }});
  if (!confirm('Ask ' + {{ agent_label|tojson }} + ' for ' + n + ' new topic(s) that follow your research direction, save them as searches and run them?\n' +
               ({{ agent_local|tojson }} ? 'Free (local).' : 'About $' + c.toFixed(2) + '.') + ' Results go to this tab only.')) return;
  adjStart({explore: '1'}, true);
}
async function adjSearch(id, fields, reload){
  if (fields.delete && !confirm('Delete this saved search? The items it found stay.')) return;
  const r = await (await fetch('/adjacent/searches/' + id, {method: 'POST', body: new URLSearchParams(fields)})).json();
  if (r.error) { alert(r.error); return; }
  if (reload) location.reload();
}
async function adjSaveSearch(fields, btn){
  const r = await (await fetch('/adjacent/searches', {method: 'POST', body: new URLSearchParams(fields)})).json();
  if (r.error) { alert(r.error); return; }
  if (btn) { btn.textContent = 'saved'; btn.disabled = true; } else location.reload();
}
async function adjSuggest(btn){
  const body = new URLSearchParams({per_field: '2'});
  document.querySelectorAll('input[name=sfield]:checked').forEach(c => body.append('field', c.value));
  btn.disabled = true; btn.textContent = 'Thinking…';
  const r = await (await fetch('/adjacent/suggest', {method: 'POST', body})).json();
  btn.disabled = false; btn.textContent = 'Suggest again';
  const box = document.getElementById('adjsuggestions'); box.innerHTML = '';
  if (r.error) { box.textContent = r.error; return; }
  if (!r.topics.length) { box.textContent = 'No new topics came back.'; return; }
  for (const t of r.topics) {
    const row = document.createElement('div'); row.className = 'adjsug';
    const txt = document.createElement('div');
    const b = document.createElement('b'); b.textContent = t.topic;
    const m = document.createElement('span'); m.className = 'note'; m.textContent = ' ' + t.field + (t.kind && t.kind !== 'any' ? ' · ' + t.kind + 's' : '');
    const why = document.createElement('div'); why.className = 'note'; why.textContent = t.why || '';
    txt.append(b, m, why);
    const save = document.createElement('button'); save.type = 'button'; save.className = 'ghost'; save.textContent = 'Save, repeat weekly';
    save.onclick = () => adjSaveSearch({topic: t.topic, field: t.field, kind: t.kind || 'any', every_days: 7, origin: 'suggested'}, save);
    const use = document.createElement('button'); use.type = 'button'; use.className = 'linkbtn'; use.textContent = 'put in the lookup box';
    use.onclick = () => { document.getElementById('adjtopic').value = t.topic; const s = document.getElementById('adjfield'); s.value = t.field; adjHelp(); document.getElementById('adjtopic').scrollIntoView({behavior: 'smooth', block: 'center'}); };
    row.append(txt, save, use); box.append(row);
  }
}
async function adjAdd(ev){
  ev.preventDefault();
  const r = await (await fetch('/adjacent/add', {method: 'POST', body: new URLSearchParams(new FormData(ev.target))})).json();
  if (r.error) { alert(r.error); return; }
  location.reload();
}
async function adjUpdate(id, fields, el, reload){
  const r = await (await fetch('/adjacent/' + id + '/update', {method: 'POST', body: new URLSearchParams(fields)})).json();
  if (r.error) { alert(r.error); return; }
  if (el) { el.classList.add('saved'); setTimeout(() => el.classList.remove('saved'), 900); }
  if (reload) location.reload();
}
</script>

{% elif tab == 'equipment' %}
<div class="wrap full"><main>
<p class="count">Equipment the authors used, read from each paper in a separate pass (it doesn't touch the defect
extraction). Every item is backed by a quote from the paper; <span class="b warn">flagged</span> means a quote, or the make
or model, couldn't be found in the paper, so check it before trusting it.</p>
<div class="card" style="display:flex;flex-wrap:wrap;gap:10px;align-items:center">
{{ beamswitch() }}<span><b>{{ done }} of {{ total }}</b> papers read for equipment · {{ n_all }} items, {{ named }} with a model number.</span>
{% if eq_todo %}<button onclick='runJob("equipment", {{ eq_todo|tojson }})'>Read the {{ eq_todo|length }} remaining paper{{ '' if eq_todo|length==1 else 's' }}</button>
<select id="eqbackend" title="Which model reads the papers" style="padding:6px 8px;border:1px solid var(--line);border-radius:8px;background:var(--bg);color:var(--ink);font:inherit">
<option value="claude-batch">Claude Batch API ({{ eq_model }}, half price, ~1 h)</option>
<option value="claude">Claude API ({{ eq_model }}), several at once</option>
<option value="lmstudio">Local LLM (LM Studio)</option></select>
<span class="note">You'll see the estimated cost before anything is sent.</span>{% endif %}</div>
{% set keep = dict(category=f.category or None, q=f.q or None, named=f.named or None, verified=f.verified or None) %}
<div class="tabs" style="margin:0 0 10px">{% for v, label in [('kind', 'By kind'), ('type', 'By type'), ('list', 'List')] %}
<a href="{{ url_for('equipment_view', view=v, **keep) }}" class="{{ 'on' if view==v }}">{{ label }}</a>{% endfor %}</div>
<form method="get" class="actions"><input type="hidden" name="view" value="{{ view }}">{% if view == 'list' %}<input type="hidden" name="sort" value="{{ sort }}">{% if desc %}<input type="hidden" name="desc" value="1">{% endif %}{% endif %}
<select name="category" onchange="this.form.submit()" style="padding:6px 8px;border:1px solid var(--line);border-radius:8px;background:var(--bg);color:var(--ink);font:inherit">
<option value="">All kinds</option>{% for k, label in labels.items() %}<option value="{{ k }}" {{ 'selected' if f.category==k }}>{{ label }}{% if counts.get(k) %} ({{ counts[k] }}){% endif %}</option>{% endfor %}</select>
<input type="text" name="q" value="{{ f.q }}" placeholder="search: camera, Fronius, TPS…" style="padding:6px 8px;border:1px solid var(--line);border-radius:8px;background:var(--bg);color:var(--ink);font:inherit">
<label class="note"><input type="checkbox" name="named" value="1" {{ 'checked' if f.named }} onchange="this.form.submit()"> with a model number</label>
<label class="note"><input type="checkbox" name="verified" value="1" {{ 'checked' if f.verified }} onchange="this.form.submit()"> checked only</label>
<button class="ghost">Filter</button>{% if f.category or f.q or f.named or f.verified %}<a class="mini" href="{{ url_for('equipment_view') }}">Clear</a>{% endif %}
{% if view != 'list' %}<span style="flex:1"></span>
<button type="button" class="ghost" onclick="eqFold(false)" title="Fold every section, and close any papers-and-quotes lists">Fold all</button>
<button type="button" class="ghost" onclick="eqFold(true)" title="Unfold every section (papers-and-quotes lists stay closed)">Unfold all</button>{% endif %}</form>
{% if not cats %}<div class="card">{% if n_all %}Nothing matches.{% else %}No equipment read yet: use the button above (try a few papers first from a paper's page).{% endif %}</div>{% endif %}
{% if view == 'type' and cats %}
{% for ty in types %}<details class="card eqsec" data-key="type:{{ ty.type }}" open><summary><h2 style="display:inline">{{ ty.type }}</h2>
<span class="note"> · {{ ty.label }} · {{ ty.groups|length }} make{{ '' if ty.groups|length==1 else 's' }}/model{{ '' if ty.groups|length==1 else 's' }}, used in {{ ty.papers }} paper{{ '' if ty.papers==1 else 's' }}</span></summary>
{% if ty.groups|length > 1 %}<div class="eqpies">{% for key, title in [('brand_pie', 'By make'), ('model_pie', 'By model')] %}{% set pc = ty[key] %}
<div class="eqpie"><h3>{{ title }}</h3><div class="eqpiebody"><svg viewBox="-74 -74 148 148" width="148" height="148" role="img" aria-label="{{ ty.type }}: {{ title|lower }}">
{% for sl in pc.slices %}<path d="{{ sl.d }}" fill="{{ 'var(--muted)' if sl.name in ('make not named', 'model not named') else sl.colour }}" stroke="var(--panel)" stroke-width="2"><title>{{ sl.name }}: {{ sl.n }} paper{{ '' if sl.n==1 else 's' }} ({{ '%.0f'|format(sl.pct) }}%)</title></path>{% endfor %}
{% for sl in pc.slices if sl.label %}<text x="{{ '%.1f'|format(sl.lx) }}" y="{{ '%.1f'|format(sl.ly) }}">{{ '%.0f'|format(sl.pct) }}%</text>{% endfor %}</svg>
<div><table class="legend">{% for sl in pc.slices %}<tr><td><span class="sw" style="background:{{ 'var(--muted)' if sl.name in ('make not named', 'model not named') else sl.colour }}"></span>{{ sl.name }}</td><td class="num">{{ sl.n }}</td><td class="num note">{{ '%.0f'|format(sl.pct) }}%</td></tr>{% endfor %}</table>
{% if pc.rest %}<details class="note"><summary>the other {{ pc.rest|length }}</summary><table class="legend">{% for nm, n, x in pc.rest %}<tr class="sub"><td>{{ nm }}</td><td class="num">{{ n }}</td></tr>{% endfor %}</table></details>{% endif %}</div></div></div>{% endfor %}</div>
<p class="note" style="margin:-4px 0 8px">Papers using each make or model (a paper with two counts for each). Spellings of the same make or model are counted together; hover over a model below to see them.</p>{% endif %}
<table><tr><th>Make</th><th>Model</th><th>Described as</th><th>Papers</th><th></th></tr>
{% for g in ty.groups %}<tr><td>{{ g.maker or '' }}</td><td><b{% if g.spellings %} title="Also written: {{ g.spellings|join(', ') }}"{% endif %}>{{ g.model or '' }}</b>{% if g.spellings %} <span class="cat">+{{ g.spellings|length }} spelling{{ '' if g.spellings|length==1 else 's' }}</span>{% endif %}{% if not g.model and not g.maker %}<span class="note">not named</span>{% endif %}</td>
<td class="note">{{ g.whats|list|join(', ') }}</td><td>{{ g.papers|length }}</td>
<td>{{ eq_uses(g) }}</td></tr>{% endfor %}</table></details>{% endfor %}
{% elif view == 'list' and cats %}
<div class="card"><table>
<tr>{% for col, label in [('kind', 'Kind'), ('type', 'Type'), ('make', 'Make'), ('model', 'Model'), ('papers', 'Papers')] %}
<th><a href="{{ url_for('equipment_view', view='list', sort=col, desc='1' if sort==col and not desc else None, **keep) }}">{{ label }}{% if sort==col %} {{ '▲' if not desc else '▼' }}{% endif %}</a></th>{% endfor %}<th></th></tr>
{% for g in flat %}<tr><td class="note">{{ g.label }}</td><td>{{ g.type }}</td><td>{{ g.maker or '' }}</td><td><b>{{ g.model or '' }}</b></td>
<td>{{ g.papers|length }}</td><td>{{ eq_uses(g) }}</td></tr>{% endfor %}</table></div>
{% else %}
{% for key, label, groups in cats %}<details class="card eqsec" data-key="kind:{{ key }}" open><summary><h2 style="display:inline">{{ label }}</h2>
<span class="note"> · {{ groups|length }} distinct, used in {{ groups|map(attribute='uses')|map('length')|sum }} paper entries</span></summary>
<table><tr><th>Equipment</th><th>Make</th><th>Model</th><th>Papers</th><th></th></tr>
{% for g in groups %}<tr><td>{{ g.what }}</td><td>{{ g.maker or '' }}</td><td><b>{{ g.model or '' }}</b></td>
<td>{{ g.papers|length }}</td>
<td><details><summary class="note">{% if g.verified == g.uses|length %}<span class="b ok">checked</span>{% elif g.verified %}<span class="b warn">partly checked</span>{% else %}<span class="b warn">flagged</span>{% endif %} papers and quotes</summary>
{% for u in g.uses %}<div class="note" style="margin:6px 0"><a href="{{ url_for('paper', slug=u.slug) }}">{{ u.title }}</a> ({{ u.year or '' }})
{% if u.used_for %} · {{ u.used_for }}{% endif %}{% if u.details %} · {{ u.details }}{% endif %}
{% if u.status != 'verified' %} · <span class="b warn">{{ u.problems }}</span>{% endif %}
{% for q in json.loads(u.evidence or '[]') %}<div>“{{ q.quote }}” <span class="cat">p. {{ q.found_page or q.page }}</span></div>{% endfor %}</div>{% endfor %}
</details></td></tr>{% endfor %}</table></details>{% endfor %}
{% endif %}
<script>
const EQ_KEY='equipmentFolded';
function eqFolded(){try{return new Set(JSON.parse(localStorage.getItem(EQ_KEY))||[]);}catch(_){return new Set();}}
function eqSave(s){try{localStorage.setItem(EQ_KEY, JSON.stringify([...s]));}catch(_){}}
function eqFold(open){
  const s=eqFolded();
  document.querySelectorAll('details.eqsec').forEach(d=>{d.open=open; open?s.delete(d.dataset.key):s.add(d.dataset.key);});
  if(!open) document.querySelectorAll('main details:not(.eqsec)').forEach(d=>d.open=false);
  eqSave(s);
}
(function(){                       // put back what was folded last time, and remember each fold as it's clicked
  const s=eqFolded();
  document.querySelectorAll('details.eqsec').forEach(d=>{
    if(s.has(d.dataset.key)) d.open=false;
    d.addEventListener('toggle',()=>{const t=eqFolded(); d.open?t.delete(d.dataset.key):t.add(d.dataset.key); eqSave(t);});
  });
})();
</script>
</main></div>

{% elif tab == 'authors' %}
{% set keep = dict(type=f.type or 'all', country=f.country or None, examples=f.examples or None, since=f.since or None) %}
<div class="wrap full"><main>
<p class="count">Where the papers come from: each paper's authors and their institutions, from OpenAlex. A paper counts once
for each institution its authors list. {{ stats.with }} of {{ stats.papers }} papers have author data · {{ '{:,}'.format(stats.authors) }} authors ·
{{ '{:,}'.format(stats.insts) }} institutions{% if stats.no_doi %} · {{ stats.no_doi }} paper{{ '' if stats.no_doi==1 else 's' }} without a DOI can't be looked up{% endif %}.
{% if stats.todo %}<button onclick="runJob('authors', [])">Look up authors for {{ stats.todo }} paper{{ '' if stats.todo==1 else 's' }}</button>{% endif %}</p>
{% if detail %}<div class="card">
{% if detail.kind == 'inst' %}{% set i = detail.row %}
<h2>{{ i.name }}</h2><p class="note">{{ country(i.country) }} · {{ types.get(i.type, i.type or '') }} · {{ detail.papers|length }} paper{{ '' if detail.papers|length==1 else 's' }}
· <a href="https://openalex.org/{{ i.id }}" target="_blank">OpenAlex</a> · <a href="{{ url_for('authors_view', **keep) }}">← back to the lists</a></p>
<div style="display:grid;grid-template-columns:2fr 1fr;gap:16px"><div><h3>Papers</h3><table>
{% for p in detail.papers %}<tr><td><a href="{{ url_for('paper', slug=p.slug) }}">{{ p.title }}</a></td><td class="note">{{ p.year or '' }}</td>
<td class="note">{% if p.n %}{{ p.n }} example{{ '' if p.n==1 else 's' }}{% endif %}</td></tr>{% endfor %}</table></div>
<div><h3>Its authors</h3><table>{% for a in detail.people %}<tr><td><a href="{{ url_for('authors_view', author=a.id, **keep) }}">{{ a.name }}</a></td><td class="note">{{ a.papers }}</td></tr>{% endfor %}</table></div></div>
{% else %}{% set a = detail.row %}
<h2>{{ a.name }}</h2><p class="note">{{ detail.papers|length }} paper{{ '' if detail.papers|length==1 else 's' }}{% if a.orcid %} · <a href="https://orcid.org/{{ a.orcid }}" target="_blank">ORCID {{ a.orcid }}</a>{% endif %}
· <a href="https://openalex.org/{{ a.id }}" target="_blank">OpenAlex</a> · <a href="{{ url_for('authors_view', **keep) }}">← back to the lists</a></p>
<p class="note">Listed at: {% for pl in detail.places %}<a href="{{ url_for('authors_view', inst=pl.id, **keep) }}">{{ pl.name }}</a> ({{ pl.n }}){{ ', ' if not loop.last }}{% endfor %}</p>
<table>{% for p in detail.papers %}<tr><td><a href="{{ url_for('paper', slug=p.slug) }}">{{ p.title }}</a></td><td class="note">{{ p.year or '' }}</td>
<td class="note">{{ p.role or '' }} author</td><td class="note">{% if p.n %}{{ p.n }} example{{ '' if p.n==1 else 's' }}{% endif %}</td></tr>{% endfor %}</table>
{% endif %}</div>{% endif %}
<div class="tabs" style="margin:0 0 8px">{% for k, label in [('education', 'Universities'), ('facility', 'Research institutes'), ('company', 'Companies'), ('government', 'Government'), ('all', 'All institutions')] %}
<a href="{{ url_for('authors_view', **dict(keep, type=k)) }}" class="{{ 'on' if (f.type or 'all') == k }}">{{ label }}</a>{% endfor %}</div>
<form method="get" class="actions"><input type="hidden" name="type" value="{{ f.type or 'all' }}">
<select name="country" onchange="this.form.submit()" style="padding:6px 8px;border:1px solid var(--line);border-radius:8px;background:var(--bg);color:var(--ink);font:inherit">
<option value="">All countries</option>{% for c in ctry %}<option value="{{ c.country }}" {{ 'selected' if f.country==c.country }}>{{ country(c.country) }} ({{ c.papers }})</option>{% endfor %}</select>
<select name="since" onchange="this.form.submit()" style="padding:6px 8px;border:1px solid var(--line);border-radius:8px;background:var(--bg);color:var(--ink);font:inherit">
<option value="">Any year</option>{% for y in [2015, 2018, 2020, 2022, 2024] %}<option value="{{ y }}" {{ 'selected' if f.since==y|string }}>{{ y }} or later</option>{% endfor %}</select>
<label class="note"><input type="checkbox" name="examples" value="1" {{ 'checked' if f.examples }} onchange="this.form.submit()"> only papers with defect examples</label>
{% if f.country or f.since or f.examples %}<a class="mini" href="{{ url_for('authors_view', type=f.type or 'all') }}">Clear</a>{% endif %}</form>
<p class="note" style="margin:0 0 10px">By country: {% for c in ctry[:15] %}<a href="{{ url_for('authors_view', **dict(keep, country=c.country)) }}"{% if f.country==c.country %} style="font-weight:700"{% endif %}>{{ country(c.country) }}</a> {{ c.papers }}{{ ' · ' if not loop.last }}{% endfor %}</p>
<div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(380px,1fr));gap:16px;align-items:start">
<div class="card"><h2>{{ {'education': 'Universities', 'facility': 'Research institutes', 'company': 'Companies', 'government': 'Government bodies'}.get(f.type, 'Institutions') }} by number of papers</h2>
<table><tr><th>#</th><th>Institution</th><th>Country</th><th style="width:40%">Papers</th><th>Authors</th></tr>
{% for r in insts %}<tr><td class="note">{{ loop.index }}</td><td><a href="{{ url_for('authors_view', inst=r.id, **keep) }}">{{ r.name }}</a>{% if not f.type %}<div class="note">{{ types.get(r.type, r.type or '') }}</div>{% endif %}</td>
<td class="note">{{ country(r.country) }}</td>
<td><div style="display:flex;align-items:center;gap:6px"><span style="flex:none;min-width:2.2em;text-align:right">{{ r.papers }}</span><div style="flex:1"><div style="height:8px;border-radius:4px;background:var(--accent);width:{{ (100 * r.papers / top_i)|int }}%"></div></div></div></td>
<td class="note">{{ r.authors }}</td></tr>{% else %}<tr><td colspan="5" class="note">None match.</td></tr>{% endfor %}</table></div>
<div class="card"><h2>Top authors</h2>
<table><tr><th>#</th><th>Author</th><th style="width:34%">Papers</th><th>First author</th></tr>
{% for r in people %}<tr><td class="note">{{ loop.index }}</td><td><a href="{{ url_for('authors_view', author=r.id, **keep) }}">{{ r.name }}</a>
<div class="note">{{ r.home or '' }}{% if r.home_country %}, {{ country(r.home_country) }}{% endif %}</div></td>
<td><div style="display:flex;align-items:center;gap:6px"><span style="flex:none;min-width:2.2em;text-align:right">{{ r.papers }}</span><div style="flex:1"><div style="height:8px;border-radius:4px;background:var(--accent);width:{{ (100 * r.papers / top_a)|int }}%"></div></div></div></td>
<td class="note">{{ r.first_author or 0 }}</td></tr>{% else %}<tr><td colspan="4" class="note">None match.</td></tr>{% endfor %}</table></div></div>
{% if not show_all %}<p class="note"><a href="{{ url_for('authors_view', all=1, **keep) }}">Show everyone, not just the top 40</a></p>{% endif %}
</main></div>

{% elif tab == 'backup' %}
<div class="wrap full"><main>
<p class="count">Copy the database and papers to a folder you choose: an external drive, a cloud-synced folder,
anywhere. Each backup is a new dated folder (or one .zip file) inside it, so older backups are never overwritten.
The database is copied safely even while jobs are running.</p>
<div class="card"><h2>Back up now</h2>
<div class="actions" style="margin:6px 0 10px">
<input type="text" id="bdest" value="{{ dest }}" placeholder="/Volumes/MyDrive/Backups" style="flex:1;min-width:320px;padding:8px 10px;border:1px solid var(--line);border-radius:8px;background:var(--bg);color:var(--ink);font:inherit">
<button class="ghost" onclick="chooseFolder(this)" title="Opens the Mac's folder picker">Choose folder…</button></div>
<table>
<tr><td><input type="checkbox" checked disabled></td><td><b>Database and your work</b><div class="note">{{ sections[0][2] }}</div></td>
<td class="note" style="white-space:nowrap">{{ '%.0f'|format(core[1] / 1e6) }} MB</td></tr>
{% for key, label, desc, on, always in sections if not always %}<tr><td><input type="checkbox" class="bsec" value="{{ key }}" {{ 'checked' if on }} onchange="bTotal()" data-bytes="{{ sizes[key][1] - core[1] }}"></td>
<td><b>{{ label }}</b><div class="note">{{ desc }}</div></td><td class="note" style="white-space:nowrap">{{ '%.2f'|format((sizes[key][1] - core[1]) / 1e9) }} GB</td></tr>{% endfor %}
</table>
<div class="actions" style="margin-top:10px">
<label class="note"><input type="checkbox" id="bzip"> As one .zip file (easier to move; a folder is faster and you can open files in it directly)</label></div>
<div class="actions"><button onclick="runBackup()">Back up now</button><span class="note" id="btotal"></span></div>
<p class="note">Not included: the download cache (rebuilt when needed), the inbox's processed originals (already copied in), the
embedding model (downloaded again when needed), and <code>.env</code>, which holds your API keys. To restore, copy the backup's <code>data</code>, <code>vocab</code> and <code>prompts</code>
folders back into the tool folder and restart.</p></div>
{% if history %}<div class="card"><h2>Recent backups</h2><table><tr><th>When</th><th>Where</th><th>Size</th><th>Included</th></tr>
{% for h in history %}<tr><td class="note" style="white-space:nowrap">{{ h.when.replace('T', ' ') }}</td><td><code>{{ h.path }}</code></td>
<td class="note">{{ '%.2f'|format(h.bytes / 1e9) }} GB</td><td class="note">{{ h.sections|join(', ') }}{% if h.zip %} · zip{% endif %}</td></tr>{% endfor %}</table></div>{% endif %}
<script>
const CORE={{ core[1] }};
function bTotal(){
  let b=CORE; document.querySelectorAll('.bsec:checked').forEach(c=>b+=+c.dataset.bytes);
  document.getElementById('btotal').textContent='About '+(b/1e9).toFixed(2)+' GB';
}
bTotal();
async function chooseFolder(btn){
  btn.disabled=true; btn.textContent='Choose in the window that opened…';
  try{
    const j=await (await fetch('/backup/choose',{method:'POST'})).json();
    if(j.path){document.getElementById('bdest').value=j.path; document.getElementById('btotal').textContent+=' · '+(j.free/1e9).toFixed(0)+' GB free there';}
  } finally {btn.disabled=false; btn.textContent='Choose folder…';}
}
async function runBackup(){
  const dest=document.getElementById('bdest').value.trim();
  if(!dest){alert('Choose where to save the backup first.');return;}
  const body=new URLSearchParams({action:'backup', backend:'claude', dest, zip:document.getElementById('bzip').checked?'1':''});
  document.querySelectorAll('.bsec:checked').forEach(c=>body.append('section', c.value));
  const j=await (await fetch('{{ url_for("start_job") }}',{method:'POST',body})).json();
  if(j.error){alert(j.error);return;}
  seenRunning.add(j.id); poll();
}
</script>
</main></div>

{% elif tab == 'graph' %}
<div class="wrap full"><main>
<div class="actions">
  <span class="note">Shared references cited by at least</span>
  {% for m in ['2','3','4'] %}<a class="mini {{ 'on' if min_shared==m }}" href="{{ url_for('graph', min=m) }}">{{ m }} papers</a>{% endfor %}
  <label class="note"><input type="checkbox" id="papersOnly" onchange="draw()"> Papers only</label>
  <label class="note"><input type="checkbox" id="hideTitles" onchange="showTitles()"> Hide titles</label>
  <span class="note" id="gstats"></span>
</div>
<div class="card" style="padding:0;overflow:hidden;position:relative">
  <svg id="graph" style="width:100%;height:calc(100vh - 190px);min-height:420px;display:block"></svg>
  <div id="tip" class="note" style="position:absolute;pointer-events:none;background:var(--panel);border:1px solid var(--line);border-radius:8px;padding:6px 8px;max-width:320px;display:none"></div>
  <div class="note" style="position:absolute;left:12px;bottom:10px;background:var(--panel);padding:6px 8px;border-radius:8px;border:1px solid var(--line)">
    <span style="color:var(--accent)">●</span> paper (bigger = more defect examples) &nbsp; <span style="color:var(--accent)">○</span> added from references &nbsp; <span style="color:var(--muted)">●</span> work cited by several papers
    &nbsp; <b style="color:var(--accent)">→</b> paper cites paper &nbsp; Drag to move · scroll to zoom · click to open</div>
</div>
</main></div>
<script src="https://cdn.jsdelivr.net/npm/d3@7.9.0/dist/d3.min.js"></script>
<script>
let DATA=null;
fetch('{{ url_for("graph_json") }}?min={{ min_shared }}').then(r=>r.json()).then(d=>{DATA=d;
  const s=d.stats; document.getElementById('gstats').textContent=
   `${s.papers} papers · ${s.citations_between_papers} citations between them · ${s.shared_works} shared references (from ${s.references} references parsed)`;
  draw();});
function showTitles(){
  // only hides the text, so the layout stays as it is; hover a dot to see its title
  const hide=document.getElementById('hideTitles').checked;
  const g=document.getElementById('titles'); if(g) g.style.display=hide?'none':'';
  try{localStorage.setItem('graphHideTitles', hide?'1':'');}catch(_){}
}
try{ document.getElementById('hideTitles').checked=!!localStorage.getItem('graphHideTitles'); }catch(_){}
function draw(){
  if(!DATA) return;
  const only=document.getElementById('papersOnly').checked;
  const nodes=DATA.nodes.filter(n=>!only||n.kind=='paper').map(n=>({...n}));
  const ids=new Set(nodes.map(n=>n.id));
  const links=DATA.links.filter(l=>ids.has(l.source)&&ids.has(l.target)).map(l=>({...l}));
  const css=getComputedStyle(document.documentElement), accent=css.getPropertyValue('--accent').trim(),
        muted=css.getPropertyValue('--muted').trim(), line=css.getPropertyValue('--line').trim(), ink=css.getPropertyValue('--ink').trim();
  const svg=d3.select('#graph'); svg.selectAll('*').remove();
  const W=svg.node().clientWidth, H=svg.node().clientHeight;
  svg.append('defs').append('marker').attr('id','arrow').attr('viewBox','0 -5 10 10').attr('refX',10).attr('refY',0)
     .attr('markerWidth',7).attr('markerHeight',7).attr('orient','auto').append('path').attr('d','M0,-5L10,0L0,5').attr('fill',accent);
  const g=svg.append('g');
  const zoom=d3.zoom().scaleExtent([0.15,4]).on('zoom',e=>g.attr('transform',e.transform));
  svg.call(zoom);
  const r=n=>n.kind=='paper'?9+3*Math.sqrt(n.examples||0)*2:4+1.5*(n.cited_by||2);
  const sim=d3.forceSimulation(nodes)
    .force('link',d3.forceLink(links).id(d=>d.id).distance(l=>l.kind=='cites'?110:70).strength(l=>l.kind=='cites'?0.6:0.25))
    .force('charge',d3.forceManyBody().strength(n=>n.kind=='paper'?-420:-60))
    .force('center',d3.forceCenter(W/2,H/2)).force('collide',d3.forceCollide().radius(n=>r(n)+3))
    .force('x',d3.forceX(W/2).strength(0.06)).force('y',d3.forceY(H/2).strength(0.06)).stop();
  for(let i=0;i<300;i++) sim.tick();   // settle before drawing, so nothing flies around
  const link=g.append('g').selectAll('line').data(links).join('line')
    .attr('stroke',l=>l.kind=='cites'?accent:line).attr('stroke-width',l=>l.kind=='cites'?2.2:1)
    .attr('marker-end',l=>l.kind=='cites'?'url(#arrow)':null);
  const node=g.append('g').selectAll('circle').data(nodes).join('circle')
    .attr('r',r).attr('fill',n=>n.kind!='paper'?muted:(n.added=='reference'?css.getPropertyValue('--panel').trim():accent))
    .attr('fill-opacity',n=>n.kind=='paper'?0.9:0.55)
    .attr('stroke',n=>n.kind=='paper'&&n.added=='reference'?accent:css.getPropertyValue('--panel').trim())
    .attr('stroke-width',n=>n.kind=='paper'&&n.added=='reference'?2.5:1.5).style('cursor','pointer')
    .call(d3.drag().on('start',(e,d)=>{if(!e.active)sim.alphaTarget(0.3).restart();d.fx=d.x;d.fy=d.y;})
      .on('drag',(e,d)=>{d.fx=e.x;d.fy=e.y;}).on('end',(e,d)=>{if(!e.active)sim.alphaTarget(0);d.fx=null;d.fy=null;}))
    .on('click',(e,n)=>{ if(n.kind=='paper') location.href='/paper/'+n.slug; else if(n.doi) window.open('https://doi.org/'+n.doi,'_blank'); });
  const label=g.append('g').attr('id','titles').selectAll('text').data(nodes.filter(n=>n.kind=='paper')).join('text')
    .text(n=>n.label.length>42?n.label.slice(0,40)+'…':n.label).attr('font-size',11).attr('fill',ink).attr('pointer-events','none');
  const tip=document.getElementById('tip');
  node.on('mousemove',(e,n)=>{tip.style.display='block';tip.style.left=(e.offsetX+14)+'px';tip.style.top=(e.offsetY+10)+'px';
      tip.innerHTML=n.kind=='paper'?`<b>${n.label}</b> (${n.year||'?'})<br>${n.extracted?n.examples+' defect examples':'not extracted yet'} · ${n.refs} references${n.added=='reference'?'<br>added from references':''}`
        :`<b>${n.label}</b>${n.year?' ('+n.year+')':''}<br>cited by ${n.cited_by} of these papers`;})
      .on('mouseleave',()=>tip.style.display='none');
  sim.on('tick',()=>{
    link.attr('x1',l=>l.source.x).attr('y1',l=>l.source.y)
        .attr('x2',l=>{const dx=l.target.x-l.source.x,dy=l.target.y-l.source.y,d=Math.hypot(dx,dy)||1;return l.target.x-dx/d*(r(l.target)+2);})
        .attr('y2',l=>{const dx=l.target.x-l.source.x,dy=l.target.y-l.source.y,d=Math.hypot(dx,dy)||1;return l.target.y-dy/d*(r(l.target)+2);});
    node.attr('cx',n=>n.x).attr('cy',n=>n.y);
    label.attr('x',n=>n.x+r(n)+4).attr('y',n=>n.y+4);
  });
  sim.alpha(0.05).restart();
  // zoom to fit everything
  const xs=nodes.map(n=>n.x), ys=nodes.map(n=>n.y), pad=60;
  const x0=Math.min(...xs)-pad, x1=Math.max(...xs)+pad+160, y0=Math.min(...ys)-pad, y1=Math.max(...ys)+pad;
  const k=Math.min(2, W/(x1-x0), H/(y1-y0));
  svg.call(zoom.transform, d3.zoomIdentity.translate((W-k*(x0+x1))/2,(H-k*(y0+y1))/2).scale(k));
  showTitles();                                   // a redraw makes new titles: keep them hidden if ticked
}
</script>

{% elif tab == 'candidates' %}
<div class="wrap full"><main>
<p class="count">{{ n_all }} downloaded references aren't papers in the database yet; {{ n_sugg }} look relevant to WAAM defects or sensing
<b>and</b> involve a wire-arc process (laser, powder-bed, friction-stir and other non-arc work is never suggested).
Adding one copies its PDF in, extracts its text, fills in title/authors/year from OpenAlex and parses its own references,
so you can search those next. Defect examples still need the extraction step.{% if pending %} <b>{{ pending }} paper{{ '' if pending==1 else 's' }} already waiting for extraction.</b>{% endif %}</p>
<div class="actions"><a class="mini {{ 'on' if show=='suggested' }}" href="{{ url_for('candidates_view') }}">Suggested ({{ n_sugg }})</a>
<a class="mini {{ 'on' if show=='all' }}" href="{{ url_for('candidates_view', show='all') }}">All ({{ n_all }})</a>
<label class="note"><input type="checkbox" onclick="document.querySelectorAll('.refpick').forEach(c=>c.checked=this.checked)" {{ 'checked' if show=='suggested' }}> Select all shown</label>
<button onclick="runAdd()">Add ticked as papers</button></div>
<div class="card"><table><tr><th></th><th>Reference</th><th>Why suggested</th><th>Cited by</th><th></th></tr>
{% for c in cands %}{% set r = c.ref %}<tr>
<td><input type="checkbox" class="refpick" value="{{ r.id }}" {{ 'checked' if c.rel.suggested and show=='suggested' }}></td>
<td><b>{{ r.title or r.text[:150] }}</b>{% if r.year %} ({{ r.year }}){% endif %}<div class="note">{{ r.doi }}{% if not c.rel.has_abstract %} · no abstract available, judged on title only{% endif %}</div></td>
<td>{% for k in c.rel.core %}<span class="b info">{{ k }}</span> {% endfor %}{% for k in c.rel.topics %}<span class="b mute">{{ k }}</span> {% endfor %}
{% if not c.rel.core and not c.rel.topics %}<span class="note">no WAAM/welding keywords</span>{% endif %}
{% if c.rel.scope != 'wire-arc' %}<br><span class="b warn">{{ c.rel.scope }}</span>{% endif %}</td>
<td class="note">{% for s in c.cited_by %}<a href="{{ url_for('paper', slug=s) }}">{{ titles.get(s, s)[:40] }}…</a><br>{% endfor %}</td>
<td style="white-space:nowrap"><a href="{{ url_for('refpdf', name=r.pdf_file) }}" target="_blank">PDF</a> · <a href="https://doi.org/{{ r.doi }}" target="_blank">DOI</a></td></tr>
{% else %}<tr><td colspan="5">Nothing to add. Download free PDFs for some papers' references first.</td></tr>{% endfor %}
</table></div></main></div>

{% elif tab == 'pile' %}
<div class="wrap full"><main>
<p class="count">Papers that look like WAAM work and aren't in the database yet. They come from the reference lists of
your papers (each of the {{ n_refs }} references checked on its title) and from <a href="{{ url_for('search_view') }}">web searches</a>.
Works cited by several of your papers come first. Tick some, then <b>Find and download free PDFs</b> (legal open-access copies only),
then <b>Add to the database</b>; added papers wait for the extraction step{% if pending %} ({{ pending }} waiting now){% endif %}.</p>
<div class="actions"><button onclick="runJob('scan', [])">Check all references again</button>
<span class="note">takes a second; papers you dismissed stay dismissed ·</span>
<a class="note" href="{{ url_for('candidates_view') }}">older view: downloaded references only</a></div>
<details class="card" {{ 'open' if status == 'nofree' }}><summary>Papers without a free copy: get them yourself</summary>
<p class="note" style="margin:8px 0">Most WAAM papers are paywalled. <b>Find and download free PDFs</b> already tries OpenAlex, then
Semantic Scholar and arXiv. For the rest: open the <b>Library</b> link (your university's access{% if not has_proxy %}; set
<code>LIBRARY_PROXY</code> in <code>.env</code> to show it, see README{% endif %}) or <b>Scholar</b> (often finds the author's own copy
on a university or ResearchGate page), or ask the author / your library. Then either press <b>Upload</b> on that paper, or put the
PDFs in the inbox and press <b>Check the inbox</b>: each is matched to its paper by the DOI or title on its first pages.
PDFs that match nothing on the pile are added as new papers.</p>
<div class="actions" style="margin:0"><button class="ghost" onclick="document.getElementById('inboxfiles').click()">Add PDFs you have…</button>
<input type="file" id="inboxfiles" accept="application/pdf,.pdf" multiple style="display:none" onchange="uploadInbox(this)">
<button onclick="runJob('inbox', [])">Check the inbox{% if n_inbox %} ({{ n_inbox }} waiting){% endif %}</button>
<span class="note">inbox: {% for d, own in inbox %}<code>{{ d }}</code>{% if not own %} (read only: matching PDFs from the last 60 days are copied, nothing else touched){% endif %}{{ ', ' if not loop.last }}{% endfor %}</span></div></details>
<div class="tabs">{% for k, label in pile_tabs %}<a href="{{ url_for('pile_view', status=k, source=src, q=q or None, focus='1' if focus else None) }}" class="{{ 'on' if status==k }}">{{ label }} ({{ counts.get(k, 0) }})</a>{% endfor %}</div>
<form method="get" class="actions"><input type="hidden" name="status" value="{{ status }}">
<input type="text" name="q" value="{{ q }}" placeholder="filter by words in the title" style="padding:6px 8px;border:1px solid var(--line);border-radius:8px;background:var(--bg);color:var(--ink);font:inherit;min-width:220px">
<select name="source" style="padding:6px 8px;border:1px solid var(--line);border-radius:8px;background:var(--bg);color:var(--ink);font:inherit">
<option value="">from references and searches</option><option value="references" {{ 'selected' if src=='references' }}>from references</option>
<option value="web search" {{ 'selected' if src=='web search' }}>from web searches</option></select>
<label class="note"><input type="checkbox" name="focus" value="1" {{ 'checked' if focus }}> defect or sensing topics only</label>
<button class="ghost">Filter</button></form>
<div class="actions"><label class="note"><input type="checkbox" onclick="document.querySelectorAll('.pilepick').forEach(c=>c.checked=this.checked)"> Select all shown</label>
{% if status in ('suggested', 'nofree', 'all') %}<button onclick="runPile('pile_fetch')">Find and download free PDFs</button>{% endif %}
{% if status in ('downloaded', 'all') %}<button onclick="runPile('pile_add')">Add to the database</button>{% endif %}
{% if status != 'dismissed' %}<button class="ghost" onclick="pileStatus('dismissed')">Dismiss (not relevant)</button>{% else %}<button class="ghost" onclick="pileStatus('suggested')">Put back on the pile</button>{% endif %}
<span class="note">{{ n_rows }} shown{% if n_rows > rows|length %} (first {{ rows|length }} listed; filter to narrow){% endif %}</span></div>
<div class="card"><table><tr><th></th><th>Paper</th><th>Why suggested</th><th>Found in</th><th>Status</th><th>Links</th></tr>
{% for r in rows %}{% set st = pile_status.get(r.status, ('mute', r.status)) %}<tr>
<td>{% if r.status != 'added' %}<input type="checkbox" class="pilepick" value="{{ r.id }}">{% endif %}</td>
<td>{% if r.doi or r.source == 'web search' %}<b>{{ r.title }}</b>{% else %}{{ r.title }}<div class="note">as printed in the reference list</div>{% endif %}
<div class="note">{% if r.authors_list %}{{ r.authors_list[:3]|join(', ') }}{% if r.authors_list|length > 3 %} et al.{% endif %} · {% endif %}{{ r.year or '' }}{% if r.venue %} · {{ r.venue }}{% endif %}</div></td>
<td>{% for k in r.rel.get('core', []) %}<span class="b info">{{ k }}</span> {% endfor %}{% for k in r.rel.get('topics', []) %}<span class="b {{ 'warn' if k in ('defects', 'sensing / NDT') else 'mute' }}">{{ k }}</span> {% endfor %}</td>
<td class="note">{% if r.cited %}cited by {{ r.cited|length }} of your papers{% for s in r.cited[:3] %}<br><a href="{{ url_for('paper', slug=s) }}">{{ titles.get(s, s)[:38] }}…</a>{% endfor %}{% if r.cited|length > 3 %}<br>+{{ r.cited|length - 3 }} more{% endif %}{% endif %}
{% if r.query %}{% if r.cited %}<br>{% endif %}search: <a href="{{ url_for('search_view', q=r.query) }}">{{ r.query }}</a>{% endif %}</td>
<td>{% if r.status == 'added' and r.paper_slug %}<a class="b ok" href="{{ url_for('paper', slug=r.paper_slug) }}">in database</a>{% else %}<span class="b {{ st[0] }}">{{ st[1] }}</span>{% endif %}
{% if r.note and r.status != 'added' %}<div class="note">{{ r.note[:140] }}</div>{% endif %}
{% if r.status == 'download_failed' and r.urls %}<div class="note"><b>Tip:</b> the site refuses scripts; open "free copy" in your browser, save it, then Upload.</div>{% endif %}</td>
<td style="white-space:nowrap">{% if r.pdf_file %}<a href="{{ url_for('pilepdf', name=r.pdf_file) }}" target="_blank">PDF</a><br>{% endif %}
{% if r.doi %}<a href="https://doi.org/{{ r.doi }}" target="_blank">DOI</a>{% endif %}
{% for u in r.urls[:2] %}{% if not r.pdf_file %}<br><a href="{{ u }}" target="_blank" title="{{ u }}">free copy {{ loop.index }}</a>{% endif %}{% endfor %}
{% if r.status not in ('added', 'downloaded') %}{% for label, u in r.hand_links %}<br><a href="{{ u }}" target="_blank">{{ label }}</a>{% endfor %}
<br><a href="#" onclick="pickUpload({{ r.id }});return false;" title="attach a PDF you got yourself">Upload…</a>{% endif %}</td></tr>
{% else %}<tr><td colspan="6">{% if counts.get('all') %}Nothing here.{% else %}The pile is empty: press <b>Check all references again</b> to fill it from your papers' reference lists, or run a web search.{% endif %}</td></tr>{% endfor %}
</table></div></main></div>

{% elif tab == 'search' %}
<div class="wrap full"><main>
<p class="count">Search <a href="https://openalex.org" target="_blank">OpenAlex</a> (an open index of ~250 million papers) for new work.
Each result's title and abstract get the same check as references: suggested results (WAAM, or arc welding with defects or sensing;
no laser, powder or friction-stir work) come pre-ticked. Tick the ones you want and put them on the <a href="{{ url_for('pile_view') }}">suggested pile</a>.</p>
<form method="get" class="card" style="display:flex;flex-wrap:wrap;gap:8px;align-items:center">
<input type="text" name="q" value="{{ form.q }}" placeholder="e.g. WAAM porosity acoustic monitoring" autofocus
 style="flex:1 1 320px;padding:8px 10px;border:1px solid var(--line);border-radius:8px;background:var(--bg);color:var(--ink);font:inherit">
<label class="note">from year <input type="text" name="from_year" value="{{ form.from_year }}" size="5" placeholder="any"
 style="padding:6px;border:1px solid var(--line);border-radius:8px;background:var(--bg);color:var(--ink);font:inherit"></label>
<select name="sort" style="padding:6px 8px;border:1px solid var(--line);border-radius:8px;background:var(--bg);color:var(--ink);font:inherit">
{% for s in sorts %}<option value="{{ s }}" {{ 'selected' if form.sort==s }}>{{ s }}</option>{% endfor %}</select>
<select name="limit" style="padding:6px 8px;border:1px solid var(--line);border-radius:8px;background:var(--bg);color:var(--ink);font:inherit">
{% for n in ['25', '50', '100', '200', '500'] %}<option value="{{ n }}" {{ 'selected' if form.limit==n }}>{{ n }} results</option>{% endfor %}</select>
<label class="note"><input type="checkbox" name="oa" value="1" {{ 'checked' if form.oa }}> free to read only</label>
<label class="note"><input type="checkbox" name="hide" value="1" {{ 'checked' if form.hide }}> hide papers already in the database or on the list</label>
<button>Search</button></form>
<div class="chips"><span class="note">Try:</span>{% for s in quick %}<a class="chip" href="{{ url_for('search_view', q=s, from_year=form.from_year or None, limit=form.limit, hide='1' if form.hide else None, oa='1' if form.oa else None) }}">{{ s }}</a>{% endfor %}</div>
{% if error %}<div class="card"><span class="b bad">couldn't search</span> {{ error }}</div>{% endif %}
{% if res %}
<div class="actions"><span class="count" style="margin:0">{{ '{:,}'.format(res.total or 0) }} matches; showing {{ res.results|length }}
{% if res.hidden %}of the first {{ res.fetched }} ({{ res.hidden }} already in the database or on the list, hidden){% endif %} ·
{{ res.results|selectattr('rel.suggested')|list|length }} look relevant</span>
<label class="note"><input type="checkbox" onclick="document.querySelectorAll('.srpick').forEach(c=>c.checked=this.checked)"> Select all</label>
<button onclick="addSearch('{{ sid }}')">Put ticked on the suggested pile</button><span id="srmsg" class="note"></span></div>
<div class="card"><table><tr><th></th><th>Paper</th><th>Why suggested</th><th>Free copy</th><th>Status</th></tr>
{% for r in res.results %}<tr>
<td>{% if not r.in_db and not r.pile_id %}<input type="checkbox" class="srpick" value="{{ loop.index0 }}" {{ 'checked' if r.rel.suggested }}>{% endif %}</td>
<td><b>{{ r.title }}</b><div class="note">{{ r.authors[:3]|join(', ') }}{% if r.authors|length > 3 %} et al.{% endif %} · {{ r.year or '' }}{% if r.venue %} · {{ r.venue }}{% endif %}{% if r.cited_by_count %} · cited {{ r.cited_by_count }}×{% endif %}
{% if r.doi %} · <a href="https://doi.org/{{ r.doi }}" target="_blank">DOI</a>{% endif %}</div>
{% if r.abstract %}<details><summary>Abstract</summary><div class="note" style="margin-top:4px">{{ r.abstract[:1500] }}{% if r.abstract|length > 1500 %}…{% endif %}</div></details>{% endif %}</td>
<td>{% for k in r.rel.core %}<span class="b info">{{ k }}</span> {% endfor %}{% for k in r.rel.topics %}<span class="b {{ 'warn' if k in ('defects', 'sensing / NDT') else 'mute' }}">{{ k }}</span> {% endfor %}
{% if r.rel.scope != 'wire-arc' %}<br><span class="b warn">{{ r.rel.scope }}</span>{% elif not r.rel.suggested %}<br><span class="note">not enough WAAM / defect / sensing words</span>{% endif %}</td>
<td>{% if r.pdf_urls %}<a href="{{ r.pdf_urls[0] }}" target="_blank" class="b ok">PDF link</a>{% elif r.is_oa %}<span class="b info">free to read</span>{% else %}<span class="note">none listed</span>{% endif %}</td>
<td>{% if r.in_db %}<a class="b ok" href="{{ url_for('paper', slug=r.in_db) }}">in database</a>{% elif r.pile_id %}<a class="b info" href="{{ url_for('pile_view', status='all', q=r.title[:40]) }}">on the pile</a>{% endif %}</td></tr>
{% else %}<tr><td colspan="5">No results.</td></tr>{% endfor %}
</table></div>{% endif %}
</main></div>

{% elif tab == 'byhand' %}
<div class="wrap full"><main>
<p class="count">The {{ rows|length }} suggested papers with no free copy{% if focus %}, about defects or sensing{% endif %}{% if cited2 %}, cited by 2+ of your papers{% endif %}{% if sensor %}, about {{ sensor }}{% endif %},
{% if order == 'priority' %}highest priority first. <b>Start with the top {{ n_priority }}</b> (priority {{ high }} or more). A paper's priority adds up:
cited by your papers (3 each, up to 30), vision / arc current and voltage / microphone sensing (10 each, up to 20), defects (6),
monitoring or detection (4), a review (−6), and the author institution with the most papers in your database (up to 12).
Hover over a priority to see its reasons.{% else %}most-cited by your papers first.{% endif %}
Get each one through the <b>Library</b> link{% if not has_proxy %} (set <code>LIBRARY_PROXY</code> in <code>.env</code> to show it, see README){% endif %},
<b>Google Scholar</b> (often finds the author's own copy), Tim, or the author, then drop the PDF below.
A PDF dropped in the box is matched to its paper by the DOI or title on its first pages; drop it <b>onto a row</b> to attach it to that paper.
PDFs that match nothing on the list are added as new papers.</p>
<div id="dropzone" class="drop"><b>Drop PDFs here</b><br><span id="dropmsg">or <button class="linkbtn" onclick="document.getElementById('inboxfiles').click()">choose files</button>
· several at once is fine</span></div>
<input type="file" id="inboxfiles" accept="application/pdf,.pdf" multiple style="display:none" onchange="uploadFiles(this.files)">
<div class="actions">
{% if ready %}<button onclick='runJob("pile_add", [], [], {{ ready|tojson }})'>Add the {{ ready|length }} ready paper{{ '' if ready|length==1 else 's' }} to the database</button>{% endif %}
{% if retry %}<button class="ghost" onclick='runJob("pile_fetch", [], [], {{ retry|tojson }})' title="These got a web page instead of the PDF (or a network error). The tool now reads the PDF link those pages name and tries it.">Try the {{ retry|length }} that gave a web page again</button>{% endif %}
<button class="ghost" onclick="runJob('tidy', [])" title="Merge duplicate entries and take off papers already in the database (also runs by itself after every change to the list)">Tidy the list</button>
{% if unchecked %}<button class="ghost" onclick='runJob("pile_fetch", [], [], {{ unchecked|tojson }})' title="these may have a free copy; checking takes a few seconds each">Check {{ unchecked|length }} unchecked suggestion{{ '' if unchecked|length==1 else 's' }} for free copies first</button>{% endif %}
<form method="get" style="display:flex;gap:8px;align-items:center">
<input type="text" name="q" value="{{ q }}" placeholder="filter by words in the title" style="padding:6px 8px;border:1px solid var(--line);border-radius:8px;background:var(--bg);color:var(--ink);font:inherit">
<label class="note"><input type="checkbox" name="focus" value="1" {{ 'checked' if focus }} onchange="this.form.submit()"> defect or sensing topics only</label>
<label class="note"><input type="checkbox" name="cited2" value="1" {{ 'checked' if cited2 }} onchange="this.form.submit()"> cited by 2+ of your papers</label>
<select name="sensor" onchange="this.form.submit()" style="padding:6px 8px;border:1px solid var(--line);border-radius:8px;background:var(--bg);color:var(--ink);font:inherit">
<option value="">Any sensing</option>{% for s in sensors %}<option value="{{ s }}" {{ 'selected' if sensor==s }}>{{ s }}</option>{% endfor %}</select>
<select name="order" onchange="this.form.submit()" style="padding:6px 8px;border:1px solid var(--line);border-radius:8px;background:var(--bg);color:var(--ink);font:inherit">
<option value="priority" {{ 'selected' if order=='priority' }}>Highest priority first</option><option value="cited" {{ 'selected' if order=='cited' }}>Most cited by your papers first</option></select>
<button class="ghost">Filter</button></form></div>
{% if browser %}<div class="card" id="browsercard"><h2>Free copies that only open in a browser</h2>
<p class="note" style="margin:4px 0 8px">{{ browser|length }} of the papers below have a free, legal copy that the site won't give the tool (it blocks
scripts) but does give to a browser. Open them in batches in your own browser, save each PDF, and they're matched to their papers for you.</p>
<div class="actions" style="margin:0 0 6px">
<select id="batchn" style="padding:6px 8px;border:1px solid var(--line);border-radius:8px;background:var(--bg);color:var(--ink);font:inherit">
<option value="10">10</option><option value="20" selected>20</option><option value="30">30</option></select>
<button onclick="openBatch(true)" {{ 'disabled' if not n_imp_unopened }} title="Opens the highest-priority papers first (priority {{ imp_min }} or more), skipping ones already opened">Open the most important first</button>
<button class="ghost" onclick="openBatch()" title="Opens the next free copies in the list (top first, skipping ones already opened) as tabs in your default browser">Open the next in the list</button>
<span class="note" id="impmsg">{{ n_imp_unopened }} with priority {{ imp_min }}+ not opened yet ·</span>
<span class="note" id="batchmsg">{{ n_unopened }} not opened yet{% if n_unopened < browser|length %}, {{ browser|length - n_unopened }} opened before{% endif %}</span></div>
<ol class="flow note" style="margin:4px 0 8px">
<li>Each opens as a tab. Where the PDF shows, save it to Downloads (⌘S, or the browser's download button). If a site asks you to confirm you're a person, do that yourself.</li>
<li>Come back to this page: <span id="dlstate">{% if downloads_on %}Downloads is checked for them automatically when you do.{% else %}turn on the box below, or drop the PDFs in the box above.{% endif %}</span>
<button class="linkbtn" onclick="checkDownloads()">Check Downloads now</button></li></ol>
<label class="note"><input type="checkbox" id="dlwatch" {{ 'checked' if downloads_on }} onchange="setDownloads(this)"> Check my Downloads folder for these papers.
Read only: PDFs saved there in the last 60 days are read, matching ones are copied in, and nothing there is moved or deleted.</label>
</div>{% endif %}
<div class="card" id="apicard"><h2>Publisher and repository APIs</h2>
<p class="note" style="margin:4px 0 8px">Elsevier and Wiley let researchers fetch the PDFs of papers their university subscribes to through
an API, for text and data mining; CORE finds copies in university repositories. Each needs a free key of your own, added to
<code>.env</code> in the tool folder (no restart needed for a new key).</p>
<table>
<tr><th>Service</th><th>Key</th><th>Papers here not tried with it yet</th><th>How to get the key</th></tr>
<tr><td><b>Elsevier</b> (ScienceDirect)</td><td>{% if keys.elsevier %}<span class="b ok">set</span>
<button class="linkbtn" onclick="testElsevier(this)" title="Asks Elsevier whether this key gets full text from the network you're on now">Test access</button>
<div class="note" id="elsmsg"></div>{% else %}<span class="b mute">not set</span>{% endif %}</td>
<td>{{ api_cover.elsevier }}</td><td class="note"><a href="https://dev.elsevier.com/" target="_blank">dev.elsevier.com</a>, <i>I want an API key</i>; add
<code>ELSEVIER_API_KEY=…</code>. Works on the university network or VPN; off campus, ask the library for an institutional token
(<code>ELSEVIER_INSTTOKEN=…</code>).</td></tr>
<tr><td><b>Wiley</b></td><td>{% if keys.wiley %}<span class="b ok">set</span>{% else %}<span class="b mute">not set</span>{% endif %}</td>
<td>{{ api_cover.wiley }}</td><td class="note">Accept Wiley's text-and-data-mining licence with your ORCID
(<a href="https://onlinelibrary.wiley.com/library-info/resources/text-and-datamining" target="_blank">Wiley TDM</a>); add <code>WILEY_TDM_TOKEN=…</code>.
Works on the university network or VPN.</td></tr>
<tr><td><b>CORE</b> (repositories)</td><td>{% if keys.core %}<span class="b ok">set</span>{% else %}<span class="b mute">not set</span>{% endif %}</td>
<td>{{ api_cover.core }}</td><td class="note"><a href="https://core.ac.uk/services/api" target="_blank">core.ac.uk/services/api</a> (free); add <code>CORE_API_KEY=…</code>.</td></tr>
</table>
<div class="actions" style="margin:8px 0 0">
{% if api_ids %}<button onclick='runJob("pile_api", [], [], {{ api_ids|tojson }})' title="Each paper is tried once; a first-page preview (no access) is thrown away">Try the APIs for {{ api_ids|length }} paper{{ '' if api_ids|length==1 else 's' }}</button>
{% elif keys.elsevier or keys.wiley or keys.core %}<span class="note">Nothing left here for the keys you've set.</span>
{% else %}<span class="note">Add a key above to turn this on.</span>{% endif %}
{% if api_tried %}<span class="note">{{ api_tried }} already tried.</span>{% endif %}
<span class="note">Springer Nature isn't included: its subscription API gives text without page numbers (which the quote check needs) and costs extra.</span></div>
</div>
{% if zstatus %}<div class="card" id="zsync"><h2>Your Zotero library and the database</h2>
{% if zstatus.error %}<p class="note">Couldn't read Zotero's database just now ({{ zstatus.error }}). Try again in a moment.</p>
{% else %}{% set c = zstatus.counts %}
<p style="margin:4px 0 8px">{% if zstatus.complete %}<span class="b ok">up to date</span> All {{ zstatus.total }} papers in Zotero are in the database.
{% else %}<b>{{ c.in_database }} of {{ zstatus.total }}</b> papers in Zotero are in the database.{% endif %}</p>
<div style="display:flex;height:10px;border-radius:5px;overflow:hidden;background:var(--line);margin-bottom:8px">
{% for k, col in [('in_database','var(--ok, #3fb950)'),('ready','var(--accent)'),('pdf_waiting','#d29922'),('no_pdf','var(--muted)')] %}
{% if c[k] %}<div title="{{ c[k] }} {{ zstates[k] }}" style="width:{{ 100 * c[k] / zstatus.total }}%;background:{{ col }}"></div>{% endif %}{% endfor %}</div>
<p class="note" style="margin:0 0 8px">{{ c.in_database }} in the database · {{ c.ready }} copied in, ready to add ·
{{ c.pdf_waiting }} with a PDF in Zotero not copied in yet · {{ c.no_pdf }} with no PDF in Zotero yet (run <b>Find Full Text</b> on them in Zotero)</p>
<div class="actions" style="margin:0 0 6px">
{% if c.ready or c.pdf_waiting %}<button onclick="runJob('zotero_sync', [])" title="Copies in the Zotero PDFs that aren't in the database yet and adds them (papers not on the list are added as new papers). Zotero itself isn't changed.">Add the {{ c.ready + c.pdf_waiting }} from Zotero to the database</button>
{% else %}<button class="ghost" onclick="runJob('zotero_sync', [])" title="Reads Zotero again and adds anything new">Check Zotero again</button>{% endif %}
<a class="mini" href="{{ url_for('byhand_view') }}#zsync">Refresh</a></div>
{% if not zstatus.complete %}<details><summary class="note">The {{ zstatus.total - c.in_database }} not in the database yet</summary>
<table>{% for it in zstatus['items'] if it.state != 'in_database' %}<tr><td>{{ it.title }}<div class="note">{{ it.year or '' }}{% if it.doi %} · {{ it.doi }}{% endif %}</div></td>
<td>{% if it.state == 'ready' %}<span class="b info">ready to add</span>{% elif it.state == 'pdf_waiting' %}<span class="b warn">PDF in Zotero</span>{% else %}<span class="b mute">no PDF in Zotero</span>{% endif %}</td></tr>{% endfor %}</table></details>{% endif %}
{% endif %}</div>{% endif %}
<div class="card" id="zoterocard"><h2>Get them through Zotero</h2>
<p class="note" style="margin:4px 0 8px">Zotero (free, <a href="https://www.zotero.org/download/" target="_blank">zotero.org</a>) can fetch
a whole batch of PDFs through your university's access. Copy a batch of DOIs here, add them to Zotero, let it find the PDFs,
and they're matched to their papers here.</p>
<div class="actions" style="margin:0 0 6px">
<select id="zn" style="padding:6px 8px;border:1px solid var(--line);border-radius:8px;background:var(--bg);color:var(--ink);font:inherit">
<option value="25">25</option><option value="50" selected>50</option><option value="100">100</option></select>
<button onclick="copyDois()" title="Copies the DOIs of the next papers in the list (top first, skipping ones copied before)">Copy the next DOIs for Zotero</button>
<span class="note" id="zmsg">{{ n_zotero_unsent }} with a DOI not copied yet</span></div>
<textarea id="zdois" readonly rows="4" style="display:none;width:100%;font:12px ui-monospace,monospace;border:1px solid var(--line);border-radius:8px;background:var(--bg);color:var(--ink);padding:6px"></textarea>
<ol class="flow note" style="margin:4px 0 8px">
<li><b>Once:</b> install Zotero and open it; tick the box below.</li>
<li>Be on the university network or VPN: that's how publishers know you have access.</li>
<li>Copy the next DOIs (button above). In Zotero, click the magic-wand button (<i>Add Item by Identifier</i>), paste, and press Enter.</li>
<li>Select the new items, right-click, <b>Find Full Text</b> (<i>Find Available PDF</i> in older Zotero).</li>
<li>Back here: <button class="linkbtn" onclick="checkZotero()">Check Zotero now</button>. Zotero is also checked whenever the inbox is.</li></ol>
<p class="note" style="margin:0 0 8px">Keep it to about <b>50–100 papers a day</b>: publishers watch for bulk downloading through a
university login and can block it, for you or the whole university.</p>
<label class="note"><input type="checkbox" id="zwatch" {{ 'checked' if zotero_on }} onchange="setZotero(this)"> Check my Zotero library for these papers.
Read only: a copy of Zotero's database is read to find each PDF's DOI and title, matching PDFs are copied in, and nothing of Zotero's is changed.</label>
</div>
<div class="card" style="overflow-x:auto">{% if n_pub_unopened or rows|selectattr('pub_ok')|list %}<div class="actions" style="margin:0 0 8px">
<select id="pubn" style="padding:6px 8px;border:1px solid var(--line);border-radius:8px;background:var(--bg);color:var(--ink);font:inherit">
<option value="5">5</option><option value="10" selected>10</option><option value="20">20</option></select>
<button onclick="openPublisher()" title="Opens the publisher page of the next papers in this list (top first: {{ 'the highest priority' if order == 'priority' else 'the most cited by your papers' }}) that have no free copy, skipping ones opened before. {{ 'Through your library proxy.' if has_proxy else 'On the university network or VPN the page usually offers the PDF.' }}">Open the next publisher pages</button>
<span class="note" id="pubmsg">{{ n_pub_unopened }} without a free copy not opened yet{% if not has_proxy %} · be on the university network or VPN{% endif %}; save each PDF to Downloads</span></div>{% endif %}
<table><tr><th>Priority</th><th>Paper</th><th>Cited by</th><th>Get it</th><th>Status</th></tr>
{% for r in rows %}<tr data-pile="{{ r.id }}"{% if r.status == 'download_failed' and r.urls %} data-free="1"{% if r.id in imp_rank %} data-imp="{{ imp_rank[r.id] }}"{% endif %}{% endif %}{% if r.opened_at %} data-opened="1"{% endif %}{% if r.doi %} data-doi="{{ r.doi }}"{% endif %}{% if r.zotero_at %} data-zsent="1"{% endif %}{% if r.pub_ok %} data-pub="1"{% endif %}{% if r.publisher_opened_at %} data-pubopened="1"{% endif %}>
<td class="prio" title="{% for w, p in r.why %}{{ w }}: {{ '%+g'|format(p) }}&#10;{% endfor %}"><b>{{ '%g'|format(r.priority) }}</b></td>
<td>{% if r.doi or r.source == 'web search' %}<b>{{ r.title }}</b>{% else %}{{ r.title }}{% endif %}
<div class="note">{% if r.authors_list %}{{ r.authors_list[:3]|join(', ') }}{% if r.authors_list|length > 3 %} et al.{% endif %} · {% endif %}{{ r.year or '' }}{% if r.venue %} · {{ r.venue }}{% endif %}
{% if r.doi %} · {{ r.doi }}{% endif %} · <button class="linkbtn" onclick='copyText(this, {{ r.title|tojson }})'>copy title</button></div>
{% if r.why %}<div class="why">{% for w, p in r.why if p > 0 or w == 'wire-fed laser / electron beam' %}<span class="b {{ 'info' if w in sensors or ' + ' in w else 'mute' }}">{{ w }}</span> {% endfor %}</div>{% endif %}</td>
<td class="note" style="white-space:nowrap">{% if r.cited %}{{ r.cited|length }} paper{{ '' if r.cited|length==1 else 's' }}{% elif r.query %}web search{% endif %}</td>
<td style="white-space:nowrap">{% for label, u in r.hand_links|reverse %}<a href="{{ u }}" target="_blank">{{ label }}</a><br>{% endfor %}
{% if r.doi %}<a href="https://doi.org/{{ r.doi }}" target="_blank">Publisher</a><br>{% endif %}
{% for u in r.urls[:2] %}<a href="{{ u }}" target="_blank" title="{{ u }}">free copy {{ loop.index }}</a><br>{% endfor %}
<button class="linkbtn" onclick="pickUpload({{ r.id }})">Upload…</button></td>
<td class="st">{% if r.status == 'download_failed' and r.urls and r.opened_at %}<span class="b info">opened in your browser</span><div class="note">{{ r.opened_at[:10] }}; save the PDF to Downloads</div>
{% elif r.publisher_opened_at %}<span class="b info">publisher page opened</span><div class="note">{{ r.publisher_opened_at[:10] }}; save the PDF to Downloads</div>
{% elif r.zotero_at and zstate.get((r.doi or '')|lower) == 'no_pdf' %}<span class="b warn">Zotero found no PDF</span><div class="note">sent {{ r.zotero_at[:10] }}; it's in Zotero without a PDF: try the library proxy or Publisher link, or request it</div>
{% elif r.zotero_at and zstate.get((r.doi or '')|lower) == 'pdf_waiting' %}<span class="b info">PDF in Zotero</span><div class="note">Check Zotero to copy it in</div>
{% elif r.zotero_at %}<span class="b info">sent to Zotero</span><div class="note">{{ r.zotero_at[:10] }}; Find Full Text there, then Check Zotero</div>
{% elif r.status == 'download_failed' and r.urls %}<span class="b warn">site blocks scripts</span><div class="note">open "free copy", save it, drop it here</div>
{% elif r.status == 'download_failed' %}<span class="b warn">download failed</span>{% else %}<span class="b mute">no free copy</span>{% endif %}</td></tr>
{% else %}<tr><td colspan="4">{% if unchecked %}Nothing here yet: check the suggestions for free copies first (button above); the ones without one land here.{% else %}Nothing to get by hand.{% endif %}</td></tr>{% endfor %}
</table></div>
<script>
let DL_ON={{ 'true' if downloads_on else 'false' }}, Z_ON={{ 'true' if zotero_on else 'false' }}, batchOpened=false, lastCheck=0;
async function copyDois(){
  const n=+document.getElementById('zn').value;
  const rows=[...document.querySelectorAll('tr[data-doi]:not([data-zsent])')].slice(0,n);
  if(!rows.length){alert('Every DOI shown here has been copied for Zotero already.');return;}
  const text=rows.map(r=>r.dataset.doi).join('\n'), box=document.getElementById('zdois'), msg=document.getElementById('zmsg');
  box.value=text; box.style.display='block';
  let copied=true; try{await navigator.clipboard.writeText(text);}catch(_){copied=false; box.focus(); box.select();}
  const body=new URLSearchParams(); rows.forEach(r=>body.append('pile', r.dataset.pile));
  const j=await (await fetch('/byhand/zotero',{method:'POST',body})).json(); if(j.error){alert(j.error);return;}
  rows.forEach(tr=>{tr.dataset.zsent='1'; if(!tr.classList.contains('done')) tr.querySelector('td.st').innerHTML='<span class="b info">sent to Zotero</span><div class="note">Find Full Text there, then Check Zotero</div>';});
  const left=document.querySelectorAll('tr[data-doi]:not([data-zsent])').length;
  msg.textContent=rows.length+' DOIs '+(copied?'copied: paste them into Zotero':'selected below: press ⌘C, then paste them into Zotero')+'. '+left+' not copied yet';
}
async function testElsevier(btn){
  const m=document.getElementById('elsmsg'); m.textContent='asking Elsevier…';
  const j=await (await fetch('/publisher/elsevier')).json();
  m.innerHTML=j.ok?'<span class="b ok">full-text access</span>':'<span class="b warn">no access</span> '+j.message;
}
function checkZotero(){
  if(!Z_ON){alert('Tick "Check my Zotero library" first.');return;}
  runJob('inbox', []);
}
async function setZotero(box){
  const j=await (await fetch('/inbox/zotero',{method:'POST',body:new URLSearchParams({on:box.checked?'1':''})})).json();
  if(j.error){alert(j.error); box.checked=!box.checked; return;}
  Z_ON=j.on;
}
async function openPublisher(){
  const n=+document.getElementById('pubn').value;
  const rows=[...document.querySelectorAll('tr[data-pub]:not([data-pubopened])')].slice(0,n);
  if(!rows.length){alert('Every publisher page shown here has been opened already.');return;}
  const msg=document.getElementById('pubmsg'); msg.textContent='Opening '+rows.length+' publisher pages…';
  const body=new URLSearchParams(); rows.forEach(r=>body.append('pile', r.dataset.pile));
  const j=await (await fetch('/byhand/publisher',{method:'POST',body})).json(); if(j.error){alert(j.error);return;}
  j.opened.forEach(id=>{const tr=document.querySelector('tr[data-pile="'+id+'"]'); if(!tr) return; tr.dataset.pubopened='1';
    if(!tr.classList.contains('done')) tr.querySelector('td.st').innerHTML='<span class="b info">publisher page opened</span><div class="note">save the PDF to Downloads</div>';});
  const left=document.querySelectorAll('tr[data-pub]:not([data-pubopened])').length;
  msg.textContent=j.opened.length+' opened in your browser; '+left+' not opened yet; save each PDF to Downloads';
  batchOpened=true; lastCheck=Date.now();
}
async function openBatch(important){
  const n=+document.getElementById('batchn').value;
  let rows=[...document.querySelectorAll(important?'tr[data-imp]:not([data-opened])':'tr[data-free="1"]:not([data-opened])')];
  if(important) rows.sort((a,b)=>a.dataset.imp-b.dataset.imp);
  rows=rows.slice(0,n);
  if(!rows.length){alert(important?'Every free copy with priority {{ imp_min }} or more has been opened already.':'Every free copy shown here has been opened already.');return;}
  const msg=document.getElementById('batchmsg'); msg.textContent='Opening '+rows.length+' in your browser…';
  const body=new URLSearchParams(); rows.forEach(r=>body.append('pile', r.dataset.pile));
  const j=await (await fetch('/byhand/open',{method:'POST',body})).json(); if(j.error){alert(j.error);return;}
  j.opened.forEach(id=>{const tr=document.querySelector('tr[data-pile="'+id+'"]'); if(!tr) return; tr.dataset.opened='1';
    tr.querySelector('td.st').innerHTML='<span class="b info">opened in your browser</span><div class="note">save the PDF to Downloads</div>';});
  const left=document.querySelectorAll('tr[data-free="1"]:not([data-opened])').length;
  msg.textContent=j.opened.length+' opened in your browser; '+left+' not opened yet';
  const imp=document.getElementById('impmsg'); if(imp) imp.textContent=document.querySelectorAll('tr[data-imp]:not([data-opened])').length+' with priority {{ imp_min }}+ not opened yet ·';
  batchOpened=true; lastCheck=Date.now();
}
function checkDownloads(){
  if(!DL_ON && !confirm('Downloads checking is off, so this only checks the tool\'s own inbox folder. Check it anyway?')) return;
  lastCheck=Date.now(); runJob('inbox', []);
}
document.addEventListener('visibilitychange',()=>{
  if(document.visibilityState=='visible' && batchOpened && DL_ON && Date.now()-lastCheck>20000){lastCheck=Date.now(); runJob('inbox', []);}
});
async function setDownloads(box){
  const j=await (await fetch('/inbox/downloads',{method:'POST',body:new URLSearchParams({on:box.checked?'1':''})})).json();
  if(j.error){alert(j.error); box.checked=!box.checked; return;}
  DL_ON=j.on; document.getElementById('dlstate').textContent=DL_ON?'Downloads is checked for them automatically when you do.':'turn on the box below, or drop the PDFs in the box above.';
}
</script>
{% if mine or manual %}<div class="card"><h2>Your copies so far</h2>
<table>{% for r in mine %}<tr><td>{{ r.title }}</td><td class="note">{{ r.note }}</td>
<td>{% if r.status == 'added' and r.paper_slug %}<a class="b ok" href="{{ url_for('paper', slug=r.paper_slug) }}">in database</a>{% else %}<span class="b ok">ready to add</span>{% endif %}</td></tr>{% endfor %}
{% for m in manual %}<tr><td>{{ m.title }}</td><td class="note">not on the list, added as a new paper</td><td><a class="b ok" href="{{ url_for('paper', slug=m.slug) }}">in database</a></td></tr>{% endfor %}
</table></div>{% endif %}
</main></div>

{% elif tab == 'help' %}
<div class="wrap full"><main>
<p class="count">What every page, button and label means. Hover over any of them in the explorer to see the same
explanation as a tooltip.</p>
<div class="card"><h2>How the pieces fit together</h2>
<p class="note" style="margin:6px 0">The menu has two halves: what's in the database, and growing it.</p>
<ul class="flow note">
<li><b>Examples</b>: every defect example found in the papers, with the quotes that back it. <b>Defect × sensor</b>: the
same examples counted as a grid, which sensors found which defects (filter by material or timing). <b>Papers</b>: the
papers themselves, their references, and the citation graph.</li>
<li><b>Add papers</b> takes you through growing the database in five steps:
<ol class="flow" style="margin-top:4px">
<li><b>Find</b> papers you don't have yet, in your papers' reference lists or by web search;</li>
<li>get <b>free copies</b> (legal open-access PDFs) of them;</li>
<li>get the rest <b>by hand</b> through your library or Google Scholar, and drop the PDFs in;</li>
<li><b>add</b> them to the database;</li>
<li><b>extract</b> their defect details: the model drafts each example with quotes, every quote is checked against the paper,
and examples that fail a check are <b>flagged</b> rather than dropped.</li></ol></li>
</ul></div>
<div class="actions"><input type="text" id="glossq" placeholder="find a word, e.g. flagged" oninput="filterGloss(this.value)" autofocus
 style="padding:8px 10px;border:1px solid var(--line);border-radius:8px;background:var(--bg);color:var(--ink);font:inherit;min-width:260px">
<span class="note">{% for title, entries in sections %}<a href="#{{ title|lower|replace(' ', '-') }}">{{ title }}</a>{{ ' · ' if not loop.last }}{% endfor %}</span></div>
{% for title, entries in sections %}<div class="card gloss" id="{{ title|lower|replace(' ', '-') }}"><h2>{{ title }}</h2>
<table>{% for term, text, also in entries %}<tr><td>{{ term }}</td><td>{{ text }}</td></tr>{% endfor %}</table></div>{% endfor %}
<p class="note" id="glossnone" style="display:none">Nothing matches.</p>
</main></div>

{% elif tab == 'workflow' %}
<div class="wrap full"><main>
<p class="count">The database has <b>{{ stats.papers }}</b> papers and <b>{{ stats.examples }}</b> defect examples ({{ stats.verified }} verified).
To grow it, go through these steps from the top. Each shows what's waiting; a green step has nothing to do.</p>
<div class="steps">

<div class="card step"><div class="n">1</div><div>
<h2>Find new papers</h2>
<p>Look through the reference lists of your {{ stats.papers }} papers ({{ '{:,}'.format(stats.refs) }} references) for WAAM papers you don't have,
or search the web. What's found goes on a list of suggestions ({{ '{:,}'.format(st.on_pile) }} so far).</p>
<div class="actions"><button onclick="runJob('scan', [])">Check references for new papers</button>
<form method="get" action="{{ url_for('search_view') }}" style="display:flex;gap:6px;flex:1;min-width:260px">
<input type="text" name="q" placeholder="or search the web, e.g. WAAM porosity acoustic monitoring"
 style="flex:1;padding:7px 10px;border:1px solid var(--line);border-radius:8px;background:var(--bg);color:var(--ink);font:inherit">
<button class="ghost">Search the web</button></form></div></div></div>

<div class="card step {{ 'done' if not st.unchecked }}" id="step2"><div class="n">{{ '✓' if not st.unchecked else 2 }}</div><div>
<h2>Get free copies</h2>
{% if st.unchecked %}<p><span class="big">{{ st.unchecked|length }}</span> suggestion{{ '' if st.unchecked|length==1 else 's' }} not checked yet.
The tool looks for a legal free PDF of each and downloads it. You can look through the list first and dismiss any that aren't relevant.</p>
<div class="actions"><button onclick='runJob("pile_fetch", [], [], {{ st.unchecked|tojson }})'>Get free PDFs for all {{ st.unchecked|length }}</button>
<a class="btn ghost" href="{{ url_for('pile_view') }}">Look through the list first</a></div>
{% else %}<p>Every suggestion has been checked for a free copy. <a href="{{ url_for('pile_view', status='all') }}">See all suggestions</a></p>{% endif %}
</div></div>

<div class="card step {{ 'done' if not st.nofree }}" id="step3"><div class="n">{{ '✓' if not st.nofree else 3 }}</div><div>
<h2>Get the rest by hand</h2>
{% if st.nofree %}<p><span class="big">{{ st.nofree }}</span> paper{{ '' if st.nofree==1 else 's' }} have no free copy. Get them through your library or
Google Scholar (each has links), then drop the PDFs in. Optional: skip the ones you don't need.</p>
<div class="actions"><a class="btn" href="{{ url_for('byhand_view') }}">Open the list and drop box</a></div>
{% else %}<p>Nothing to get by hand.</p>{% endif %}
</div></div>

<div class="card step {{ 'done' if not st.ready }}" id="step4"><div class="n">{{ '✓' if not st.ready else 4 }}</div><div>
<h2>Add to the database</h2>
{% if st.ready %}<p><span class="big">{{ st.ready|length }}</span> paper{{ '' if st.ready|length==1 else 's' }} have a PDF and are ready.
Adding copies each PDF in, reads its text and reference list, and queues it for step 5.</p>
<div class="actions"><button onclick='runJob("pile_add", [], [], {{ st.ready|tojson }})'>Add all {{ st.ready|length }}</button>
<a class="btn ghost" href="{{ url_for('pile_view', status='downloaded') }}">Choose which</a></div>
{% else %}<p>Nothing waiting to be added.</p>{% endif %}
</div></div>

<div class="card step {{ 'done' if not st.to_extract and not st.open_batches }}" id="step5"><div class="n">{{ '✓' if not st.to_extract and not st.open_batches else 5 }}</div><div>
<h2>Extract defect details</h2>
{% if st.to_extract %}<p><span class="big">{{ st.to_extract|length }}</span> paper{{ '' if st.to_extract|length==1 else 's' }} need their defect details extracted.
The model drafts each paper's defect examples with quotes, and every quote is checked against the paper before it's added.</p>
<p style="margin:10px 0 4px"><b>1. Quick check</b> <span class="note">A cheap model reads each paper first and says whether it has defect
examples worth a full extraction, so reviews, simulations, non-arc processes and defect-free studies don't cost an Opus call.
Tested on 109 papers Opus had already done: it passed on all 69 that had examples and skipped 29 of the 40 that had none.</span></p>
{% if st.not_triaged %}<div class="actions"><button onclick='runJob("triage", {{ st.not_triaged|tojson }})'>Quick-check the {{ st.not_triaged|length }} not checked yet</button>
<select id="tribackend" title="Which model does the quick check" style="padding:6px 8px;border:1px solid var(--line);border-radius:8px;background:var(--bg);color:var(--ink);font:inherit">
<option value="claude">Claude Haiku 5.5 (about 0.2¢ a paper)</option><option value="lmstudio">Local LLM (free, slower)</option></select></div>
{% else %}<p class="note">All {{ st.to_extract|length }} checked: {{ st.worth|length }} worth extracting, {{ st.skipped|length }} skipped.</p>{% endif %}
<p style="margin:12px 0 4px"><b>2. Full extraction</b> <span class="note">of the papers the check passed ("yes" or "unsure").</span></p>
<div class="actions">{% if st.worth %}<button onclick='runJob("extract", {{ st.worth|tojson }})'>Extract the {{ st.worth|length }} worth extracting</button>{% endif %}
<button class="{{ 'ghost' if st.worth or st.not_triaged else '' }}" onclick='runJob("extract", {{ st.to_extract|tojson }})' title="Extract every paper, checked or not">Extract all {{ st.to_extract|length }}{% if st.worth or st.skipped %} (ignore the check){% endif %}</button>
<select id="backend" title="Which model extracts the defect details" style="padding:6px 8px;border:1px solid var(--line);border-radius:8px;background:var(--bg);color:var(--ink);font:inherit">
<option value="claude">Claude API (Opus 5.5), several at once</option>
<option value="claude-batch">Claude Batch API (half price, results within ~1 h)</option>
<option value="lmstudio">Local LLM (LM Studio)</option></select>
<a class="btn ghost" href="{{ url_for('papers') }}">Choose which</a></div>
{% if st.local_limit %}<div class="card" style="margin:10px 0 0;padding:10px 12px"><span class="b warn">local model ran out of output</span>
<b>{{ st.local_limit|length }} paper{{ '' if st.local_limit|length==1 else 's' }}</b> the local model couldn't finish: its reply hit the output limit, which
usually means it got stuck repeating itself (a real extraction is far shorter). Local runs skip {{ 'it' if st.local_limit|length==1 else 'them' }} now.
<button onclick='extractWithClaude({{ st.local_limit|map(attribute="slug")|list|tojson }})'>Extract {{ 'it' if st.local_limit|length==1 else 'them' }} with Claude (Opus)</button>
<details><summary class="note">Which</summary><ul class="note">{% for r in st.local_limit %}<li><a href="{{ url_for('paper', slug=r.slug) }}">{{ r.title }}</a></li>{% endfor %}</ul></details></div>{% endif %}
{% if st.ranking %}<details style="margin-top:8px"><summary class="note">Papers go in priority order, highest first (the same scoring as the By hand list):
cited by your papers, vision / arc current and voltage / microphone sensing, defects, monitoring, reviews last, and well-represented institutions. See the order</summary>
<table style="margin-top:6px">{% for r in st.ranking[:40] %}<tr><td class="num" style="text-align:right;font-variant-numeric:tabular-nums;white-space:nowrap"><b>{{ '%g'|format(r.priority) }}</b></td>
<td><a href="{{ url_for('paper', slug=r.slug) }}">{{ r.title }}</a><div class="why">{% for w, p in r.why if p > 0 %}<span class="b {{ 'info' if w.split(' + ')[0] in ['vision', 'arc current and voltage', 'microphone / acoustic'] else 'mute' }}">{{ w }}</span> {% endfor %}{% if r.slug in st.worth %}{% elif r.slug in st.not_triaged %}<span class="b mute">not quick-checked yet</span>{% else %}<span class="b warn">skipped by the quick check</span>{% endif %}</div></td></tr>{% endfor %}</table>
{% if st.ranking|length > 40 %}<p class="note">and {{ st.ranking|length - 40 }} more.</p>{% endif %}</details>{% endif %}
{% if st.skipped %}<details style="margin-top:8px"><summary class="note">{{ st.skipped|length }} paper{{ '' if st.skipped|length==1 else 's' }} skipped by the quick check (no defect examples expected): see why, or extract any of them anyway</summary>
<table>{% for s in st.skipped %}<tr><td><a href="{{ url_for('paper', slug=s.slug) }}">{{ s.title }}</a><div class="note">{{ s.note.reason or '' }}</div></td>
<td><button class="linkbtn" onclick='runJob("extract", {{ [s.slug]|tojson }})'>extract anyway</button></td></tr>{% endfor %}</table></details>{% endif %}
{% else %}<p>Every paper has been extracted.</p>{% endif %}
{% for b in st.open_batches %}<div class="note card batch" data-batch="{{ b.id }}" style="margin:10px 0 0;display:flex;flex-wrap:wrap;gap:10px;align-items:center">
<span class="b info">batch</span> {{ b.papers|length }} paper{{ '' if b.papers|length==1 else 's' }} sent at {{ b.submitted[11:16] }} on {{ b.submitted[:10] }}
<span class="bstate">checking progress…</span><button onclick="runJob('batch_collect', [])">Collect batch results</button></div>{% endfor %}
{% if st.unreadable %}<p class="note" style="margin-top:8px"><span class="b bad">no readable text</span> {{ st.unreadable|length }} paper{{ '' if st.unreadable|length==1 else 's' }}
are scans; <button class="linkbtn" onclick='runJob("ocr", {{ st.unreadable|tojson }})'>read {{ 'it' if st.unreadable|length==1 else 'them' }} with OCR</button> first.</p>{% endif %}
</div></div>

<div class="card step done"><div class="n">→</div><div>
<h2>See the results</h2>
<p>New defect examples appear in <a href="{{ url_for('examples') }}">Examples</a> and <a href="{{ url_for('matrix_view') }}">Defect × sensor</a>.
Flagged ones need a human look (open one and see "Why flagged").</p></div></div>
</div>
</main></div>

{% elif tab == 'jobs' %}
<div class="wrap full"><main>
<p class="count">Everything the explorer does in the background: finding references, downloading PDFs, adding and extracting
papers. Jobs of different kinds run at the same time; two of the same kind (two extractions, say) take turns, and the
second shows as "queued". Logs are kept in <code>data/jobs/</code>.</p>
<div class="card"><h2>Running now</h2><div id="activejobs"><p class="note">Nothing running.</p></div></div>
<div class="card"><h2>Finished</h2>
<table><tr><th>Started</th><th>Job</th><th>Status</th><th>Took</th><th>How it ended</th></tr>
{% for j in history if j.status not in ('queued', 'running') %}<tr>
<td class="note" style="white-space:nowrap">{{ j.started|fmt_time }}</td>
<td><b>{{ j.label }}</b>{% if j.n %} <span class="note">· {{ j.n }} item{{ '' if j.n==1 else 's' }}</span>{% endif %}</td>
<td><span class="b {{ {'done':'ok','error':'bad','interrupted':'bad','stopped':'warn'}.get(j.status,'mute') }}">{{ j.status }}</span></td>
<td class="note" style="white-space:nowrap">{% if j.finished %}{{ (j.finished - j.started)|fmt_dur }}{% endif %}</td>
<td><span class="note">{{ (j.log or [''])[-1][:160] }}</span>
<details data-job="{{ j.id }}" ontoggle="loadLog(this)"><summary>Full log ({{ j.log|length }} lines)</summary><pre class="joblog">loading…</pre></details></td></tr>
{% else %}<tr><td colspan="5" class="note">No finished jobs yet.</td></tr>{% endfor %}
</table></div>
</main></div>

{% elif tab == 'crosscheck' %}
{% set xcls = {'confirmed': 'ok', 'confirmed_unquoted': 'warn', 'partly': 'warn', 'wrong': 'bad', 'not_found': 'bad', 'no_answer': 'mute'} %}
<div class="wrap full"><main>
<div class="card"><h2>Second opinion</h2>
<p class="note" style="max-width:900px">A second model checks what the first one extracted, in one of two ways.
<b>Check</b>: it reads the paper together with the first answer, and for every fact finds the place in the paper itself:
confirmed, partly right, wrong or not found, with its own quote (checked against the paper, like any other). It also says
which examples the paper only mentions rather than observed, and lists defects the first answer missed.
<b>Blind</b>: it extracts the paper again without seeing the first answer, and a script lines the two up (examples by
defect type, detections by sensor, other facts by wording and quotes). A judge model can then read the paper for just the
points where they disagree, without being told which answer is which. Nothing here changes the drafts or the examples.</p></div>

<div class="card" id="xclaunch"><h2>Run a second opinion</h2>
<div class="xcform">
<label>Papers<select id="xcwhich" onchange="xcPapers()">
{% if one %}<option value="one" selected>This paper: {{ one.title[:70] }}</option>{% endif %}
<option value="picked" id="xcpickedopt" hidden>Papers ticked on the Papers page</option>
<option value="by" {{ '' if one else 'selected' }}>Papers extracted by…</option></select></label>
<label id="xcbywrap">Extracted by<select id="xcby" onchange="xcPapers()">
{% for e in extractors %}<option value="{{ e.extractor }}">{{ e.extractor }} ({{ e.n }})</option>{% endfor %}</select></label>
<label id="xcnwrap">How many<input id="xcn" type="number" min="1" max="2000" value="10" onchange="xcPapers()"></label>
<label>Way<select id="xcmode" onchange="xcModeChanged()">
<option value="check">Check: it sees the first answer</option>
<option value="blind">Blind: extract again, then compare</option></select></label>
<label>Second model<select id="xcmodel" onchange="xcPapers()"><option value="">loading…</option></select></label>
<label id="xcjudgewrap" style="display:none">Judge for disagreements<select id="xcjudge"><option value="">None: compare with the script only</option></select></label>
<label title="LM Studio answers several requests at once (its &quot;parallel&quot; setting, 4 by default); the Claude API does too">Papers at once<select id="xcpar">
{% for n in range(1, xc_max_parallel + 1) %}<option value="{{ n }}" {{ 'selected' if n == 4 }}>{{ n }}</option>{% endfor %}</select></label>
<label title="LM Studio shares one context among the papers it reads at once, so a bigger context lets more run together (and fits longer papers). It takes more memory: Qwen 4 needs about 37.6 GiB at 65,536 and 39.8 GiB at 131,072.">Local context<select id="xcctx">
{% for c in xc_contexts %}<option value="{{ c }}" {{ 'selected' if c == 131072 }}>{{ '{:,}'.format(c) }} tokens</option>{% endfor %}</select></label>
<button onclick="xcStart()">Start</button></div>
<div class="note" id="xcinfo" style="margin-top:8px"></div></div>

<div class="card"><h2>Results</h2>
<p class="note">{% if totals.check_papers %}<b>Check</b> on {{ totals.check_papers }} paper{{ '' if totals.check_papers==1 else 's' }}: of {{ totals.facts }} facts,
{{ totals.confirmed }} confirmed ({{ (100 * totals.confirmed / totals.facts)|round|int if totals.facts else 0 }}%), {{ totals.partly }} partly right,
{{ totals.wrong }} wrong, {{ totals.not_found }} not found{% if totals.confirmed_unquoted %}, {{ totals.confirmed_unquoted }} confirmed without a quote that's in the paper{% endif %};
{{ totals.not_observed }} example{{ '' if totals.not_observed==1 else 's' }} not really observed, {{ totals.missed }} missed defect{{ '' if totals.missed==1 else 's' }} found.{% endif %}
{% if totals.blind_papers %} <b>Blind</b> on {{ totals.blind_papers }} paper{{ '' if totals.blind_papers==1 else 's' }}: {{ totals.agreement }}% agreement on average.{% endif %}
{% if not all_rows %}None yet.{% endif %}</p>
{% if all_rows %}<div class="tabs"><a href="{{ url_for('crosscheck_view') }}" class="{{ 'on' if not mode }}">All {{ all_rows|length }}</a>
{% for k, v in modes.items() %}<a href="{{ url_for('crosscheck_view', mode=k) }}" class="{{ 'on' if mode==k }}">{{ 'Check' if k=='check' else 'Blind' }} ({{ all_rows|selectattr('mode', 'equalto', k)|list|length }})</a>{% endfor %}</div>
<table><tr><th>Paper</th><th>Way</th><th>Second model</th><th>Result</th><th>Date</th></tr>
{% for r in rows %}{% set c = r.counts %}<tr><td><a href="{{ url_for('crosscheck_paper', slug=r.slug) }}">{{ r.title }}</a>
{% if r.stale %} <span class="b mute" title="The paper was extracted again after this second opinion">out of date</span>{% endif %}</td>
<td><span class="b {{ 'info' if r.mode=='check' else 'mute' }}">{{ 'check' if r.mode=='check' else 'blind' }}</span></td>
<td class="note">{{ r.model }}{% if r.judge %}<br>judge: {{ r.judge }}{% endif %}</td>
<td>{% if r.mode == 'check' %}{% if c.facts %}{% for k in ('confirmed', 'confirmed_unquoted', 'partly', 'wrong', 'not_found', 'no_answer') %}{% if c[k] %}<span class="b {{ xcls[k] }}">{{ c[k] }} {{ labels[k] }}</span> {% endif %}{% endfor %}{% else %}<span class="note">no examples to check</span>{% endif %}
{% if c.not_observed %}<span class="b bad">{{ c.not_observed }} not observed</span> {% endif %}{% if c.missed %}<span class="b warn">{{ c.missed }} missed</span>{% endif %}
{% else %}<b>{{ (c.agreement * 100)|round|int }}%</b> agree · <span class="note">{{ c.agreed }} both, {{ c.differ }} told differently, {{ c.only_a }} only first, {{ c.only_b }} only second</span>
{% if c.judge %}<div class="note">judge: only-first {{ c.judge.a_confirmed }} confirmed / {{ c.judge.a_rejected }} rejected; only-second {{ c.judge.b_confirmed }} confirmed / {{ c.judge.b_rejected }} rejected</div>{% endif %}{% endif %}</td>
<td class="note">{{ r.run_on }}</td></tr>{% endfor %}</table>{% endif %}</div>
</main></div>
<script>
let xcModels=null;
const XC_ONE={{ (one.slug if one else '')|tojson }}, XC_ONE_BY={{ (one.extractor if one else '')|tojson }};
function xcPicked(){try{return JSON.parse(sessionStorage.getItem('xcSlugs')||'[]');}catch(_){return [];}}
let xcSlugs=[];
async function xcLoadModels(){
  const j=await (await fetch('/crosscheck/models')).json(); xcModels=j;
  const opts=[];
  (j.local||[]).forEach(m=>opts.push('<option value="'+m.id+'">'+m.id+(m.gb?' ('+m.gb+' GB)':'')+(m.loaded?', loaded now':'')+' · local</option>'));
  (j.claude||[]).forEach(m=>opts.push('<option value="'+m.id+'">'+m.name+' · Claude API</option>'));
  document.getElementById('xcmodel').innerHTML=opts.join('');
  document.getElementById('xcjudge').innerHTML='<option value="">None: compare with the script only</option>'+opts.join('');
  if(!j.reachable) document.getElementById('xcinfo').innerHTML='<span class="b warn">LM Studio isn\'t answering</span> Start its server to use a local model; the Claude models still work.';
  xcPapers();
}
function xcFirst(){ // the model that wrote the first answers
  const w=document.getElementById('xcwhich').value;
  return (w=='one'?XC_ONE_BY:w=='by'?document.getElementById('xcby').value:'').split(' via ')[0];
}
function xcDefaultModel(){
  const sel=document.getElementById('xcmodel'), first=xcFirst();
  if(sel.dataset.touched) return;
  const loc=(xcModels&&xcModels.local)||[];
  const pick=loc.find(m=>m.loaded&&m.id!=first)||loc.find(m=>m.id!=first&&m.gb&&m.gb<29);
  if(pick) sel.value=pick.id;
}
async function xcPapers(){
  const w=document.getElementById('xcwhich').value, info=document.getElementById('xcinfo');
  document.getElementById('xcbywrap').style.display=w=='by'?'':'none';
  document.getElementById('xcnwrap').style.display=w=='by'?'':'none';
  xcDefaultModel();
  if(w=='one') xcSlugs=[XC_ONE];
  else if(w=='picked') xcSlugs=xcPicked();
  else{
    const q=new URLSearchParams({by:document.getElementById('xcby').value, mode:document.getElementById('xcmode').value, n:document.getElementById('xcn').value});
    const j=await (await fetch('/crosscheck/pick?'+q)).json(); xcSlugs=j.slugs;
    info.dataset.left=j.left;
  }
  xcSay();
}
function xcSay(){
  const info=document.getElementById('xcinfo'), w=document.getElementById('xcwhich').value, m=document.getElementById('xcmodel').value, first=xcFirst();
  const loc=(xcModels&&xcModels.local)||[], mm=loc.find(x=>x.id==m), loaded=loc.filter(x=>x.loaded).map(x=>x.id);
  let t=xcSlugs.length+' paper'+(xcSlugs.length==1?'':'s')+' chosen'+(w=='by'?' (of '+(info.dataset.left||0)+' not yet given this kind of second opinion)':'')+'.';
  if(first&&m==first) t+=' <span class="b bad">same model</span> These were extracted by '+first+'; choose a different model.';
  if(mm&&!mm.loaded) t+=' LM Studio will unload '+(loaded.join(', ')||'nothing')+' and load '+m+(mm.gb?' ('+mm.gb+' GB)':'')+', then put the old model back at the end.';
  if(mm&&!mm.loaded&&mm.gb>=29) t+=' <span class="b warn">large</span> A 29.5 GB model once ran this Mac out of memory; only one model is kept loaded, but watch the memory.';
  info.innerHTML=t;
}
function xcModeChanged(){document.getElementById('xcjudgewrap').style.display=document.getElementById('xcmode').value=='blind'?'':'none'; xcPapers();}
document.getElementById('xcmodel').addEventListener('change',e=>{e.target.dataset.touched='1'; xcSay();});
async function xcStart(){
  const mode=document.getElementById('xcmode').value, model=document.getElementById('xcmodel').value,
        judge=mode=='blind'?document.getElementById('xcjudge').value:'';
  if(!xcSlugs.length){alert('No papers chosen.');return;}
  if(!model){alert('Choose the second model.');return;}
  if(judge&&judge==model){alert('The judge should be a different model from the second reader.');return;}
  const q=new URLSearchParams({mode, model, judge}); xcSlugs.forEach(s=>q.append('slug',s));
  const parallel=document.getElementById('xcpar').value;
  const e=await (await fetch('/crosscheck/estimate',{method:'POST',body:q})).json();
  const claude=model.startsWith('claude-')||judge.startsWith('claude-');
  const per=mode=='blind'?'a full extraction':'a read of the paper';
  if(!confirm('Second opinion on '+e.papers+' paper'+(e.papers==1?'':'s')+' by '+model+(judge?', judged by '+judge:'')+'.\n'+
     (mode=='check'?'It checks every fact of the first answer against the paper.':'It extracts each paper again without seeing the first answer; a script then compares the two.')+
     (xcSlugs.length>1&&parallel>1?'\n'+Math.min(parallel,xcSlugs.length)+' papers at a time.':'')+
     '\nEach paper is '+per+' (~'+Math.round(e.tokens/Math.max(1,e.papers)).toLocaleString()+' tokens)'+(claude?'; estimated cost about $'+e.cost.toFixed(2):'; free, but a local model can take several minutes a paper')+'.'+
     '\n\nNothing changes the drafts or the examples.')) return;
  const body=new URLSearchParams({action:'crosscheck', mode, model, judge, parallel, context:document.getElementById('xcctx').value}); xcSlugs.forEach(s=>body.append('slug',s));
  const j=await (await fetch('{{ url_for("start_job") }}',{method:'POST',body})).json(); if(j.error){alert(j.error);return;}
  seenRunning.add(j.id); poll();
}
if(xcPicked().length && !XC_ONE){const o=document.getElementById('xcpickedopt'); o.hidden=false; o.textContent='Papers ticked on the Papers page ('+xcPicked().length+')';
  if(new URLSearchParams(location.search).get('picked')) document.getElementById('xcwhich').value='picked';}
xcLoadModels();
</script>

{% elif tab == 'clips' %}
<div class="wrap full"><main class="cl">
<p class="count">A dumping ground for links you know matter to the project but haven't time to write notes on. Paste a
link and save it; the tool reads the page's title once. <b>Auto tag</b> adds the defect, sensor, material and process
names the page mentions (free) and a few topic tags from Claude, with a line on why it might matter. Tags you add
yourself are kept. Links here stay out of every other page's counts.</p>
<div id="clroot"></div>
<script>const CL = {{ cl|tojson }};</script>
<script src="{{ static_url('clips.js') }}"></script>
</main></div>

{% elif tab == 'charts' %}
<div class="wrap full"><main class="cg">
<p class="count">Ways to show data, for the next version of this tool: each chart below draws the database's own numbers
({{ '{:,}'.format(cg.totals.examples) }} defect examples, {{ '{:,}'.format(cg.totals.detections) }} detection claims,
{{ '{:,}'.format(cg.totals.papers) }} papers), says the question it answers and what it would be good for here, and has a
table view. Hover over any mark for its numbers. Nothing on this page is saved.</p>
<div class="card"><h2>Which chart for which question</h2>
<p class="note" style="margin:2px 0 10px">The usual way to choose is by the question, not the look: the Financial Times'
<a href="https://www.tableau.com/solutions/gallery/visual-vocabulary" target="_blank" rel="noopener">Visual Vocabulary</a>
sorts chart types by what they show best, and the
<a href="https://data.europa.eu/apps/data-visualisation-guide/visual-vocabulary" target="_blank" rel="noopener">data.europa.eu guide</a>
does the same. The sections below follow those groups.</p>
<table class="cgguide"><tr><th>The question</th><th>Try</th></tr>
<tr><td><a href="#cg-rank">Which is biggest? How do they compare?</a></td><td>ranked bars, dot plots, dumbbells, diverging bars</td></tr>
<tr><td><a href="#cg-gaps">Where is the evidence, and where are the gaps?</a></td><td>evidence-and-gap map, UpSet plot</td></tr>
<tr><td><a href="#cg-dist">How are the values spread?</a></td><td>beeswarm with medians</td></tr>
<tr><td><a href="#cg-time">How has it changed over the years?</a></td><td>stream / stacked area, small multiples, bump chart</td></tr>
<tr><td><a href="#cg-part">What is it made of?</a></td><td>treemap, sunburst, waffle, segmented bar</td></tr>
<tr><td><a href="#cg-flow">Where does it lead? What causes what?</a></td><td>Sankey (two and three stages, from causes to defects to consequences), alluvial (parallel sets)</td></tr>
<tr><td><a href="#cg-net">What is connected to what?</a></td><td>force-directed web, adjacency matrix, arc diagram, chord, bundled edges</td></tr>
</table></div>
<div id="cgroot"></div>
<div class="card" id="cg-web"><h2>Found on the web</h2>
<ul class="note cgsources">
<li><b>Choosing by the question.</b> The FT's <a href="https://www.tableau.com/solutions/gallery/visual-vocabulary" target="_blank" rel="noopener">Visual Vocabulary</a> (deviation, correlation, ranking, distribution, change over time, magnitude, part-to-whole, spatial, flow) and the <a href="https://data.europa.eu/apps/data-visualisation-guide/choosing-charts-the-message" target="_blank" rel="noopener">data.europa.eu guide</a>, which lists Sankey, waterfall, chord and network under flow.</li>
<li><b>Evidence-and-gap maps.</b> Systematic reviews show a field as an intervention × outcome matrix with a bubble per cell, sized by the number of studies and coloured by a second property, and hover lists the studies (<a href="https://www.ncbi.nlm.nih.gov/pmc/articles/PMC11795909/" target="_blank" rel="noopener">review of evidence and gap maps</a>). Here: defect × sensor.</li>
<li><b>Networks: node-link or matrix?</b> Node-link webs are easy to read but clutter as they grow; adjacency matrices were the most reliable across tasks for larger, denser networks, though following paths is harder in them, and their ordering matters (<a href="https://arxiv.org/pdf/2208.04458" target="_blank" rel="noopener">comparison of bipartite, node-link and matrix views</a>; <a href="https://arxiv.org/pdf/1709.00293" target="_blank" rel="noopener">node-link vs matrix, revisited</a>). Edge bundling tidies webs by merging lines into shared paths.</li>
<li><b>UpSet instead of Venn.</b> Sets as rows, intersections as columns, sizes as bars; it scales to many more sets than a Venn diagram, which stays better for two or three (<a href="https://en.wikipedia.org/wiki/UpSet_plot" target="_blank" rel="noopener">UpSet plot</a>; <a href="https://pmc.ncbi.nlm.nih.gov/articles/PMC4720993" target="_blank" rel="noopener">the original paper</a>).</li>
<li><b>Parallel sets and alluvial diagrams</b> show how categorical records flow from one grouping to the next (<a href="https://www.tableau.com/research/publications/parallel-sets-interactive-exploration-and-visual-analysis-categorical-data" target="_blank" rel="noopener">Parallel Sets</a>; <a href="https://cran.r-project.org/web/packages/ggalluvial/vignettes/ggalluvial.html" target="_blank" rel="noopener">ggalluvial</a>, which also warns that simpler charts can show proportions better).</li>
<li><b>Beeswarms over box plots</b> when there are tens to a few hundred values: every point stays visible, so gaps and clusters a box plot would hide show up; a median mark keeps the summary (<a href="https://labs.ala.org.au/posts/2023-08-28_alternatives-to-box-plots" target="_blank" rel="noopener">alternatives to box plots</a>; <a href="https://flourish.studio/blog/what-is-a-beeswarm-plot/" target="_blank" rel="noopener">what is a beeswarm</a>).</li>
<li><b>Literature maps.</b> Connected Papers and Litmaps lay papers out by citations and by shared references, with node size for citations and colour for year (<a href="https://library.hkust.edu.hk/news-events/news/citation-mapping-tools-literature-discovery" target="_blank" rel="noopener">citation mapping tools</a>). This tool's Citation graph and Similar passages could grow into one.</li>
<li><b>Not built here yet:</b> a world map of the authors' institutions (the Authors tab has the countries), raincloud plots (half-violin, box and points together), and a similarity map of papers from the passage embeddings.</li>
</ul></div>
<script>const CG = {{ cg|tojson }};</script>
<script src="https://cdn.jsdelivr.net/npm/d3@7.9.0/dist/d3.min.js"></script>
<script src="https://cdn.jsdelivr.net/npm/d3-sankey@0.12.3/dist/d3-sankey.min.js"></script>
<script src="{{ static_url('charts.js') }}"></script>
</main></div>

{% elif tab == 'uikit' %}
<div class="wrap full"><main>
<p class="count">Building blocks for the next version of this tool: common interface elements, each one working, on
real numbers, names and documents from the database, with a line on what it would be good for here. Nothing on this
page is saved or changes the database. Preview them in light or dark, and with comfortable or compact spacing.</p>
<div id="uktools" class="uktools"></div>
<div id="uk" class="uk"></div>
<script>const UK = {{ uk|tojson }};</script>
<script src="{{ static_url('uikit.js') }}"></script>
</main></div>

{% elif tab == 'dragdrop' %}
<div class="wrap full"><main>
<p class="count">A playground for drag and drop: small examples of the different kinds, on real defect and sensor names
and papers from the database. Nothing here is saved or changes the database; <b>Reset</b> puts an example back as it
was, and reloading the page resets them all.</p>
<div class="card ddintro"><h2>Two ways a browser does it</h2>
<div class="ddways"><div><span class="b info">HTML5 drag and drop</span>
<p class="note">The browser's own: mark an element <code>draggable</code>, listen for <code>dragstart</code>,
<code>dragover</code> and <code>drop</code>. The only way to take files in from Finder, to drag things out to other apps, or
to accept text and links from other windows. But it doesn't work on touch screens, the image that follows the pointer
is a snapshot you can barely style, and Esc or a drop outside cancels it.</p></div>
<div><span class="b ok">Pointer events</span>
<p class="note">Do-it-yourself: <code>pointerdown</code>, <code>pointermove</code> and <code>pointerup</code>, moving the element
yourself. Full control over what moves and how (animation, snapping, lines, handles), and it works with a mouse,
trackpad, pen or finger. But it can't leave the page: no files, no other apps.</p></div></div></div>
<div class="ddgrid" id="ddgrid"></div>
<script>const DD = {{ dd|tojson }};</script>
<script src="{{ static_url('dragdrop.js') }}"></script>
</main></div>

{% elif tab == 'similar' %}
<div class="wrap full"><main>
<div class="card"><h2>Similar passages</h2>
<p class="note" style="max-width:900px">Every paper's text is split into passages of a few sentences, and each passage
is turned into a vector by a small local embedding model ({{ st.model }}, the one the Cause web uses; it runs on this Mac,
nothing is sent anywhere). Passages that say similar things get similar vectors, even in different words. Highlight a
sentence in a paper (open one from the list below), or type one here, to find the closest passages in other papers.
Nothing here changes the paper database.</p>
<p><b>{{ st.papers }}</b> of {{ st.with_text }} papers with text are embedded, <b>{{ '{:,}'.format(st.passages) }}</b> passages
({{ st.mb }} MB).{% if left %} {{ left }} still to do.{% endif %}</p>
<div class="xcform"><label>Papers to embed<input id="smn" type="number" min="1" max="{{ [left, 1]|max }}" value="{{ [left, 100]|min if left else 100 }}"></label>
<button onclick="smEmbed()" {{ 'disabled' if not left }}>Embed {{ 'them' if left else 'papers' }}</button>
<span class="note">Extracted papers go first. About 40 passages a second on the CPU, roughly 3 seconds a paper. Papers whose
text has changed since are embedded again.</span></div></div>

<div class="card"><h2>Search</h2>
<textarea id="smq" rows="3" style="width:100%;font:inherit;padding:8px;border:1px solid var(--line);border-radius:8px;background:var(--bg);color:var(--ink)"
 placeholder="A sentence or a few, e.g. Hydrogen from moisture on the aluminium wire caused porosity in the deposit"></textarea>
<div style="margin-top:6px;display:flex;gap:10px;align-items:center"><button onclick="smSearch(document.getElementById('smq').value)">Find similar passages</button>
<label class="note">Up to <select id="smper"><option>1</option><option>2</option><option selected>3</option><option>5</option></select> passages per paper</label></div>
<div id="smres" style="margin-top:12px"></div></div>

<div class="card"><h2>Embedded papers ({{ papers|length }})</h2>
<input id="smfilter" placeholder="Filter by title" oninput="smFilter(this.value)" style="width:100%;max-width:420px;padding:7px 8px;border:1px solid var(--line);border-radius:8px;background:var(--bg);color:var(--ink);font:inherit">
<div id="smlist" style="margin-top:10px;columns:2 420px;column-gap:28px">
{% for r in papers %}<div class="smp" style="break-inside:avoid;margin:0 0 4px"><a href="{{ url_for('similar_read', slug=r.slug) }}">{{ r.title }}</a> <span class="note">{{ r.year or '' }} · {{ r.chunks }} passages</span></div>{% endfor %}
{% if not papers %}<p class="note">None yet: embed some papers above.</p>{% endif %}</div></div>
</main></div>
<script>
async function smEmbed(){
  const n=document.getElementById('smn').value;
  const j=await (await fetch('{{ url_for("start_job") }}',{method:'POST',body:new URLSearchParams({action:'similar_embed',count:n})})).json();
  if(j.error){alert(j.error);return;} seenRunning.add(j.id); poll();
}
function smFilter(q){q=q.toLowerCase(); document.querySelectorAll('.smp').forEach(d=>d.style.display=d.textContent.toLowerCase().includes(q)?'':'none');}
</script>
<script>
const SM_STOP=new Set('the a an of in on at to and or for with by from as is are was were be been this that these those it its into than then also can may which such their there has have had not but both more most other only over very when where while after before during between under using used use based each'.split(' '));
function smEsc(s){return s.replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));}
function smMark(text, query){            // the query's content words, in bold, so you can see what lines up
  const words=new Set((query.toLowerCase().match(/[a-z][a-z0-9-]{3,}/g)||[]).filter(w=>!SM_STOP.has(w)).map(w=>w.slice(0,6)));
  return smEsc(text).replace(/[A-Za-z][A-Za-z0-9-]{3,}/g,w=>words.has(w.toLowerCase().slice(0,6))?'<b>'+w+'</b>':w);
}
async function smSearch(text, chunk){
  const res=document.getElementById('smres'), q=document.getElementById('smquery');
  if(!chunk&&(!text||text.trim().length<3)){res.innerHTML='<p class="note">Type or highlight a few words first.</p>';return;}
  const self=document.getElementById('smself');
  const body=new URLSearchParams({text:text||'', chunk:chunk||'', per_paper:document.getElementById('smper').value,
                                  exclude:(typeof SM_SLUG!=='undefined'&&!(self&&self.checked))?SM_SLUG:''});
  if(q) q.innerHTML='For: “'+smEsc(text.length>220?text.slice(0,220)+'…':text)+'”';
  res.innerHTML='<p class="note">Searching…</p>';
  const j=await (await fetch('{{ url_for("similar_search") }}',{method:'POST',body})).json();
  if(j.error){res.innerHTML='<p class="note"><span class="b bad">error</span> '+smEsc(j.error)+'</p>';return;}
  if(!j.results.length){res.innerHTML='<p class="note">Nothing yet: '+(j.passages?'no other embedded paper is close.':'no papers are embedded yet.')+'</p>';return;}
  res.innerHTML='<p class="note">Closest of '+j.passages.toLocaleString()+' passages. Similarity: 1 is the same meaning; above about 0.8 is usually the same idea.</p>'+
   j.results.map(r=>{
    const cls=r.score>=0.85?'ok':r.score>=0.78?'info':'mute';
    return '<div style="border-top:1px solid var(--line);padding:8px 0"><div><span class="b '+cls+'">'+r.score.toFixed(2)+'</span> '+
      '<a href="{{ url_for("similar_read", slug="__S__") }}#c'.replace('__S__',r.slug)+r.id+'">'+smEsc(r.title)+'</a> <span class="note">'+(r.year||'')+' · page '+r.page+'</span></div>'+
      '<div style="margin-top:4px;font-size:13px;line-height:1.5">'+smMark(r.text, text||'')+'</div></div>';
   }).join('');
}
</script>

{% elif tab == 'similarread' %}
<div class="wrap full"><main>
<div class="card"><h2>{{ p.title }}</h2>
<p class="note">{{ p.authors or '' }}{% if p.year %} · {{ p.year }}{% endif %} · <a href="{{ url_for('paper', slug=p.slug) }}">Paper page</a> · <a href="{{ url_for('similar_view') }}">All similar passages</a></p>
{% if not has_text %}<p><span class="b warn">no text</span> This paper has no text yet (no PDF, or not read yet).</p>
{% elif not embedded %}<p><span class="b warn">not embedded</span> Highlighting still finds similar passages in the embedded papers, but this paper's own passages can't be compared one by one until it's embedded. <button onclick="smEmbedThis()">Embed this paper</button></p>
{% elif stale %}<p><span class="b warn">text changed</span> The text has changed since it was embedded ({{ embedded.embedded_on }}). <button onclick="smEmbedThis()">Embed it again</button></p>
{% else %}<p class="note">Highlight any sentence to find passages like it in other papers, or press <b>≈</b> beside a passage to compare that whole passage. Embedded {{ embedded.embedded_on }}, {{ parts|length }} passages.</p>{% endif %}
</div>
{% if has_text %}<div style="display:grid;grid-template-columns:minmax(0,1fr) minmax(320px,420px);gap:18px;align-items:start" class="smgrid">
<div class="card" id="smtext" style="line-height:1.6">
{% set ns = namespace(page=None) %}{% for c in parts %}{% if c.page != ns.page %}{% set ns.page = c.page %}<div class="note" style="margin:14px 0 4px;font-weight:600">Page {{ c.page }}</div>{% endif %}
<p class="smc" id="c{{ ids.get(c.n, 'n' ~ c.n) }}" data-id="{{ ids.get(c.n, '') }}">{% if ids.get(c.n) %}<button class="smsim" title="Find passages like this one" onclick="smSearchChunk({{ ids[c.n] }}, this)">≈</button>{% endif %}{{ c.text }}</p>{% endfor %}
</div>
<aside id="smside" style="position:sticky;top:64px;max-height:calc(100vh - 80px);overflow:auto">
<div style="display:flex;justify-content:space-between;align-items:center;gap:8px"><b>Similar passages</b>
<label class="note"><input type="checkbox" id="smself"> include this paper</label></div>
<label class="note" style="text-transform:none;letter-spacing:0">Up to <select id="smper" style="width:auto"><option>1</option><option>2</option><option selected>3</option><option>5</option></select> per paper</label>
<div id="smquery" class="note" style="margin-top:8px"></div>
<div id="smres"><p class="note">Highlight a sentence in the text.</p></div></aside></div>
<button id="smfloat" style="position:absolute;display:none;z-index:20;box-shadow:0 2px 8px rgba(0,0,0,.25)">Find similar</button>{% endif %}
</main></div>
<style>
.smc{margin:0 0 10px;padding:4px 6px;border-radius:6px;position:relative}
.smc.hit{background:var(--accent-soft);outline:2px solid var(--accent)}
.smc.from{background:var(--warn-soft)}
.smsim{float:right;margin:0 0 4px 8px;padding:0 7px;font-size:13px;line-height:20px;background:transparent;color:var(--accent);opacity:.35}
.smc:hover .smsim{opacity:1}
@media (max-width:900px){.smgrid{grid-template-columns:1fr !important} #smside{position:static !important;max-height:none !important}}
</style>
<script>
const SM_SLUG={{ p.slug|tojson }};
async function smEmbedThis(){
  const j=await (await fetch('{{ url_for("start_job") }}',{method:'POST',body:new URLSearchParams({action:'similar_embed',slug:SM_SLUG})})).json();
  if(j.error){alert(j.error);return;} seenRunning.add(j.id); poll();
}
const smFloat=document.getElementById('smfloat'); let smSel='';
document.addEventListener('mouseup',e=>{
  if(e.target===smFloat) return;
  setTimeout(()=>{
    const sel=window.getSelection(), t=sel.toString().trim(), box=document.getElementById('smtext');
    if(!smFloat||!box||t.length<12||!sel.rangeCount||!box.contains(sel.anchorNode)){if(smFloat) smFloat.style.display='none'; return;}
    const r=sel.getRangeAt(0).getBoundingClientRect(); smSel=t;
    smFloat.style.left=(window.scrollX+r.left)+'px'; smFloat.style.top=(window.scrollY+r.bottom+6)+'px'; smFloat.style.display='';
  },0);
});
if(smFloat) smFloat.onclick=()=>{smFloat.style.display='none'; document.querySelectorAll('.smc.from').forEach(x=>x.classList.remove('from')); smSearch(smSel);};
function smSearchChunk(id, btn){
  document.querySelectorAll('.smc.from').forEach(x=>x.classList.remove('from'));
  const p=btn.closest('.smc'); p.classList.add('from');
  smSearch(p.textContent.replace(/^≈/,'').trim(), id);
}
(function(){ const h=location.hash; if(!h) return; const el=document.getElementById(h.slice(1)); if(el){el.classList.add('hit'); setTimeout(()=>el.scrollIntoView({block:'center'}),50);} })();
</script>
<script>
const SM_STOP=new Set('the a an of in on at to and or for with by from as is are was were be been this that these those it its into than then also can may which such their there has have had not but both more most other only over very when where while after before during between under using used use based each'.split(' '));
function smEsc(s){return s.replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));}
function smMark(text, query){            // the query's content words, in bold, so you can see what lines up
  const words=new Set((query.toLowerCase().match(/[a-z][a-z0-9-]{3,}/g)||[]).filter(w=>!SM_STOP.has(w)).map(w=>w.slice(0,6)));
  return smEsc(text).replace(/[A-Za-z][A-Za-z0-9-]{3,}/g,w=>words.has(w.toLowerCase().slice(0,6))?'<b>'+w+'</b>':w);
}
async function smSearch(text, chunk){
  const res=document.getElementById('smres'), q=document.getElementById('smquery');
  if(!chunk&&(!text||text.trim().length<3)){res.innerHTML='<p class="note">Type or highlight a few words first.</p>';return;}
  const self=document.getElementById('smself');
  const body=new URLSearchParams({text:text||'', chunk:chunk||'', per_paper:document.getElementById('smper').value,
                                  exclude:(typeof SM_SLUG!=='undefined'&&!(self&&self.checked))?SM_SLUG:''});
  if(q) q.innerHTML='For: “'+smEsc(text.length>220?text.slice(0,220)+'…':text)+'”';
  res.innerHTML='<p class="note">Searching…</p>';
  const j=await (await fetch('{{ url_for("similar_search") }}',{method:'POST',body})).json();
  if(j.error){res.innerHTML='<p class="note"><span class="b bad">error</span> '+smEsc(j.error)+'</p>';return;}
  if(!j.results.length){res.innerHTML='<p class="note">Nothing yet: '+(j.passages?'no other embedded paper is close.':'no papers are embedded yet.')+'</p>';return;}
  res.innerHTML='<p class="note">Closest of '+j.passages.toLocaleString()+' passages. Similarity: 1 is the same meaning; above about 0.8 is usually the same idea.</p>'+
   j.results.map(r=>{
    const cls=r.score>=0.85?'ok':r.score>=0.78?'info':'mute';
    return '<div style="border-top:1px solid var(--line);padding:8px 0"><div><span class="b '+cls+'">'+r.score.toFixed(2)+'</span> '+
      '<a href="{{ url_for("similar_read", slug="__S__") }}#c'.replace('__S__',r.slug)+r.id+'">'+smEsc(r.title)+'</a> <span class="note">'+(r.year||'')+' · page '+r.page+'</span></div>'+
      '<div style="margin-top:4px;font-size:13px;line-height:1.5">'+smMark(r.text, text||'')+'</div></div>';
   }).join('');
}
</script>
{% elif tab == 'crosscheckpaper' %}
{% set xcls = {'confirmed': 'ok', 'confirmed_unquoted': 'warn', 'partly': 'warn', 'wrong': 'bad', 'not_found': 'bad', 'no_answer': 'mute'} %}
{% macro xfact(item) -%}{% if item %}<div><span class="cat">{{ item.list }}</span> {{ item.claim }}</div>
{% for e in item.fact.evidence or [] %}<div class="note">“{{ e.quote }}” <span class="cat">p. {{ e.page }}</span></div>{% endfor %}{% endif %}{%- endmacro %}
{% macro xverdict(v) -%}{% if v %}<span class="b {{ xcls[v.status] }}">{{ labels[v.status] }}</span>
{% if v.reason %}<div class="note">{{ v.reason }}</div>{% endif %}{% if v.correction %}<div class="note"><b>The paper says:</b> {{ v.correction }}</div>{% endif %}
{% for e in v.evidence %}<div class="note">“{{ e.quote }}” <span class="cat">p. {{ e.page }}</span>{% if not e.found %} <span class="b bad">not in the paper</span>{% endif %}</div>{% endfor %}{% endif %}{%- endmacro %}
{% macro xjudged(js, k) -%}{% for j in js %}<td>{{ xverdict((j.facts or {}).get(k)) }}</td>{% else %}<td></td>{% endfor %}{%- endmacro %}
{% macro xsplit(on) -%}{% if on %}<div style="margin-top:4px"><span class="b warn" title="One judge confirmed this and another rejected it: worth reading the paper yourself">judges disagree</span></div>{% endif %}{%- endmacro %}
<div class="wrap full"><main>
<p class="count"><a href="{{ url_for('crosscheck_view') }}">← Second opinion</a> · <a href="{{ url_for('paper', slug=p.slug) }}">Paper page</a>
· <a href="{{ url_for('crosscheck_view', slug=p.slug) }}">Run another second opinion on it</a></p>
<div class="card"><h2>{{ p.title }}</h2><div class="sub">First answer: {{ (d.draft._meta or {}).extractor or 'unknown' }}{% if (d.draft._meta or {}).date %}, {{ d.draft._meta.date }}{% endif %}
· {{ d.draft.examples|length }} example{{ '' if d.draft.examples|length==1 else 's' }}, {{ d.facts|length }} fact{{ '' if d.facts|length==1 else 's' }}</div>
{% if not d.check and not d.blind %}<p class="note">No second opinion on this paper yet.</p>{% endif %}</div>

{% if d.check %}{% set ck = d.check %}<div class="card"><h2>Check by {{ ck.model }}</h2>
<div class="sub">{{ ck.date }}{% if ck.seconds %} · {{ (ck.seconds / 60)|round(1) }} min{% endif %}{% if ck.cost_usd %} · ${{ '%.3f'|format(ck.cost_usd) }}{% endif %}
{% if ck.draft_sig != d.sig %} · <span class="b mute">out of date: the paper was extracted again since</span>{% endif %}</div>
<p>{% for k in ('confirmed', 'confirmed_unquoted', 'partly', 'wrong', 'not_found', 'no_answer') %}{% if ck.counts[k] %}<span class="b {{ xcls[k] }}">{{ ck.counts[k] }} {{ labels[k] }}</span> {% endif %}{% endfor %}</p>
{% for ex in d.draft.examples %}{% set ek = 'ex' ~ loop.index %}{% set ev = ck.examples.get(ek) %}
<h3 style="margin:16px 0 6px">Example {{ loop.index }}: {{ ex.defect_type }} <span class="note">{{ ex.material or '' }}{% if ex.process %} · {{ ex.process }}{% endif %}</span>
{% if ev %}{% if ev.observed == 'no' %}<span class="b bad">not observed in this paper</span>{% elif ev.observed == 'unsure' %}<span class="b warn">observed? unsure</span>{% endif %}
{% if ev.labels == 'wrong' %}<span class="b bad">labels wrong</span>{% endif %}{% endif %}</h3>
{% if ev and ev.note %}<div class="note">{{ ev.note }}</div>{% endif %}
<table><tr><th style="width:50%">First answer</th><th>Second opinion</th></tr>
{% for k, item in d.facts.items() if item.example == loop.index %}<tr><td>{{ xfact(item) }}</td><td>{{ xverdict(ck.facts.get(k)) }}</td></tr>{% endfor %}</table>{% endfor %}
{% if ck.missed %}<h3 style="margin:16px 0 6px">Missed by the first answer</h3><table>
{% for m in ck.missed %}<tr><td><b>{{ m.defect_type }}</b> <span class="note">{{ m.what }}</span>
{% for e in m.evidence %}<div class="note">“{{ e.quote }}” <span class="cat">p. {{ e.page }}</span>{% if not e.found %} <span class="b bad">not in the paper</span>{% endif %}</div>{% endfor %}</td></tr>{% endfor %}</table>{% endif %}
</div>{% endif %}

{% if d.blind %}{% set bl = d.blind %}{% set js = d.judges or [] %}{% set split = d.judges_split or [] %}{% set nj = [js|length, 1]|max %}<div class="card"><h2>Blind second answer by {{ bl.model }}</h2>
<div class="sub">{{ bl.date }}{% if bl.seconds %} · {{ (bl.seconds / 60)|round(1) }} min{% endif %}{% if js %} · judged by {% for j in js %}{{ j.model }}{{ ' and ' if not loop.last }}{% endfor %}{% endif %}
{% if bl.draft_sig != d.sig %} · <span class="b mute">out of date: the paper was extracted again since</span>{% endif %}</div>
<p><b>{{ (bl.counts.agreement * 100)|round|int }}% agreement</b> · {{ bl.counts.agreed }} fact{{ '' if bl.counts.agreed==1 else 's' }} both found,
{{ bl.counts.differ }} told differently, {{ bl.counts.only_a }} only in the first answer, {{ bl.counts.only_b }} only in the second ·
examples {{ bl.counts.examples_a }} / {{ bl.counts.examples_b }}, {{ bl.counts.examples_matched }} matched ·
the second answer's quotes: {{ bl.counts.quotes_found }} of {{ bl.counts.quotes }} found in the paper</p>
{% if bl.counts.a_facts is defined %}<p class="note">Of the first answer's {{ bl.counts.a_facts }} facts, the second also found {{ bl.counts.agreed + bl.counts.differ }};
of the second answer's {{ bl.counts.b_facts }}, the first also found {{ bl.counts.agreed + bl.counts.differ }}. A fact one answer splits into several
counts once as found and the rest as extra.{% for j in js if j.counts %} {{ j.short }} as judge confirmed {{ j.counts.a_confirmed }} of what only the first had
(rejected {{ j.counts.a_rejected }}) and {{ j.counts.b_confirmed }} of what only the second had (rejected {{ j.counts.b_rejected }}).{% endfor %}
{% if js|length > 1 %} The judges give opposite verdicts on {{ split|length }} point{{ '' if split|length == 1 else 's' }}{{ ', marked below' if split }}.{% endif %}</p>{% endif %}
{% for row in bl.compare %}
<h3 style="margin:16px 0 6px">{{ row.defect }}
{% if row.a and row.b %}<span class="b ok">both found it</span>{% elif row.a %}<span class="b warn">only the first answer</span>{% else %}<span class="b warn">only the second answer</span>{% endif %}
{% for j in js %}{% set je = j.examples.get('ex' ~ row.a if row.a else 'b:ex' ~ row.b) if j.examples else none %}{% if je and je.observed == 'no' %}<span class="b bad">{{ j.short }}: not observed</span>{% elif je and je.observed == 'yes' %}<span class="b ok">{{ j.short }}: observed</span>{% endif %}{% endfor %}</h3>
{% for f, v in row.fields.items() %}<div class="note">{{ f }}: first <b>{{ v[0] }}</b>, second <b>{{ v[1] }}</b></div>{% endfor %}
<table><tr><th style="width:{{ 38 if nj == 1 else 30 }}%">First answer</th><th style="width:{{ 38 if nj == 1 else 30 }}%">Second answer</th>{% for j in js %}<th>Judge: {{ j.short }}</th>{% else %}<th></th>{% endfor %}</tr>
{% if row.lists %}{% for l in lists %}{% set g = row.lists[l] %}
{% for pr in g.agreed %}<tr><td>{{ xfact(d.facts[pr[0]]) }}</td><td>{{ xfact(d.second_facts[pr[1]]) }}</td><td colspan="{{ nj }}"><span class="b ok">agree</span></td></tr>{% endfor %}
{% for pr in g.differ %}<tr><td>{{ xfact(d.facts[pr[0]]) }}</td><td>{{ xfact(d.second_facts[pr[1]]) }}<div class="note">differs in: {% for k, v in pr[3].items() %}{{ k }} ({{ v[0] }} / {{ v[1] }}){{ ', ' if not loop.last }}{% endfor %}</div>{{ xsplit(pr[0] in split or pr[1] in split) }}</td>
{% for j in js %}<td>{% if j.facts %}<div class="note">first:</div>{{ xverdict(j.facts.get(pr[0])) }}<div class="note">second:</div>{{ xverdict(j.facts.get(pr[1])) }}{% endif %}</td>{% else %}<td></td>{% endfor %}</tr>{% endfor %}
{% for k in g.only_a %}<tr><td>{{ xfact(d.facts[k]) }}{{ xsplit(k in split) }}</td><td></td>{{ xjudged(js, k) }}</tr>{% endfor %}
{% for k in g.only_b %}<tr><td></td><td>{{ xfact(d.second_facts[k]) }}{{ xsplit(k in split) }}</td>{{ xjudged(js, k) }}</tr>{% endfor %}
{% endfor %}{% else %}
{% for k in row.only_a or [] %}<tr><td>{{ xfact(d.facts[k]) }}{{ xsplit(k in split) }}</td><td></td>{{ xjudged(js, k) }}</tr>{% endfor %}
{% for k in row.only_b or [] %}<tr><td></td><td>{{ xfact(d.second_facts[k]) }}{{ xsplit(k in split) }}</td>{{ xjudged(js, k) }}</tr>{% endfor %}
{% endif %}</table>{% endfor %}
{% if not bl.compare %}<p class="note">Neither answer found any defect examples.</p>{% endif %}
</div>{% endif %}
</main></div>

{% elif tab == 'paper' %}
<div class="wrap full"><main>
<p class="count"><a href="{{ url_for('papers') }}">← All papers</a></p>
<div class="card"><h2>{{ p.title }}{% if p.wire_beam %} <span class="b warn" title="Wire melted by a laser or electron beam, not an arc. Can be left out of the analysis pages.">wire-laser / EB</span>{% endif %}</h2>
<div class="sub">{{ json.loads(p.authors or '[]')|join(', ') }} · {{ p.year or '' }}{% if p.doi %} · <a href="https://doi.org/{{ p.doi }}" target="_blank">DOI</a>{% endif %}
{% if p.pdf_file %} · <a href="{{ url_for('pdf', name=p.pdf_file) }}" target="_blank">PDF</a>{% endif %}
· {% if n_examples %}<a href="{{ url_for('examples', q=p.title) }}">{{ n_examples }} defect example{{ '' if n_examples==1 else 's' }}</a>{% else %}no defect examples{% endif %}</div>
<div class="actions" style="margin:12px 0 0"><button onclick="runJob('find', ['{{ p.slug }}'])">Find references online</button>
<button class="ghost" onclick="runJob('download', ['{{ p.slug }}'])">Download free PDFs</button>
<button class="ghost" onclick="runAdd()">Add ticked references as papers</button>
<button class="{{ '' if not p.extracted else 'ghost' }}" onclick="runJob('extract', ['{{ p.slug }}'])">{{ 'Extract defect details' if not p.extracted else 'Re-extract defect details' }}</button>
<select id="backend" title="Which model extracts the defect details" style="padding:6px 8px;border:1px solid var(--line);border-radius:8px;background:var(--bg);color:var(--ink);font:inherit">
<option value="claude">Claude API (Opus 5.5), several at once</option>
<option value="claude-batch">Claude Batch API (half price, results within ~1 h)</option>
<option value="lmstudio">Local LLM (LM Studio)</option></select>
<span class="note">Looks up DOIs (Crossref) and legal open-access copies (OpenAlex); downloads open-access PDFs only.</span></div>
{% if extractor %}<div class="note" style="margin-top:8px">Defect details extracted: {{ extractor }}
· <a href="{{ url_for('crosscheck_paper', slug=p.slug) if crosschecked else url_for('crosscheck_view', slug=p.slug) }}">{{ 'Second opinion: see it' if crosschecked else 'Get a second opinion from another model' }}</a></div>{% endif %}
<div class="note" style="margin-top:8px"><a href="{{ url_for('similar_read', slug=p.slug) }}">Read it and find similar passages in other papers</a>: highlight a sentence to find the closest passages elsewhere.</div>
{% if p.triage %}{% set tn = json.loads(p.triage_note or '{}') %}<div class="note" style="margin-top:8px">Quick check ({{ p.triage_by }}, {{ p.triage_on }}):
<span class="b {{ 'mute' if p.triage == 'no' else 'info' }}">{{ {'yes': 'worth extracting', 'unsure': 'unsure', 'no': 'skip'}[p.triage] }}</span> {{ tn.reason or '' }}
{% if tn.defects %}Defects seen: {{ tn.defects|join(', ') }}.{% endif %}</div>{% endif %}
{% if text_chars < thin %}<div class="note" style="margin-top:8px"><span class="b bad">no readable text</span> This PDF has
{{ text_chars }} characters of text, so it's probably a scan (pictures of pages). Extraction won't send it until it's been read with OCR.
<button style="margin-left:6px" onclick="runJob('ocr', ['{{ p.slug }}'])">Read scanned pages (OCR)</button></div>
{% elif ocr_note %}<div class="note" style="margin-top:8px"><span class="b info">text read by OCR</span> Page{{ '' if ocr_note.pages|length==1 else 's' }}
{{ ocr_note.pages|join(', ') }} of {{ ocr_note.of }} had no text layer and were read by OCR ({{ ocr_note.engine }}), so expect the odd misread word.</div>{% endif %}
{% if p.scope_note %}<div class="note" style="margin-top:8px"><span class="b mute">outside wire-fed scope</span> {{ p.scope_note[24:] }}: its defect examples are kept in the draft but not added to the database.</div>{% endif %}
<div class="note" style="margin-top:8px">{% if p.equipment_on %}Equipment: {{ equip|length }} item{{ '' if equip|length==1 else 's' }}
({{ p.equipment_by }}, {{ p.equipment_on }}){% else %}Equipment: not read yet{% endif %}
<button class="linkbtn" onclick='runJob("equipment", {{ [p.slug]|tojson }})'>{{ 'read again' if p.equipment_on else 'read it now' }}</button>
<select id="eqbackend" title="Which model reads the paper for equipment" style="padding:2px 4px;border:1px solid var(--line);border-radius:6px;background:var(--bg);color:var(--ink);font:inherit;font-size:12px">
<option value="claude">Claude API</option><option value="lmstudio">Local LLM</option></select>
<br>{% if p.vision_on %}<a href="{{ url_for('cameras_view', q=p.title[:60]) }}">In-situ cameras</a>: {{ cams|length }} ({{ p.vision_by }}, {{ p.vision_on }}){% else %}In-situ cameras: not read yet{% endif %}
<button class="linkbtn" onclick='runJob("vision", {{ [p.slug]|tojson }})'>{{ 'read again' if p.vision_on else 'read it now' }}</button>
<br>{% if p.audio_on %}<a href="{{ url_for('microphones_view', q=p.title[:60]) }}">Microphones and acoustic sensors</a>: {{ mics|length }} ({{ p.audio_by }}, {{ p.audio_on }}){% else %}Microphones and acoustic sensors: not read yet{% endif %}
<button class="linkbtn" onclick='runJob("audio", {{ [p.slug]|tojson }})'>{{ 'read again' if p.audio_on else 'read it now' }}</button>
<br>{% if p.accuracy_on %}<a href="{{ url_for('accuracy_view', q=p.title[:60]) }}">Reported accuracy</a>: {{ accs|length }} result{{ '' if accs|length==1 else 's' }} ({{ p.accuracy_by }}, {{ p.accuracy_on }}){% else %}Reported accuracy: not read yet{% endif %}
<button class="linkbtn" onclick='runJob("accuracy", {{ [p.slug]|tojson }})'>{{ 'read again' if p.accuracy_on else 'read it now' }}</button>
<br>{% if p.datasets_on %}<a href="{{ url_for('datasets_view', q=p.title[:60]) }}">Training data</a>: {{ dsets|length }} dataset{{ '' if dsets|length==1 else 's' }}{% for d in dsets if d.availability == 'public link' %}{% if loop.first %}, published:{% endif %}{% for l in json.loads(d.links or '[]') %} <a href="{{ l.url }}" target="_blank">{{ d.name or 'link' }}</a>{% endfor %}{% endfor %} ({{ p.datasets_by }}, {{ p.datasets_on }}){% else %}Training data: not read yet{% endif %}
<button class="linkbtn" onclick='runJob("datasets", {{ [p.slug]|tojson }})'>{{ 'read again' if p.datasets_on else 'read it now' }}</button>
<br>{% if rel %}<a href="{{ url_for('relevance_view', q=p.title[:60]) }}">Relevance</a>: <b>{{ rel_level(rel.process, rel.defects) }}</b> ({{ rel.process }}, defects {{ rel.defects }}, {{ rel.kind }}; {{ rel.read_by }}, {{ rel.read_on }}){% else %}Relevance: not sorted yet{% endif %}
<button class="linkbtn" onclick='runJob("relevance", {{ [p.slug]|tojson }})'>{{ 'sort again' if rel else 'sort it now' }}</button></div>
{% if cited_from %}<div class="note" style="margin-top:8px">Added from the references of <a href="{{ url_for('paper', slug=cited_from.slug) }}">{{ cited_from.title }}</a>{% if not p.extracted %} · <span class="b warn">needs extraction</span>{% endif %}</div>{% endif %}</div>
{% if equip %}<div class="card"><h2>Equipment used</h2><table>
<tr><th>Kind</th><th>Equipment</th><th>Used for</th><th>Evidence</th><th></th></tr>
{% for e in equip %}<tr><td class="note">{{ eq_labels.get(e.category, e.category) }}</td>
<td><b>{{ ((e.maker or '') ~ ' ' ~ (e.model or ''))|trim or e.what }}</b>{% if e.maker or e.model %}<div class="note">{{ e.what }}</div>{% endif %}
{% if e.details %}<div class="note">{{ e.details }}</div>{% endif %}{% if e.sensor %}<div class="note">sensor: {{ e.sensor }}</div>{% endif %}</td>
<td class="note">{{ e.used_for or '' }}</td>
<td class="note">{% for q in json.loads(e.evidence or '[]') %}<div>“{{ q.quote }}” <span class="cat">p. {{ q.found_page or q.page }}</span></div>{% endfor %}</td>
<td>{% if e.status == 'verified' %}<span class="b ok">checked</span>{% else %}<span class="b warn" title="{{ e.problems }}">flagged</span><div class="note">{{ e.problems }}</div>{% endif %}</td></tr>{% endfor %}
</table></div>{% endif %}
<div class="tabs"><a href="{{ url_for('paper', slug=p.slug) }}" class="{{ 'on' if not rf }}">All {{ counts.values()|sum }}</a>
{% for k,(cls,label) in ref_status.items() %}{% if counts.get(k) %}<a href="{{ url_for('paper', slug=p.slug, status=k) }}" class="{{ 'on' if rf==k }}">{{ label }} ({{ counts[k] }})</a>{% endif %}{% endfor %}</div>
<div class="card"><table><tr><th></th><th>#</th><th>Reference</th><th>Status</th><th>Links</th></tr>
{% for r in refs %}{% set st = ref_status.get(r.status, ('mute', r.status)) %}{% set here = in_db.get((r.doi or '').lower()) %}<tr>
<td>{% if r.status == 'downloaded' and not here %}<input type="checkbox" class="refpick" value="{{ r.id }}">{% endif %}</td>
<td>{{ r.n }}</td>
<td>{% if r.title %}<b>{{ r.title }}</b>{% if r.year %} ({{ r.year }}){% endif %}<div class="note">{{ r.text[:260] }}{% if r.text|length > 260 %}…{% endif %}</div>{% else %}{{ r.text[:300] }}{% if r.text|length > 300 %}…{% endif %}{% endif %}
{% if r.note %}<div class="note">{{ r.note }}</div>{% endif %}</td>
<td>{% if here %}<a class="b ok" href="{{ url_for('paper', slug=here) }}">in database</a>{% else %}<span class="b {{ st[0] }}">{{ st[1] }}</span>{% endif %}{% if r.doi_source == 'crossref' %}<div class="note">DOI via Crossref</div>{% endif %}</td>
<td style="white-space:nowrap">{% if r.pdf_file %}<a href="{{ url_for('refpdf', name=r.pdf_file) }}" target="_blank">PDF</a><br>{% endif %}
{% if r.doi %}<a href="https://doi.org/{{ r.doi }}" target="_blank">DOI</a>{% endif %}
{% for u in json.loads(r.pdf_urls or '[]')[:2] %}{% if not r.pdf_file %}<br><a href="{{ u }}" target="_blank" title="{{ u }}">free copy {{ loop.index }}</a>{% endif %}{% endfor %}</td></tr>
{% else %}<tr><td colspan="5">No references{% if rf %} with this status{% endif %}.</td></tr>{% endfor %}
</table></div></main></div>

{% else %}
<div class="wrap full"><main>
<p class="count">{{ papers|length }} papers · <a href="{{ url_for('graph') }}">Citation graph</a> (how they cite each other) ·
<a href="{{ url_for('workflow_view') }}">Add papers</a>. "none" = extracted, but the paper observed no real defects of its own; "not extracted" = added from references, waiting for the extraction step.</p>
{% for b in open_batches %}<div class="card batch" data-batch="{{ b.id }}" style="display:flex;flex-wrap:wrap;gap:10px;align-items:center">
<span class="b info">batch</span> <b>{{ b.papers|length }} paper{{ '' if b.papers|length==1 else 's' }}</b> sent to the Claude Batch API at {{ b.submitted[11:16] }} on {{ b.submitted[:10] }}
<span class="note">(about ${{ '%.2f'|format(b.estimate_usd or 0) }} at half price)</span>
<span class="note bstate">checking progress…</span>
<button onclick="runJob('batch_collect', [])">Collect batch results</button>
<button class="ghost" onclick="cancelBatch('{{ b.id }}')">Cancel batch</button></div>{% endfor %}
<form method="get" class="actions"><label class="note" for="byx">Extracted by</label>
<select id="byx" name="by" onchange="this.form.submit()" style="padding:6px 8px;border:1px solid var(--line);border-radius:8px;background:var(--bg);color:var(--ink);font:inherit">
<option value="">Any ({{ groups|map(attribute='1')|map(attribute='1')|sum }})</option>
{% for key, g in groups %}<option value="{{ key }}" {{ 'selected' if by==key }}>{{ g[0] }} ({{ g[1] }})</option>{% endfor %}</select>
{% if by %}<a class="mini" href="{{ url_for('papers') }}">Clear</a>{% endif %}</form>
{% if by and by != 'none' %}{% set shown = papers|map(attribute='slug')|list %}
<div class="card" style="display:flex;flex-wrap:wrap;gap:10px;align-items:center;margin-bottom:12px">
<span>Re-extract these <b>{{ shown|length }}</b> paper{{ '' if shown|length==1 else 's' }} ({{ (groups|selectattr('0', 'equalto', by)|first)[1][0] }}) with</span>
<select id="rebackend" style="padding:6px 8px;border:1px solid var(--line);border-radius:8px;background:var(--bg);color:var(--ink);font:inherit">
<option value="claude">Claude API (Opus 5.5), several at once</option>
<option value="claude-batch">Claude Batch API (half price, results within ~1 h)</option>
<option value="lmstudio" {{ 'selected' if by in ('claude', 'claude-batch', 'hand') }}>Local LLM (LM Studio)</option></select>
<button onclick='document.getElementById("backend").value=document.getElementById("rebackend").value; runJob("extract", {{ shown|tojson }})'>Re-extract all {{ shown|length }}</button>
<span class="note">The current drafts are kept in data/drafts/archive/, so the two models can be compared. Or tick some below.</span></div>{% endif %}
<div class="actions"><label class="note"><input type="checkbox" id="all" onclick="document.querySelectorAll('.pick').forEach(c=>c.checked=this.checked)"> Select all</label>
<button onclick="runSelected('find')">Find references online</button>
<button class="ghost" onclick="runSelected('download')">Download free PDFs</button>
<button class="ghost" onclick="runSelected('extract')">Extract defect details</button>
<button class="ghost" onclick="xcSelected()" title="A second model checks the ticked papers' extractions">Second opinion</button>
<select id="backend" title="Which model extracts the defect details" style="padding:6px 8px;border:1px solid var(--line);border-radius:8px;background:var(--bg);color:var(--ink);font:inherit">
<option value="claude">Claude API (Opus 5.5), several at once</option>
<option value="claude-batch">Claude Batch API (half price, results within ~1 h)</option>
<option value="lmstudio">Local LLM (LM Studio)</option></select>
<span class="note">for the selected papers ·</span>
<a class="mini" href="#" onclick="document.querySelectorAll('.pick').forEach(c=>c.checked=c.dataset.pending=='1');return false;">Select papers needing extraction</a></div>
<div class="card"><table><tr><th></th><th>Paper</th><th>Year</th><th>Type</th><th>Extracted by</th><th>Examples</th><th>References</th><th></th></tr>
{% for p in papers %}<tr><td><input type="checkbox" class="pick" value="{{ p.slug }}" data-pending="{{ 0 if p.extracted else 1 }}"></td><td><a href="{{ url_for('paper', slug=p.slug) }}">{{ p.title }}</a>
{% if p.wire_beam %} <span class="b warn">wire-laser / EB</span>{% endif %}{% if p.added_via == 'reference' %} <span class="b info">from references</span>{% elif p.added_via == 'search' %} <span class="b info">from web search</span>{% elif p.added_via == 'manual' %} <span class="b info">added by hand</span>{% elif p.added_via == 'zotero' %} <span class="b info">from Zotero</span>{% endif %}{% if p.scope_note %} <span class="b mute" title="{{ p.scope_note }}">outside wire-arc scope</span>{% endif %}{% if p.slug in unreadable %} <a class="b bad" href="{{ url_for('paper', slug=p.slug) }}">no readable text</a>{% endif %}{% if p.slug in in_batch %} <span class="b info">in a batch</span>{% elif not p.extracted %} <span class="b warn">needs extraction</span>{% endif %}{% if not p.extracted and p.triage %} <span class="b {{ 'mute' if p.triage == 'no' else 'info' }}" title="{{ (json.loads(p.triage_note or '{}')).get('reason', '') }}">check: {{ {'yes': 'worth extracting', 'unsure': 'unsure', 'no': 'skip'}[p.triage] }}</span>{% endif %}<div class="note">{{ json.loads(p.authors or '[]')[:3]|join(', ') }}{% if json.loads(p.authors or '[]')|length > 3 %} et al.{% endif %}</div></td>
<td>{{ p.year or '' }}</td><td><span class="b mute">{{ p.paper_type }}</span></td>
<td>{% set xl = xlabel(p.extractor, p.extracted) %}{% if xl[0] != 'none' %}<a class="b {{ 'info' if xl[0].startswith('claude') else ('warn' if xl[0].startswith('local') else 'mute') }}"
 href="{{ url_for('papers', by=xl[0]) }}" title="{{ p.extractor }}{% if p.extracted_on %}, {{ p.extracted_on }}{% endif %}">{{ xl[1] }}</a>{% endif %}</td>
<td>{% if p.n %}<a href="{{ url_for('examples', q=p.title) }}">{{ p.n }}</a>{% if p.v != p.n %} <span class="b bad">{{ p.n - p.v }} flagged</span>{% endif %}{% elif not p.extracted %}<span class="note">not extracted</span>{% else %}<span class="note">none</span>{% endif %}</td>
<td><a class="mini" href="{{ url_for('paper', slug=p.slug) }}">{{ p.nrefs }} refs</a>{% if p.ngot %} <span class="b ok">{{ p.ngot }} PDFs</span>{% endif %}{% if p.noa %} <span class="b info">{{ p.noa }} free</span>{% endif %}</td>
<td>{% if p.pdf_file %}<a href="{{ url_for('pdf', name=p.pdf_file) }}" target="_blank">PDF</a>{% endif %}</td></tr>{% endfor %}
</table></div></main></div>
{% endif %}
<input type="file" id="onefile" accept="application/pdf,.pdf" style="display:none" onchange="uploadOne(this)">

<script>
function xcSelected(){
  const slugs=[...document.querySelectorAll('.pick:checked')].map(c=>c.value);
  if(!slugs.length){alert('Tick at least one paper first.');return;}
  try{sessionStorage.setItem('xcSlugs', JSON.stringify(slugs));}catch(_){}
  location.href='{{ url_for("crosscheck_view") }}?picked=1';
}
function runSelected(action){
  const slugs=[...document.querySelectorAll('.pick:checked')].map(c=>c.value);
  if(!slugs.length){alert('Tick at least one paper first.');return;}
  runJob(action, slugs);
}
function runAdd(){
  const ids=[...document.querySelectorAll('.refpick:checked')].map(c=>c.value);
  if(!ids.length){alert('Tick at least one downloaded reference first.');return;}
  runJob('add', [], ids);
}
function pileIds(){return [...document.querySelectorAll('.pilepick:checked')].map(c=>c.value);}
function runPile(action){
  const ids=pileIds(); if(!ids.length){alert('Tick at least one paper first.');return;}
  runJob(action, [], [], ids);
}
async function pileStatus(status){
  const ids=pileIds(); if(!ids.length){alert('Tick at least one paper first.');return;}
  const body=new URLSearchParams({status}); ids.forEach(i=>body.append('pile',i));
  const j=await (await fetch('/pile/status',{method:'POST',body})).json(); if(j.error){alert(j.error);return;}
  location.reload();
}
let uploadFor=null;
function pickUpload(id){uploadFor=id; const f=document.getElementById('onefile'); f.value=''; f.click();}
async function uploadOne(input){
  if(!input.files.length||uploadFor===null) return;
  const row=document.querySelector('tr[data-pile="'+uploadFor+'"]');
  if(row){uploadToRow(row, input.files[0]); return;}
  const body=new FormData(); body.append('pile', uploadFor); body.append('pdf', input.files[0]);
  const j=await (await fetch('/pile/upload',{method:'POST',body})).json(); if(j.error){alert(j.error);return;}
  location.reload();
}
async function uploadInbox(input){ uploadFiles(input.files); }
async function uploadFiles(files){
  const pdfs=[...files].filter(f=>/\.pdf$/i.test(f.name));
  if(!pdfs.length){alert('Only PDF files can be added.');return;}
  const dz=document.getElementById('dropzone'), msg=document.getElementById('dropmsg');
  if(dz){dz.classList.add('busy'); msg.textContent='Uploading '+pdfs.length+' PDF'+(pdfs.length==1?'':'s')+'…';}
  const body=new FormData(); pdfs.forEach(f=>body.append('pdf', f));
  const j=await (await fetch('/pile/upload',{method:'POST',body})).json();
  if(dz) dz.classList.remove('busy');
  if(j.error){alert(j.error); if(msg) msg.textContent='Drop more PDFs here'; return;}
  if(msg) msg.textContent=j.saved.length+' uploaded; matching them to papers (see the panel, then Reload page)';
  runJob('inbox', []);
}
async function uploadToRow(tr, file){
  if(!/\.pdf$/i.test(file.name)){alert('Only PDF files can be added.');return;}
  const st=tr.querySelector('td.st'); st.innerHTML='<span class="b info">uploading…</span>';
  const body=new FormData(); body.append('pile', tr.dataset.pile); body.append('pdf', file);
  const j=await (await fetch('/pile/upload',{method:'POST',body})).json();
  if(j.error){st.innerHTML='<span class="b bad">'+j.error+'</span>';return;}
  st.innerHTML='<span class="b ok">your copy attached</span><div class="note">ready to add</div>'; tr.classList.add('done');
}
function copyText(btn, text){
  navigator.clipboard.writeText(text).then(()=>{const o=btn.textContent; btn.textContent='copied'; setTimeout(()=>btn.textContent=o,1200);});
}
(function(){
  const hasFiles=e=>e.dataTransfer&&[...e.dataTransfer.types].includes('Files');
  window.addEventListener('dragover',e=>{if(hasFiles(e)) e.preventDefault();});   // never let the browser open a dropped PDF
  window.addEventListener('drop',e=>{if(hasFiles(e)) e.preventDefault();});
  const dz=document.getElementById('dropzone');
  if(dz){
    let depth=0;
    dz.addEventListener('dragenter',e=>{if(hasFiles(e)){depth++;dz.classList.add('over');}});
    dz.addEventListener('dragleave',()=>{if(--depth<=0){depth=0;dz.classList.remove('over');}});
    dz.addEventListener('drop',e=>{e.preventDefault();depth=0;dz.classList.remove('over');uploadFiles(e.dataTransfer.files);});
  }
  document.querySelectorAll('tr[data-pile]').forEach(tr=>{
    tr.addEventListener('dragover',e=>{if(hasFiles(e)){e.preventDefault();tr.classList.add('over');}});
    tr.addEventListener('dragleave',e=>{if(!tr.contains(e.relatedTarget)) tr.classList.remove('over');});
    tr.addEventListener('drop',e=>{e.preventDefault();e.stopPropagation();tr.classList.remove('over');
      if(e.dataTransfer.files.length) uploadToRow(tr, e.dataTransfer.files[0]);});
  });
})();
async function addSearch(sid){
  const idx=[...document.querySelectorAll('.srpick:checked')].map(c=>c.value);
  if(!idx.length){alert('Tick at least one result first.');return;}
  const body=new URLSearchParams({sid}); idx.forEach(i=>body.append('i',i));
  const j=await (await fetch('/pile/add-search',{method:'POST',body})).json(); if(j.error){alert(j.error);return;}
  document.getElementById('srmsg').innerHTML=j.added+' added to the <a href="/pile?status=suggested&source=web+search">suggested pile</a>'+(j.skipped?' ('+j.skipped+' already there)':'');
  document.querySelectorAll('.srpick:checked').forEach(c=>{c.checked=false;c.disabled=true;});
}
function extractWithClaude(slugs){
  const sel=document.getElementById('backend'); if(sel) sel.value='claude';    // the cost is shown before anything is sent
  runJob('extract', slugs);
}
async function runJob(action, slugs, refIds, pileIds){
  let backend='claude', vmodel='';
  if(action=='extract'){
    const sel=document.getElementById('backend'); backend=sel?sel.value:'claude';
    try{localStorage.setItem('defectsBackend', backend);}catch(_){}
    const q=new URLSearchParams({backend}); slugs.forEach(s=>q.append('slug',s));
    const e=await (await fetch('/extract/estimate',{method:'POST',body:q})).json();
    if(e.backend=='lmstudio'){
      if(!e.reachable){alert('LM Studio is not answering at '+e.url+'.\n\nIn LM Studio: Developer tab → Start Server, and load a model\n(or run: lms server start).');return;}
      if(!e.model){alert('LM Studio is running but no model is loaded.\n\nLoad one in LM Studio (downloaded: '+e.available.join(', ')+').');return;}
      const ctx = e.context ? e.context.toLocaleString()+' tokens' : 'unknown';
      const warn = e.too_long ? '\n\n'+e.too_long+' of these papers are too long for that context and will be skipped (reload the model with a longer context length to include them).' : '';
      if(!confirm('Extract '+e.papers+' paper'+(e.papers==1?'':'s')+' with the local model '+e.model+' (context '+ctx+')?\nFree, but each paper can take several minutes on this Mac.'+warn+'\n\nEach result goes through the quote and support checks before it appears.')) return;
    } else if(e.backend=='claude-batch'){
      if(!e.credentials){alert('Extraction uses the Claude API, and no API key is set up yet.\n\nCreate a file called .env in the tool folder containing:\nANTHROPIC_API_KEY=your-key\n\nthen restart the explorer (see README).');return;}
      if(!e.papers){alert('All of these papers are already in a batch that has not been collected yet.');return;}
      const plural = e.papers==1 ? '' : 's';
      if(!confirm('Submit ' + e.papers + ' paper' + plural + ' (~' + e.tokens.toLocaleString() + ' tokens) to the Claude Batch API (' + e.model + ')?' +
                  '\nEstimated cost: about $' + e.cost.toFixed(2) + ' (half of the $' + e.full_cost.toFixed(2) + ' a live run costs).' +
                  (e.already ? '\n' + e.already + ' already in an open batch will be skipped.' : '') +
                  '\n\nResults usually arrive within an hour (at most 24 h). A bar on the Papers page shows progress; press "Collect batch results" when it says ready.')) return;
    } else {
    if(!e.credentials){alert('Extraction uses the Claude API, and no API key is set up yet.\n\nCreate a file called .env in the tool folder containing:\nANTHROPIC_API_KEY=your-key\n\nthen restart the explorer (see README).');return;}
    const plural = e.papers==1 ? '' : 's';
    if(!confirm('Send ' + e.papers + ' paper' + plural + ' (~' + e.tokens.toLocaleString() + ' tokens) to ' + e.model +
                (e.papers > 1 ? ', ' + Math.min(e.workers, e.papers) + ' at a time' : '') +
                '?\nEstimated cost: about $' + e.cost.toFixed(2) + ' (the Batch API option costs half, but takes up to an hour).' +
                '\n\nEach result goes through the quote and support checks before it appears.')) return;
    }
  }
  if(action=='triage'){
    const sel=document.getElementById('tribackend'); backend=sel?sel.value:'claude';
    if(backend=='claude'){
      const q=new URLSearchParams(); slugs.forEach(s=>q.append('slug',s));
      const e=await (await fetch('/triage/estimate',{method:'POST',body:q})).json();
      if(!e.credentials){alert('This uses the Claude API, and no API key is set up yet (ANTHROPIC_API_KEY in .env).');return;}
      if(!confirm('Quick-check '+e.papers+' paper'+(e.papers==1?'':'s')+' with '+e.model+' to see which are worth a full extraction?\n'+
                  'Estimated cost: about $'+e.cost.toFixed(2)+'. Nothing is extracted yet; papers judged "no" are listed so you can still extract them.')) return;
    } else if(slugs.length>1 && !confirm('Quick-check '+slugs.length+' papers with the local LLM? Free, but each paper can take a minute or more.')) return;
  }
  if(action=='vision' || action=='audio' || action=='accuracy' || action=='datasets'){
    const cam=action=='vision', acc=action=='accuracy', dat=action=='datasets',
          what=cam?'cameras':acc?'reported accuracy':dat?'training data':'microphones';
    const sel=document.getElementById(cam?'visbackend':acc?'accbackend':dat?'datbackend':'audbackend'), v=sel?sel.value:'claude:';
    backend=v.split(':')[0]; vmodel=v.split(':')[1]||'';
    const q=new URLSearchParams({backend, model:vmodel}); slugs.forEach(s=>q.append('slug',s));
    const e=await (await fetch('/'+action+'/estimate',{method:'POST',body:q})).json();
    if(e.backend=='lmstudio'){
      if(!e.reachable){alert('LM Studio is not answering at '+e.url+'. Start its server and load a model.');return;}
      if(!e.model){alert('LM Studio is running but no model is loaded.');return;}
      if(slugs.length>1 && !confirm('Read '+e.papers+' papers for their '+what+' with the local model '+e.model+'? Free, but slow: each paper can take minutes.')) return;
    } else {
      if(!e.credentials){alert('This uses the Claude API, and no API key is set up yet (ANTHROPIC_API_KEY in .env).');return;}
      if(!confirm('Send '+e.papers+' paper'+(e.papers==1?'':'s')+' (~'+e.tokens.toLocaleString()+' tokens) to '+e.model+
                  (cam?' to describe their in-situ cameras?':acc?' to list the accuracy their detection methods achieved?':dat?' to find their training data and whether it is published?':' to describe their microphones and acoustic sensors?')+
                  '\nEstimated cost: about $'+e.cost.toFixed(2)+'.'+
                  (dat?'\n\nEvery dataset is checked: its quotes and links must be printed in the paper, and each link is opened once to see if it works.':acc?'\n\nEvery result is checked: its quotes and figures must be printed in the paper.':
                  '\n\nEvery '+(cam?'camera':'sensor')+' is checked: its quotes, make, model and numbers must be printed in the paper.'))) return;
    }
  }
  if(action=='relevance'){
    const sel=document.getElementById('relbackend'), v=sel?sel.value:'claude:';
    backend=v.split(':')[0]; vmodel=v.split(':')[1]||'';
    const q=new URLSearchParams({backend, model:vmodel}); slugs.forEach(s=>q.append('slug',s));
    const e=await (await fetch('/relevance/estimate',{method:'POST',body:q})).json();
    if(e.backend=='lmstudio'){
      if(!e.reachable){alert('LM Studio is not answering at '+e.url+'. Start its server and load a model.');return;}
      if(!e.model){alert('LM Studio is running but no model is loaded.');return;}
      if(slugs.length>1 && !confirm('Sort '+e.papers+' papers with the local model '+e.model+'? Free, but each paper can take a minute or more.')) return;
    } else {
      if(!e.credentials){alert('This uses the Claude API, and no API key is set up yet (ANTHROPIC_API_KEY in .env).');return;}
      if(!confirm('Send the start and conclusions of '+e.papers+' paper'+(e.papers==1?'':'s')+' (~'+e.tokens.toLocaleString()+' tokens) to '+e.model+
                  ' to sort them by process and how central defects are?\nEstimated cost: about $'+e.cost.toFixed(2)+'.\n\nEvery answer is checked: its quotes must be printed in the paper.')) return;
    }
  }
  if(action=='equipment'){
    const sel=document.getElementById('eqbackend'); backend=sel?sel.value:'claude';
    const q=new URLSearchParams({backend}); slugs.forEach(s=>q.append('slug',s));
    const e=await (await fetch('/equipment/estimate',{method:'POST',body:q})).json();
    if(e.backend=='lmstudio'){
      if(!e.reachable){alert('LM Studio is not answering at '+e.url+'. Start its server and load a model.');return;}
      if(!e.model){alert('LM Studio is running but no model is loaded.');return;}
      if(slugs.length>1 && !confirm('Read '+e.papers+' papers for equipment with the local model '+e.model+'? Free, but slow: each paper can take minutes.')) return;
    } else {
      if(!e.credentials){alert('This uses the Claude API, and no API key is set up yet (ANTHROPIC_API_KEY in .env).');return;}
      if(!e.papers){alert('All of these papers are already in an equipment batch that has not been collected yet.');return;}
      if(!confirm((e.backend=='claude-batch'?'Submit ':'Send ')+e.papers+' paper'+(e.papers==1?'':'s')+' (~'+e.tokens.toLocaleString()+' tokens) to '+e.model+
                  (e.backend=='claude-batch'?' as a batch (half price; results usually within an hour, then press Collect batch results on the Add papers page)':'')+
                  ' to list the equipment used?\nEstimated cost: about $'+e.cost.toFixed(2)+'.'+
                  (e.already?'\n'+e.already+' already in an open batch will be skipped.':'')+
                  '\n\nEvery item is checked: its quote must be in the paper, and so must its make and model.')) return;
    }
  }
  const body=new URLSearchParams({action, backend}); if(vmodel) body.append('model', vmodel); slugs.forEach(s=>body.append('slug',s)); (refIds||[]).forEach(i=>body.append('ref',i)); (pileIds||[]).forEach(i=>body.append('pile',i));
  const r=await fetch('{{ url_for("start_job") }}',{method:'POST',body});
  const j=await r.json(); if(j.error){alert(j.error);return;}
  seenRunning.add(j.id); poll();
}
async function cancelBatch(id){
  if(!confirm('Cancel this batch? Papers it has already finished can still be collected (and are charged); the rest are not.')) return;
  const j=await (await fetch('/batches/'+id+'/cancel',{method:'POST'})).json();
  alert(j.message||'Cancelling.'); refreshBatches();
}
async function refreshBatches(){
  const bars=document.querySelectorAll('.card.batch'); if(!bars.length) return;
  let j; try{ j=await (await fetch('/batches/status')).json(); }catch(_){ return; }
  const by={}; (j.batches||[]).forEach(b=>by[b.id]=b);
  bars.forEach(bar=>{
    const b=by[bar.dataset.batch], st=bar.querySelector('.bstate'); if(!b){ if(j.errors&&j.errors.length) st.textContent=j.errors[0]; return; }
    const done=b.succeeded+b.errored+b.canceled+b.expired;
    st.innerHTML = b.state=='ended' ? '<span class="b ok">ready</span> '+b.succeeded+' of '+b.papers+' finished'
      : (b.state=='canceling' ? 'cancelling… ' : 'running: ')+done+' of '+b.papers+' finished';
  });
  setTimeout(refreshBatches, 60000);
}
refreshBatches();
const TIPS={{ tip_map|tojson }};
function tipNorm(s){return (s||'').toLowerCase().replace(/[0-9$()…]+|\.\.\./g,' ').replace(/\s+/g,' ').trim().replace(/^[\s·:—-]+|[\s·:—-]+$/g,'');}
function applyTips(root){
  if(!root||!root.querySelectorAll) return;
  const els=[...root.querySelectorAll('nav a, button, a, .b, th, label, summary, .chip')];
  if(root.matches&&root.matches('nav a, button, a, .b, th, label, summary, .chip')) els.push(root);
  els.forEach(el=>{
    if(el.title&&!el.dataset.tip) return;                 // keep tooltips written into the page
    const map=el.closest('nav')?TIPS.nav:TIPS.other;
    let k=tipNorm(el.dataset.key||el.textContent);
    if(el.classList.contains('chip')&&k.startsWith('gas:')) k='gas';
    if(el.classList.contains('b')&&k.startsWith('found on p')) k='found on p';
    const t=map[k];
    if(t){el.title=t; el.dataset.tip='1'; el.classList.add('has-tip');}
  });
}
applyTips(document.body);
new MutationObserver(ms=>ms.forEach(m=>{
  m.addedNodes.forEach(n=>applyTips(n.nodeType===1?n:n.parentElement));
  if(m.type==='characterData') applyTips(m.target.parentElement);
})).observe(document.body,{childList:true,subtree:true,characterData:true});
function filterGloss(q){
  q=q.trim().toLowerCase(); let any=false;
  document.querySelectorAll('.gloss').forEach(card=>{
    let shown=0;
    card.querySelectorAll('tr').forEach(tr=>{const hit=!q||tr.textContent.toLowerCase().includes(q); tr.classList.toggle('hide',!hit); shown+=hit;});
    card.style.display=shown?'':'none'; any=any||shown>0;
  });
  document.getElementById('glossnone').style.display=any?'none':'';
}
async function stopJob(id){
  if(!confirm('Stop this job? Work already finished is kept; the rest is left as it was.')) return;
  await fetch('/jobs/'+id+'/stop',{method:'POST'}); poll();
}
// Jobs: a bar under the menu while something runs, the count on the Jobs tab, and the live list on the Jobs page.
let jobTimer=null, seenRunning=new Set();
function esc(s){return (s||'').replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));}
async function poll(){
  clearTimeout(jobTimer);
  let j; try{ j=await (await fetch('/jobs/active')).json(); }catch(_){ jobTimer=setTimeout(poll,5000); return; }
  const pill=document.getElementById('jobspill');
  pill.textContent=j.running; pill.style.display=j.running?'inline-block':'none';
  const bar=document.getElementById('jobbar'), onJobsPage=!!document.getElementById('activejobs');
  bar.innerHTML = onJobsPage ? '' : j.jobs.map(x=>{
    const fin=!['queued','running'].includes(x.status);
    if(fin && !seenRunning.has(x.id)) return '';              // only report endings this page saw running
    if(!fin) seenRunning.add(x.id);
    return '<div class="jb '+x.status+'"><b>'+esc(x.label)+'</b> <span class="b '+({done:'ok',error:'bad',running:'info'}[x.status]||'mute')+'">'+x.status+'</span>'
      +'<span class="note">'+esc(x.current)+'</span><span class="last">'+esc(x.last)+'</span>'
      +(fin?'<button onclick="location.reload()">Reload page</button>':(x.stoppable?'<button class="ghost" onclick="stopJob(\''+x.id+'\')">Stop</button>':''))
      +'<a href="/jobs">Jobs tab</a></div>';
  }).join('');
  if(onJobsPage) renderActive(j.jobs);
  jobTimer=setTimeout(poll, j.running ? 1500 : 15000);
}
async function renderActive(jobs){
  const box=document.getElementById('activejobs');
  const live=jobs.filter(x=>['queued','running'].includes(x.status));
  if(!live.length){
    box.innerHTML='<p class="note">Nothing running.</p>';
    if(jobs.some(x=>seenRunning.has(x.id))){ seenRunning.clear(); location.reload(); }   // a job ended: refresh the history
    return;
  }
  const parts=await Promise.all(live.map(async x=>{
    seenRunning.add(x.id);
    let log=''; try{ log=(await (await fetch('/jobs/'+x.id+'?full=1')).json()).log.slice(-300).join('\n'); }catch(_){}
    return '<div style="margin-top:10px"><b>'+esc(x.label)+'</b>'+(x.n?' <span class="note">· '+x.n+' items</span>':'')
      +' <span class="b '+(x.status=='running'?'info':'mute')+'">'+x.status+'</span> <span class="note">'+esc(x.current)+'</span> '
      +(x.stoppable?'<button class="ghost" onclick="stopJob(\''+x.id+'\')">Stop</button>':'')
      +'<pre class="joblog" id="log-'+x.id+'">'+esc(log)+'</pre></div>';
  }));
  const keep={}; box.querySelectorAll('pre.joblog').forEach(p=>keep[p.id]=p.scrollHeight-p.scrollTop-p.clientHeight<30);
  box.innerHTML=parts.join('');
  box.querySelectorAll('pre.joblog').forEach(p=>{ if(keep[p.id]!==false) p.scrollTop=p.scrollHeight; });
}
async function loadLog(d){
  if(!d.open||d.dataset.loaded) return;
  const pre=d.querySelector('pre');
  try{ pre.textContent=(await (await fetch('/jobs/'+d.dataset.job+'?full=1')).json()).log.join('\n'); d.dataset.loaded='1'; }
  catch(_){ pre.textContent='Couldn\'t load the log.'; }
}
poll();
try{const b=localStorage.getItem('defectsBackend'); const s=document.getElementById('backend'); if(b&&s) s.value=b;}catch(e){}
</script>
</body></html>
"""


# Every page is the one PAGE template: compiled once and kept (render_template_string compiled all 3,000 lines on
# every request, about 0.7 s a page).
from jinja2 import DictLoader  # noqa: E402

app.jinja_loader = DictLoader({"page.html": PAGE})
