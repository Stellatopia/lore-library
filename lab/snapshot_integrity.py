"""Finalize a downloaded snapshot for the existing intake.

solve(x) validates one snapshot record ``{kind, size, declared, expected,
observed, signature}`` and returns the intake record, or ``None`` when the
record is malformed or inconsistent. No hash is calculated here: ``observed``
is trusted as computed upstream and only checked for shape and agreement.
"""

_KEYS = frozenset({"kind", "size", "declared", "expected", "observed", "signature"})
_KINDS = ("html", "txt", "pdf")
_HEX = frozenset("0123456789abcdef")
_MAX_SIZE = 1048576
_PDF_KIND = "pdf"


def _is_int(value):
    """Return True when ``value`` is an int and not a bool."""
    return isinstance(value, int) and not isinstance(value, bool)


def _is_sha256(value):
    """Return True when ``value`` is 64 lower-case ASCII hex characters."""
    return isinstance(value, str) and len(value) == 64 and all(char in _HEX for char in value)


def solve(x):
    """Return ``{sha256, byte_size, extension, pinned}`` for a sound snapshot record.

    Returns ``None`` unless ``x`` has exactly the six snapshot keys, ``kind``
    is html, txt or pdf, ``size`` is an int in 1..1048576, ``declared`` is
    null or that same int, ``observed`` is a lower-case hex SHA-256 string,
    ``expected`` is null or equal to ``observed`` and the bool ``signature``
    is true exactly for pdf. Types are strict: a bool is never an int.
    """
    if not isinstance(x, dict) or set(x) != _KEYS:
        return None
    kind = x["kind"]
    size = x["size"]
    declared = x["declared"]
    expected = x["expected"]
    observed = x["observed"]
    signature = x["signature"]
    if kind not in _KINDS:
        return None
    if not _is_int(size) or not 1 <= size <= _MAX_SIZE:
        return None
    if declared is not None and not (_is_int(declared) and declared == size):
        return None
    if not _is_sha256(observed):
        return None
    if expected is not None and expected != observed:
        return None
    if not isinstance(signature, bool) or signature != (kind == _PDF_KIND):
        return None
    return {
        "sha256": observed,
        "byte_size": size,
        "extension": kind,
        "pinned": expected is not None,
    }
