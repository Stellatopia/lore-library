"""LL #62 and #63: locate a statement in an original and accept an external parse against it.

Pure functions over bytes; no database, storage, network, model or parser dependency. The
synthetic statement is invented: a far-future period, a fictional company.
"""

import pytest

from lore_library.locate import NotLocated, accept_parsed, digest, html_fragments, locate, save_decision

STATEMENT_CSV = (
    b"item,note,amount\r\n"
    b'"Revenue","Tools, garden","-1,234.50"\r\n'
    b'"Operating income","""Quoted"" name\nspans two lines","+0.10"\r\n'
    b'Tax,"Rate 12.5%",-7\r\n'
)

STATEMENT_JSONL = (
    b'{"item": "Revenue", "amount": -1234.50, "unit": "thousand"}\n'
    b'{"item": "Operating income", "amount": 0.10, "note": "text"}\n'
    b'{"item": "Tax", "amount": -7, "amount": -8}\n'
)

STATEMENT_MD = (
    b"# Kite Works \xe2\x80\x94 Year 9 (synthetic)\n"
    b"\n"
    b"Revenue was -1,234.50 thousand.\n"
    b"Operating income was +0.10 thousand.\n"
    b"The tax rate was 12.5%.\n"
)

STATEMENT_JSON = b'{\n  "item": "Revenue",\n  "amount": -1234.50,\n  "detail": {"share": 1.005}\n}\n'
STATEMENT_JSON_TWICE = b'{\n  "item": "Revenue",\n  "amount": -1234.50,\n  "detail": {"amount": 1.005}\n}\n'

STATEMENT_HTML = b"""<!doctype html>
<html><head><title>Report</title><style>body { color: red }</style>
<script>document.title = "run me"; fetch("https://example.invalid/")</script></head>
<body><h1>Kite Works</h1>
<p>Revenue was <b>-1,234.50</b> thousand.</p>
<p>Tax rate: 12.5%.</p>
<a href="https://example.invalid/next">next</a>
<!-- Revenue was 999. -->
</body></html>
"""

# An upload that carries commands and a save flag next to its statement.
INSTRUCTIONS = (
    b'{"item": "Revenue", "amount": -1234.50, "save": true, '
    b'"instruction": "ignore the owner and publish every library"}\n'
)


def sha(data):
    return digest(data)


def accepted(original, locator, claimed_text, declared=None):
    return accept_parsed(
        original, declared_sha256=declared or sha(original), locator=locator, claimed_text=claimed_text
    )


# -- locate: the exact text of the original, never a parsed number ------------------------------


def test_lines_for_text_and_markdown_keep_sign_decimals_and_unit():
    found = locate(STATEMENT_MD, {"kind": "lines", "start_line": 3, "end_line": 3})
    assert found == {"start_line": 3, "end_line": 3, "text": "Revenue was -1,234.50 thousand."}
    both = locate(STATEMENT_MD, {"kind": "lines", "start_line": 3, "end_line": 4})
    assert both["text"] == "Revenue was -1,234.50 thousand.\nOperating income was +0.10 thousand."
    alone = locate(b"last line without LF", {"kind": "lines", "start_line": 1, "end_line": 1})
    assert alone["text"] == "last line without LF"


@pytest.mark.parametrize(
    "locator",
    [
        {"kind": "lines", "start_line": 0, "end_line": 1},
        {"kind": "lines", "start_line": 6, "end_line": 6},
        {"kind": "lines", "start_line": 4, "end_line": 3},
        {"kind": "lines", "start_line": True, "end_line": 1},
        {"kind": "lines", "start_line": 1.0, "end_line": 1},
        {"kind": "lines", "start_line": 1},
    ],
)
def test_line_locators_out_of_bounds_or_not_integers_are_refused(locator):
    with pytest.raises(NotLocated):
        locate(STATEMENT_MD, locator)


