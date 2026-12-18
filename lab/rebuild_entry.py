"""Rebuild support after a withdrawal (LL #60): the ``solve(x)`` entry point."""

from impact_tally import solve as tally
from rebuild_plan import validate
from rebuild_support import release


def solve(x):
    """Return ``{eligible, pending, counts}`` for ``x``, or ``None`` when malformed.

    ``eligible`` lists the visible derived IDs: the unaffected ones and the
    rewritten ones whose new dependencies are all supported. ``pending``
    lists the affected IDs still hidden. ``counts`` is the owner-only impact
    tally of the affected IDs against the restored ones. No source ID, title
    or text is returned and the caller's data is never modified.
    """
    parsed = validate(x)
    if parsed is None:
        return None
    kinds, unaffected, affected, supported, rewrites = parsed
    restored = release(supported, rewrites)
    return {
        "eligible": sorted(unaffected.union(restored)),
        "pending": sorted(affected.difference(restored)),
        "counts": tally([kinds, sorted(affected), restored]),
    }
