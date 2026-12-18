"""Strict calendar dates and half-open effectiveness windows.

A date is valid only when it is a ``YYYY-MM-DD`` calendar string that
``date.fromisoformat`` parses and ``isoformat`` reproduces exactly. A window
is an object with optional ``from`` (inclusive) and ``until`` (exclusive)
bounds; an absent or null bound is unbounded. No published or uploaded
date and no version number implies effectiveness.
"""

from datetime import date


def parse_date(value):
    """Return the date for a strict calendar ``YYYY-MM-DD`` string.

    Raises ValueError for anything else.
    """
    if not isinstance(value, str):
        raise ValueError("date must be a string")
    parsed = date.fromisoformat(value)
    if parsed.isoformat() != value:
        raise ValueError("date must be a calendar YYYY-MM-DD string")
    return parsed


def parse_window(window):
    """Return ``(start, end)`` for a window; ``None`` is an unbounded side.

    Raises ValueError for a malformed bound or inverted/equal bounds.
    """
    if window is None:
        return None, None
    if not isinstance(window, dict):
        raise ValueError("window must be an object")
    start = window.get("from")
    end = window.get("until")
    start = None if start is None else parse_date(start)
    end = None if end is None else parse_date(end)
    if start is not None and end is not None and start >= end:
        raise ValueError("window 'from' must be before 'until'")
    return start, end


def in_window(bounds, day):
    """Return True when ``day`` is within parsed ``bounds``."""
    start, end = bounds
    return (start is None or start <= day) and (end is None or day < end)
