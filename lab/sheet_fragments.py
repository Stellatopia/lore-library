"""Build the complete locator list from ordered openpyxl records.

solve(x) takes ``[sheet, coordinate, kind, value]`` rows, all strings: a
nonblank sheet, a canonical uppercase Excel coordinate from A1 to
XFD1048576 without a leading zero, a kind of text, number or formula and the
parser's value text. Numeric strings are kept as written and formulas are
never calculated; a formula must start with ``=`` and have content after it.
Only blank text values are skipped. The result keeps input order and no
parser is implemented here.
"""

from sheet_evidence import _valid_cell

_KINDS = ("text", "number", "formula")
_MAX_ITEMS = 100


def _is_text(value):
    """Return True when ``value`` is a nonblank string."""
    return isinstance(value, str) and bool(value.strip())


def solve(x):
    """Return the ordered ``[[sheet, coordinate, kind], value]`` items of ``x``.

    Blank text values are skipped; every other row keeps its exact value text
    and the input order. Returns ``None`` for any malformed row, any duplicate
    sheet and coordinate (even a blank one), or when fewer than 1 or more than
    100 items would be emitted.
    """
    if not isinstance(x, (list, tuple)):
        return None
    seen = set()
    items = []
    for row in x:
        if not isinstance(row, (list, tuple)) or len(row) != 4:
            return None
        sheet, coordinate, kind, value = row
        if not _is_text(sheet) or not _valid_cell(coordinate):
            return None
        if kind not in _KINDS or not isinstance(value, str):
            return None
        if (sheet, coordinate) in seen:
            return None
        seen.add((sheet, coordinate))
        if kind == "formula":
            if not value.startswith("=") or not value[1:].strip():
                return None
            items.append([[sheet, coordinate, kind], value])
        elif value.strip():
            items.append([[sheet, coordinate, kind], value])
        elif kind != "text":
            return None
    return items if 1 <= len(items) <= _MAX_ITEMS else None
