"""MAC-DAY-1218 M09 (LL #62, #63): a locator may not name fields that are not its own.

A locator of one kind carrying the field of another used to be accepted, and the verified receipt
then kept a position that was never located: ``{"kind": "json", "key": "a", "start_line": 99}``
came back verified with the real line. Bytes only; no database.
"""

import pytest

from lore_library.intake_claim import verify_submission
from lore_library.locate import NotLocated, accept_parsed, digest, locate

JSON = b'{"a": 13}\n'
CSV = b"item,amount\nRevenue,-1\n"
LINES = b"one\ntwo\n"
HTML = b"<p>Rate 12.5%.</p>\n"
JSONL = b'{"a": 13}\n{"b": 14}\n'

OWN = {
    "lines": ("kind", "start_line", "end_line"),
    "text": ("kind", "fragment"),
    "csv": ("kind", "record", "field"),
    "jsonl": ("kind", "line", "key"),
    "json": ("kind", "key"),
    "html": ("kind", "fragment"),
}
EVERY_FIELD = ("start_line", "end_line", "fragment", "record", "field", "line", "key")
VALID = {  # one correct locator, its original and the text it must return
    "lines": ({"kind": "lines", "start_line": 2, "end_line": 2}, LINES, "two"),
    "text": ({"kind": "text", "fragment": "two"}, LINES, "two"),
    "csv": ({"kind": "csv", "record": 2, "field": 2}, CSV, "-1"),
    "jsonl": ({"kind": "jsonl", "line": 2, "key": "b"}, JSONL, "14"),
    "json": ({"kind": "json", "key": "a"}, JSON, "13"),
    "html": ({"kind": "html", "fragment": "Rate 12.5%."}, HTML, "Rate 12.5%."),
}


def foreign(kind):
    return [field for field in EVERY_FIELD if field not in OWN[kind]]


@pytest.mark.parametrize("kind", list(VALID))
def test_a_locator_of_its_own_kind_still_locates_the_same_span(kind):
    locator, original, text = VALID[kind]
    found = locate(original, locator)
    assert found["text"] == text
    assert (
        accept_parsed(original, declared_sha256=digest(original), locator=locator, claimed_text=text)
        == {"verified": True, "source_sha256": digest(original)} | found
    )


@pytest.mark.parametrize("kind", list(VALID))
@pytest.mark.parametrize("value", [99, None, 1, "x"])
def test_a_field_of_another_kind_is_refused_whatever_its_value(kind, value):
    locator, original, text = VALID[kind]
    for field in foreign(kind):
        with pytest.raises(NotLocated, match="^invalid_locator$"):
            locate(original, dict(locator, **{field: value}))
        assert accept_parsed(
            original,
            declared_sha256=digest(original),
            locator=dict(locator, **{field: value}),
            claimed_text=text,
        ) == {"verified": False, "reason": "invalid_locator"}


def test_the_two_cases_that_kept_a_wrong_position_in_a_verified_receipt():
    # A JSON locator carrying a line, as Lead found: verified before, with the real line 1.
    forged_json = {"kind": "json", "key": "a", "start_line": 99}
    assert accept_parsed(JSON, declared_sha256=digest(JSON), locator=forged_json, claimed_text="13") == {
        "verified": False,
        "reason": "invalid_locator",
    }
    # A CSV locator carrying a fragment.
    forged_csv = {"kind": "csv", "record": 2, "field": 2, "fragment": "Revenue"}
    assert accept_parsed(CSV, declared_sha256=digest(CSV), locator=forged_csv, claimed_text="-1") == {
        "verified": False,
        "reason": "invalid_locator",
    }
    assert locate(JSON, {"kind": "json", "key": "a"})["start_line"] == 1


@pytest.mark.parametrize(
    "locator",
    [
        {"kind": "pdf", "page": 2},
        {"kind": "JSON", "key": "a"},
        {"kind": None},
        {},
        None,
        "json",
        {"key": "a"},
    ],
)
def test_an_unknown_kind_or_no_kind_is_refused(locator):
    with pytest.raises(NotLocated, match="^invalid_locator$"):
        locate(JSON, locator)


def test_a_field_that_belongs_to_no_kind_is_refused():
    for kind, (locator, original, _text) in VALID.items():
        with pytest.raises(NotLocated, match="^invalid_locator$"):
            locate(original, dict(locator, page=2))
        assert set(OWN[kind]) <= set(VALID[kind][0])


@pytest.mark.parametrize(
    "kind, missing, code",
    [
        ("lines", "start_line", "invalid_start_line"),
        ("lines", "end_line", "invalid_end_line"),
        ("text", "fragment", "invalid_fragment"),
        ("html", "fragment", "invalid_fragment"),
        ("csv", "record", "invalid_record"),
        ("csv", "field", "invalid_field"),
        ("jsonl", "line", "invalid_line"),
        ("jsonl", "key", "invalid_locator"),
        ("json", "key", "invalid_locator"),
    ],
)
def test_a_missing_field_keeps_its_own_error_code(kind, missing, code):
    locator, original, _text = VALID[kind]
    incomplete = {key: value for key, value in locator.items() if key != missing}
    with pytest.raises(NotLocated, match=f"^{code}$"):
        locate(original, incomplete)


def test_a_mixed_submission_is_refused_whole():
    good = {"locator": {"kind": "json", "key": "a"}, "claimed_text": "13"}
    forged = {"locator": {"kind": "json", "key": "a", "start_line": 99}, "claimed_text": "13"}
    true_text_wrong_place = {
        "locator": {"kind": "lines", "start_line": 1, "end_line": 1, "key": "a"},
        "claimed_text": '{"a": 13}',
    }
    for statements in ([forged], [good, forged], [good, true_text_wrong_place], [forged, good]):
        with pytest.raises(ValueError, match="^UNVERIFIED$"):
            verify_submission(JSON, declared_sha256=digest(JSON), requested=True, statements=statements)
    result = verify_submission(JSON, declared_sha256=digest(JSON), requested=True, statements=[good])
    assert result == [
        {
            "locator": {"kind": "json", "key": "a"},
            "verified": True,
            "source_sha256": digest(JSON),
            "start_line": 1,
            "end_line": 1,
            "text": "13",
        }
    ]
