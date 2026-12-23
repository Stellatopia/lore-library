"""Text extraction from PDFs (LL-L3b).

Every PDF is generated here with reportlab. No database, no service, no model. No real document was
ever tried: the acceptance with a real annual report is the owner's first step.
"""

from io import BytesIO

import pypdf
import pypdf._crypt_providers._fallback
import pypdf._encryption
import pytest
from PIL import Image
from pypdf.generic import DecodedStreamObject, NameObject
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.utils import ImageReader
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.cidfonts import UnicodeCIDFont
from reportlab.pdfgen import canvas
from reportlab.platypus import Table, TableStyle

from lore_library.pdf_extract import (
    AES_WITHOUT_CRYPTOGRAPHY,
    TEXTLESS_PAGE,
    PdfRejected,
    extract_pdf,
    page_of,
)

WIDTH, HEIGHT = A4
HELVETICA = "Helvetica"
SONG = "STSong-Light"  # a CID font that needs no font file
MARKER = "private-sentinel-7f3a"  # text of every refused document below; it never belongs in a detail

pdfmetrics.registerFont(UnicodeCIDFont(SONG))


def pdf(*pages, password=None):
    """Bytes of a PDF with one page per entry; an entry draws that page on a reportlab canvas."""
    buffer = BytesIO()
    c = canvas.Canvas(buffer, pagesize=A4)
    for draw in pages:
        draw(c)
        c.showPage()
    c.save()
    data = buffer.getvalue()
    return encrypted(data, password) if password is not None else data


def encrypted(data, password, algorithm=None):
    """The same pages, encrypted with ``password``, which may be empty. ``algorithm`` is one pypdf
    names ("RC4-128", "AES-256", …); None is its default, RC4-128."""
    writer = pypdf.PdfWriter()
    for page in pypdf.PdfReader(BytesIO(data)).pages:
        writer.add_page(page)
    writer.encrypt(password, algorithm=algorithm)
    buffer = BytesIO()
    writer.write(buffer)
    return buffer.getvalue()


@pytest.fixture
def aes_stand_in(monkeypatch):
    """Stands in for the AES that pypdf lacks without ``cryptography``, which this project does not
    install, while a sample is written. The sample then declares AES and keeps its bytes as they are:
    it is for tests of what that declaration makes pypdf do, not of the cipher."""
    encryption = pypdf._encryption

    class PassThrough(encryption.CryptIdentity):
        def __init__(self, key):
            super().__init__()

    def passes_bytes_through(key, *rest):  # the data is the last argument of every call
        return rest[-1]

    monkeypatch.setattr(encryption, "CryptAES", PassThrough)
    for name in ("aes_cbc_encrypt", "aes_ecb_encrypt"):
        monkeypatch.setattr(encryption, name, passes_bytes_through)


def with_brotli_page(data):
    """The same pages, then the first one again, its content stream replaced by one that says it is
    compressed with Brotli. Reading it takes ``brotli``, which this project does not install: pypdf
    raises DependencyError, the class it also raises for AES without ``cryptography``, for a file
    that is not encrypted."""
    writer = pypdf.PdfWriter()
    pages = pypdf.PdfReader(BytesIO(data)).pages
    for page in pages:
        writer.add_page(page)
    stream = DecodedStreamObject()
    stream.set_data(b"BT ET")
    stream[NameObject("/Filter")] = NameObject("/BrotliDecode")
    writer.add_page(pages[0]).replace_contents(stream)
    buffer = BytesIO()
    writer.write(buffer)
    return buffer.getvalue()


def text(*columns):
    """A page of text. A column is ``(x, font, lines)``, one line under the other."""

    def draw(c):
        for x, font, lines in columns:
            for n, line in enumerate(lines):
                c.setFont(font, 12)
                c.drawString(x, HEIGHT - 72 - 18 * n, line)

    return draw


def blank(c):
    pass


def picture():
    """A page holding only an image."""
    png = BytesIO()
    Image.new("RGB", (60, 40), "red").save(png, "PNG")

    def draw(c):
        c.drawImage(ImageReader(png), 72, 600, 60, 40)

    return draw


def table(rows):
    """A page holding only a table of plain-text cells with a grid."""
    grid = Table(rows)
    grid.setStyle(
        TableStyle([("FONTNAME", (0, 0), (-1, -1), HELVETICA), ("GRID", (0, 0), (-1, -1), 0.5, colors.black)])
    )

    def draw(c):
        grid.wrap(400, 400)
        grid.drawOn(c, 72, 600)

    return draw


def refusal_of(data):
    with pytest.raises(PdfRejected) as refused:
        extract_pdf(data)
    return refused.value


