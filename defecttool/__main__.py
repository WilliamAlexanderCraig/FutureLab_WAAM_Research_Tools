"""Command line: python -m defecttool <command> ...

  init                      create the database and load the vocabulary
  add PDF [PDF ...]         copy PDFs into data/pdfs and extract their text
  prompt SLUG               print the extraction instructions for one paper
  check SLUG                check a draft's quotes without saving anything
  support-sheet SLUG|--all  write a review sheet for judging whether quotes support claims
  ingest SLUG | --all       check drafts and load them into the database
  search [filters]          find defect examples (see --help)
  summary                   counts by defect, material and sensor
  refs STEP SLUG|--all      reference lists: extract, resolve (find DOIs + open-access links),
                            download (open-access PDFs only), status,
                            candidates (downloaded refs not yet papers, with relevance),
                            add --ids 1,2 | --suggested (turn downloaded refs into papers)
  pile STEP                 the suggested pile: scan (check every reference's title), list,
                            fetch --ids 1,2 | --all (find + download free PDFs), add --ids | --all, dismiss --ids,
                            inbox (match PDFs in data/inbox to the pile), attach --ids N --file your-copy.pdf
  websearch "WORDS"         search OpenAlex for papers (--limit, --from-year, --oa, --add: put suggested ones on the pile)
  local-examples            rebuild the worked examples local models are shown (prompts/local_examples.md)
  ocr SLUG | --scanned      read scanned PDFs (no text layer) with OCR (Tesseract), then they can be extracted
  extract SLUG|--pending    extract defect examples (--backend claude|claude-batch|lmstudio; --estimate: cost only;
                            --workers N); extract --collect / --batch-status for batches
  serve [--port 5050]       open the web explorer at http://127.0.0.1:5050
"""

from __future__ import annotations

import argparse
import shutil
import sys
from pathlib import Path

from . import DB_PATH, DRAFT_DIR, PDF_DIR, TEXT_DIR
from . import db, drafts, ingest, pdftext, support
from .vocab import Vocab


def cmd_init(args, vocab):
    con = db.connect()
    db.init(con, vocab)
    n = con.execute("SELECT count(*) FROM terms").fetchone()[0]
    print(f"Database ready at {DB_PATH} ({n} vocabulary terms).")


def cmd_add(args, vocab):
    PDF_DIR.mkdir(parents=True, exist_ok=True)
    for src in map(Path, args.pdfs):
        dest = PDF_DIR / src.name
        if src.resolve() != dest.resolve():
            shutil.copy2(src, dest)
        out = pdftext.extract(dest)
        slug = pdftext.slug_for(dest)
        n = len(pdftext.read_pages(out))
        print(f"{slug}\n  {n} pages -> {out.relative_to(TEXT_DIR.parent.parent)}"
              f"\n  next: write data/drafts/{slug}.json (python -m defecttool prompt {slug})")


def cmd_prompt(args, vocab):
    text_file = TEXT_DIR / f"{args.slug}.txt"
    pdfs = [p for p in PDF_DIR.glob("*.pdf") if pdftext.slug_for(p) == args.slug]
    print(drafts.build_prompt(vocab, pdfs[0].name if pdfs else "?"))
    print(f"\n## Paper text\n\nRead it from: {text_file}")


def cmd_check(args, vocab):
    _, _, _, report = ingest.check(args.slug, vocab)
    print(report)


def cmd_support_sheet(args, vocab):
    support.SUPPORT_DIR.mkdir(parents=True, exist_ok=True)
    slugs = [p.stem for p in sorted(DRAFT_DIR.glob("*.json"))] if args.all else [args.slug]
    for slug in slugs:
        draft = drafts.load(DRAFT_DIR / f"{slug}.json")
        out = support.SUPPORT_DIR / f"{slug}.sheet.md"
        out.write_text(support.sheet(slug, draft, ingest.pages_for(slug, draft), vocab))
        have = "verdicts exist" if (support.SUPPORT_DIR / f"{slug}.json").exists() else "no verdicts yet"
        print(f"{out.relative_to(DRAFT_DIR.parent.parent)} ({have})")


