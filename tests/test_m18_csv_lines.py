"""MAC-DAY-1218 M18 (LL #63): a CSV record's stored line must be a line of the original.

Stored lines are counted the way ``sources.count_lines`` counts them: by LF, a last LF adding
none. Lead measured a record put on line 2 of a one-line original, and on line 3 of a two-line
one. Bytes only.
"""

import csv
import io

import pytest

from lore_library.locate import NotLocated, accept_parsed, digest, locate
from lore_library.sources import count_lines


def cell(original, record, field=1):
    return locate(original, {"kind": "csv", "record": record, "field": field})


def verified(original, record, text, field=1):
    found = cell(original, record, field)
    result = accept_parsed(
        original,
        declared_sha256=digest(original),
        locator={"kind": "csv", "record": record, "field": field},
        claimed_text=text,
    )
    assert result == {"verified": True, "source_sha256": digest(original)} | found
    return found


def every_record(original):
    """(record, field, stored first line, stored last line, text) for every cell."""
    rows = list(csv.reader(io.StringIO(original.decode("utf-8"), newline=""), strict=True))
    cells = []
    for number, row in enumerate(rows, start=1):
        for field, text in enumerate(row, start=1):
            found = cell(original, number, field)
            cells.append((found["start_line"], found["end_line"], text))
            assert found["text"] == text
            assert (
                1 <= found["start_line"] <= found["end_line"] <= count_lines(original)
            )  # never a phantom line
    return cells


def test_a_record_after_a_lone_cr_is_on_the_same_stored_line():
    original = b"a,b\rc,d\n"
    assert count_lines(original) == 1
    assert verified(original, 2, "c") == {"start_line": 1, "end_line": 1, "text": "c"}
    assert every_record(original) == [(1, 1, "a"), (1, 1, "b"), (1, 1, "c"), (1, 1, "d")]


def test_a_unicode_line_separator_inside_quotes_is_not_a_stored_line():
    original = 'a,"b z"\nc,d\n'.encode()
    assert count_lines(original) == 2
    assert verified(original, 1, "b z", 2) == {"start_line": 1, "end_line": 1, "text": "b z"}
    assert verified(original, 2, "c") == {"start_line": 2, "end_line": 2, "text": "c"}
    assert every_record(original) == [(1, 1, "a"), (1, 1, "b z"), (2, 2, "c"), (2, 2, "d")]


def test_a_unicode_line_separator_outside_quotes_is_part_of_the_field():
    original = "a,b z\nc,d\n".encode()
    rows = list(csv.reader(io.StringIO(original.decode(), newline=""), strict=True))
    assert rows == [["a", "b z"], ["c", "d"]]  # z is not a record of its own
    assert cell(original, 1, 2) == {"start_line": 1, "end_line": 1, "text": "b z"}
    assert cell(original, 2, 1) == {"start_line": 2, "end_line": 2, "text": "c"}
    with pytest.raises(NotLocated, match="^out_of_bounds$"):
        cell(original, 3)


@pytest.mark.parametrize(
    "original, lines",
    [
        (b"a,b\r\nc,d\r\n", [(1, 1), (2, 2)]),  # CRLF
        (b"a,b\nc,d\n", [(1, 1), (2, 2)]),  # LF
        (b"a,b\nc,d", [(1, 1), (2, 2)]),  # no final line break
        (b"a,b\rc,d", [(1, 1), (1, 1)]),  # a lone CR, no final line break
        (b"a,b\r\rc,d\r", [(1, 1), (1, 1), (1, 1)]),  # the empty record between is on the same line
        (b"a,b\r\nc,d\ne,f\rg,h\n", [(1, 1), (2, 2), (3, 3), (3, 3)]),  # mixed
        (b"a,b\rc,d\re,f\n", [(1, 1), (1, 1), (1, 1)]),  # three records on one stored line
        (b'a,"x\r\ny",b\nc,d\n', [(1, 2), (3, 3)]),  # a quoted CRLF inside a cell
        (b'a,"x\ny",b\nc,d\n', [(1, 2), (3, 3)]),  # a quoted LF inside a cell
        (b'a,"x\ny\nz",b\nc,d\n', [(1, 3), (4, 4)]),  # over three lines
    ],
)
def test_stored_lines_follow_the_lf_count(original, lines):
    assert count_lines(original) == lines[-1][1]
    for number, span in enumerate(lines, start=1):
        found = cell(original, number)
        assert (found["start_line"], found["end_line"]) == span
    every_record(original)


@pytest.mark.parametrize(
    "separator",
    [
        "\u2028",  # line separator
        "\u2029",  # paragraph separator
        "\u0085",  # next line
        "\u000b",  # vertical tab
        "\u000c",  # form feed
        "\u001c",
        "\u001d",
        "\u001e",
    ],
)
def test_other_line_separators_split_nothing(separator):
    """str.splitlines would cut at each of these. They are characters of a field, stored or not."""
    for quoted in (True, False):
        original = ('a,"b' + separator + 'z"\nc,d\n' if quoted else "a,b" + separator + "z\nc,d\n").encode(
            "utf-8"
        )
        assert (
            original.decode().splitlines() != original.decode().split("\n")[:-1]
        )  # splitlines would disagree
        text = "b" + separator + "z"
        assert cell(original, 1, 2) == {"start_line": 1, "end_line": 1, "text": text}
        assert cell(original, 2, 1) == {"start_line": 2, "end_line": 2, "text": "c"}
        assert count_lines(original) == 2
        every_record(original)


def test_a_quoted_line_break_keeps_its_own_characters():
    original = b'a,"x\ry",b\nc,d\n'
    assert cell(original, 1, 2) == {
        "start_line": 1,
        "end_line": 1,
        "text": "x\ry",
    }  # a CR alone adds no stored line
    original = 'a,"x y",b\nc,d\n'.encode()
    assert cell(original, 1, 2) == {"start_line": 1, "end_line": 1, "text": "x y"}


def test_the_last_line_break_does_not_start_a_line():
    assert cell(b"a,b\n", 1) == {"start_line": 1, "end_line": 1, "text": "a"}
    assert cell(b"a,b\r\n", 1)["end_line"] == 1
    assert cell(b'a,"x\ny"\n', 1, 2)["end_line"] == 2
    with pytest.raises(NotLocated, match="^out_of_bounds$"):
        cell(b"a,b\n", 2)


@pytest.mark.parametrize(
    "original",
    [
        b'a,b\nc,d\n,e,f"g\n',  # an unclosed quote after the record that was asked for
        b'a,b\nc,"d\n',
        b'a,b\nc,"d',
        b'a,b\n"c"d,x\n',  # a strict error after the asked record
        b'a,b\r\nc,"x\ry",d\n',  # a lone CR inside quotes, unclosed
    ],
)
def test_an_error_at_the_end_still_refuses_the_whole_file(original):
    with pytest.raises(NotLocated, match="^malformed$"):
        cell(original, 1)
    assert accept_parsed(
        original,
        declared_sha256=digest(original),
        locator={"kind": "csv", "record": 1, "field": 1},
        claimed_text="a",
    ) == {"verified": False, "reason": "malformed"}


def test_the_lines_reported_are_lines_of_the_served_original():
    original = b"item,amount\rRevenue,-1\rTax,-2\nOther,3\n"
    stored = original.decode().split("\n")[:-1]
    assert count_lines(original) == len(stored) == 2
    for record, line in [(2, 0), (3, 0), (4, 1)]:
        found = verified(original, record, stored[line].split(",")[1])
        assert found["start_line"] == found["end_line"] == line + 1