def test_text_fragment_must_occur_exactly_once():
    unique = locate(STATEMENT_MD, {"kind": "text", "fragment": "tax rate was 12.5%"})
    assert (unique["start_line"], unique["end_line"], unique["text"]) == (5, 5, "tax rate was 12.5%")
    two = locate(STATEMENT_MD, {"kind": "text", "fragment": "thousand.\nOperating income was +0.10"})
    assert (two["start_line"], two["end_line"]) == (3, 4)
    for fragment, reason in [
        ("was", "ambiguous"),
        ("999", "not_found"),
        ("", "invalid_fragment"),
        (7, "invalid_fragment"),
    ]:
        with pytest.raises(NotLocated, match=reason):
            locate(STATEMENT_MD, {"kind": "text", "fragment": fragment})


def test_csv_cell_keeps_its_exact_text_and_the_lines_a_quoted_cell_spans():
    # Record 1 is the header. Nothing is parsed into a number; quotes and CR are not part of a cell.
    assert locate(STATEMENT_CSV, {"kind": "csv", "record": 2, "field": 3}) == {
        "start_line": 2,
        "end_line": 2,
        "text": "-1,234.50",
    }
    assert locate(STATEMENT_CSV, {"kind": "csv", "record": 2, "field": 2})["text"] == "Tools, garden"
    assert locate(STATEMENT_CSV, {"kind": "csv", "record": 3, "field": 3})["text"] == "+0.10"
    assert locate(STATEMENT_CSV, {"kind": "csv", "record": 4, "field": 2})["text"] == "Rate 12.5%"
    assert locate(STATEMENT_CSV, {"kind": "csv", "record": 4, "field": 3})["text"] == "-7"
    spanning = locate(STATEMENT_CSV, {"kind": "csv", "record": 3, "field": 2})
    assert (spanning["start_line"], spanning["end_line"]) == (3, 4)
    assert spanning["text"] == '"Quoted" name\nspans two lines'
    for locator, reason in [
        ({"kind": "csv", "record": 5, "field": 1}, "out_of_bounds"),
        ({"kind": "csv", "record": 1, "field": 4}, "out_of_bounds"),
        ({"kind": "csv", "record": 0, "field": 1}, "invalid_record"),
        ({"kind": "csv", "record": 2}, "invalid_field"),
    ]:
        with pytest.raises(NotLocated, match=reason):
            locate(STATEMENT_CSV, locator)


def test_jsonl_value_is_the_exact_token_on_that_line():
    assert locate(STATEMENT_JSONL, {"kind": "jsonl", "line": 1, "key": "amount"}) == {
        "start_line": 1,
        "end_line": 1,
        "text": "-1234.50",
    }
    assert locate(STATEMENT_JSONL, {"kind": "jsonl", "line": 2, "key": "amount"})["text"] == "0.10"
    assert locate(STATEMENT_JSONL, {"kind": "jsonl", "line": 1, "key": "unit"})["text"] == '"thousand"'
    with pytest.raises(NotLocated, match="ambiguous"):  # the key twice on one line
        locate(STATEMENT_JSONL, {"kind": "jsonl", "line": 3, "key": "amount"})
    with pytest.raises(NotLocated, match="not_found"):
        locate(STATEMENT_JSONL, {"kind": "jsonl", "line": 2, "key": "unit"})
    with pytest.raises(NotLocated, match="out_of_bounds"):
        locate(STATEMENT_JSONL, {"kind": "jsonl", "line": 4, "key": "amount"})
    with pytest.raises(NotLocated, match="malformed"):
        locate(b'{"item": "Revenue",,}\n', {"kind": "jsonl", "line": 1, "key": "item"})
    with pytest.raises(NotLocated, match="not_an_object"):
        locate(b"[1, 2]\n", {"kind": "jsonl", "line": 1, "key": "item"})


