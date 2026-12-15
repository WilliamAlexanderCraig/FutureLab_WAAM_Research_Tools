import json
import sqlite3
import unittest
import unittest.mock
from pathlib import Path

from defecttool import db, pile
from defecttool.refs import screen
from defecttool.vocab import Vocab


def memory_db():
    con = sqlite3.connect(":memory:")
    con.row_factory = sqlite3.Row
    db.init(con, Vocab.load())
    return con


class TitleCheck(unittest.TestCase):
    def test_journal_names_taken_out(self):
        t = pile.match_text("Smith J (2019) Microstructure of a steel. Additive Manufacturing 21 (2018) 298-306")
        self.assertNotIn("Additive Manufacturing", t)
        self.assertNotIn("Welding in the World", pile.match_text("A. B, Some title. Welding in the World, 2020. 64(8)"))
        self.assertNotIn("Sensors", pile.match_text("Cayo, E. A title. Sensors 2009, 9, 7150"))

    def test_title_words_kept(self):
        t = pile.match_text("Treutler, K. The Current State of Research of Wire Arc Additive Manufacturing (WAAM): A Review. Appl. Sci. 2021")
        self.assertIn("Wire Arc Additive Manufacturing (WAAM)", t)

    def test_published_in_a_waam_journal_is_not_enough(self):
        ref = "Simonyan K. Very deep convolutional networks for image recognition. Additive Manufacturing 21 (2018) 1-9"
        self.assertTrue(screen(ref)["core"])                      # raw text mentions additive manufacturing...
        self.assertFalse(screen(pile.match_text(ref))["suggested"])  # ...but only as the journal

    def test_weld_sensing_is_suggested(self):
        self.assertTrue(screen("Control of the welding process using infrared sensors")["suggested"])
        self.assertTrue(screen("Using the multi-wire GMAW processes for controlling the formation of humping")["suggested"])
        self.assertFalse(screen("Laser welding monitoring with a photodiode")["suggested"])
        self.assertFalse(screen("Recrystallization mechanisms during friction stir welding of aluminum alloys")["suggested"])
        self.assertFalse(screen("S. Kou, Welding Metallurgy, 2nd ed., John Wiley & Sons, 2002")["suggested"])

    def test_wire_based_ded_counts_as_arc(self):
        s = screen("Monitoring and flaw detection during wire-based directed energy deposition using in-situ acoustic sensing")
        self.assertEqual(s["scope"], "wire-arc")
        self.assertTrue(s["suggested"])

    def test_year(self):
        self.assertEqual(pile.year_of("Shen C (2017) Influences of deposition current. Int J Adv Manuf Technol 88:2009–2018"), 2017)
        self.assertEqual(pile.year_of("Qi, Z. Title. Mater. Lett. 2018, 233, 348–350."), 2018)


class Scan(unittest.TestCase):
    def setUp(self):
        self.con = memory_db()
        c = self.con
        c.execute("INSERT INTO papers (id, slug, title) VALUES (1, 'paper-a', 'Paper A'), (2, 'paper-b', 'Paper B'), "
                  "(3, 'in-db', 'Porosity in wire arc additive manufacturing of aluminium alloys')")
        refs = [
            (1, 1, "Lopez A, Bacelar R (2018) Non-destructive testing application of radiography and ultrasound for wire and arc additive manufacturing. Addit Manuf 21:298-306"),
            (2, 1, "A. Lopez, R. Bacelar, Non-destructive testing application of radiography and ultrasound for wire and arc additive manufacturing, Additive Manufacturing 21 (2018) 298-306"),
            (2, 2, "K. He, Deep residual learning for image recognition, CVPR 2016"),
            (1, 2, "Derekar K. Porosity in wire arc additive manufacturing of aluminium alloys. Addit Manuf 2021"),
        ]
        for paper_id, n, text in refs:
            c.execute("INSERT INTO refs (paper_id, n, text) VALUES (?, ?, ?)", (paper_id, n, text))
        c.commit()

    def test_two_printings_become_one_item_cited_by_both(self):
        stats = pile.scan_references(self.con, log=lambda m: None)
        rows = pile.listing(self.con, "all")
        self.assertEqual(len(rows), 1)
        self.assertEqual(sorted(rows[0]["cited"]), ["paper-a", "paper-b"])
        self.assertEqual(stats["already_papers"], 1)   # the porosity paper is in the database already

    def test_rescan_keeps_dismissed(self):
        pile.scan_references(self.con, log=lambda m: None)
        pid = pile.listing(self.con, "all")[0]["id"]
        pile.set_status(self.con, [pid], "dismissed")
        pile.scan_references(self.con, log=lambda m: None)
        self.assertEqual([r["status"] for r in pile.listing(self.con, "all")], ["dismissed"])

    def test_search_result_fills_in_a_reference_printed_without_doi(self):
        pile.scan_references(self.con, log=lambda m: None)
        result = {"doi": "10.1016/j.addma.2018.03.020", "title": "Non-destructive testing application of radiography "
                  "and ultrasound for wire and arc additive manufacturing", "year": 2018, "authors": ["A. Lopez"],
                  "venue": "Additive Manufacturing", "is_oa": 1, "pdf_urls": [], "in_db": None,
                  "rel": screen("non-destructive testing wire and arc additive manufacturing")}
        added, skipped = pile.add_search_results(self.con, [result], "waam ndt")
        self.assertEqual((added, skipped), (0, 1))
        row = pile.listing(self.con, "all")[0]
        self.assertEqual(row["doi"], "10.1016/j.addma.2018.03.020")
        self.assertEqual(json.loads(row["authors"]), ["A. Lopez"])


