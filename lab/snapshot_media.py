"""Classify the Content-Type of a synthetic final HTTP 200 response.

solve(x) takes the list of raw header values and requires exactly one: 1..150
printable ASCII characters or tabs. After ignoring spaces and tabs around the
parts, the media type must be exactly text/html, text/plain or application/pdf
(matched case-insensitively). Only the text types may carry one parameter,
``charset=utf-8``, with optional spaces or tabs around ``=`` and optional
matching double quotes around utf-8. Any other parameter, quote, comma or
repeated key yields ``None``; nothing is parsed here.
"""

_MEDIA = {"text/html": "html", "text/plain": "txt", "application/pdf": "pdf"}
_HSPACE = " \t"
_MAX_LENGTH = 150


def _ascii_header(value):
    """Return True when ``value`` is 1..150 printable ASCII characters or tabs."""
    if not isinstance(value, str) or not 1 <= len(value) <= _MAX_LENGTH:
        return False
    return all(char == "\t" or " " <= char <= "~" for char in value)


def _charset_ok(parameter):
    """Return True when ``parameter`` is a single ``charset=utf-8`` parameter."""
    name, sep, value = parameter.partition("=")
    if not sep or "=" in value or name.strip(_HSPACE).lower() != "charset":
        return False
    value = value.strip(_HSPACE)
    if value.startswith('"'):
        if len(value) < 2 or not value.endswith('"'):
            return False
        value = value[1:-1]
    elif value.endswith('"'):
        return False
    return value.lower() == "utf-8"


def solve(x):
    """Return 'html', 'txt' or 'pdf' for one Content-Type header value, else None."""
    if not isinstance(x, (list, tuple)) or len(x) != 1 or not _ascii_header(x[0]):
        return None
    value = x[0]
    if "," in value:
        return None
    media, sep, parameter = value.partition(";")
    kind = _MEDIA.get(media.strip(_HSPACE).lower())
    if kind is None or ";" in parameter:
        return None
    if sep and (kind == "pdf" or not _charset_ok(parameter)):
        return None
    return kind