def cmd_ingest(args, vocab):
    con = db.connect()
    db.init(con, vocab)
    slugs = [p.stem for p in sorted(DRAFT_DIR.glob("*.json"))] if args.all else [args.slug]
    for slug in slugs:
        report, checks, structure = ingest.ingest(con, slug, vocab)
        if structure:
            print(f"{slug}: NOT ingested ({len(structure)} structure errors, see data/reports/{slug}.md)")
        else:
            v = sum(c.status == "verified" for c in checks)
            fl = sum(c.status == "flagged" for c in checks)
            sk = sum(c.status == "skipped" for c in checks)
            print(f"{slug}: {v + fl} examples ({v} verified, {fl} flagged)"
                  + (f", {sk} skipped as outside wire-fed scope" if sk else ""))


def _resolve(vocab, kind, value):
    return vocab.canonical(kind, value) or value


def cmd_search(args, vocab):
    con = db.connect()
    where, params = [], []
    if args.defect:
        where.append("o.defect = ?"); params.append(_resolve(vocab, "defect", args.defect))
    if args.material:
        where.append("o.material = ?"); params.append(_resolve(vocab, "material", args.material))
    if args.process:
        where.append("o.process = ?"); params.append(_resolve(vocab, "process", args.process))
    if args.origin:
        where.append("o.origin = ?"); params.append(args.origin)
    if args.verified_only:
        where.append("o.status = 'verified'")
    if args.sensor or args.timing or args.category:
        sub, sp = ["d.example_id = o.example_id", "d.purpose = 'detection'", "d.result IN ('detected', 'partial')",
                   "d.support <> 'unsupported'"], []
        if args.sensor:
            sub.append("d.sensor = ?"); sp.append(_resolve(vocab, "sensor", args.sensor))
        if args.timing:
            sub.append("d.timing = ?"); sp.append(args.timing)
        if args.category:
            sub.append("d.sensor_category = ?"); sp.append(args.category)
        where.append(f"EXISTS (SELECT 1 FROM detection_overview d WHERE {' AND '.join(sub)})"); params += sp
    sql = "SELECT * FROM example_overview o" + (f" WHERE {' AND '.join(where)}" if where else "") + \
          " ORDER BY o.defect, o.material, o.year"
    rows = con.execute(sql, params).fetchall()
    if not rows:
        print("No matching examples."); return
    for r in rows:
        sensors = "; ".join(f"{label}: {r[col]}" for col, label in
                            [("in_situ_sensors", "in-situ"), ("between_layer_sensors", "between layers"),
                             ("post_print_sensors", "post-print")] if r[col])
        print(f"[{r['status']}] {r['defect']} | {r['material'] or '?'} | {r['process'] or '?'} | {r['origin']}")
        print(f"    {r['paper']} ({r['year']})")
        if r["mechanism"]:
            print(f"    mechanism: {r['mechanism']}")
        if sensors:
            print(f"    detected by: {sensors}")
        if r["missed_by"]:
            print(f"    missed by: {r['missed_by']}")
    print(f"\n{len(rows)} example(s)")


def cmd_summary(args, vocab):
    con = db.connect()
    for title, sql in [
        ("Examples by defect", "SELECT defect, count(*) n FROM example_overview GROUP BY defect ORDER BY n DESC"),
        ("Examples by material", "SELECT coalesce(material, '?') m, count(*) n FROM example_overview GROUP BY m ORDER BY n DESC"),
        ("Detections by sensor (detected, any timing)",
         "SELECT sensor, timing, count(*) n FROM detection_overview WHERE purpose = 'detection' "
         "AND result IN ('detected', 'partial') GROUP BY sensor, timing ORDER BY n DESC"),
        ("Provisional terms (not in vocab yet)", "SELECT kind, name, '' FROM terms WHERE provisional = 1"),
    ]:
        print(f"\n{title}")
        rows = con.execute(sql).fetchall()
        for r in rows:
            print("  " + " | ".join(str(x) for x in r if x != ""))
        if not rows:
            print("  (none)")


