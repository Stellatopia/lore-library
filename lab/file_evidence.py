"""Opt-in technical trial, only for trusted, small synthetic documents generated in tests.

No URL, user upload or production route. The parser process is not an untrusted-file sandbox.
"""

import hashlib
from io import BytesIO

from docx import Document
from openpyxl import load_workbook
from pypdf import PdfReader
from sheet_evidence import solve as check_cell
from verify_bundle import solve as compare_pages
from word_evidence import solve as check_word


def check(kind, raw, declared_sha256, locator, expected):
    """Compare one claimed span, or an entire PDF's extracted pages, against pinned bytes."""
    if not isinstance(raw, bytes) or not 0 < len(raw) <= 1048576:
        return "invalid"
    if hashlib.sha256(raw).hexdigest() != declared_sha256:
        return "digest_mismatch"
    stream = BytesIO(raw)
    if kind == "pdf":
        pdf = PdfReader(stream, strict=True)
        if pdf.is_encrypted or locator is not None:
            return "invalid"
        pages = [page.extract_text() for page in pdf.pages]
        if any(not page.strip() for page in pages):
            return "invalid"
        return compare_pages([pages, expected])
    if kind == "docx":
        doc = Document(stream)
        paragraphs = [p.text for p in doc.paragraphs]
        tables = [[[c.text for c in row.cells] for row in t.rows] for t in doc.tables]
        return check_word([paragraphs, tables, locator, expected])
    if kind == "xlsx":
        # Preserve formulas as literal expressions. No calculation or cached value fallback.
        book = load_workbook(stream, read_only=True, data_only=False, keep_links=False)
        rows = []
        try:
            for sheet in book:
                for row in sheet.iter_rows():
                    for cell in row:
                        tag = {"f": "formula", "s": "text", "n": "number"}.get(cell.data_type)
                        if cell.value is not None and tag:
                            rows.append([sheet.title, cell.coordinate, tag, str(cell.value)])
        finally:
            book.close()
        return check_cell([rows, locator, expected])
    return "invalid"
