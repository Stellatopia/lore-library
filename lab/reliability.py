"""Reliability gates for an isolated prototype: strict source-reference
validation and exact matching of synthetic-corpus fact lines."""

import re

_UUID_RE = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")
_SHA256_RE = re.compile(r"[0-9a-f]{64}")

MAX_SPAN_LINES = 400  # inclusive line count: end_line - start_line + 1

FACT_KEYS = ("beacon", "lantern")
FACT_COLORS = ("amber", "violet")


def _is_int(value):
    """True for a real int. bool subclasses int, so it is excluded explicitly."""
    return isinstance(value, int) and not isinstance(value, bool)


def _matches(pattern, value):
    """Exact string match; fullmatch also rejects a trailing newline."""
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def valid(ref):
    """Strictly validate a source-reference dict. Extra fields are allowed.

    Malformed input returns False instead of raising.
    """
    if not isinstance(ref, dict):
        return False
    if not all(
        (
            _matches(_UUID_RE, ref.get("library_id")),
            _matches(_UUID_RE, ref.get("source_id")),
            _matches(_SHA256_RE, ref.get("content_sha256")),
        )
    ):
        return False
    version = ref.get("version")
    start = ref.get("start_line")
    end = ref.get("end_line")
    if not (_is_int(version) and _is_int(start) and _is_int(end)):
        return False
    return version >= 1 and 1 <= start <= end and end - start + 1 <= MAX_SPAN_LINES


def supports_fact(key, text):
    """True only for the exact single line f"{key} color: <color>".

    No stripping, no negation handling, no natural-language guessing.
    """
    if not (isinstance(key, str) and isinstance(text, str)):
        return False
    return key in FACT_KEYS and any(text == f"{key} color: {color}" for color in FACT_COLORS)
