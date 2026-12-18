"""Validation of one citation question (LL #60).

Pure function over decoded JSON data: no I/O and no mutation of caller
data. The input is exactly ``{at, actor, condition, A, B}``: ``at`` is a
strict day, ``actor`` an ID, ``condition`` a strict boolean or null, and
``A`` and ``B`` are fragments with exactly ``{id, window, readers,
excluded, removed, available, verified, line}`` and distinct IDs.
``current_basis.solve`` validates and classifies both rows, inactive ones
included, with the actor injected and ``applicable`` derived from the
window; ``line`` is ``[first, last]`` with positive integers. Any
malformed data yields ``None`` before any decision.
"""

from current_basis import solve as classify
from effective_dates import in_window, parse_date, parse_window

_KEYS = frozenset(("at", "actor", "condition", "A", "B"))
_ROW_KEYS = frozenset(("id", "window", "readers", "excluded", "removed", "available", "verified", "line"))
_WINDOW_KEYS = frozenset(("from", "until"))


def _is_id(value):
    """True for an opaque ID: a nonempty, nonblank string."""
    return isinstance(value, str) and bool(value.strip())


def _is_line(value):
    """True for ``[first, last]``: positive integers, never bool, first <= last."""
    if not isinstance(value, list) or len(value) != 2:
        return False
    first, last = value
    for index in (first, last):
        if type(index) is not int or index < 1:
            return False
    return first <= last


def _fragment(row, actor, day):
    """Return the parsed fragment, or None when malformed.

    The result carries the decision facts: ``label`` from
    ``current_basis.solve`` and ``applicable`` from the window on ``day``.
    """
    if not isinstance(row, dict) or row.keys() != _ROW_KEYS:
        return None
    if not _is_id(row["id"]) or not _is_line(row["line"]):
        return None
    if not isinstance(row["verified"], bool):
        return None
    window = row["window"]
    if window is not None and not (isinstance(window, dict) and window.keys() <= _WINDOW_KEYS):
        return None
    try:
        bounds = parse_window(window)
    except ValueError:
        return None
    applicable = in_window(bounds, day)
    label = classify(
        {
            "actor": actor,
            "readers": row["readers"],
            "excluded": row["excluded"],
            "removed": row["removed"],
            "applicable": applicable,
            "available": row["available"],
        }
    )
    if label is None:
        return None
    return {
        "id": row["id"],
        "window": window,
        "removed": row["removed"],
        "verified": row["verified"],
        "line": tuple(row["line"]),
        "label": label,
        "applicable": applicable,
    }


def validate(x):
    """Return ``(at, condition, A, B)`` parsed, or None when malformed."""
    if not isinstance(x, dict) or x.keys() != _KEYS:
        return None
    at, actor, condition = x["at"], x["actor"], x["condition"]
    if not _is_id(actor):
        return None
    if condition is not None and not isinstance(condition, bool):
        return None
    try:
        day = parse_date(at)
    except ValueError:
        return None
    first = _fragment(x["A"], actor, day)
    if first is None:
        return None
    second = _fragment(x["B"], actor, day)
    if second is None or first["id"] == second["id"]:
        return None
    return at, condition, first, second
