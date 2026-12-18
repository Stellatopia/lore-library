"""Validation of the rebuild proposals for a withdrawn original (LL #60).

The input is exactly ``{sources, links, removed, kinds, updates}``. The
first three fields are validated by ``withdraw_plan.build`` with an empty
journal and a zero budget; ``kinds`` maps every derived ID, and nothing
else, to a valid ``impact_tally`` kind; ``updates`` is a list of
``[affected_id, replacement_dependencies]`` proposals whose IDs are unique
and belong to the affected closure. The final graph with every replacement
applied is validated by ``withdraw_plan.build`` again, so an unknown
reference, a cycle (even among hidden items), an empty or duplicate
dependency list or a bad type is rejected. Malformed input yields ``None``
and the caller's data is never modified.
"""

from withdraw_plan import build

_KEYS = frozenset(("sources", "links", "removed", "kinds", "updates"))
_KINDS = ("wiki", "summary", "analysis", "edge")


def _is_tally(kinds, derived):
    """Return True when ``kinds`` maps exactly the derived IDs to valid kinds."""
    return (
        isinstance(kinds, dict) and kinds.keys() == derived and all(kind in _KINDS for kind in kinds.values())
    )


def _rewrites(updates, affected):
    """Return ``{affected ID: replacement dependencies}`` or ``None``.

    Every proposal is a two-element list, its ID is an affected derived ID
    and no ID is proposed twice; the dependencies themselves are left to the
    final graph validation.
    """
    if not isinstance(updates, list):
        return None
    rewrites = {}
    for update in updates:
        if not isinstance(update, list) or len(update) != 2:
            return None
        item, deps = update
        if not isinstance(item, str) or item not in affected or item in rewrites:
            return None
        rewrites[item] = deps
    return rewrites


def validate(x):
    """Return ``(kinds, unaffected, affected, supported, rewrites)`` or ``None``.

    ``unaffected`` and ``affected`` split the derived IDs by the original
    withdrawal; ``supported`` holds the retained originals and the unaffected
    derived IDs, the only dependencies trusted before any release.
    """
    if not isinstance(x, dict) or x.keys() != _KEYS:
        return None
    graph = {
        "sources": x["sources"],
        "links": x["links"],
        "removed": x["removed"],
        "journal": [],
        "budget": 0,
    }
    plan = build(graph)
    if plan is None:
        return None
    derived, affected, _ = plan
    if not _is_tally(x["kinds"], derived):
        return None
    rewrites = _rewrites(x["updates"], affected)
    if rewrites is None:
        return None
    graph["links"] = dict(x["links"])
    graph["links"].update(rewrites)
    if build(graph) is None:
        return None
    retained = set(x["sources"]) - set(x["removed"])
    unaffected = derived - affected
    return x["kinds"], unaffected, affected, retained | unaffected, rewrites