def test_a_single_column_comes_out_as_the_lines_that_were_written():
    lines = ["Microsoft Corporation", "Form 10-K for the fiscal year ended June 30, 2024", "Revenue grew 24%"]

    extracted = extract_pdf(pdf(text((72, HELVETICA, lines))))

    assert extracted.text.split("\n") == ["## Page 1", *lines]
    assert extracted.page_count == 1
    assert extracted.page_starts == (1,)
    assert extracted.control_chars_replaced == 0
    assert extracted.tool == f"pypdf {pypdf.__version__}"


def test_a_left_column_is_read_to_its_end_before_the_right_column_starts():
    left = [f"left column line {n}" for n in range(6)]
    right = [f"right column line {n}" for n in range(6)]

    extracted = extract_pdf(pdf(text((72, HELVETICA, left), (320, HELVETICA, right))))

    body = extracted.text.split("\n")[1:]
    assert sorted(body) == sorted([*left, *right])
    last_left = max(body.index(line) for line in left)
    first_right = min(body.index(line) for line in right)
    assert last_left < first_right


def test_chinese_comes_out_character_for_character():
    lines = ["微软公司", "截至二零二四年六月三十日止财年的 10-K 表格", "营业收入增长 24%"]

    extracted = extract_pdf(pdf(text((72, SONG, lines))))

    assert extracted.text.split("\n") == ["## Page 1", *lines]


def test_each_page_start_is_the_line_of_its_heading_and_locates_the_pages_around_it():
    pages = [
        ["page one, line one", "page one, line two"],
        ["page two, line one", "page two, line two", "page two, line three"],
        ["page three, line one", "page three, line two"],
    ]

    extracted = extract_pdf(pdf(*(text((72, HELVETICA, lines)) for lines in pages)))

    body = extracted.text.split("\n")
    assert extracted.page_count == 3
    assert extracted.page_starts == tuple(body.index(f"## Page {number}") + 1 for number in (1, 2, 3))
    assert body == ["## Page 1", *pages[0], "## Page 2", *pages[1], "## Page 3", *pages[2]]
    assert page_of(extracted, extracted.page_starts[1]) == 2  # the first line of a page
    assert page_of(extracted, extracted.page_starts[1] + 2) == 2  # a line in the middle of a page
    assert page_of(extracted, extracted.page_starts[1] - 1) == 1  # the last line of the page before
    assert page_of(extracted, len(body)) == 3  # the last line of the last page
    assert page_of(extracted, 0) is None
    assert page_of(extracted, len(body) + 1) is None


def test_text_that_is_not_a_pdf_is_refused():
    refused = refusal_of(f"Plain text mentioning {MARKER}".encode())

    assert (refused.reason, refused.pages) == ("not-a-pdf", ())
    assert MARKER not in refused.detail


@pytest.mark.parametrize("password", ["", "a secret"])
def test_an_encrypted_pdf_is_refused_by_its_flag_even_with_an_empty_password(password):
    document = pdf(text((72, HELVETICA, [MARKER])), password=password)
    assert pypdf.PdfReader(BytesIO(document)).is_encrypted  # pypdf would still extract the text

    refused = refusal_of(document)

    assert (refused.reason, refused.pages) == ("encrypted", ())
    assert MARKER not in refused.detail


@pytest.mark.parametrize("password", ["", "a secret"])
def test_an_aes_encrypted_pdf_is_refused_whether_or_not_aes_is_available(aes_stand_in, password):
    # With cryptography installed pypdf opens the file and the flag refuses it. Without it pypdf
    # cannot even check the password: it raises DependencyError, which is not a PdfReadError.
    document = encrypted(pdf(text((72, HELVETICA, [MARKER]))), password, algorithm="AES-256")

    refused = refusal_of(document)

    assert (refused.reason, refused.pages) == ("encrypted", ())
    assert MARKER not in refused.detail


def test_a_missing_package_other_than_cryptography_is_a_parser_error_not_encryption():
    document = with_brotli_page(pdf(text((72, HELVETICA, [MARKER]))))
    with pytest.raises(pypdf.errors.DependencyError):  # so brotli is missing here, as in uv.lock
        pypdf.PdfReader(BytesIO(document)).pages[1].extract_text()

    refused = refusal_of(document)

    assert (refused.reason, refused.pages) == ("parser-error", ())
    assert MARKER not in refused.detail


def test_pypdf_still_says_what_the_module_takes_for_an_encrypted_file():
    # The module tells that one DependencyError from the others by this sentence. pypdf is held below
    # 6.22; if its wording moves, this fails before an AES file starts being called a parser error.
    with pytest.raises(pypdf.errors.DependencyError) as raised:
        pypdf._crypt_providers._fallback.aes_cbc_decrypt(b"", b"", b"")  # what it does without cryptography

    assert str(raised.value) == AES_WITHOUT_CRYPTOGRAPHY


