"""MAC-DAY-1218 M02 (LL #62, #63): evidence that must not be located or verified.

Bytes only. Each case is something an earlier version of ``lore_library.locate`` accepted or
placed on the wrong line. ``accept_parsed`` is called with the correct digest of the original, so
only the locating decides.
"""

import pytest

from lore_library.locate import NotLocated, accept_parsed, digest, locate


def verdict(original, locator, claimed_text):
    return accept_parsed(
        original, declared_sha256=digest(original), locator=locator, claimed_text=claimed_text
    )


def refused(original, locator, claimed_text, reason):
    with pytest.raises(NotLocated, match=reason):
        locate(original, locator)
    result = verdict(original, locator, claimed_text)
    assert result == {"verified": False, "reason": reason}


# -- JSON and JSON Lines: a key is its decoded name -------------------------------------------------


@pytest.mark.parametrize(
    "original",
    [
        b'{"total": 1, "\\u0074otal": 1}\n',
        b'{"total": 1, "\\u0074otal": 2}\n',
        b'{"total": 1, "x": {"total": 1}}\n',
        b'{"a": {"total": 1}, "total": 1}\n',
        b'{"a": {"\\u0074otal": 1}, "total": 1}\n',
        b'{"a": [{"total": 1}], "\\u0074otal": 1}\n',
        b'{"total": 1, "total": 1}\n',
        b'{"\\u0074otal": 1, "\\u0074otal": 1}\n',
    ],
)
def test_a_jsonl_key_decoding_to_the_same_name_twice_is_ambiguous(original):
    refused(original, {"kind": "jsonl", "line": 1, "key": "total"}, "1", "ambiguous")


@pytest.mark.parametrize(
    "original",
    [
        b'{\n  "total": 1,\n  "\\u0074otal": 1\n}\n',
        b'{\n  "total": 1,\n  "x": {"total": 1}\n}\n',
        b'{\n  "a": {"total": 1},\n  "total": 1\n}\n',
    ],
)
def test_a_json_key_decoding_to_the_same_name_twice_is_ambiguous(original):
    refused(original, {"kind": "json", "key": "total"}, "1", "ambiguous")


def test_an_escaped_key_alone_is_located_by_its_decoded_name():
    found = locate(b'{"\\u0074otal": -12.50}\n', {"kind": "jsonl", "line": 1, "key": "total"})
    assert found == {"start_line": 1, "end_line": 1, "text": "-12.50"}
    document = b'{\n  "\\u0074otal": -12.50\n}\n'
    assert locate(document, {"kind": "json", "key": "total"}) == {
        "start_line": 2,
        "end_line": 2,
        "text": "-12.50",
    }


@pytest.mark.parametrize(
    "original",
    [
        b'{"note": "the text \\"total\\": 5 is quoted", "total": 7}\n',
        b'{"note": "see total: 5", "total": 7}\n',
        b'{"note": "\\u0074otal", "total": 7}\n',
        b'{"total_note": 1, "total": 7}\n',
    ],
)
def test_key_like_text_inside_a_string_or_another_key_is_not_a_key(original):
    assert locate(original, {"kind": "jsonl", "line": 1, "key": "total"}) == {
        "start_line": 1,
        "end_line": 1,
        "text": "7",
    }


def test_a_json_value_is_on_the_line_of_its_own_characters_not_of_its_text():
    # "1" also appears on line 2; the value under "total" is on line 3.
    document = b'{\n  "other": 1,\n  "total": 1\n}\n'
    assert locate(document, {"kind": "json", "key": "total"})["start_line"] == 3
    string = b'{\n  "total": "x",\n  "other": "x"\n}\n'
    assert locate(string, {"kind": "json", "key": "other"}) == {
        "start_line": 3,
        "end_line": 3,
        "text": '"x"',
    }


# -- HTML: one place, the line of its own characters, no guesses through entities --------------


PAGE = (
    "<html><body>\n"
    "<p>Amount was 12.5 and again 12.5.</p>\n"
    "<p>— Tax rate: 12.5%.</p>\n"
    "<p>Revenue\nwas -1,234.50.</p>\n"
    "<p>A &amp; B; rate &lt; 5%</p>\n"
    "<p>Plain 7 units.</p>\n"
    "</body></html>\n"
).encode()


