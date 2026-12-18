"""Validation and per-day basis for the dated reader question (LL #60).

Pure functions over decoded JSON data: no I/O and no mutation of caller
data. The input is exactly ``{actor, sources, links, kinds, updates, dates}``.
``actor``, ``links``, ``kinds`` and ``updates`` follow ``reader_entry.solve``;
``sources`` is the nonempty basis mapping whose entries carry ``window``,
``published`` and ``ingested`` instead of ``applicable``. Every source is
validated, including the ones hidden for this reader; ``published`` and
``ingested`` must be null or strict dates but never influence a decision.
Any malformed input yields ``None`` instead of raising.
"""

from current_basis import solve as classify
from effective_dates import in_window, parse_date, parse_window

_KEYS = frozenset(("actor", "sources", "links", "kinds", "updates", "dates"))
_SOURCE_KEYS = frozenset(("readers", "excluded", "removed", "available", "window", "published", "ingested"))
_WINDOW_KEYS = frozenset(("from", "until"))
_MAX_DATES = 32


def _is_name(value):
    """True for an opaque ID: a nonempty, nonblank string."""
    return isinstance(value, str) and bool(value.strip())


def _is_date(value):
    """True for None or a strict calendar ``YYYY-MM-DD`` string."""
    if value is None:
        return True
    try:
        parse_date(value)
    except ValueError:
        return False
    return True


def _entry(name, source, actor):
    """Return ``(name, facts, bounds)`` for one source, or None when malformed.

    ``facts`` holds the per-source ``reader_entry`` fields: the actor is
    added by ``recovery_scope.scope`` and ``applicable`` is derived per
    day. ``bounds`` is the parsed effectiveness window. ``current_basis.solve``
    remains the authority on the classification fields, so a malformed
    actor is rejected here as well.
    """
    if not _is_name(name):
        return None
    if not isinstance(source, dict) or source.keys() != _SOURCE_KEYS:
        return None
    if not (_is_date(source["published"]) and _is_date(source["ingested"])):
        return None
    window = source["window"]
    if window is not None and not (isinstance(window, dict) and window.keys() <= _WINDOW_KEYS):
        return None
    try:
        bounds = parse_window(window)
    except ValueError:
        return None
    facts = {
        "readers": source["readers"],
        "excluded": source["excluded"],
        "removed": source["removed"],
        "available": source["available"],
    }
    if classify(facts | {"actor": actor, "applicable": True}) is None:
        return None
    return name, facts, bounds


def validate(x):
    """Return ``(actor, entries, links, kinds, updates, days)``, or None.

    ``entries`` lists ``(name, facts, bounds)`` per source and ``days`` the
    parsed query dates in query order. ``links``, ``kinds`` and ``updates``
    pass through untouched: ``reader_entry.solve`` validates them.
    """
    if not isinstance(x, dict) or x.keys() != _KEYS:
        return None
    actor, sources, dates = x["actor"], x["sources"], x["dates"]
    if not isinstance(sources, dict) or not sources:
        return None
    entries = []
    for name, source in sources.items():
        entry = _entry(name, source, actor)
        if entry is None:
            return None
        entries.append(entry)
    if not isinstance(dates, list) or not 0 < len(dates) <= _MAX_DATES:
        return None
    days = []
    for value in dates:
        try:
            days.append(parse_date(value))
        except ValueError:
            return None
    return actor, entries, x["links"], x["kinds"], x["updates"], days


def bases(entries, day):
    """Return the ``(actual, ideal)`` ``reader_entry`` bases for ``day``.

    Both report each source applicable per ``effective_dates.in_window``.
    The actual basis keeps the recorded availability; the ideal basis
    reports every source available, so the two differ only by outages.
    """
    actual, ideal = {}, {}
    for name, facts, bounds in entries:
        entry = facts | {"applicable": in_window(bounds, day)}
        actual[name] = entry
        ideal[name] = entry | {"available": True}
    return actual, ideal
