"""Interpret one normalized HTTP response before any body is read.

Pure decision over decoded JSON data: no imports, no I/O, no mutation. Any
malformed input yields None instead of raising.
"""

_KEYS = frozenset(("status", "media", "encoding", "length", "locations", "hops"))
_MEDIA = {"text/html": "html", "text/plain": "txt", "application/pdf": "pdf"}
_REDIRECTS = (301, 302, 303, 307, 308)
_MAX_LENGTH = 1048576
_MAX_LOCATION = 2048


def _is_int(value):
    """True for a strict int; bool and float are rejected."""
    return type(value) is int


def _safe_location(value):
    """True for one usable Location value.

    A nonempty ASCII string of at most 2048 characters containing no
    whitespace, control, backslash or DEL character (only U+0021..U+007E
    except the backslash).
    """
    if not isinstance(value, str) or not 1 <= len(value) <= _MAX_LOCATION:
        return False
    return all(33 <= ord(char) <= 126 and char != "\\" for char in value)


def solve(x):
    """Return 'html', 'txt', 'pdf' or 'redirect', or None when nothing applies.

    x is exactly {status, media, encoding, length, locations, hops} with
    strict types: status int, media and encoding str, length None or int in
    0..1048576, locations list, hops int in 0..3. encoding must be '' or
    'identity'. Any other shape, type or value is malformed and yields None.

    Status 200 with no locations, a length that is not zero and media
    text/html, text/plain or application/pdf yields 'html', 'txt' or 'pdf'.
    Status 301, 302, 303, 307 or 308 with hops below 3 and exactly one safe
    location yields 'redirect' (any string media); the caller checks URL
    safety separately before the next request. Everything else yields None.
    """
    if not isinstance(x, dict) or x.keys() != _KEYS:
        return None
    status, media, encoding = x["status"], x["media"], x["encoding"]
    length, locations, hops = x["length"], x["locations"], x["hops"]
    if not _is_int(status):
        return None
    if not isinstance(media, str) or not isinstance(encoding, str):
        return None
    if length is not None and not (_is_int(length) and 0 <= length <= _MAX_LENGTH):
        return None
    if not isinstance(locations, list) or not _is_int(hops) or not 0 <= hops <= 3:
        return None
    if encoding not in ("", "identity"):
        return None
    if status == 200:
        if locations or length == 0:
            return None
        return _MEDIA.get(media)
    if status in _REDIRECTS and hops < 3 and len(locations) == 1:
        if _safe_location(locations[0]):
            return "redirect"
    return None
