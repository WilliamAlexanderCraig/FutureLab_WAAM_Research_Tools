"""Authors and institutions: storing OpenAlex authorships, counting papers per institution and author."""

import sqlite3
import unittest

from defecttool import authors, db
from defecttool.vocab import Vocab


def authorship(aid, name, insts, role="middle", corresponding=False):
    return {"author_position": role, "is_corresponding": corresponding,
            "author": {"id": f"https://openalex.org/{aid}", "display_name": name, "orcid": None},
            "institutions": [{"id": f"https://openalex.org/{i}", "display_name": n, "country_code": c, "type": t}
                             for i, n, c, t in insts]}


CRAN = ("I1", "Cranfield University", "GB", "education")
TEC = ("I2", "Tecnalia", "ES", "other")
UOW = ("I3", "University of Wollongong", "AU", "education")


class Authors(unittest.TestCase):
    def setUp(self):
        self.con = sqlite3.connect(":memory:")
        self.con.row_factory = sqlite3.Row
        db.init(self.con, Vocab.load())
        for i in (1, 2, 3):
            self.con.execute("INSERT INTO papers (id, slug, title, year, doi) VALUES (?, ?, ?, ?, ?)",
                             (i, f"p{i}", f"Paper {i}", 2018 + i, f"10.1/p{i}"))
        self.con.commit()
        # paper 1: two Cranfield authors (counts once for Cranfield); paper 2: Williams at Cranfield and Tecnalia;
        # paper 3: Wollongong only
        authors.save_work(self.con, 1, {"authorships": [
            authorship("A1", "Stewart Williams", [CRAN], "first", True), authorship("A2", "Jialuo Ding", [CRAN], "last")]})
        authors.save_work(self.con, 2, {"authorships": [
            authorship("A1", "S. Williams", [CRAN, TEC], "last"), authorship("A3", "Fernando Veiga", [TEC], "first")]})
        authors.save_work(self.con, 3, {"authorships": [authorship("A4", "Zengxi Pan", [UOW], "first")]})

    def test_a_paper_counts_once_per_institution(self):
        got = {r["name"]: r["papers"] for r in authors.top_institutions(self.con, {"type": ""})}
        self.assertEqual(got, {"Cranfield University": 2, "Tecnalia": 1, "University of Wollongong": 1})

    def test_universities_only_and_country(self):
        names = [r["name"] for r in authors.top_institutions(self.con, {"type": "education"})]
        self.assertEqual(names, ["Cranfield University", "University of Wollongong"])
        self.assertEqual([r["name"] for r in authors.top_institutions(self.con, {"country": "AU"})], ["University of Wollongong"])

    def test_authors_merge_name_variants_and_find_home(self):
        top = authors.top_authors(self.con, {})
        self.assertEqual(top[0]["name"], "S. Williams")      # the latest spelling, one person (same OpenAlex id)
        self.assertEqual(top[0]["papers"], 2)
        self.assertEqual(top[0]["first_author"], 1)
        self.assertEqual(top[0]["home"], "Cranfield University")

    def test_year_filter_and_reload_replaces(self):
        # papers are from 2019, 2020 and 2021: "2021 or later" is paper 3 alone
        self.assertEqual([r["name"] for r in authors.top_institutions(self.con, {"since": "2021"})], ["University of Wollongong"])
        authors.save_work(self.con, 3, {"authorships": []})
        self.assertEqual(self.con.execute("SELECT count(*) FROM paper_authors WHERE paper_id = 3").fetchone()[0], 0)
        self.assertEqual(authors.to_do(self.con), [])

    def test_countries(self):
        self.assertEqual({r["country"]: r["papers"] for r in authors.countries(self.con, {})}, {"GB": 2, "ES": 1, "AU": 1})
        self.assertEqual(authors.country("GB"), "United Kingdom")
        self.assertEqual(authors.country("ZZ"), "ZZ")


if __name__ == "__main__":
    unittest.main()
