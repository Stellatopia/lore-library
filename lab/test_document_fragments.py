"""Extract, then resolve every body fragment against synthetic local original bytes."""

import json
import unittest
from hashlib import sha256
from io import BytesIO
from pathlib import Path

import file_evidence
from docx import Document
from openpyxl import Workbook
from test_office_evidence import book, pdf, word


def extract(kind, raw):
    return file_evidence.extract(kind, raw, sha256(raw).hexdigest())


class Fragments(unittest.TestCase):
    def test_local_parser_round_trip(self):
        for kind, raw, expected in [
            (
                "docx",
                word(),
                [
                    [["p", 1], "Quarterly report"],
                    [["cell", 1, 1, 1], "Margin"],
                    [["cell", 1, 1, 2], "-5.00 %"],
                ],
            ),
            (
                "xlsx",
                book(),
                [
                    [["Current", "A1", "number"], "-34"],
                    [["Current", "A2", "formula"], "=A1*2"],
                    [["Current", "A3", "text"], "USD"],
                    [["Other", "A1", "number"], "11"],
                ],
            ),
            ("pdf", pdf(), [[None, [[1, "Sales -34 USD\n"], [2, "Margin -5.00 %\n"]]]]),
        ]:
            with self.subTest(kind=kind):
                output = extract(kind, raw)
                self.assertEqual(output["fragments"], expected)
                self.assertEqual(output["accepted"], len(expected))
                self.assertIs(output["external"], False)
                self.assertIn("@", output["parser"])
                self.assertEqual(output["sha256"], sha256(raw).hexdigest())
                for loc, text in output["fragments"]:
                    self.assertEqual(file_evidence.check(kind, raw, output["sha256"], loc, text), "verified")
                self.assertNotIn("fragments", file_evidence.extract(kind, raw, "0" * 64))

    def test_no_partial_result(self):
        for value in [True, "#REF!"]:
            wb = Workbook()
            wb.active["A1"] = "should not escape"
            wb.active["B1"] = value
            buf = BytesIO()
            wb.save(buf)
            self.assertEqual(extract("xlsx", buf.getvalue()), {"status": "invalid", "accepted": 0})
        for count in [0, 101]:
            doc = Document()
            for _ in range(count):
                doc.add_paragraph("Row")
            buf = BytesIO()
            doc.save(buf)
            self.assertNotIn("fragments", extract("docx", buf.getvalue()))

    def test_body_location(self):
        doc = Document()
        for value in [" A ", "", " A "]:
            doc.add_paragraph(value)
        buf = BytesIO()
        doc.save(buf)
        self.assertEqual(extract("docx", buf.getvalue())["fragments"], [[["p", 1], " A "], [["p", 3], " A "]])

    def test_oversized_coordinate(self):
        import sheet_fragments

        self.assertIsNone(sheet_fragments.solve([["Q", "A" + "2" * 5000, "number", "0"]]))

    def test_supplied_vectors(self):
        import sheet_fragments
        import word_fragments

        cases = json.loads(Path(__file__).with_name("fragment_vectors.json").read_text())
        for mod in (sheet_fragments, word_fragments):
            for n, (x, y) in enumerate(cases[mod.__name__]):
                with self.subTest(tool=mod.__name__, index=n):
                    self.assertEqual(mod.solve(x), y)