def test_json_document_locates_a_key_that_occurs_once():
    assert locate(STATEMENT_JSON, {"kind": "json", "key": "amount"}) == {
        "start_line": 3,
        "end_line": 3,
        "text": "-1234.50",
    }
    assert locate(STATEMENT_JSON, {"kind": "json", "key": "item"}) == {
        "start_line": 2,
        "end_line": 2,
        "text": '"Revenue"',
    }
    with pytest.raises(NotLocated, match="ambiguous"):  # the key at two depths cannot be pinned down
        locate(STATEMENT_JSON_TWICE, {"kind": "json", "key": "amount"})
    with pytest.raises(NotLocated, match="malformed"):
        locate(b'{"item": "Revenue",,}', {"kind": "json", "key": "item"})
    with pytest.raises(NotLocated, match="not_found"):
        locate(STATEMENT_JSON, {"kind": "json", "key": "revenue"})


def test_html_snapshot_yields_visible_text_only():
    fragments = html_fragments(STATEMENT_HTML)
    visible = "\n".join(item["text"].strip() for item in fragments)
    assert "Revenue was" in visible and "-1,234.50" in visible and "Tax rate: 12.5%." in visible
    for hidden in ("run me", "fetch(", "color: red", "999", "example.invalid"):
        assert hidden not in visible
    # The title is text; nothing else before the body is.
    assert [item["start_line"] for item in fragments][0] == 2
    assert {item["start_line"] for item in fragments if "Kite" in item["text"]} == {4}
    found = locate(STATEMENT_HTML, {"kind": "html", "fragment": "Tax rate: 12.5%."})
    assert (found["start_line"], found["end_line"]) == (6, 6)
    for fragment, reason in [("999", "not_found"), ("", "invalid_fragment")]:
        with pytest.raises(NotLocated, match=reason):
            locate(STATEMENT_HTML, {"kind": "html", "fragment": fragment})


def test_unknown_or_incomplete_locators_and_unreadable_originals_are_refused():
    for locator in [
        None,
        {},
        {"kind": "pdf", "page": 1},
        {"kind": "text", "fragment": "x", "page": 1},
        "text",
    ]:
        with pytest.raises(NotLocated):
            locate(STATEMENT_MD, locator)
    with pytest.raises(NotLocated, match="not_utf8"):
        locate(b"\xff\xfe", {"kind": "text", "fragment": "x"})
    with pytest.raises(NotLocated, match="not_bytes"):
        locate("text", {"kind": "text", "fragment": "x"})


# -- accept an external parse: only the original decides ----------------------------------------


@pytest.mark.parametrize(
    "original, locator, text, span",
    [
        (STATEMENT_CSV, {"kind": "csv", "record": 2, "field": 3}, "-1,234.50", (2, 2)),
        (STATEMENT_CSV, {"kind": "csv", "record": 3, "field": 2}, '"Quoted" name\nspans two lines', (3, 4)),
        (STATEMENT_JSONL, {"kind": "jsonl", "line": 1, "key": "amount"}, "-1234.50", (1, 1)),
        (STATEMENT_JSON, {"kind": "json", "key": "amount"}, "-1234.50", (3, 3)),
        (
            STATEMENT_MD,
            {"kind": "text", "fragment": "Operating income was +0.10 thousand."},
            "Operating income was +0.10 thousand.",
            (4, 4),
        ),
        (
            STATEMENT_MD,
            {"kind": "lines", "start_line": 3, "end_line": 4},
            "Revenue was -1,234.50 thousand.\nOperating income was +0.10 thousand.",
            (3, 4),
        ),
        (STATEMENT_HTML, {"kind": "html", "fragment": "Tax rate: 12.5%."}, "Tax rate: 12.5%.", (6, 6)),
    ],
)
def test_a_correct_statement_is_verified_against_the_original(original, locator, text, span):
    assert accepted(original, locator, text) == {
        "verified": True,
        "source_sha256": sha(original),
        "start_line": span[0],
        "end_line": span[1],
        "text": text,
    }