def cmd_refs(args, vocab):
    from . import refs
    con = db.connect()
    db.init(con, vocab)
    slug = None if args.all else args.slug
    if args.step == "extract":
        for s, n, d in refs.extract(con, slug):
            print(f"{n:4d} references ({d:3d} with a printed DOI)  {s}")
    elif args.step == "resolve":
        refs.resolve(con, slug, args.limit)
    elif args.step == "download":
        refs.download(con, slug, args.limit, args.dry_run)
    elif args.step == "candidates":
        for c in refs.candidates(con, slug):
            r, rel = c["ref"], c["rel"]
            print(f"{'SUGGESTED' if rel['suggested'] else '         '} id={r['id']:<4} {(r['title'] or r['text'])[:80]}"
                  f"  [{', '.join(rel['core'] + rel['topics'])}]")
        return
    elif args.step == "add":
        if args.ids:
            ids = [int(x) for x in args.ids.split(",")]
        elif args.suggested:
            ids = [c["ref"]["id"] for c in refs.candidates(con, slug) if c["rel"]["suggested"]]
        else:
            sys.exit("refs add needs --ids 12,34 or --suggested")
        for ref_id in ids:
            refs.add_as_paper(con, ref_id)
        return
    rows = refs.status_counts(con)
    print("\nreferences | have DOI | open-access found | downloaded | closed | no DOI | failed | not looked up | paper")
    tot = [0] * 8
    for r in rows:
        vals = [r[k] or 0 for k in ("total", "doi", "oa", "got", "closed", "nodoi", "failed", "todo")]
        tot = [a + b for a, b in zip(tot, vals)]
        print(" ".join(f"{v:>5}" for v in vals), " ", r["slug"][:55])
    print(" ".join(f"{v:>5}" for v in tot), "  TOTAL")


def cmd_extract(args, vocab):
    from . import extract, batches
    con = db.connect()
    db.init(con, vocab)
    if args.batch_status:
        rows = batches.status()
        for b in rows:
            done = b["succeeded"] + b["errored"] + b["canceled"] + b["expired"]
            print(f"{b['id']}  {b['state']:<11} {done}/{b['papers']} finished  submitted {b['submitted']}")
        if not rows:
            print("No open batches.")
        return
    if args.collect:
        batches.collect(con, vocab)
        return
    if not (args.slug or args.pending):
        sys.exit("extract needs SLUG, --pending, --collect or --batch-status")
    slugs = [r["slug"] for r in con.execute("SELECT slug FROM papers WHERE extracted = 0 ORDER BY slug")] \
        if args.pending else [args.slug]
    tokens, cost = extract.estimate(slugs)
    if args.backend == "lmstudio":
        from . import localllm
        extract.load_dotenv()
        st = localllm.status()
        model = localllm.pick_model(st) if st["reachable"] else None
        if not model:
            desc = "none (LM Studio not running or no model loaded)"
        elif model.get("context"):
            desc = f"{model['id']} (context {model['context']:,} tokens)"
        else:
            desc = model["id"]
        print(f"{len(slugs)} paper(s), ~{tokens:,} input tokens, local model: {desc}")
    else:
        print(f"{len(slugs)} paper(s), ~{tokens:,} input tokens, estimated ${cost:.2f} on {extract.MODEL}")
    if args.estimate or not slugs:
        return
    if args.backend == "claude-batch":
        print(f"Batch price: about ${cost / 2:.2f}")
        if not args.estimate and slugs:
            batches.submit(con, slugs, vocab)
        return
    if args.backend == "claude" and not extract.has_credentials():
        sys.exit("No Claude API credentials. Put ANTHROPIC_API_KEY=... in the .env file in this folder (see README).")
    extract.extract_many(con, slugs, vocab, backend=args.backend, workers=args.workers)


def cmd_pile(args, vocab):
    from . import pile
    con = db.connect()
    db.init(con, vocab)
    ids = [int(x) for x in args.ids.split(",")] if args.ids else None
    if args.step == "scan":
        pile.scan_references(con)
    elif args.step == "inbox":
        from . import finders
        finders.match_inbox(con)
        pile.tidy(con)
    elif args.step == "tidy":
        pile.tidy(con)
    elif args.step == "attach":
        from . import finders
        if not (ids and len(ids) == 1 and args.file):
            sys.exit("pile attach needs --ids N --file path/to/your-copy.pdf")
        print(finders.attach(con, ids[0], Path(args.file), f"by hand: {Path(args.file).name}"))
    elif args.step == "list":
        rows = pile.listing(con, args.status, focus=args.focus)
        for r in rows[: args.limit or None]:
            rel = r["rel"]
            print(f"#{r['id']:<5} {r['status']:<15} cited by {len(r['cited'])}  {r['title'][:90]}"
                  f"  [{', '.join(rel.get('core', []) + rel.get('topics', []))}]")
        print(f"{len(rows)} item(s); counts: {pile.counts(con)}")
    elif args.step in ("fetch", "add", "dismiss"):
        if not ids and args.all:
            want = {"fetch": "suggested", "add": "downloaded", "dismiss": None}[args.step]
            ids = [r["id"] for r in pile.listing(con, want or "suggested", focus=args.focus)][: args.limit or None]
        if not ids:
            sys.exit(f"pile {args.step} needs --ids 12,34 (or --all)")
        if args.step == "fetch":
            pile.fetch(con, ids, workers=args.workers)
        elif args.step == "add":
            pile.add_papers(con, ids)
        else:
            print(f"dismissed {pile.set_status(con, ids, 'dismissed')}")


