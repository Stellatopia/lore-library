"""MAC-DAY-1218 M05 (LL #62): the strict entry for an Agent's submission of parsed statements.

Pure function over bytes. No database, file parsing or network: the last test pins that.
"""

import socket
from unittest import mock

import pytest

from lore_library.intake_claim import verify_submission
from lore_library.locate import digest
from lore_library.sources import MAX_BYTES

ORIGINAL = (
    b"item,note,amount\r\n"
    b'"Revenue","Tools, garden","-1,234.50"\r\n'
    b'"Operating income","""Quoted"" name\nspans two lines","+0.10"\r\n'
    b'Tax,"Rate 12.5%",-7\r\n'
)
SHA = digest(ORIGINAL)
REVENUE = {"kind": "csv", "record": 2, "field": 3}
TAX = {"kind": "csv", "record": 4, "field": 3}
CANARY = "synthetic-private-canary-7f3a"

CODES = {"ORIGINAL", "DIGEST", "REQUEST", "STATEMENTS", "UNVERIFIED"}


def statement(locator, text):
    return {"locator": dict(locator), "claimed_text": text}


def submit(original=ORIGINAL, **changes):
    arguments = {"declared_sha256": SHA, "requested": True, "statements": []} | changes
    return verify_submission(original, **arguments)


def refused(**changes):
    with pytest.raises(ValueError) as raised:
        submit(**changes)
    code = str(raised.value)
    assert code in CODES and raised.value.__cause__ is None and raised.value.__context__ is None
    assert CANARY not in code
    return code


def test_verified_statements_come_back_with_their_locator_and_the_span():
    result = submit(statements=[statement(REVENUE, "-1,234.50"), statement(TAX, "-7")])
    assert result == [
        {
            "locator": REVENUE,
            "verified": True,
            "source_sha256": SHA,
            "start_line": 2,
            "end_line": 2,
            "text": "-1,234.50",
        },
        # Record 4 starts on line 5: a cell of record 3 spans lines 3 and 4.
        {
            "locator": TAX,
            "verified": True,
            "source_sha256": SHA,
            "start_line": 5,
            "end_line": 5,
            "text": "-7",
        },
    ]


def test_no_statements_is_allowed_and_means_no_parsed_conclusion():
    assert submit(statements=[]) == []


def test_the_result_does_not_change_with_the_caller_objects_afterwards():
    statements = [statement(REVENUE, "-1,234.50")]
    result = submit(statements=statements)
    expected = [dict(item, locator=dict(item["locator"])) for item in result]
    statements[0]["locator"]["kind"] = "text"
    statements[0]["locator"]["record"] = 999
    statements[0]["claimed_text"] = CANARY
    statements.clear()
    result[0]["locator"]["record"] = 999
    assert submit(statements=[statement(REVENUE, "-1,234.50")]) == expected


@pytest.mark.parametrize(
    "original",
    [b"", b"x" * (MAX_BYTES + 1), bytearray(ORIGINAL), ORIGINAL.decode(), None, memoryview(ORIGINAL)],
)
def test_the_original_must_be_non_empty_bytes_within_one_mebibyte(original):
    assert refused(original=original) == "ORIGINAL"
    at_limit = b"x" * MAX_BYTES
    assert verify_submission(at_limit, declared_sha256=digest(at_limit), requested=True, statements=[]) == []


@pytest.mark.parametrize(
    "declared", [None, SHA.upper(), "sha-256=" + SHA, "0" * 64, SHA[:-1], 5, "", SHA + "\n", CANARY]
)
def test_the_digest_must_be_the_lowercase_hex_of_the_original(declared):
    assert refused(declared_sha256=declared) == "DIGEST"


@pytest.mark.parametrize("requested", [False, 1, "true", None, [True], 1.0])
def test_saving_must_be_requested_explicitly(requested):
    assert refused(requested=requested) == "REQUEST"


def good_batch(count):
    return [statement(REVENUE, "-1,234.50") for _ in range(count)]


@pytest.mark.parametrize(
    "statements",
    [
        None,
        (),
        good_batch(101),
        "none",
        [None],
        [{"locator": REVENUE}],
        [{"claimed_text": "-1,234.50"}],
        [statement(REVENUE, "-1,234.50") | {"save": True}],
        [{"locator": "csv", "claimed_text": "-1,234.50"}],
        [{"locator": None, "claimed_text": "-1,234.50"}],
        [{"locator": REVENUE, "claimed_text": b"-1,234.50"}],
        [{"locator": REVENUE, "claimed_text": 5}],
    ],
)
def test_statements_must_be_a_short_list_of_exact_pairs(statements):
    assert refused(statements=statements) == "STATEMENTS"
    assert len(submit(statements=good_batch(100))) == 100  # the limit itself is allowed


@pytest.mark.parametrize(
    "bad",
    [
        statement(REVENUE, "1,234.50"),  # re-signed
        statement(REVENUE, "-1234.50"),  # re-formatted
        statement(REVENUE, "-1,234.5"),  # rounded
        statement(REVENUE, "0"),  # invented
        statement(REVENUE, CANARY),  # a text that is not in the original
        statement({"kind": "csv", "record": 99, "field": 3}, "-1,234.50"),  # out of bounds
        statement({"kind": "text", "fragment": "Revenue"}, "x"),  # not found at that place
        statement({"kind": "pdf", "page": 2}, "x"),  # a forged locator
        statement({"kind": "json", "key": "amount"}, "-1,234.50"),  # the original is not JSON
    ],
)
def test_a_statement_the_original_does_not_show_refuses_the_whole_submission(bad):
    assert refused(statements=[bad]) == "UNVERIFIED"
    # One false statement among true ones refuses everything: nothing is published in part.
    assert refused(statements=[statement(REVENUE, "-1,234.50"), bad, statement(TAX, "-7")]) == "UNVERIFIED"


def test_an_ambiguous_position_is_not_verified():
    twice = b"item,amount\nRevenue,-1\nTax,-1\n"
    ambiguous = {"kind": "text", "fragment": "-1"}
    with pytest.raises(ValueError, match="^UNVERIFIED$"):
        verify_submission(
            twice, declared_sha256=digest(twice), requested=True, statements=[statement(ambiguous, "-1")]
        )


def test_a_refusal_names_a_code_and_nothing_of_the_input():
    statements = [{"locator": REVENUE, "claimed_text": CANARY, "note": CANARY}]
    with pytest.raises(ValueError) as raised:
        submit(statements=statements, declared_sha256=CANARY)
    assert str(raised.value) == "DIGEST"
    assert CANARY not in repr(raised.value.__traceback__.tb_frame.f_locals.get("code", ""))


def test_the_entry_opens_no_file_and_no_connection():
    with (
        mock.patch("builtins.open", side_effect=AssertionError("opened a file")),
        mock.patch("socket.socket", side_effect=AssertionError("opened a connection")),
    ):
        assert len(submit(statements=[statement(REVENUE, "-1,234.50")])) == 1
        assert refused(statements=[statement(REVENUE, "0")]) == "UNVERIFIED"
    assert socket.socket is not None
