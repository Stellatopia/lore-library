"""Decide whether a cached derived answer can be served from its recorded basis.

Pure decision over decoded JSON data: no imports, no I/O, no mutation. Any
malformed input yields None instead of raising.
"""

_KEYS = frozenset(("subject", "library", "day", "basis"))
_HEX = frozenset("0123456789abcdef")


def _is_name(value):
    """True for an opaque name: a nonempty, nonblank string."""
    return isinstance(value, str) and bool(value.strip())


def _is_digest(value):
    """True for a lower-case ASCII 64 character SHA256 hex digest."""
    return isinstance(value, str) and len(value) == 64 and all(char in _HEX for char in value)


def _parse(record):
    """Return (subject, library, day, {name: digest}), or None when malformed."""
    if not isinstance(record, dict) or record.keys() != _KEYS:
        return None
    subject, library, day = record["subject"], record["library"], record["day"]
    if not (_is_name(subject) and _is_name(library) and _is_name(day)):
        return None
    basis = record["basis"]
    if not isinstance(basis, list) or not basis:
        return None
    pairs = {}
    for pair in basis:
        if not isinstance(pair, list) or len(pair) != 2:
            return None
        name, digest = pair
        if not _is_name(name) or not _is_digest(digest) or name in pairs:
            return None
        pairs[name] = digest
    return subject, library, day, pairs


def solve(x):
    """Return True when the cached answer matches the current basis, else False.

    x is [cached, current]. Each record has exactly the keys subject,
    library, day and basis: three opaque names (the caller has already
    checked the date) and a nonempty basis, a list of [source name, digest]
    pairs where each name appears once and digest is a lower-case ASCII 64
    character SHA256 hex digest.

    Both records are validated first; None is returned when either is
    malformed. Otherwise True only when subject, library, day and every
    basis pair agree (basis compared by name, independent of list order),
    False when they differ. There is no fallback to an older digest; the
    caller verifies authorization separately.
    """
    if not isinstance(x, list) or len(x) != 2:
        return None
    cached = _parse(x[0])
    current = _parse(x[1])
    if cached is None or current is None:
        return None
    return cached == current
