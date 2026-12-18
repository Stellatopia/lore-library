"""Exact verification of one external claim against a trusted DOCX extraction.

The extraction supplies paragraphs as a list of strings and tables as a list
of rows of cell strings. Both are treated as read-only data: nothing is
parsed, normalized, coerced or logged.
"""


def _is_int(value):
    """True only for a strict int; bool, float and str positions are rejected."""
    return type(value) is int


def _at(container, number):
    """Return the 1-based member `number` of `container`, else None.

    None means `container` is not a list, `number` is not a strict int, or
    `number` is out of range; every such result is an invalid target.
    """
    if not isinstance(container, list) or not _is_int(number):
        return None
    if not 1 <= number <= len(container):
        return None
    return container[number - 1]


def verify_docx_claim(paragraphs, tables, locator, text):
    """Compare `text` with the single paragraph or table cell `locator` cites.

    `locator` is exactly ['p', paragraph] or ['cell', table, row, column]
    with 1-based strict int positions. Only the containers on the way to the
    target are validated; the rest of the document is not checked.

    Returns 'verified' on exact agreement, 'mismatch' when the cited text
    differs, and 'invalid' for malformed input or a missing target: a
    non-list locator, an unknown kind, a missing or extra selector, a
    non-integer or out-of-range position, a non-list container on the path, a
    non-text or blank target, or a claim that is not a non-blank string.
    """
    if not isinstance(text, str) or not text.strip():
        return "invalid"
    if not isinstance(locator, list):
        return "invalid"
    if len(locator) == 2 and locator[0] == "p":
        target = _at(paragraphs, locator[1])
    elif len(locator) == 4 and locator[0] == "cell":
        row = _at(_at(tables, locator[1]), locator[2])
        target = _at(row, locator[3])
    else:
        return "invalid"
    if not isinstance(target, str) or not target.strip():
        return "invalid"
    return "verified" if text == target else "mismatch"


def solve(x):
    """Return the verdict for one JSON input [paragraphs, tables, locator, text]."""
    if not isinstance(x, list) or len(x) != 4:
        return "invalid"
    return verify_docx_claim(*x)