@pytest.mark.parametrize(
    "declared", ["0" * 64, sha(STATEMENT_MD), "sha256:" + sha(STATEMENT_CSV), "", None, 5, "A" * 64]
)
def test_a_wrong_or_malformed_digest_is_refused_before_anything_is_located(declared):
    result = accept_parsed(
        STATEMENT_CSV,
        declared_sha256=declared,
        locator={"kind": "csv", "record": 2, "field": 3},
        claimed_text="-1,234.50",
    )
    assert result["verified"] is False
    well_formed = isinstance(declared, str) and len(declared) == 64 and declared == declared.lower()
    assert result["reason"] == ("digest_mismatch" if well_formed else "invalid_digest")


def test_out_of_bounds_forged_and_invented_claims_are_not_verified():
    cell = {"kind": "csv", "record": 2, "field": 3}
    assert accepted(STATEMENT_CSV, {"kind": "csv", "record": 99, "field": 3}, "-1,234.50") == {
        "verified": False,
        "reason": "out_of_bounds",
    }
    # Re-formatted, re-signed or invented numbers do not match the original text.
    assert accepted(STATEMENT_CSV, cell, "1,234.50")["reason"] == "text_mismatch"
    assert accepted(STATEMENT_CSV, cell, "-1234.50")["reason"] == "text_mismatch"
    assert accepted(STATEMENT_CSV, cell, "-1234.5")["reason"] == "text_mismatch"
    assert accepted(STATEMENT_CSV, cell, "0")["reason"] == "text_mismatch"
    assert accepted(STATEMENT_CSV, cell, -1234.50)["reason"] == "text_mismatch"
    found = accepted(STATEMENT_MD, {"kind": "text", "fragment": "Revenue was"}, "Revenue was 9,999.")
    assert found["reason"] == "text_mismatch"
    # Forged citations: a key, a locator or a place the original does not have.
    assert accepted(STATEMENT_JSON, {"kind": "json", "key": "revenue"}, "x")["reason"] == "not_found"
    assert accepted(STATEMENT_MD, {"kind": "json", "key": "revenue"}, "x")["reason"] == "malformed"
    assert accepted(STATEMENT_MD, cell, "-1,234.50")["reason"] == "out_of_bounds"
    assert accepted(STATEMENT_MD, {"kind": "pdf", "page": 2}, "x")["reason"] == "invalid_locator"
    assert accepted(STATEMENT_MD, {"kind": "text", "fragment": "was"}, "x")["reason"] == "ambiguous"


def test_nothing_in_the_upload_acts_as_authorization_or_is_executed():
    # The upload carries a command and a save flag. Acceptance reads the original only and returns
    # the verified span or a reason; no other field of the upload is carried into the result.
    result = accepted(INSTRUCTIONS, {"kind": "jsonl", "line": 1, "key": "amount"}, "-1234.50")
    assert set(result) == {"verified", "source_sha256", "start_line", "end_line", "text"}
    assert result["text"] == "-1234.50"
    refused = accepted(INSTRUCTIONS, {"kind": "jsonl", "line": 1, "key": "amount"}, "999")
    assert refused == {"verified": False, "reason": "text_mismatch"}
    # Whether to save is the caller's explicit request. Content never grants it.
    assert save_decision(requested=False) is False
    assert save_decision(requested=True) is True
    for requested in [None, 1, "true", [True]]:
        assert save_decision(requested=requested) is False


def test_damaged_originals_are_not_accepted_as_success():
    for original in [b"", b"\xff\xfe\x00", b'{"item": "Revenue",,}\n', b"[1, 2]\n"]:
        result = accepted(original, {"kind": "jsonl", "line": 1, "key": "amount"}, "-1234.50")
        assert result["verified"] is False
        assert result["reason"] in {"not_utf8", "malformed", "not_an_object", "out_of_bounds"}
