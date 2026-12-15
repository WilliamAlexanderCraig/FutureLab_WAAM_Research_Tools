import unittest

from defecttool.refs import find_doi, pdf_candidates, reference_section, split_references


class Splitting(unittest.TestCase):
    def test_bracketed(self):
        s = "[1] A. Lopez, NDT of WAAM, Addit Manuf. 21, 2018.\n[2] K. Pal, Arc sound and metal transfer, JMPT 210, 2010.\n" \
            "[3] B. Chen, Multi-sensor fusion in pulsed GTAW, Industrial Robot 37, 2010."
        self.assertEqual(len(split_references(s)), 3)

    def test_numbered_with_springer_split_digits(self):
        s = " 1 .  Zeng ZB et al (2020) Wire and arc additive manufacturing of NiTi\n" \
            " 2.\n Rodrigues TA et al (2022) Steel-copper functionally graded material\n" \
            " 3\n. Ke W et al (2022) Multi-layer deposition mechanism in WAAM\n"
        s += "".join(f" {n}. Author {n} et al (2020) Some title about welding number {n}\n" for n in range(4, 28))
        s += " 2\n8. Liu Z et al (2016) Stable keyhole welding process with K-TIG\n"
        entries = split_references(s)
        self.assertEqual(len(entries), 28)
        self.assertTrue(entries[2].startswith("Ke W"))
        self.assertTrue(entries[27].startswith("Liu Z"))

    def test_author_year(self):
        s = "Akbari, M., Ding, Y. and Kovacevic, R. (2017), “Process development for laser wire AM”.\n" \
            "Alfaro, S.C.A., Vargas, J.A.R. (2015), “Sensor fusion in welding”.\n" \
            "Bai, X., Zhang, H. (2018), “Thermal analysis of WAAM walls”.\n"
        self.assertEqual(len(split_references(s)), 3)

    def test_section_found_after_heading(self):
        text = "Intro " * 200 + "\nReferences\n[1] A first reference, 2020.\n"
        self.assertIn("[1] A first", reference_section(text))


class Doi(unittest.TestCase):
    def test_plain(self):
        self.assertEqual(find_doi("J Manuf Syst 57:31-45. https://doi.org/10.1016/j.jmsy.2020.08.008."),
                         "10.1016/j.jmsy.2020.08.008")

    def test_spaced_out_by_pdf_extraction(self):
        self.assertEqual(find_doi("54:473001. h t t p s : / / d o i . o r g / 1 0 . 1 0 8 8 / 1 3 6 1 - 6 4 6 3 / a c 1 e 4 a"),
                         "10.1088/1361-6463/ac1e4a")

    def test_none(self):
        self.assertIsNone(find_doi("Workman GL (Ed.) Nondestructive Testing Handbook, 3rd ed.; 2012"))

    def test_springer_spaces_inside(self):
        self.assertEqual(find_doi("Inventions 8:52. https:// doi. org/ 10. 3390/ inven tions 80200 52"),
                         "10.3390/inventions8020052")

    def test_line_wrap_inside(self):
        self.assertEqual(find_doi("J Manuf Process 128:84-97. https://doi.org/10.1016/j. jmapro.2024.07.142 50. Boutin T"),
                         "10.1016/j.jmapro.2024.07.142")
        self.assertEqual(find_doi("J Intell Manuf. https://doi.org/10.1007/ s10845-023-02287-x The International Journal"),
                         "10.1007/s10845-023-02287-x")

    def test_following_text_not_glued_on(self):
        self.assertEqual(find_doi("doi: 10.1016/j.jii.2021.100291 Publisher's Note Springer Nature remains"),
                         "10.1016/j.jii.2021.100291")
        self.assertEqual(find_doi("3), https://doi.org/10.1115/1.4023363 011016"), "10.1115/1.4023363")
        self.assertEqual(find_doi("https://doi.org/10.1016/j.addma.2017.10.007 analysed for tension"),
                         "10.1016/j.addma.2017.10.007")
        self.assertEqual(find_doi("http://dx.doi.org/10.1126/science.1228183. PMid: 22984059"), "10.1126/science.1228183")


class Candidates(unittest.TestCase):
    def test_repository_copies_first(self):
        work = {"best_oa_location": {"pdf_url": "https://www.sciencedirect.com/x/pdf"},
                "oa_locations": [{"pdf_url": "https://eprints.example.ac.uk/1/paper.pdf"}, {"pdf_url": None}]}
        self.assertEqual(pdf_candidates(work)[0], "https://eprints.example.ac.uk/1/paper.pdf")


if __name__ == "__main__":
    unittest.main()


class Relevance(unittest.TestCase):
    def rel(self, title):
        from defecttool.refs import relevance
        return relevance({"doi": None, "title": title, "text": title})

    def test_waam_defect_paper_suggested(self):
        self.assertTrue(self.rel("Porosity in wire arc additive manufacturing of aluminium alloys")["suggested"])

    def test_general_ml_paper_not_suggested(self):
        self.assertFalse(self.rel("Very deep convolutional networks for large-scale image recognition")["suggested"])

    def test_general_am_needs_two_topics(self):
        self.assertFalse(self.rel("Measurement science roadmap for polymer-based additive manufacturing monitoring")["suggested"])
        # wire-arc scope: general AM with no arc process isn't suggested; the same with an arc process is
        self.assertFalse(self.rel("Monitoring porosity defects in additive manufacturing with acoustic sensors")["suggested"])
        self.assertTrue(self.rel("Monitoring porosity defects in wire arc additive manufacturing with acoustic sensors")["suggested"])

    def test_non_arc_process_not_suggested(self):
        self.assertFalse(self.rel("Porosity defects in laser powder bed fusion additive manufacturing")["suggested"])
        self.assertFalse(self.rel("Additive friction stir deposition of AA7075: defects and microstructure")["suggested"])
