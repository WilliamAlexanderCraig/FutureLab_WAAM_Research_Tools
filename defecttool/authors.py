"""Who wrote the papers, and where: authors and their institutions, from OpenAlex (free, by DOI).

OpenAlex gives each author a stable id, so "J. Franke" and "Jan Franke" count as one person, and each institution
its name, country and type (education = universities, company, facility = research institutes, government, ...).
A paper counts once per institution however many of its authors are there; an author with two affiliations on a
paper counts for both.

Papers added from now on get their authors when they're added (add_pdf already looks the paper up in OpenAlex);
`lookup` fills in the rest.
"""

from __future__ import annotations

import datetime

from . import refs as refsmod

TYPES = {"education": "University", "facility": "Research institute", "company": "Company",
         "government": "Government", "healthcare": "Healthcare", "nonprofit": "Non-profit",
         "archive": "Archive", "funder": "Funder", "other": "Other"}


COUNTRIES = {
    "CN": "China", "US": "United States", "GB": "United Kingdom", "DE": "Germany", "FR": "France", "IN": "India",
    "IT": "Italy", "AU": "Australia", "ES": "Spain", "PT": "Portugal", "NL": "Netherlands", "KR": "South Korea",
    "JP": "Japan", "CA": "Canada", "SG": "Singapore", "BR": "Brazil", "IR": "Iran", "TR": "Türkiye", "PL": "Poland",
    "SE": "Sweden", "NO": "Norway", "DK": "Denmark", "FI": "Finland", "BE": "Belgium", "CH": "Switzerland",
    "AT": "Austria", "IE": "Ireland", "CZ": "Czechia", "RU": "Russia", "UA": "Ukraine", "SA": "Saudi Arabia",
    "AE": "United Arab Emirates", "EG": "Egypt", "ZA": "South Africa", "MY": "Malaysia", "TH": "Thailand",
    "VN": "Vietnam", "ID": "Indonesia", "TW": "Taiwan", "HK": "Hong Kong", "NZ": "New Zealand", "MX": "Mexico",
    "CL": "Chile", "AR": "Argentina", "CO": "Colombia", "GR": "Greece", "HU": "Hungary", "RO": "Romania",
    "SK": "Slovakia", "SI": "Slovenia", "HR": "Croatia", "RS": "Serbia", "IL": "Israel", "PK": "Pakistan",
    "BD": "Bangladesh", "QA": "Qatar", "KW": "Kuwait", "MA": "Morocco", "TN": "Tunisia", "NG": "Nigeria",
    "LT": "Lithuania", "LV": "Latvia", "EE": "Estonia", "LU": "Luxembourg", "CY": "Cyprus", "IS": "Iceland",
}


def country(code: str | None) -> str:
    return COUNTRIES.get(code or "", code or "?")


def _short(openalex_id: str | None) -> str | None:
    return openalex_id.rsplit("/", 1)[-1] if openalex_id else None


def save_work(con, paper_id: int, work: dict) -> int:
    """Store a paper's authors and affiliations from its OpenAlex record. Returns the number of authors."""
    rows = work.get("authorships") or []
    with con:
        con.execute("DELETE FROM paper_author_institutions WHERE paper_id = ?", (paper_id,))
        con.execute("DELETE FROM paper_authors WHERE paper_id = ?", (paper_id,))
        for pos, a in enumerate(rows, start=1):
            au = a.get("author") or {}
            aid = _short(au.get("id")) or f"name:{(au.get('display_name') or a.get('raw_author_name') or '?').lower()}"
            name = au.get("display_name") or a.get("raw_author_name") or "?"
            con.execute("INSERT INTO authors (id, name, orcid) VALUES (?, ?, ?) ON CONFLICT (id) DO UPDATE SET "
                        "name = excluded.name, orcid = coalesce(excluded.orcid, authors.orcid)",
                        (aid, name, (au.get("orcid") or "").rsplit("/", 1)[-1] or None))
            con.execute("INSERT INTO paper_authors (paper_id, position, author_id, role, corresponding) VALUES (?, ?, ?, ?, ?)",
                        (paper_id, pos, aid, a.get("author_position"), int(bool(a.get("is_corresponding")))))
            for inst in a.get("institutions") or []:
                iid = _short(inst.get("id"))
                if not iid:
                    continue
                con.execute("INSERT INTO institutions (id, name, country, type) VALUES (?, ?, ?, ?) ON CONFLICT (id) "
                            "DO UPDATE SET name = excluded.name, country = excluded.country, type = excluded.type",
                            (iid, inst.get("display_name") or "?", inst.get("country_code"), inst.get("type")))
                con.execute("INSERT OR IGNORE INTO paper_author_institutions (paper_id, position, institution_id) "
                            "VALUES (?, ?, ?)", (paper_id, pos, iid))
        con.execute("UPDATE papers SET authors_on = ? WHERE id = ?", (datetime.date.today().isoformat(), paper_id))
    return len(rows)