def test_a_pdf_without_a_single_page_is_refused_and_no_page_is_named():
    refused = refusal_of(pdf())

    assert (refused.reason, refused.pages) == ("no-text-layer", ())
    assert "no pages" in refused.detail


def test_a_blank_page_in_the_middle_is_kept_with_a_note():
    pages = [text((72, HELVETICA, [MARKER])), blank, text((72, HELVETICA, ["third page"]))]

    extracted = extract_pdf(pdf(*pages))

    body = "## Page 1\n" + MARKER + "\n## Page 2\n" + TEXTLESS_PAGE + "\n## Page 3\nthird page"
    assert extracted.text == body
    assert extracted.page_starts == (1, 3, 5)
    assert extracted.textless_pages == (2,)
    assert page_of(extracted, 4) == 2  # the note is a line of page 2


def test_a_last_page_holding_only_an_image_is_kept_with_a_note():
    extracted = extract_pdf(pdf(text((72, HELVETICA, [MARKER])), picture()))

    assert extracted.textless_pages == (2,)
    assert extracted.text.split("\n")[-1] == TEXTLESS_PAGE


def test_every_page_without_text_is_recorded():
    pages = [text((72, HELVETICA, [MARKER])), blank, text((72, HELVETICA, ["third"])), picture(), blank]

    extracted = extract_pdf(pdf(*pages))

    assert extracted.textless_pages == (2, 4, 5)
    assert extracted.page_count == 5
    assert extracted.page_starts == (1, 3, 5, 7, 9)


def test_a_whole_pdf_without_a_single_line_of_text_is_refused_and_named():
    for data in (pdf(blank, blank), pdf(picture(), picture())):
        refused = refusal_of(data)

        assert (refused.reason, refused.pages) == ("no-text-layer", (1, 2))
        assert "OCR" in refused.detail
        assert MARKER not in refused.detail


def test_a_damaged_pdf_is_refused():
    whole = pdf(text((72, HELVETICA, [MARKER])))
    truncated = whole[: len(whole) // 2]

    assert truncated.startswith(b"%PDF-")
    refused = refusal_of(truncated)

    assert (refused.reason, refused.pages) == ("parser-error", ())
    assert MARKER not in refused.detail


def test_table_cells_are_all_there_in_the_order_of_each_row():
    rows = [["2023", "88,523", "24%"], ["2024", "109,433", "19%"]]
    cells = [cell for row in rows for cell in row]

    extracted = extract_pdf(pdf(table(rows)))

    # What comes out now: one cell per line, in the order the table was drawn, row by row. Nothing
    # says which row or column a line belongs to; the grid is lost. The structure is not asserted.
    body = extracted.text.split("\n")[1:]
    assert sorted(body) == sorted(cells)
    positions = [body.index(cell) for cell in cells]
    for row in (slice(0, 3), slice(3, 6)):
        assert positions[row] == sorted(positions[row])


def test_control_characters_become_one_space_each_and_are_counted(monkeypatch):
    # pypdf hands these pages' text to the module; the rule under test is the module's own.
    texts = iter(["tab\there\x00\x07next\x1b[0m", "a\rb\r\nc\x7f\x9b\r\n"])
    monkeypatch.setattr(pypdf.PageObject, "extract_text", lambda self: next(texts))

    extracted = extract_pdf(pdf(text((72, HELVETICA, ["x"])), text((72, HELVETICA, ["y"]))))

    assert extracted.text == "## Page 1\ntab\there  next [0m\n## Page 2\na\nb\nc  "
    assert extracted.page_starts == (1, 3)
    # 3 on the first page, 2 on the second; line breaks are not counted
    assert extracted.control_chars_replaced == 5


def test_a_page_holding_only_control_characters_is_kept_with_a_note(monkeypatch):
    texts = iter(["readable", "\x00\x07"])
    monkeypatch.setattr(pypdf.PageObject, "extract_text", lambda self: next(texts))

    extracted = extract_pdf(pdf(text((72, HELVETICA, ["x"])), text((72, HELVETICA, ["y"]))))

    assert extracted.textless_pages == (2,)
    assert extracted.text.split("\n")[2:4] == ["## Page 2", TEXTLESS_PAGE]


def test_a_page_with_text_records_no_textless_pages_and_no_note():
    extracted = extract_pdf(pdf(text((72, HELVETICA, ["one"])), text((72, HELVETICA, ["two"]))))

    assert extracted.textless_pages == ()
    assert TEXTLESS_PAGE not in extracted.text


def test_the_note_is_written_once_per_textless_page():
    extracted = extract_pdf(pdf(text((72, HELVETICA, ["first"])), blank, text((72, HELVETICA, ["third"]))))

    assert extracted.text.count(TEXTLESS_PAGE) == 1
