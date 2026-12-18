"""Opt-in technical trial, only for trusted, small synthetic documents generated in tests.

No URL, user upload or production route. The parser process is not an untrusted-file sandbox.
"""

import csv
import hashlib
import json
import platform
from importlib.metadata import version
from io import BytesIO, StringIO
from zipfile import BadZipFile

from claim_set import solve as consolidate
from docx import Document
from lxml.etree import XMLSyntaxError
from openpyxl import load_workbook
from parse_record import solve as provenance
from pypdf import PdfReader
from pypdf.errors import PyPdfError
from sheet_evidence import solve as check_cell
from sheet_fragments import solve as sheet_items
from verify_bundle import solve as compare_pages
from word_evidence import solve as check_word
from word_fragments import solve as word_items


def check(kind, raw, declared_sha256, locator, expected):
    """Compare one claimed span, or an entire PDF's extracted pages, against pinned bytes."""
    if not isinstance(raw, bytes) or not 0 < len(raw) <= 1048576:
        return "invalid"
    if hashlib.sha256(raw).hexdigest() != declared_sha256:
        return "digest_mismatch"
    try:
        return _reader(kind, raw, set())(locator, expected)
    except (ValueError, KeyError, BadZipFile, PyPdfError, XMLSyntaxError):
        return "invalid"


def _reader(kind, raw, warnings, *, fragments=None):
    stream = BytesIO(raw)
    if kind == "pdf":
        pdf = PdfReader(stream, strict=True)
        if pdf.is_encrypted:
            raise ValueError
        pages = [page.extract_text() for page in pdf.pages]
        if any(not page.strip() for page in pages):
            raise ValueError
        if fragments is not None and 0 < len(pages) <= 100:
            fragments.append([None, [[i, text] for i, text in enumerate(pages, 1)]])
        return lambda locator, expected: compare_pages([pages, expected]) if locator is None else "invalid"
    if kind == "docx":
        try:
            doc = Document(stream)
        except AttributeError as exc:
            # python-docx expects typed XML roots when resolving package
            # relationships and content types. A foreign root lacks those fields.
            raise ValueError("invalid Word package metadata") from exc
        if getattr(doc.element, "body", None) is None:
            raise ValueError("missing Word document body")
        paragraphs = [p.text for p in doc.paragraphs]
        tables = [[[c.text for c in row.cells] for row in t.rows] for t in doc.tables]
        if fragments is not None:
            fragments.extend(word_items([paragraphs, tables]) or [])
        return lambda locator, expected: check_word([paragraphs, tables, locator, expected])
    if kind == "xlsx":
        # Preserve formulas as literal expressions. No calculation or cached value fallback.
        try:
            book = load_workbook(stream, read_only=True, data_only=False, keep_links=False)
        except OSError as exc:
            # The input is in memory. openpyxl raises OSError when the
            # package metadata cannot identify a valid workbook part.
            raise ValueError("invalid spreadsheet package metadata") from exc
        rows = []
        try:
            for sheet in book:
                for row in sheet.iter_rows():
                    for cell in row:
                        tag = {"f": "formula", "s": "text", "n": "number"}.get(cell.data_type)
                        if cell.value is not None and not tag:
                            warnings.add("unsupported_cell")
                        if tag == "formula":
                            warnings.add("formula_literal")
                        if cell.value is not None and tag:
                            rows.append([sheet.title, cell.coordinate, tag, str(cell.value)])
        finally:
            book.close()
        if fragments is not None and "unsupported_cell" not in warnings:
            fragments.extend(sheet_items(rows) or [])
        return lambda locator, expected: check_cell([rows, locator, expected])
    raise ValueError


def report(kind, raw, declared_sha256, claims):
    """One parse, a local provenance record and all-or-nothing acceptance of the requested claims."""
    return _report(kind, raw, declared_sha256, claims, extracting=False)


def extract(kind, raw, declared_sha256):
    """Return all supported nonblank body fragments of a small, trusted synthetic document."""
    return _report(kind, raw, declared_sha256, [], extracting=True)