def to_do(con) -> list[int]:
    """Papers with a DOI whose authors haven't been looked up."""
    return [r[0] for r in con.execute("SELECT id FROM papers WHERE authors_on IS NULL AND doi IS NOT NULL ORDER BY id")]


def lookup(con, ids: list[int], log=print, progress=None, should_stop=None) -> dict:
    """Fetch each paper's OpenAlex record (most are cached already) and store its authors."""
    from . import parallel
    rows = [dict(r) for r in con.execute(
        f"SELECT id, slug, doi FROM papers WHERE doi IS NOT NULL AND id IN ({','.join('?' * len(ids))})", ids)] if ids else []
    stats = {"done": 0, "not_found": 0, "error": 0, "stopped": 0}
    log(f"Looking up authors for {len(rows)} paper(s) in OpenAlex")
    done = 0

    def save(r, work):
        nonlocal done
        done += 1
        if isinstance(work, Exception):
            stats["error"] += 1
            log(f"{r['slug'][:50]}: not looked up ({work.__class__.__name__}: {work})")
        elif not work:
            stats["not_found"] += 1
            with con:   # OpenAlex doesn't know this DOI: note it, so it isn't asked again every time
                con.execute("UPDATE papers SET authors_on = ? WHERE id = ?", ("not found", r["id"]))
            log(f"{r['slug'][:50]}: not in OpenAlex ({r['doi']})")
        else:
            n = save_work(con, r["id"], work)
            stats["done"] += 1
            if done % 50 == 0:
                log(f"[{done}/{len(rows)}] {r['slug'][:40]}: {n} author(s)")
        if progress:
            progress(done, len(rows))

    run = parallel.run(rows, lambda r: refsmod.openalex_lookup(r["doi"]), save, workers=6, log=log,
                       should_stop=should_stop, is_negative=lambda w: not w)
    stats["stopped"] = run["stopped"]
    log(f"Authors: {stats['done']} paper(s) done, {stats['not_found']} not in OpenAlex, {stats['error']} errors"
        + (f", {stats['stopped']} not looked up (stopped)" if stats["stopped"] else ""))
    return stats


# ---------------------------------------------------------------- summaries for the Authors page

def _where(f: dict) -> tuple[str, list]:
    """Filters on papers: only those with defect examples; a year range."""
    w, params = ["1"], []
    if f.get("examples"):
        w.append("EXISTS (SELECT 1 FROM examples e WHERE e.paper_id = p.id)")
    if f.get("since"):
        w.append("p.year >= ?"); params.append(int(f["since"]))
    return " AND ".join(w), params


