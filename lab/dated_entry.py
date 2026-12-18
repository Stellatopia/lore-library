"""Dated reader question over a historical range (LL #60): the ``solve(x)`` entry point."""

from dated_basis import validate
from dated_changes import changes


def solve(x):
    """Return the per-day change rows for ``x``, or ``None`` when malformed.

    ``x`` is exactly ``{actor, sources, links, kinds, updates, dates}``;
    ``dated_basis`` states the contract and validates every field before any
    projection. The rows come back in query order, one per date, and the
    caller's data is never modified.
    """
    parsed = validate(x)
    if parsed is None:
        return None
    return changes(*parsed)
