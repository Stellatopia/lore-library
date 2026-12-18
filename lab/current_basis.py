"""Classify one original after date resolution.

Pure decision over decoded JSON data: no imports, no I/O, no mutation. Any
malformed input yields None instead of raising.
"""

_KEYS = frozenset(("actor", "readers", "excluded", "removed", "applicable", "available"))


def _is_name(value):
    """True for an opaque name: a nonempty, nonblank string."""
    return isinstance(value, str) and bool(value.strip())


def _is_name_list(value):
    """True for a list of names without duplicates."""
    return isinstance(value, list) and all(_is_name(name) for name in value) and len(set(value)) == len(value)


def solve(x):
    """Return one of five basis labels for an original, or None when malformed.

    x is exactly {actor, readers, excluded, removed, applicable, available}:
    actor is a name, readers and excluded are lists of unique names, and
    removed, applicable and available are strict booleans. Names are opaque:
    nonempty, nonblank strings compared exactly, never normalized.

    Everything is validated before deciding. Then, in order:
      - 'restricted' when actor is not in readers or is in excluded; this
        hides whether the original exists;
      - 'removed' when removed is true;
      - 'outside' when applicable is false (not applicable on that date);
      - 'unavailable' when available is false (no live resolution service);
      - 'current' otherwise.
    Restriction and removal override the historical date.
    """
    if not isinstance(x, dict) or x.keys() != _KEYS:
        return None
    actor, readers, excluded = x["actor"], x["readers"], x["excluded"]
    removed, applicable, available = x["removed"], x["applicable"], x["available"]
    if not _is_name(actor):
        return None
    if not (_is_name_list(readers) and _is_name_list(excluded)):
        return None
    if not all(isinstance(flag, bool) for flag in (removed, applicable, available)):
        return None
    if actor not in readers or actor in excluded:
        return "restricted"
    if removed:
        return "removed"
    if not applicable:
        return "outside"
    if not available:
        return "unavailable"
    return "current"