def top_institutions(con, f: dict, limit: int | None = 50) -> list:
    w, params = _where(f)
    extra = ""
    if f.get("country"):
        extra += " AND i.country = ?"; params.append(f["country"])
    if f.get("type"):
        extra += " AND i.type = ?"; params.append(f["type"])
    return con.execute(
        f"SELECT i.id, i.name, i.country, i.type, count(DISTINCT x.paper_id) papers, "
        f"count(DISTINCT pa.author_id) authors FROM paper_author_institutions x JOIN institutions i ON i.id = x.institution_id "
        f"JOIN papers p ON p.id = x.paper_id JOIN paper_authors pa ON pa.paper_id = x.paper_id AND pa.position = x.position "
        f"WHERE {w}{extra} GROUP BY i.id ORDER BY papers DESC, i.name" + (f" LIMIT {int(limit)}" if limit else ""),
        params).fetchall()


def top_authors(con, f: dict, limit: int | None = 50) -> list:
    """Authors by number of papers, each with the institution they're most often listed under."""
    w, params = _where(f)
    extra = ""
    if f.get("country") or f.get("type"):
        sub = ["x.paper_id = pa.paper_id", "x.position = pa.position"]
        if f.get("country"):
            sub.append("i.country = ?"); params.append(f["country"])
        if f.get("type"):
            sub.append("i.type = ?"); params.append(f["type"])
        extra = (" AND EXISTS (SELECT 1 FROM paper_author_institutions x JOIN institutions i ON i.id = x.institution_id "
                 f"WHERE {' AND '.join(sub)})")
    rows = con.execute(
        f"SELECT a.id, a.name, a.orcid, count(DISTINCT pa.paper_id) papers, sum(pa.role = 'first') first_author, "
        f"sum(pa.corresponding) corresponding FROM paper_authors pa JOIN authors a ON a.id = pa.author_id "
        f"JOIN papers p ON p.id = pa.paper_id WHERE {w}{extra} GROUP BY a.id ORDER BY papers DESC, first_author DESC, a.name"
        + (f" LIMIT {int(limit)}" if limit else ""), params).fetchall()
    out = []
    for r in rows:
        home = con.execute(
            "SELECT i.name, i.country FROM paper_authors pa JOIN paper_author_institutions x ON x.paper_id = pa.paper_id "
            "AND x.position = pa.position JOIN institutions i ON i.id = x.institution_id WHERE pa.author_id = ? "
            "GROUP BY i.id ORDER BY count(*) DESC LIMIT 1", (r["id"],)).fetchone()
        out.append(dict(r) | {"home": home["name"] if home else None, "home_country": home["country"] if home else None})
    return out


def countries(con, f: dict) -> list:
    w, params = _where(f)
    return con.execute(
        f"SELECT i.country, count(DISTINCT x.paper_id) papers FROM paper_author_institutions x JOIN institutions i "
        f"ON i.id = x.institution_id JOIN papers p ON p.id = x.paper_id WHERE {w} AND i.country IS NOT NULL "
        f"GROUP BY i.country ORDER BY papers DESC", params).fetchall()


def papers_of(con, institution: str | None = None, author: str | None = None) -> list:
    if institution:
        sql = ("SELECT DISTINCT p.slug, p.title, p.year, (SELECT count(*) FROM examples e WHERE e.paper_id = p.id) n "
               "FROM paper_author_institutions x JOIN papers p ON p.id = x.paper_id WHERE x.institution_id = ? "
               "ORDER BY p.year DESC, p.title")
        return con.execute(sql, (institution,)).fetchall()
    sql = ("SELECT DISTINCT p.slug, p.title, p.year, pa.role, (SELECT count(*) FROM examples e WHERE e.paper_id = p.id) n "
           "FROM paper_authors pa JOIN papers p ON p.id = pa.paper_id WHERE pa.author_id = ? ORDER BY p.year DESC, p.title")
    return con.execute(sql, (author,)).fetchall()


def authors_at(con, institution: str) -> list:
    return con.execute(
        "SELECT a.id, a.name, count(DISTINCT x.paper_id) papers FROM paper_author_institutions x JOIN paper_authors pa "
        "ON pa.paper_id = x.paper_id AND pa.position = x.position JOIN authors a ON a.id = pa.author_id "
        "WHERE x.institution_id = ? GROUP BY a.id ORDER BY papers DESC, a.name", (institution,)).fetchall()
