import unittest

from defecttool.scope import process_family, process_in_scope, text_is_wire_arc


class Process(unittest.TestCase):
    def test_arc_processes_in_scope(self):
        for p in ["Gas Metal Arc Welding (GMAW)", "Cold Metal Transfer (CMT)", "Plasma Arc Welding (PAW)",
                  "Gas Tungsten Arc Welding (GTAW)", "pulsed MIG", "wire arc additive manufacturing",
                  "CMT-P", "laser-arc hybrid"]:
            self.assertTrue(process_in_scope(p), p)

    def test_non_arc_processes_out_of_scope(self):
        for p in ["Additive Friction Stir Deposition (AFSD)", "Selective Laser Melting (SLM)", "LPBF",
                  "Laser powder bed fusion", "Laser Metal Deposition (LMD)", "Cold spray", "Polymer FDM"]:
            self.assertFalse(process_in_scope(p), p)

    def test_wire_laser_and_eb_in_scope_and_tagged(self):
        for p in ["Laser Wire Direct Energy Deposition (LW-DED)", "Wire Laser Additive Manufacturing (WLAM)",
                  "Electron Beam Additive Manufacturing (EBAM)", "Electron beam freeform fabrication",
                  "laser metal-wire deposition"]:
            self.assertTrue(process_in_scope(p), p)
            self.assertEqual(process_family(p), "wire-beam", p)
        self.assertEqual(process_family("laser-arc hybrid"), "wire-arc")
        self.assertEqual(process_family("Laser powder bed fusion"), "out")

    def test_unknown(self):
        self.assertIsNone(process_in_scope(None))
        self.assertIsNone(process_in_scope("Not stated"))


class Text(unittest.TestCase):
    def test_titles(self):
        self.assertEqual(text_is_wire_arc("Porosity in wire arc additive manufacturing of aluminium"), (True, False))
        self.assertEqual(text_is_wire_arc("Additive friction stir deposition of AA7075"), (False, True))
        self.assertEqual(text_is_wire_arc("Monitoring gas metal arc welding by audible sound"), (True, False))


if __name__ == "__main__":
    unittest.main()


class WeldingText(unittest.TestCase):
    def test_welding_without_non_arc_counts(self):
        self.assertTrue(text_is_wire_arc("A hybrid CNN-LSTM algorithm for online defect recognition of CO2 welding")[0])
        self.assertTrue(text_is_wire_arc("Phased array roller probe for in-process inspection of multipass welds")[0])
        self.assertTrue(text_is_wire_arc("Wall fabrication by DED combining mild steel (ER70) and stainless steel")[0])

    def test_laser_or_friction_welding_does_not(self):
        self.assertFalse(text_is_wire_arc("Laser welding of titanium sheets")[0])
        self.assertFalse(text_is_wire_arc("Friction stir welding of AA6061")[0])


class Tagging(unittest.TestCase):
    def test_papers_tagged_and_left_out_of_the_matrix(self):
        import sqlite3
        from defecttool import db
        from defecttool.scope import tag_papers
        from defecttool.vocab import Vocab
        from defecttool.web import matrix
        con = sqlite3.connect(":memory:")
        con.row_factory = sqlite3.Row
        db.init(con, Vocab.load())
        con.execute("INSERT INTO papers (slug, title) VALUES ('arc', 'WAAM paper'), ('beam', 'Laser wire DED paper'), "
                    "('bare', 'Wire laser additive manufacturing of Ti-6Al-4V')")
        d = con.execute("SELECT id FROM terms WHERE kind = 'defect' AND name = 'Porosity'").fetchone()[0]
        s = con.execute("SELECT id FROM terms WHERE kind = 'sensor' AND name = 'Microphone'").fetchone()[0]
        for pid, fam in ((1, "wire-arc"), (2, "wire-beam")):
            con.execute("INSERT INTO examples (paper_id, defect_id, status, family) VALUES (?, ?, 'verified', ?)", (pid, d, fam))
            con.execute("INSERT INTO facts (example_id, kind, text, sensor_id, timing, purpose, result, support) "
                        "VALUES (?, 'detection', 'x', ?, 'in_situ', 'detection', 'detected', 'supported')", (pid, s))
        self.assertEqual(tag_papers(con), 2)                     # the beam paper, and the bare one by its title
        self.assertEqual(matrix(con, None)["total"], 2)
        self.assertEqual(matrix(con, None, nobeam=True)["total"], 1)