if __name__ == "__main__":
    unittest.main()


class SearchPaging(unittest.TestCase):
    def fake_openalex(self, total):
        calls = []

        def get(url, max_age=None):
            import urllib.parse
            q = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(url).query))
            calls.append(q)
            page, per = int(q["page"]), int(q["per-page"])
            start = (page - 1) * per
            n = max(0, min(per, total - start))
            return {"meta": {"count": total}, "results": [
                {"id": f"W{i}", "doi": f"https://doi.org/10.1/w{i}", "title": f"Porosity monitoring in wire arc additive manufacturing {i}"}
                for i in range(start, start + n)]}
        return get, calls

    def test_500_results_come_in_pages_of_200(self):
        con = memory_db()
        get, calls = self.fake_openalex(total=10000)
        with unittest.mock.patch.object(pile.refsmod, "_get_json", get):
            res = pile.search_web(con, "waam porosity", limit=500)
        self.assertEqual(len(res["results"]), 500)
        self.assertEqual([c["page"] for c in calls], ["1", "2", "3"])
        self.assertTrue(all(c["per-page"] == "200" for c in calls))

    def test_stops_when_openalex_runs_out(self):
        con = memory_db()
        get, calls = self.fake_openalex(total=230)
        with unittest.mock.patch.object(pile.refsmod, "_get_json", get):
            res = pile.search_web(con, "waam porosity", limit=500)
        self.assertEqual((len(res["results"]), len(calls)), (230, 2))

    def test_hide_known_leaves_out_pile_and_database(self):
        con = memory_db()
        con.execute("INSERT INTO papers (slug, title, doi) VALUES ('a', 'Paper A', '10.1/w0')")
        con.execute("INSERT INTO pile (doi, title, source, match_text) VALUES ('10.1/w1', 't', 'web search', 't')")
        con.commit()
        get, _ = self.fake_openalex(total=5)
        with unittest.mock.patch.object(pile.refsmod, "_get_json", get):
            shown = pile.search_web(con, "q", limit=25)
            hidden = pile.search_web(con, "q", limit=25, hide_known=True)
        self.assertEqual(len(shown["results"]), 5)
        self.assertEqual((len(hidden["results"]), hidden["hidden"]), (3, 2))


class Extractors(unittest.TestCase):
    def test_labels(self):
        from defecttool.db import label_of
        self.assertEqual(label_of("claude-opus-5-5 via Claude API"), ("claude", "Claude"))
        self.assertEqual(label_of("claude-opus-5-5 via Claude Batch API"), ("claude-batch", "Claude (batch)"))
        self.assertEqual(label_of("google/gemma-4-26b-a4b via LM Studio (local)"),
                         ("local:gemma-4-26b-a4b", "gemma-4-26b-a4b (local)"))
        self.assertEqual(label_of("by hand in Claude Code")[0], "hand")
        self.assertEqual(label_of(None, 0), ("none", "not extracted"))

    def test_backfill_from_drafts(self):
        import json, tempfile
        from pathlib import Path
        from defecttool import db as dbmod
        con = memory_db()
        con.execute("INSERT INTO papers (slug, title, extracted) VALUES ('a', 'A', 1), ('b', 'B', 1), ('c', 'C', 0)")
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "a.json").write_text(json.dumps({"_meta": {"extractor": "x via Claude API", "date": "2026-11-27"}}))
            Path(tmp, "b.json").write_text(json.dumps({"paper": {}}))
            with unittest.mock.patch("defecttool.DRAFT_DIR", Path(tmp)):
                dbmod.backfill_extractors(con)
        got = {r["slug"]: (r["extractor"], r["extracted_on"]) for r in con.execute("SELECT * FROM papers")}
        self.assertEqual(got["a"], ("x via Claude API", "2026-11-27"))
        self.assertEqual(got["b"][0], "by hand in Claude Code")
        self.assertEqual(got["c"], (None, None))


