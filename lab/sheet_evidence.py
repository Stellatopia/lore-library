"""Verify an external cell claim against trusted spreadsheet rows.

A row is ``[sheet, cell, kind, value]``: a nonempty sheet, a canonical
uppercase Excel A1 coordinate, a kind of ``text``, ``formula`` or ``number``
and the parser's canonical value string (a formula begins with ``=``). The
claim locator is exactly ``[sheet, cell, kind]`` and its text is compared
literally; formulas are never evaluated and nothing is coerced.
"""

VERIFIED = "verified"
MISMATCH = "mismatch"
INVALID = "invalid"

_KINDS = ("text", "formula", "number")
_DIGITS = "0123456789"
_MAX_COLUMN = 16384  # XFD
_MAX_ROW = 1048576


def _valid_cell(cell):
    """Return True when ``cell`` is a canonical uppercase Excel A1 reference."""
    if not isinstance(cell, str):
        return False
    if len(cell) > 10:  # XFD1048576 is the longest legal address.
        return False
    letters = cell.rstrip(_DIGITS)
    digits = cell[len(letters) :]
    if not letters or not digits or digits[0] == "0":
        return False
    if not all("A" <= char <= "Z" for char in letters):
        return False
    column = 0
    for char in letters:
        column = column * 26 + ord(char) - ord("A") + 1
    return column <= _MAX_COLUMN and int(digits) <= _MAX_ROW


def _valid_reference(sheet, cell, kind):
    """Return True when sheet, cell and kind are well formed."""
    return (
        isinstance(sheet, str)
        and sheet != ""
        and _valid_cell(cell)
        and isinstance(kind, str)
        and kind in _KINDS
    )


def _valid_rows(rows):
    """Return True when every row is a well-formed ``[sheet, cell, kind, value]``."""
    if not isinstance(rows, (list, tuple)):
        return False
    for row in rows:
        if not isinstance(row, (list, tuple)) or len(row) != 4:
            return False
        sheet, cell, kind, value = row
        if not isinstance(value, str) or not _valid_reference(sheet, cell, kind):
            return False
        if kind == "formula" and not value.startswith("="):
            return False
    return True


def verify_cell_claim(rows, locator, text):
    """Return the verdict for the claim ``text`` at ``locator`` against ``rows``.

    'verified' only when exactly one row has the same sheet and coordinate,
    the same kind and the identical text. 'mismatch' when that row has
    another allowed kind or another text. 'invalid' for a malformed row or
    claim, whitespace-only text, or a missing or ambiguous target.
    """
    if not _valid_rows(rows):
        return INVALID
    if not isinstance(locator, (list, tuple)) or len(locator) != 3:
        return INVALID
    sheet, cell, kind = locator
    if not _valid_reference(sheet, cell, kind):
        return INVALID
    if not isinstance(text, str) or not text.strip():
        return INVALID
    matches = [row for row in rows if row[0] == sheet and row[1] == cell]
    if len(matches) != 1:
        return INVALID
    return VERIFIED if matches[0][2] == kind and matches[0][3] == text else MISMATCH


def solve(x):
    """Return the verdict for one JSON ``[rows, locator, text]`` input."""
    if not isinstance(x, (list, tuple)) or len(x) != 3:
        return INVALID
    return verify_cell_claim(x[0], x[1], x[2])
