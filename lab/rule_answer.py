"""Decide between a general rule and its exception for one person on one day (LL #60).

The two originals are named by the caller: ``general`` is the general rule and ``exception`` its
exception. Nothing is guessed from an order of results. Each is resolved at most once per
decision and checked the way a reference is checked for a question with a day (``choose_ref`` of
M14): identity, line, hash, and that the line supports the question. Which of the two applies is
then decided by the dates the resolving side gives and by what is known of the person's case
(``select_rule``).

An original that cannot be used, for any reason other than its dates not covering the day, makes
the decision ``insufficient``. It never counts as evidence that the exception does not apply.
"""

from evidence import choose_ref, dates_on
from membership import DATE_FIELDS, day
from select_rule import solve

IDENTITY = ("library_id", "source_id", "version", "content_sha256", "start_line", "end_line")
_BOUNDS = ("valid_from", "valid_until")
STATUSES = ("general", "exception", "clarify", "insufficient")


class _Unusable(Exception):
    """The original cannot stand on either side of the decision."""


def _checked(library_id, reference, resolve, supports):
    """The reference and the resolver's whole answer for it, after one resolution.

    ``choose_ref`` verifies that the reference belongs to the library, that the resolving side
    answered it with the same identity and a verified hash, and that the line supports the
    question. It is given the day only later, so that an original outside its dates can still be
    read: whether its dates matter is what the decision is about.
    """
    answered = []

    def once(ref):
        answer = resolve(ref)
        answered.append(answer)
        return answer

    found = choose_ref(library_id, {"source_refs": [reference]}, [], once, supports)
    if found is None or not answered or not isinstance(answered[0], dict):
        raise _Unusable
    return found, answered[0]


def _window(answer):
    """The effectiveness the resolving side states for an original, as ``select_rule`` reads it."""
    if any(name not in answer for name in _BOUNDS):
        raise _Unusable  # both bounds must be there; None means unknown
    for name in DATE_FIELDS:
        value = answer.get(name)
        if value is not None:
            try:
                day(value)
            except ValueError:
                raise _Unusable from None  # a damaged date is not guessed at
    start, end = answer["valid_from"], answer["valid_until"]
    if start is not None and end is not None and day(start) >= day(end):
        raise _Unusable
    return {"from": start, "until": end}


def decide(library_id, general, exception, resolve, supports, *, as_of, condition):
    """Which of the two rules answers for one person on one day.

    ``general`` and ``exception`` are references to two different originals. ``as_of`` is the day
    of the question as ``YYYY-MM-DD``. ``condition`` is what is known of the person's case for the
    exception: ``True``, ``False``, or ``None`` when it is unknown. Anything else is refused, as is
    a day that is not a real one; both are refused before anything is resolved.

    Returns ``{"status", "reference"}`` with one of four statuses:

    - ``general`` or ``exception``: the rule that applies, with its reference (the six identity
      fields and the four dates the resolving side gave) once the day is checked on it;
    - ``clarify``: the exception is in force on that day and the person's case is unknown, so no
      reference is returned;
    - ``insufficient``: no reference. The general rule does not cover the day, or either original
      cannot be used: another library, the same original twice, no permission, withdrawn, a
      failed status, a hash that does not match, a line that does not support the question, or
      dates that are damaged. A withdrawn exception is not an expired one and never yields the
      general rule.

    A resolver that fails raises, and the failure is passed on.
    """
    if not (condition is None or condition is True or condition is False):
        raise ValueError("condition must be True, False or None")
    day(as_of)
    nothing = {"status": "insufficient", "reference": None}
    if not (isinstance(general, dict) and isinstance(exception, dict)):
        return nothing
    if general.get("source_id") == exception.get("source_id"):
        return nothing  # one original cannot be both the rule and its exception
    try:
        rule, rule_answer = _checked(library_id, general, resolve, supports)
        special, special_answer = _checked(library_id, exception, resolve, supports)
        windows = {"general": _window(rule_answer), "exception": _window(special_answer)}
    except _Unusable:
        return nothing
    outcome = solve(
        {
            "at": as_of,
            "general": windows["general"],
            "exception": windows["exception"],
            "withdrawn": False,  # a withdrawn original was already refused above
            "condition": condition,
        }
    )
    if outcome == "clarify":
        return {"status": "clarify", "reference": None}
    chosen = {"A": ("general", rule, rule_answer), "B": ("exception", special, special_answer)}.get(outcome)
    if chosen is None:  # the general rule does not cover the day, or a date did not hold
        return nothing
    status, found, answer = chosen
    dates = dates_on(answer, as_of)  # the day is checked on the chosen one before it is returned
    if dates is None:
        return nothing
    return {"status": status, "reference": {field: found[field] for field in IDENTITY} | dates}
