"""The strict entry for an external Agent's submission of parsed statements (LL #62).

A pure function over the original's bytes. It reads no file, parses no document format beyond
what ``lore_library.locate`` locates, opens no connection and writes nothing. The caller decides
what to do with a verified list; nothing here saves anything.

A submission is accepted as a whole or refused as a whole. It is refused when the original is not
non-empty bytes within the upload limit, when the declared digest is not the lowercase hex SHA-256
of those bytes, when saving was not requested explicitly, when the statements are not a short list
of exact ``{"locator": dict, "claimed_text": str}`` pairs, or when the original does not show any
one of them. A refusal is one ``ValueError`` carrying a fixed code and nothing of the input.
"""

from copy import deepcopy

from lore_library.locate import accept_parsed, digest
from lore_library.sources import MAX_BYTES

MAX_STATEMENTS = 100
_CODES = ("ORIGINAL", "DIGEST", "REQUEST", "STATEMENTS", "UNVERIFIED")
_FIELDS = ("locator", "claimed_text")
_RESULT = ("verified", "source_sha256", "start_line", "end_line", "text")


def _refused(code):
    if code not in _CODES:
        raise AssertionError("unknown code")
    # From nothing: neither the chain nor the text of the error tells anything about the input.
    raise ValueError(code) from None


def _lowercase_hex(value):
    return (
        type(value) is str
        and len(value) == 64
        and all(character in "0123456789abcdef" for character in value)
    )


def _exact_statement(value):
    return (
        type(value) is dict
        and set(value) == set(_FIELDS)
        and type(value["locator"]) is dict
        and type(value["claimed_text"]) is str
    )


def verify_submission(original: bytes, *, declared_sha256, requested, statements):
    """Verify every parsed statement of one submission against the original, or refuse it all.

    ``declared_sha256`` must be the lowercase hex SHA-256 of ``original``. ``requested`` must be
    exactly ``True``: saving is never implied. ``statements`` is a list of at most
    ``MAX_STATEMENTS`` items, each exactly ``{"locator": dict, "claimed_text": str}``. An empty
    list is allowed and means the submission draws no parsed conclusion from the original.

    Returns a new list with one item per statement, in order: the locator as given, and what
    ``accept_parsed`` found (``verified``, ``source_sha256``, ``start_line``, ``end_line``,
    ``text``). The items share nothing with the caller's objects, so changing those afterwards
    changes nothing in the result.

    Raises ``ValueError`` with one fixed code: ``ORIGINAL``, ``DIGEST``, ``REQUEST``,
    ``STATEMENTS`` or ``UNVERIFIED`` (the original does not show a statement). A list that mixes
    true and false statements is refused whole; nothing is verified in part.
    """
    if type(original) is not bytes or not original or len(original) > MAX_BYTES:
        _refused("ORIGINAL")
    if not _lowercase_hex(declared_sha256) or declared_sha256 != digest(original):
        _refused("DIGEST")
    if requested is not True:
        _refused("REQUEST")
    if type(statements) is not list or len(statements) > MAX_STATEMENTS:
        _refused("STATEMENTS")
    if not all(_exact_statement(statement) for statement in statements):
        _refused("STATEMENTS")

    verified = []
    for statement in statements:
        locator, claimed_text = deepcopy(statement["locator"]), statement["claimed_text"]
        found = accept_parsed(
            original,
            declared_sha256=declared_sha256,
            locator=locator,
            claimed_text=claimed_text,
        )
        if found.get("verified") is not True:
            _refused("UNVERIFIED")
        verified.append({"locator": locator} | {field: found[field] for field in _RESULT})
    return verified
