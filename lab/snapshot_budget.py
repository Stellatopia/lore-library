"""Reserve the next request inside a single retrieval budget.

Pure decision over decoded JSON data: no imports, no network, no I/O, no
mutation. Any malformed input yields None instead of raising. URL safety is
validated separately by the host.
"""

_HEX = frozenset("0123456789abcdef")
_MAX_VISITED = 3
_MAX_ELAPSED = 15000
_MAX_TIMEOUT = 5000


def _is_digest(value):
    """True for 64 lower-case ASCII hex characters."""
    return isinstance(value, str) and len(value) == 64 and all(char in _HEX for char in value)


def solve(x):
    """Return the reservation for the next request, or None when refused.

    x is [visited, next, elapsed_ms]: visited is a list of 0..3 distinct
    digests of the fixture URLs already requested, next is one more digest
    that must not appear in visited, and elapsed_ms is a strict int (bool
    excluded) in 0..14999. A digest is 64 lower-case ASCII hex characters.

    The result holds visited with next appended once and timeout_ms, the
    smaller of 5000 and the budget left after elapsed_ms. An invalid history,
    a repeated digest, an overdue budget or any malformed shape yields None.
    The input lists are never modified.
    """
    if not isinstance(x, list) or len(x) != 3:
        return None
    visited, following, elapsed_ms = x
    if not isinstance(visited, list) or len(visited) > _MAX_VISITED:
        return None
    if not all(_is_digest(digest) for digest in visited):
        return None
    if len(set(visited)) != len(visited):
        return None
    if not _is_digest(following) or following in visited:
        return None
    if type(elapsed_ms) is not int or not 0 <= elapsed_ms < _MAX_ELAPSED:
        return None
    return {
        "visited": visited + [following],
        "timeout_ms": min(_MAX_TIMEOUT, _MAX_ELAPSED - elapsed_ms),
    }
