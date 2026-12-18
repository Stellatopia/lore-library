"""Validation and reduction of the source events behind a derived page (LL PR 112).

Pure function over decoded JSON data: no I/O and no mutation of caller
data. The input is exactly ``{events}`` with a list of events, each
exactly ``{status, same_scope, identified}`` with a known status and two
strict booleans. Every event is validated wherever it sits; any malformed
value yields invalid instead of raising. Only events with ``same_scope``
and ``identified`` both true carry evidence and the strongest one wins: a
removal, else an exclusion (which is not a removal), else a service
outage. Every other status is silence.
"""

_KEYS = frozenset(("events",))
_EVENT_KEYS = frozenset(("status", "same_scope", "identified"))
_STATUSES = frozenset(("resolved", "removed", "excluded", "expired", "unavailable", "unresolved", "invalid"))
_PRIORITY = {"removed": 0, "excluded": 1, "unavailable": 2}


def strongest(x):
    """Return ``(True, status)`` for valid input and ``(False, None)`` otherwise.

    ``status`` is the strongest trusted status, or None when no trusted
    event carries evidence.
    """
    if not isinstance(x, dict) or x.keys() != _KEYS or not isinstance(x["events"], list):
        return False, None
    best = None
    for event in x["events"]:
        if not isinstance(event, dict) or event.keys() != _EVENT_KEYS:
            return False, None
        status = event["status"]
        if not isinstance(status, str) or status not in _STATUSES:
            return False, None
        same_scope, identified = event["same_scope"], event["identified"]
        if type(same_scope) is not bool or type(identified) is not bool:
            return False, None
        if same_scope and identified:
            rank = _PRIORITY.get(status)
            if rank is not None and (best is None or rank < _PRIORITY[best]):
                best = status
    return True, best
