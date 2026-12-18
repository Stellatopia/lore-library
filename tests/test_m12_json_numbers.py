"""MAC-DAY-1218 M12 (LL #63): JSON that is not standard JSON is refused whole, and deep nesting ends.

``NaN``, ``Infinity`` and ``-Infinity`` are not JSON. Lead found ``{"k": NaN}`` accepted, and
``{"k": 1, "other": NaN}`` as well. Bytes only.
"""

import pytest

from lore_library.locate import NotLocated, accept_parsed, digest, locate

BARE = ["NaN", "Infinity", "-Infinity"]


def refused(original, locator, code):
    with pytest.raises(NotLocated, match=f"^{code}$"):
        locate(original, locator)
    assert accept_parsed(original, declared_sha256=digest(original), locator=locator, claimed_text="1") == {
        "verified": False,
        "reason": code,
    }


def test_a_bare_constant_under_the_key_is_refused():
    for constant in BARE:
        refused(f'{{"k": {constant}}}'.encode(), {"kind": "json", "key": "k"}, "malformed")


@pytest.mark.parametrize("constant", BARE)
@pytest.mark.parametrize(
    "document",
    [
        '{"k": 1, "other": %s}',  # another field
        '{"k": 1, "other": {"deep": %s}}',  # a nested object
        '{"k": 1, "other": [1, [%s]]}',  # a nested array
        '{"k": [1, %s], "other": 1}',  # inside the located value
    ],
)
def test_a_bare_constant_anywhere_refuses_the_whole_document(constant, document):
    refused((document % constant).encode(), {"kind": "json", "key": "k"}, "malformed")


@pytest.mark.parametrize(
    "token",
    [
        '"NaN"',
        '"Infinity"',
        '"-Infinity"',
        "1e309",
        "1E+2",
        "-0.0",
        "-0",
        "0.10",
        "1e-400",
        "123456789012345678901234567890",
        "0.1e0",
        "true",
        "null",
    ],
)
def test_strings_and_exact_number_tokens_are_kept_as_written(token):
    found = locate(f'{{"k": {token}}}'.encode(), {"kind": "json", "key": "k"})
    assert found["text"] == token


def test_jsonl_refuses_the_located_line_and_only_that_line():
    assert locate(b'{"k": 1}\n', {"kind": "jsonl", "line": 1, "key": "k"})["text"] == "1"
    for constant in BARE:
        refused(('{"k": ' + constant + "}\n").encode(), {"kind": "jsonl", "line": 1, "key": "k"}, "malformed")
        # A constant on another line does not reach the located one.
        others = b'{"k": 1}\n' + ('{"k": ' + constant + "}\n").encode() + b'{"k": 2}\n'
        assert locate(others, {"kind": "jsonl", "line": 1, "key": "k"})["text"] == "1"
        assert locate(others, {"kind": "jsonl", "line": 3, "key": "k"})["text"] == "2"
    assert locate(b'{"k": "NaN"}\n', {"kind": "jsonl", "line": 1, "key": "k"})["text"] == '"NaN"'


@pytest.mark.parametrize("depth", [300, 5000])
@pytest.mark.parametrize("shape", ["array", "object"])
def test_deep_nesting_is_refused_as_malformed_not_as_a_bare_exception(capsys, depth, shape):
    value = "[" * depth + "1" + "]" * depth if shape == "array" else '{"a": ' * depth + "1" + "}" * depth
    refused(('{"k": ' + value + "}").encode(), {"kind": "json", "key": "k"}, "malformed")
    assert capsys.readouterr() == ("", "")  # nothing of the original is printed


def test_nesting_within_the_limit_is_located_as_its_exact_token():
    value = "[" * 50 + "1" + "]" * 50
    assert locate(('{"k": ' + value + "}").encode(), {"kind": "json", "key": "k"})["text"] == value


def test_other_json_refusals_keep_their_codes():
    key = {"kind": "json", "key": "k"}
    refused(b'{"a": 1}', key, "not_found")
    refused(b'{"total": 1, "\\u0074otal": 1}', {"kind": "json", "key": "total"}, "ambiguous")  # escaped twin
    refused(b"[1, 2]", key, "not_an_object")
    refused(b'{"k": 1,}', key, "malformed")
    refused(b'{"k": 1}\n{"k": 2}\n', {"kind": "jsonl", "line": 9, "key": "k"}, "out_of_bounds")
