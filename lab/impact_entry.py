"""Safe public failure for a derived page without a supporting source (LL PR 112).

The ``solve(x)`` entry point never chooses a source or grants access: the
answer is always the ``insufficient`` path with a null reference, plus at
most one constant reason. Nothing from the events is echoed.
"""

from impact_events import strongest

_BASE = {"path": "insufficient", "reference": None}
_REASONS = {
    "removed": ("source_removed", True),
    "excluded": ("source_removed_from_scope", True),
    "unavailable": ("service_unavailable", False),
}


def solve(x):
    """Return ``{path, reference}`` plus the strongest evidence, or ``None``.

    Invalid input yields ``None``. A trusted removal adds ``reason`` and
    ``review_required``, an exclusion adds its own reason and the review
    flag, and a service outage adds only its reason; silence adds nothing.
    """
    valid, status = strongest(x)
    if not valid:
        return None
    result = dict(_BASE)
    evidence = _REASONS.get(status)
    if evidence is not None:
        result["reason"], review = evidence
        if review:
            result["review_required"] = True
    return result