def cmd_websearch(args, vocab):
    from . import pile
    con = db.connect()
    db.init(con, vocab)
    res = pile.search_web(con, args.words, limit=args.limit, from_year=args.from_year, oa_only=args.oa, sort=args.sort)
    print(f"{res['total']:,} matches on OpenAlex; first {len(res['results'])}:")
    for i, r in enumerate(res["results"]):
        mark = "in db" if r["in_db"] else "pile" if r["pile_id"] else "SUGG" if r["rel"]["suggested"] else ""
        print(f"{i:3d} {mark:<5} {r['year'] or '':<5} {'free' if r['pdf_urls'] else '    '} {r['title'][:95]}")
    if args.add:
        added, skipped = pile.add_search_results(con, [r for r in res["results"] if r["rel"]["suggested"]], args.words)
        print(f"put {added} suggested result(s) on the pile ({skipped} already there or in the database)")


def cmd_ocr(args, vocab):
    from . import ocr
    con = db.connect()
    db.init(con, vocab)
    slugs = ocr.unreadable_papers(con) if args.scanned else [args.slug]
    if args.scanned:
        print(f"{len(slugs)} paper(s) without readable text")
    for slug in slugs:
        ocr.reread_paper(con, slug)


def cmd_local_examples(args, vocab):
    from . import localprompt
    con = db.connect()
    db.init(con, vocab)
    text = localprompt.build_examples(con)
    guide = localprompt.category_guide(vocab)
    print(f"Wrote {localprompt.EXAMPLES_FILE} ({text.count('### Example')} worked examples). Local models now get "
          f"~{(len(text) + len(guide)) / 3.5:,.0f} extra tokens of guide and examples (LMSTUDIO_GUIDE=0 turns it off).")


def cmd_serve(args, vocab):
    from .web import app
    con = db.connect()
    db.init(con, vocab)  # creates any new tables (e.g. the suggested pile) before the read-only pages open
    slugs = [r[0] for r in con.execute("SELECT slug FROM papers")]
    con.close()
    import threading
    from . import ocr
    threading.Thread(target=ocr.warm, args=(slugs,), daemon=True).start()   # so the first pages are quick too
    from .web import start_adjacent_scheduler
    start_adjacent_scheduler()      # runs due adjacent-field searches if "automatic" is switched on (off by default)
    print(f"Paper Defects Explorer on http://127.0.0.1:{args.port}  (Ctrl+C to stop)")
    app.run(host="127.0.0.1", port=args.port, debug=False)


def cmd_mcp(args, vocab):
    from .mcpserver import main as mcp_main
    mcp_main()


