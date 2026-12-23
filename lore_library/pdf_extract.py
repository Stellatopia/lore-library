"""PDF text extraction (LL-L3b): the text lines of a PDF and the page each line is on.

Pure computation on bytes: no storage, no database, no service, no model. Writing the result into a
library (the original, the raw file, the position map) belongs to the ingest service (LL-L2d-2).

The body is ``## Page N`` followed by the lines pypdf's default ``extract_text()`` gives for that
page, page after page, in the order pypdf gives them. Lines are counted from 1. Line breaks are LF;
the body does not end with a line break.
"""

import unicodedata
from bisect import bisect_right
from dataclasses import dataclass
from importlib.metadata import version
from io import BytesIO

import pypdf

PDF_MAGIC = b"%PDF-"
TOOL = f"pypdf {version('pypdf')}"
TEXTLESS_PAGE = "（这一页没有可抽取的文字。）"  # the line a page without text still gets, under its marker
LISTED_PAGES = 20  # page numbers named in the detail of a rejection; ``pages`` always has them all
# What pypdf 6.21.4 says when it has to decrypt AES without ``cryptography``, which this project does
# not install (``pypdf/_crypt_providers/_fallback.py``). It is the only sentence that means the file is
# encrypted: its other DependencyErrors are about brotli and jbig2dec, for files that are not.
AES_WITHOUT_CRYPTOGRAPHY = "cryptography>=3.1 is required for AES algorithm"


@dataclass(frozen=True)
class ExtractedPdf:
    text: str  # the body
    page_count: int
    page_starts: tuple[int, ...]  # line of each ``## Page N``
    tool: str
    control_chars_replaced: int  # control characters that became one space each
    textless_pages: tuple[int, ...]  # the numbers of the pages that hold no text, in order; empty when none


class PdfRejected(Exception):
    """The whole file is refused. ``reason`` and ``pages`` are stable; ``detail`` is for people and
    never quotes the file."""

    def __init__(self, reason, pages=(), detail=""):
        self.reason = reason
        self.pages = tuple(pages)
        self.detail = detail
        super().__init__(f"{reason}: {detail}" if detail else reason)


def extract_pdf(data: bytes) -> ExtractedPdf:
    """Extract every page, or raise PdfRejected: not-a-pdf, encrypted, no-text-layer, parser-error.

    An encrypted file is refused by its flag alone: pypdf extracts one whose password is empty. A file
    without a single page has no text layer either, and so has a file where no page holds a line of
    text; a file with some pages of text and some without is kept, the textless pages recorded.
    """
    if not data.startswith(PDF_MAGIC):
        raise PdfRejected("not-a-pdf", detail="the file does not start with %PDF-")
    encrypted = False
    try:
        reader = pypdf.PdfReader(BytesIO(data))
        encrypted = reader.is_encrypted
        texts = None if encrypted else [page.extract_text() for page in reader.pages]
    except Exception as exc:
        if isinstance(exc, pypdf.errors.DependencyError) and str(exc) == AES_WITHOUT_CRYPTOGRAPHY:
            # An AES-256 file makes pypdf say this while PdfReader() is being built, before there is a
            # flag to read. Its other DependencyErrors mean a missing package, not an encrypted file.
            encrypted = True
        else:
            # Whatever pypdf raises on these bytes, it cannot read the file. Its message may quote the
            # file, so only the class is kept.
            unreadable = type(exc).__name__
            raise PdfRejected("parser-error", detail=f"pypdf could not read the file ({unreadable})") from exc
    if encrypted:
        raise PdfRejected("encrypted", detail="the file is encrypted")
    return _assemble([text or "" for text in texts])


def page_of(extracted: ExtractedPdf, line: int) -> int | None:
    """The page of a body line, or None for a line outside the body."""
    if not 1 <= line <= extracted.text.count("\n") + 1:
        return None
    return bisect_right(extracted.page_starts, line)


def _clean(text: str) -> tuple[str, int]:
    """Line breaks become LF; every other control character except tab becomes one space."""
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    kept = []
    replaced = 0
    for char in text:
        if char in "\n\t" or unicodedata.category(char) != "Cc":
            kept.append(char)
        else:
            kept.append(" ")
            replaced += 1
    return "".join(kept), replaced


def _assemble(texts: list[str]) -> ExtractedPdf:
    if not texts:
        raise PdfRejected("no-text-layer", detail="the file has no pages")
    pages = [_clean(text) for text in texts]
    textless = tuple(number for number, (text, _) in enumerate(pages, 1) if not text.strip())
    if len(textless) == len(pages):
        raise PdfRejected(
            "no-text-layer",
            textless,
            detail="no page has text that can be extracted; a scanned document needs OCR first, "
            "which this service does not do",
        )
    lines = []
    starts = []
    replaced = 0
    for number, (text, count) in enumerate(pages, 1):
        starts.append(len(lines) + 1)
        lines.append(f"## Page {number}")
        if not text.strip():
            lines.append(TEXTLESS_PAGE)
        else:
            lines.extend(text.rstrip("\n").split("\n"))
        replaced += count
    return ExtractedPdf("\n".join(lines), len(texts), tuple(starts), TOOL, replaced, textless)


def _listed(pages: tuple[int, ...]) -> str:
    named = ", ".join(str(number) for number in pages[:LISTED_PAGES])
    return f"{named}, … ({len(pages)} in total)" if len(pages) > LISTED_PAGES else named
