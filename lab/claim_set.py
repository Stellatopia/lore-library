"""Consolidate document claim verification results for external parsers.

solve(x) takes ``[kind, checks]``: ``kind`` is xlsx, docx or pdf and
``checks`` is a nonempty list of at most 100 ``[locator, verdict]`` pairs.
A pdf batch is exactly one check with a null locator covering all pages. An
xlsx locator is ``[sheet, coordinate, kind]`` of nonblank strings and is
unique by sheet and coordinate only. A docx locator is ``["p", n]`` or
``["cell", t, r, c]`` with strictly positive integer indices. A duplicate
target or any malformed shape yields ``None``; otherwise the batch reports
the highest-priority verdict and is accepted only when every check verified.
"""

_KINDS = ("xlsx", "docx", "pdf")
_VERDICTS = ("verified", "invalid", "incomplete", "mismatch")
_PRECEDENCE = ("invalid", "mismatch", "incomplete", "verified")
_MAX_CHECKS = 100


def _is_int(value):
    """Return True when ``value`` is an int and not a bool."""
    return isinstance(value, int) and not isinstance(value, bool)


def _is_positive(value):
    """Return True when ``value`` is an int of at least 1 and not a bool."""
    return _is_int(value) and value >= 1


def _is_text(value):
    """Return True when ``value`` is a nonblank string."""
    return isinstance(value, str) and bool(value.strip())


def _target(kind, locator):
    """Return the hashable target key of ``locator`` for ``kind``.

    Raises ValueError when the locator is malformed for that kind.
    """
    if kind == "pdf":
        if locator is not None:
            raise ValueError("pdf locator must be null")
        return ()
    if not isinstance(locator, (list, tuple)):
        raise ValueError("locator must be a list")
    if kind == "xlsx":
        if len(locator) != 3 or not all(_is_text(part) for part in locator):
            raise ValueError("xlsx locator must be three nonblank strings")
        return (locator[0], locator[1])
    tag = locator[0] if locator else None
    if tag == "p":
        if len(locator) != 2 or not _is_positive(locator[1]):
            raise ValueError("paragraph locator must be ['p', n]")
        return ("p", locator[1])
    if tag == "cell":
        if len(locator) != 4 or not all(_is_positive(i) for i in locator[1:]):
            raise ValueError("cell locator must be ['cell', t, r, c]")
        return ("cell", locator[1], locator[2], locator[3])
    raise ValueError("docx locator must be a paragraph or a table cell")


def solve(x):
    """Return ``{status, checked, accepted}`` for a claim batch.

    ``status`` is the highest-priority verdict (invalid > mismatch >
    incomplete > verified), ``checked`` is the number of checks and
    ``accepted`` is that number only when every check verified, else 0.
    Returns ``None`` for malformed input or a duplicate target.
    """
    if not isinstance(x, (list, tuple)) or len(x) != 2:
        return None
    kind, checks = x
    if kind not in _KINDS or not isinstance(checks, (list, tuple)):
        return None
    if not 1 <= len(checks) <= _MAX_CHECKS:
        return None
    if kind == "pdf" and len(checks) != 1:
        return None
    targets = set()
    verdicts = []
    for check in checks:
        try:
            if not isinstance(check, (list, tuple)) or len(check) != 2:
                raise ValueError("check must be [locator, verdict]")
            locator, verdict = check
            if verdict not in _VERDICTS:
                raise ValueError("verdict must be a known verdict")
            target = _target(kind, locator)
        except ValueError:
            return None
        if target in targets:
            return None
        targets.add(target)
        verdicts.append(verdict)
    status = min(verdicts, key=_PRECEDENCE.index)
    return {
        "status": status,
        "checked": len(verdicts),
        "accepted": len(verdicts) if status == "verified" else 0,
    }