def test_a_value_that_occurs_more_than_once_in_one_element_is_ambiguous():
    refused(PAGE, {"kind": "html", "fragment": "12.5"}, "12.5", "ambiguous")


def test_a_single_value_is_on_the_line_of_its_own_characters():
    assert locate(PAGE, {"kind": "html", "fragment": "Tax rate: 12.5%."}) == {
        "start_line": 3,
        "end_line": 3,
        "text": "Tax rate: 12.5%.",
    }
    assert locate(PAGE, {"kind": "html", "fragment": "Plain 7 units."})["start_line"] == 7
    assert locate(PAGE, {"kind": "html", "fragment": "B; rate "}) == {
        "start_line": 6,  # line 4 holds a line break, so this is the sixth line
        "end_line": 6,
        "text": "B; rate ",
    }


def test_a_fragment_across_lines_or_through_an_entity_is_refused():
    refused(PAGE, {"kind": "html", "fragment": "Revenue\nwas"}, "Revenue\nwas", "spans_lines")
    refused(PAGE, {"kind": "html", "fragment": "A & B"}, "A & B", "entity_mapping")
    refused(PAGE, {"kind": "html", "fragment": "rate < 5%"}, "rate < 5%", "entity_mapping")
    refused(PAGE, {"kind": "html", "fragment": "again 12.5.</p>\n<p>— Tax"}, "x", "spans_lines")


def test_html_normal_controls_still_locate():
    simple = (
        b"<html><body><p>Revenue was <b>-1,234.50</b> thousand.</p>\n<p>Tax rate: 12.5%.</p></body></html>\n"
    )
    assert locate(simple, {"kind": "html", "fragment": "Tax rate: 12.5%."}) == {
        "start_line": 2,
        "end_line": 2,
        "text": "Tax rate: 12.5%.",
    }
    assert locate(simple, {"kind": "html", "fragment": "Revenue was "})["start_line"] == 1
    with pytest.raises(NotLocated, match="not_found"):
        locate(simple, {"kind": "html", "fragment": "999"})


# -- CSV: an unclosed quote is damaged; a trailing LF is not a line -------------------------------


@pytest.mark.parametrize(
    "original",
    [
        b'item,amount\n"Revenue,"-1\n',
        b'item,amount\nRevenue,-1\n"Operating,"+2\n',
        b'item,amount\nRevenue,-1\n"Operating income","two\nlines\n',
    ],
)
def test_an_unclosed_quote_anywhere_refuses_the_whole_file(original):
    refused(original, {"kind": "csv", "record": 2, "field": 2}, "-1", "malformed")


def test_a_trailing_line_break_does_not_make_a_locatable_line():
    assert locate(b"one\n", {"kind": "lines", "start_line": 1, "end_line": 1})["text"] == "one"
    for original in [b"one\n", b"one\r\n"]:
        with pytest.raises(NotLocated, match="out_of_bounds"):
            locate(original, {"kind": "lines", "start_line": 2, "end_line": 2})
        with pytest.raises(NotLocated, match="out_of_bounds"):
            locate(original, {"kind": "jsonl", "line": 2, "key": "k"})
    with pytest.raises(NotLocated, match="out_of_bounds"):
        locate(b"a,b\n", {"kind": "csv", "record": 2, "field": 1})
    # A fragment that ends with the final LF is on one line, not on a following one.
    last = locate(b"first\nlast\n", {"kind": "text", "fragment": "last\n"})
    assert (last["start_line"], last["end_line"], last["text"]) == (2, 2, "last\n")
    assert verdict(b"first\nlast\n", {"kind": "text", "fragment": "last\n"}, "last\n")["verified"] is True
    for fragment in ["\n", "\n\n"]:
        with pytest.raises(NotLocated):
            locate(b"first\nlast\n", {"kind": "text", "fragment": fragment})


def test_a_quoted_cell_that_spans_lines_still_locates():
    original = b'item,note\n"Revenue","two\nlines"\n'
    found = locate(original, {"kind": "csv", "record": 2, "field": 2})
    assert (found["start_line"], found["end_line"], found["text"]) == (2, 3, "two\nlines")
    assert verdict(original, {"kind": "csv", "record": 2, "field": 2}, "two\nlines")["verified"] is True