class Tidy(unittest.TestCase):
    def setUp(self):
        self.con = memory_db()

    def add(self, id, doi, title, source="references", status="closed", year=None, cited=("p1",)):
        self.con.execute("INSERT INTO pile (id, doi, title, source, match_text, status, year, cited_by) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                         (id, doi, title, source, title, status, year, json.dumps(list(cited))))
        self.con.commit()

    def ids(self):
        return sorted(r["id"] for r in self.con.execute("SELECT id FROM pile"))

    def test_title_and_its_printed_reference_merge(self):
        self.add(1, "10.1016/j.mfglet.2022.08.008", "A digital twin implementation architecture for wire + arc additive manufacturing", cited=("p1",))
        self.add(2, None, 'D. B. Kim, G. Shao, and G. Jo, "A digital twin implementation architecture for wire + arc additive '
                          'manufacturing based on ISO 23247," Manufacturing Letters, 2022', cited=("p2",))
        pile.tidy(self.con, log=lambda m: None)
        self.assertEqual(self.ids(), [1])
        row = self.con.execute("SELECT * FROM pile").fetchone()
        self.assertEqual(sorted(json.loads(row["cited_by"])), ["p1", "p2"])

    def test_two_different_dois_never_merge(self):
        self.add(1, "10.1007/s11661-012-1444-6", "Microstructure and mechanical properties of wire and arc additive manufactured Ti-6Al-4V")
        self.add(2, "10.1016/j.jmapro.2019.09.006", "Microstructure and mechanical properties of wire and arc additive manufactured Ti-6Al-4V")
        pile.tidy(self.con, log=lambda m: None)
        self.assertEqual(self.ids(), [1, 2])

    def test_short_title_inside_a_longer_one_is_not_the_same_paper(self):
        self.add(1, "10.2478/rmzmag-2018-0015", "Wire arc additive manufacturing of mild steel")
        self.add(2, None, "Smith J (2020) High deposition wire arc additive manufacturing of mild steel: strategies and heat input effect")
        pile.tidy(self.con, log=lambda m: None)
        self.assertEqual(self.ids(), [1, 2])

    def test_years_far_apart_are_different_papers(self):
        self.add(1, None, "A. Author (2012) Defects in wire arc additive manufacturing of aluminium alloys walls and their detection", year=2012)
        self.add(2, None, "B. Writer (2021) Defects in wire arc additive manufacturing of aluminium alloys walls and their detection", year=2021)
        pile.tidy(self.con, log=lambda m: None)
        self.assertEqual(self.ids(), [1, 2])

    def test_glued_reference_cannot_join_two_papers(self):
        t1 = "Pattern recognition of weld defects detected by radiographic test images in welded joints"
        t2 = "Estimated accuracy of classification of defects detected in welded joints by radiographic tests"
        self.add(1, "10.1016/j.ndteint.2003.12.004", t1)
        self.add(2, "10.1016/j.ndteint.2004.10.007", t2)
        self.add(3, None, f"Edward G. Inspection of welded joints. ASM handbook. Silva R. {t1}. NDT&E 2004. Silva R. {t2}. NDT&E 2005")
        pile.tidy(self.con, log=lambda m: None)
        self.assertIn(1, self.ids()); self.assertIn(2, self.ids())

    def test_paper_already_in_the_database_is_marked_added(self):
        self.con.execute("INSERT INTO papers (slug, title, year) VALUES ('cong', 'Effect of arc mode in cold metal transfer process "
                         "on porosity of additively manufactured Al-6.3%Cu alloy', 2014)")
        self.add(1, None, "Cong, B., J. Ding, and S. Williams, Effect of arc mode in cold metal transfer process on porosity of "
                          "additively manufactured Al-6.3%Cu alloy. Int J Adv Manuf Technol, 2015. 76: p. 1593-1606")
        pile.tidy(self.con, log=lambda m: None)
        row = self.con.execute("SELECT status, paper_slug FROM pile").fetchone()
        self.assertEqual((row["status"], row["paper_slug"]), ("added", "cong"))


ALMEIDA_PAGE = ("INNOVATIVE PROCESS MODEL OF TI-6AL-4V ADDITIVE\nLAYER MANUFACTURING USING COLD METAL\nTRANSFER (CMT)\n"
                "P.M. Sequeira Almeida1*, S. Williams1**\n1 Welding Engineering Research Centre (WERC), Cranfield University\n"
                "ABSTRACT New approaches to modern manufacture have emerged from Additive Layer Manufacturing")
ALMEIDA_REFS = [
    "Almeida, P .S.; Williams, S. Innovative process model of Ti-6Al-4V additive layer manufacturing using cold metal "
    "transfer (CMT). In Proceedings of the Twenty-First Annual International Solid Freeform Fabrication Symposium, "
    "Austin, TX, USA, 9–11 August 2010; pp. 25–36",
    "P. S. Almeida and S. Williams: ‘Innovative process model of Ti– 6Al–4V additive layer manufacturing using cold "
    "metal transfer (CMT)’, Proc. 21st Solid Freeform Fabrication Symp., Austin, TX, USA, 2010",
    "P.M. Sequeira, P. Almeida, S. Williams, Proc. innovative process model of Ti–6Al–4V additive layer manufacturing "
    "using cold metal transfer (CMT), 21st International Solid Freeform Fabrication Symposium, Austin, TX, 2010",
]


class TitleInReference(unittest.TestCase):
    def test_finds_the_title_in_each_citation_style(self):
        for ref in ALMEIDA_REFS:
            t = pile.title_in_reference(ref, ALMEIDA_PAGE)
            self.assertIsNotNone(t, ref)
            self.assertTrue(t.lower().startswith("innovative process model") and t.endswith("(CMT)"), t)

    def test_part_of_a_different_title_is_not_a_match(self):
        page = "Experimental investigation of wire arc additively manufactured steel single-lap shear bolted connections"
        ref = "Bao S, Li Y, Ye J. Piezomagnetic Behaviour of wire arc additively manufactured steel single-lap shear bolted connections. 2023"
        self.assertIsNone(pile.title_in_reference(ref, page))

    def test_licence_text_affiliations_and_author_lists_are_not_titles(self):
        page = ("This article is an open access article distributed under the terms and conditions of the Creative "
                "Commons. Welding Engineering and Laser Processing Centre, Cranfield University, United Kingdom. "
                "Chen Shen, Zengxi Pan, Yan Ma, Dominic Cuiuri, Huijun Li")
        for ref in ["Feng, Z. This article is an open access article distributed under the terms and conditions of the",
                    "Williams, S. (2015). Welding Engineering and Laser Processing Centre, Cranfield University, UK",
                    "Chen Shen, Zengxi Pan, Yan Ma, Dominic Cuiuri, Huijun Li, Another paper on iron aluminides, 2016"]:
            self.assertIsNone(pile.title_in_reference(ref, page), ref)

    def test_the_title_must_be_near_the_top(self):
        self.assertIsNone(pile.title_in_reference(ALMEIDA_REFS[0], "x " * 1000 + ALMEIDA_PAGE))

    def test_doi_with_a_link_glued_on_is_not_a_doi(self):
        self.assertFalse(pile.DOI_OK.match("10.26153/tsw/15152.http://dx.doi.org/10.26153/tsw/15162"))
        self.assertTrue(pile.DOI_OK.match("10.1016/j.addma.2018.03.020"))


class TidyFileNamedPaper(Tidy):
    def test_paper_named_after_its_file_gets_its_title_and_its_references_are_marked(self):
        import tempfile
        from unittest import mock
        with tempfile.TemporaryDirectory() as d, mock.patch("defecttool.TEXT_DIR", Path(d)):
            (Path(d) / "2010-03-almeida.txt").write_text("=== PAGE 1 ===\n" + ALMEIDA_PAGE)
            self.con.execute("INSERT INTO papers (slug, title, pdf_file) VALUES ('2010-03-almeida', '2010-03-Almeida', 'x.pdf')")
            self.add(1, "10.26153/tsw/15152.http://dx.doi.org/10.26153/tsw/15162", ALMEIDA_REFS[0])
            self.add(2, None, ALMEIDA_REFS[1])
            self.add(3, None, ALMEIDA_REFS[2])
            self.add(4, None, "Ding, J. Thermo-mechanical analysis of wire and arc additive layer manufacturing process on large multi-layer parts. 2011")
            pile.mark_papers_you_have(self.con)
        added = {r["id"]: r["paper_slug"] for r in self.con.execute("SELECT id, paper_slug FROM pile WHERE status = 'added'")}
        self.assertEqual(added, {1: "2010-03-almeida", 2: "2010-03-almeida", 3: "2010-03-almeida"})
        title = self.con.execute("SELECT title FROM papers WHERE slug = '2010-03-almeida'").fetchone()[0]
        self.assertTrue(title.startswith("Innovative process model of Ti-6Al-4V"), title)
