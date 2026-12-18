"""Opt-in synthetic documents. No external links, macros, file system or model calls."""

import hashlib
import json
import unittest
from io import BytesIO
from pathlib import Path

from docx import Document
from file_evidence import check
from openpyxl import Workbook
from reportlab.pdfgen.canvas import Canvas
from sheet_evidence import solve as cell_check
from word_evidence import solve as word_check


def word():
    doc = Document()
    doc.add_paragraph("Quarterly report")
    table = doc.add_table(rows=1, cols=2)
    table.cell(0, 0).text = "Margin"
    table.cell(0, 1).text = "-5.00 %"
    stream = BytesIO()
    doc.save(stream)
    return stream.getvalue()


def book():
    wb = Workbook()
    ws = wb.active
    ws.title = "Current"
    ws["A1"] = -34
    ws["A2"] = "=A1*2"
    ws["A3"] = "USD"
    wb.create_sheet("Other")["A1"] = 11
    stream = BytesIO()
    wb.save(stream)
    return stream.getvalue()


def pdf():
    stream = BytesIO()
    canvas = Canvas(stream)
    for page in ["Sales -34 USD", "Margin -5.00 %"]:
        canvas.drawString(100, 500, page)
        canvas.showPage()
    canvas.save()
    return stream.getvalue()


class Files(unittest.TestCase):
    def verify(self, kind, data, locator, text, expected):
        digest = hashlib.sha256(data).hexdigest()
        self.assertEqual(check(kind, data, digest, locator, text), expected)

    def test_word(self):
        data = word()
        self.verify("docx", data, ["p", 1], "Quarterly report", "verified")
        self.verify("docx", data, ["cell", 1, 1, 2], "-5.00 %", "verified")
        self.verify("docx", data, ["cell", 1, 1, 2], "5.00 %", "mismatch")
        self.verify("docx", data, ["cell", 1, True, 2], "-5.00 %", "invalid")

    def test_workbook(self):
        data = book()
        for key, value, expected in [
            (["Current", "A1", "number"], "-34", "verified"),
            (["Current", "A2", "formula"], "=A1*2", "verified"),
            (["Current", "A3", "text"], "USD", "verified"),
            (["Current", "A2", "formula"], "-68", "mismatch"),
            (["Other", "A1", "number"], "-34", "mismatch"),
            (["Missing", "A1", "number"], "-34", "invalid"),
        ]:
            with self.subTest(key=key):
                self.verify("xlsx", data, key, value, expected)

    def test_pdf(self):
        data = pdf()
        claims = [[1, "Sales -34 USD\n"], [2, "Margin -5.00 %\n"]]
        self.verify("pdf", data, None, claims, "verified")
        self.verify("pdf", data, None, claims[:1], "incomplete")
        self.verify("pdf", data, None, [[1, "Sales -34 GBP\n"], claims[1]], "mismatch")
        self.verify("pdf", data, None, [claims[0], claims[0]], "invalid")

    def test_wrong_digest_never_parses(self):
        self.assertEqual(check("docx", b"not a doc", "0" * 64, ["p", 1], "sample"), "digest_mismatch")

    def test_document_locators(self):
        for validator, cases in zip(
            (word_check, cell_check),
            json.loads(Path(__file__).with_name("office_cases.json").read_text()),
            strict=True,
        ):
            for data, result in cases:
                with self.subTest(data=data):
                    self.assertEqual(validator(data), result)
        self.assertEqual(cell_check([[], ["S", "A" + "9" * 5000, "text"], "x"]), "invalid")
