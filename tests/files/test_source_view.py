"""The two functions of ``source_view`` without input and output (LL-L2d-2): a raw file as the
checking of citations reads it, and the lines of one that a caller asked for.

No files, no service, no database: the bytes are made here.
"""

import pytest
from library_files import DAY

from lore_library.library_disk import raw_file
from lore_library.source_view import (
    Line,
    PageMap,
    SourceFileError,
    make_raw_source,
    read_lines,
)

FIRST = b"first line\nsecond line\n"


def stored(filename, data, **options):
    """The bytes of the raw file one upload becomes, and the path it goes to."""
    path, content = raw_file(filename, data, ingested=DAY, **options)
    return path, content


def source_of(path, content, pages=None):
    return make_raw_source(path, content, pages)


def test_a_text_upload_is_its_own_body_at_the_lines_the_front_matter_is_ahead_by():
    path, content = stored("rules.md", FIRST)
    source = source_of(path, content)
    assert source.path == path
    assert source.body == FIRST.decode("utf-8")
    assert source.body_sha256  # the digest the raw file recorded, so rule 5 is checked
    assert source.status == "current"
    assert source.title == "rules"
    assert source.line_offset > 0  # the front matter and the empty line after it
    lines = read_lines(source, 1, 2)
    assert lines == [
        Line(1, 1 + source.line_offset, None, "first line"),
        Line(2, 2 + source.line_offset, None, "second line"),
    ]


def test_a_file_without_lore_fields_is_counted_and_checked_as_it_is():
    plain = b'---\ntitle: "By hand"\n---\n\nhand body\n'
    source = source_of("raw/notes/2026-12-01-hand.md", plain)
    assert source.body == "hand body\n"
    assert source.body_sha256 is None  # no digest recorded: rule 5 is not checked
    assert source.status == "current"
    assert read_lines(source, 1, 1)[0].text == "hand body"


def test_the_page_of_every_line_comes_from_the_position_map():
    _, content = stored(
        "report.pdf", b"%PDF-", body=b"## Page 1\none\ntwo\n## Page 2\n", more={"page_count": 2}
    )
    pages = PageMap([1, 4], 4)  # the map of the position file: two pages, four lines of body
    source = source_of("raw/papers/2026-12-20-report.md", content, pages)
    lines = read_lines(source, 1, 4)
    assert [line.page for line in lines] == [1, 1, 1, 2]
    assert lines[3].text == "## Page 2"


def test_a_front_matter_that_cannot_be_read_is_a_source_file_error():
    # a field whose value is a mapping: frontmatter.load reads none of it
    torn = b"---\nextra:\n  a: b\n---\n\nbody\n"
    with pytest.raises(SourceFileError):
        source_of("raw/notes/2026-12-01-torn.md", torn)


def test_a_recorded_line_count_that_is_not_the_count_of_the_body_is_a_source_file_error():
    _, content = stored("rules.md", FIRST)
    moved = content.replace(b"lore_line_count: 2", b"lore_line_count: 3")
    with pytest.raises(SourceFileError):
        source_of("raw/articles/2026-12-20-rules.md", moved)


def test_a_body_that_was_changed_by_hand_without_changing_its_count_is_read():
    _, content = stored("rules.md", FIRST)
    changed = content.replace(b"first line", b"first line, changed")
    source = source_of("raw/articles/2026-12-20-rules.md", changed)
    assert read_lines(source, 1, 2)[0].text == "first line, changed"


@pytest.mark.parametrize(
    "lines", [(0, 1), (2, 1), (1, 3), (-1, 1)], ids=["low", "turned", "beyond", "negative"]
)
def test_a_range_that_is_not_within_the_body_is_a_value_error(lines):
    _, content = stored("rules.md", FIRST)
    with pytest.raises(ValueError):
        read_lines(source_of("raw/articles/2026-12-20-rules.md", content), *lines)


def test_a_page_map_holds_no_page_for_a_line_outside_the_body():
    pages = PageMap([1, 3], 4)
    assert pages[1] == 1 and pages[4] == 2
    assert len(pages) == 4 and list(pages) == [1, 2, 3, 4]
    with pytest.raises(KeyError):
        pages[5]
    with pytest.raises(KeyError):
        pages[0]


def test_the_raw_file_of_a_pdf_carries_the_fields_of_the_extraction():
    _, content = stored(
        "report.pdf",
        b"%PDF-",
        body=b"## Page 1\nAnnual Report\n",
        more={
            "content_format": "pdf",
            "page_count": 1,
            "extraction_tool": "pypdf 6.21.4",
            "extraction_status": "ok",
        },
    )
    fields = content.decode("utf-8").split("\n---\n")[0]  # the front matter of the raw file
    assert 'content_format: "pdf"' in fields and "page_count: 1" in fields
    assert 'extraction_tool: "pypdf 6.21.4"' in fields and 'extraction_status: "ok"' in fields
    source = source_of("raw/papers/2026-12-20-report.md", content)
    assert read_lines(source, 1, 1)[0].file_line == 1 + source.line_offset