def main(argv=None):
    p = argparse.ArgumentParser(prog="defecttool", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("init")
    a = sub.add_parser("add"); a.add_argument("pdfs", nargs="+")
    a = sub.add_parser("prompt"); a.add_argument("slug")
    a = sub.add_parser("check"); a.add_argument("slug")
    a = sub.add_parser("ingest"); g = a.add_mutually_exclusive_group(required=True)
    g.add_argument("slug", nargs="?"); g.add_argument("--all", action="store_true")
    a = sub.add_parser("support-sheet"); g = a.add_mutually_exclusive_group(required=True)
    g.add_argument("slug", nargs="?"); g.add_argument("--all", action="store_true")
    a = sub.add_parser("search")
    a.add_argument("--defect"); a.add_argument("--material"); a.add_argument("--process")
    a.add_argument("--sensor"); a.add_argument("--category", help="sensor category, e.g. acoustic, thermal, optical")
    a.add_argument("--timing", choices=["in_situ", "between_layers", "post_print"])
    a.add_argument("--origin", choices=["induced", "natural", "unclear"])
    a.add_argument("--verified-only", action="store_true")
    sub.add_parser("summary")
    a = sub.add_parser("refs", help="reference lists: extract | resolve | download | status")
    a.add_argument("step", choices=["extract", "resolve", "download", "status", "candidates", "add"])
    g = a.add_mutually_exclusive_group(required=True)
    g.add_argument("slug", nargs="?"); g.add_argument("--all", action="store_true")
    a.add_argument("--limit", type=int); a.add_argument("--dry-run", action="store_true")
    a.add_argument("--ids", help="for 'add': comma-separated reference ids (see 'candidates')")
    a.add_argument("--suggested", action="store_true", help="for 'add': add every suggested candidate")
    a = sub.add_parser("extract", help="extract defect examples with the Claude API")
    g = a.add_mutually_exclusive_group(required=False)
    g.add_argument("slug", nargs="?"); g.add_argument("--pending", action="store_true", help="every paper needing extraction")
    g.add_argument("--collect", action="store_true", help="save the results of finished batches")
    g.add_argument("--batch-status", action="store_true", help="how far the open batches have got")
    a.add_argument("--estimate", action="store_true", help="only show the token and cost estimate")
    a.add_argument("--backend", choices=["claude", "claude-batch", "lmstudio"], default="claude",
                   help="claude (Claude API, several at once; default), claude-batch (Batch API: half price, "
                        "results within ~1 h; then --collect) or lmstudio (local LLM served by LM Studio)")
    a.add_argument("--workers", type=int, help="papers sent at once with --backend claude (default 4, or EXTRACT_WORKERS)")
    a = sub.add_parser("pile", help="the suggested pile")
    a.add_argument("step", choices=["scan", "list", "fetch", "add", "dismiss", "inbox", "attach", "tidy"])
    a.add_argument("--file", help="for 'attach': a PDF you got yourself")
    a.add_argument("--workers", type=int, help="for 'fetch': parallel lookups (default 6, or PILE_WORKERS)")
    a.add_argument("--ids"); a.add_argument("--all", action="store_true"); a.add_argument("--limit", type=int)
    a.add_argument("--status", default="suggested", help="for 'list': suggested, downloaded, nofree, added, dismissed, all")
    a.add_argument("--focus", action="store_true", help="only items with defect or sensing topics")
    a = sub.add_parser("websearch", help="search OpenAlex for papers")
    a.add_argument("words"); a.add_argument("--limit", type=int, default=25); a.add_argument("--from-year", type=int)
    a.add_argument("--oa", action="store_true", help="free-to-read only")
    a.add_argument("--sort", choices=["relevance", "newest", "most cited"], default="relevance")
    a.add_argument("--add", action="store_true", help="put the suggested results on the pile")
    a = sub.add_parser("ocr", help="read scanned PDFs (pages without a text layer) with OCR")
    g = a.add_mutually_exclusive_group(required=True)
    g.add_argument("slug", nargs="?"); g.add_argument("--scanned", action="store_true", help="every paper without readable text")
    sub.add_parser("local-examples", help="rebuild the worked examples shown to local models (prompts/local_examples.md)")
    a = sub.add_parser("serve"); a.add_argument("--port", type=int, default=5050)
    sub.add_parser("mcp", help="the MCP link: lets an AI app (e.g. the Claude desktop chat) use the explorer (stdin/stdout)")
    args = p.parse_args(argv)
    vocab = Vocab.load()
    {"init": cmd_init, "add": cmd_add, "prompt": cmd_prompt, "check": cmd_check, "ingest": cmd_ingest,
     "support-sheet": cmd_support_sheet, "search": cmd_search, "summary": cmd_summary,
     "serve": cmd_serve, "refs": cmd_refs, "extract": cmd_extract, "pile": cmd_pile,
     "websearch": cmd_websearch, "ocr": cmd_ocr, "local-examples": cmd_local_examples, "mcp": cmd_mcp}[args.cmd](args, vocab)


if __name__ == "__main__":
    sys.exit(main())