def _report(kind, raw, declared_sha256, claims, *, extracting):
    invalid = {"status": "invalid", "accepted": 0}
    if (
        not isinstance(raw, bytes)
        or not 0 < len(raw) <= 1048576
        or not isinstance(claims, list)
        or (not extracting and not 1 <= len(claims) <= 100)
    ):
        return invalid
    digest = hashlib.sha256(raw).hexdigest()
    if digest != declared_sha256:
        return {"status": "digest_mismatch", "accepted": 0}
    if not all(isinstance(c, list) and len(c) == 2 for c in claims):
        return invalid
    warnings = set()
    try:
        compare = _reader(kind, raw, warnings, fragments=claims if extracting else None)
        if not 1 <= len(claims) <= 100:
            return invalid
        checks = [[loc, compare(loc, claim)] for loc, claim in claims]
    except (ValueError, KeyError, BadZipFile, PyPdfError, XMLSyntaxError):
        return invalid
    result = consolidate([kind, checks])
    if not result:
        return invalid
    if result["status"] == "incomplete":
        warnings.add("partial_document")
    tool = {"xlsx": "openpyxl", "pdf": "pypdf", "docx": "python-docx"}[kind]
    origin = provenance(
        dict(
            kind=kind,
            tool=tool,
            version=version(tool),
            warnings=sorted(warnings),
            digest=digest,
            size=len(raw),
        )
    )
    if not origin:
        return invalid
    if extracting and result["status"] == "verified":
        result["fragments"] = claims
    return origin | result


def verify_fragment(originals, record, locator, claim):
    """Reopen the exact original from the trusted lab byte store, ignoring cached text."""
    from lore_library.locate import accept_parsed

    digest = record["sha256"]
    raw = originals.get(digest)
    if raw is None:
        return False
    if record["format"] in _TEXT:
        if not isinstance(locator, dict) or locator.get("kind") != _TEXT[record["format"]]:
            return False
        return accept_parsed(raw, declared_sha256=digest, locator=locator, claimed_text=claim)["verified"]
    return check(record["format"], raw, digest, locator, claim) == "verified"


_TEXT = {"md": "lines", "txt": "lines", "csv": "csv", "json": "json", "jsonl": "jsonl", "html": "html"}


def _locations(kind, raw):
    from lore_library.locate import html_fragments, lines

    if kind in ("txt", "md"):
        for n, line in enumerate(lines(raw), 1):
            if line.strip():
                yield {"kind": "lines", "start_line": n, "end_line": n}
    elif kind == "csv":
        for row, fields in enumerate(csv.reader(StringIO(raw.decode(), newline=""), strict=True), 1):
            for col, value in enumerate(fields, 1):
                if value.strip():
                    yield {"kind": "csv", "record": row, "field": col}
    elif kind == "html":
        for span in html_fragments(raw):
            if span["text"].strip():
                yield {"kind": "html", "fragment": span["text"]}
    else:
        docs = lines(raw) if kind == "jsonl" else [raw.decode()]
        for n, text in enumerate(docs, 1):
            obj = json.loads(text)
            if not isinstance(obj, dict) or not obj:
                raise ValueError("expected a nonempty object")
            for key in obj:
                loc = {"kind": kind, "key": key}
                if kind == "jsonl":
                    loc["line"] = n
                yield loc


def _text_report(kind, raw, digest):
    from lore_library.locate import locate

    invalid = {"status": "invalid", "accepted": 0}
    if not isinstance(raw, bytes) or not 0 < len(raw) <= 1048576:
        return invalid
    if hashlib.sha256(raw).hexdigest() != digest:
        return {"status": "digest_mismatch", "accepted": 0}
    fragments = []
    try:
        for loc in _locations(kind, raw):
            if len(fragments) >= 100:
                return invalid
            # Resolve the original token, never a re-serialized number or parsed DOM.
            fragments.append([loc, locate(raw, loc)["text"]])
    except (ValueError, csv.Error, RecursionError):
        return invalid
    if not fragments:
        return invalid
    return {
        "format": kind,
        "sha256": digest,
        "status": "verified",
        "accepted": len(fragments),
        "fragments": fragments,
        "tool": "python-stdlib",
        "version": platform.python_version(),
        "warnings": [],
    }


def import_batch(items, originals):
    """Local synthetic files only. One ordered receipt per input, no network or model."""
    receipts = []
    for kind, raw, digest in items:
        result = _text_report(kind, raw, digest) if kind in _TEXT else extract(kind, raw, digest)
        if result["status"] == "verified":
            originals.setdefault(digest, raw)
        receipts.append(result)
    return receipts
