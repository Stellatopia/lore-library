"""Usable search hits from a parsed search response.

solve(x) returns None when ``x`` is not an object or ``hits`` is missing or
not a list. Otherwise it returns, in order and without mutating the response,
the original zero-based indices of the usable hits. A hit is usable when it
and its ``document`` are objects, ``document.filename`` is a strict markdown
filename and ``source_refs`` is absent (page fallback) or a list; each
reference is validated downstream, so any list content is kept as is.
"""

_DIGITS = frozenset("0123456789")
_GROUP_CHARS = frozenset("abcdefghijklmnopqrstuvwxyz0123456789")


def _is_chars(text, chars):
    """Return True when ``text`` is nonempty and uses only chars from ``chars``."""
    return bool(text) and all(char in chars for char in text)


def _valid_filename(name):
    """Return True when ``name`` is a strict markdown filename.

    Two ASCII digits, a hyphen, then one or more nonempty lowercase ASCII
    letter/digit groups separated by a single hyphen, ending exactly ``.md``.
    """
    if not isinstance(name, str) or not name.endswith(".md"):
        return False
    number, hyphen, groups = name[:-3].partition("-")
    return (
        hyphen == "-"
        and len(number) == 2
        and _is_chars(number, _DIGITS)
        and all(_is_chars(group, _GROUP_CHARS) for group in groups.split("-"))
    )


def _usable(hit):
    """Return True when ``hit`` is a well-formed hit with a valid document."""
    if not isinstance(hit, dict):
        return False
    document = hit.get("document")
    if not isinstance(document, dict):
        return False
    if not _valid_filename(document.get("filename")):
        return False
    return "source_refs" not in hit or isinstance(hit["source_refs"], list)


def solve(x):
    """Return the ordered original indices of usable hits.

    Returns None when ``x`` is not an object or has no list under ``hits``.
    """
    if not isinstance(x, dict):
        return None
    hits = x.get("hits")
    if not isinstance(hits, list):
        return None
    return [index for index, hit in enumerate(hits) if _usable(hit)]
