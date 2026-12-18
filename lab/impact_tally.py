"""Owner-only impact tally over derived items.

solve(x) takes ``[kinds, affected, recomputed]``: ``kinds`` maps every derived
item name to wiki, summary, analysis or edge; ``affected`` lists names from
``kinds`` and ``recomputed`` lists names from ``affected``. Both lists are
deduplicated. The result counts distinct affected items per kind, how many of
them are still pending (not recomputed) and how many were restored
(recomputed). No names are returned and malformed input yields ``None``.
"""

_KINDS = ("wiki", "summary", "analysis", "edge")


def _is_name(value):
    """Return True when ``value`` is a nonempty, nonblank string."""
    return isinstance(value, str) and bool(value.strip())


def _names(values, known):
    """Return the distinct valid names in ``values`` that appear in ``known``."""
    if not isinstance(values, (list, tuple)):
        return None
    names = set()
    for value in values:
        if not _is_name(value) or value not in known:
            return None
        names.add(value)
    return names


def solve(x):
    """Return per-kind affected counts plus ``pending`` and ``restored`` counts."""
    if not isinstance(x, (list, tuple)) or len(x) != 3:
        return None
    kinds, affected, recomputed = x
    if not isinstance(kinds, dict):
        return None
    for name, kind in kinds.items():
        if not _is_name(name) or kind not in _KINDS:
            return None
    affected_set = _names(affected, kinds)
    if affected_set is None:
        return None
    recomputed_set = _names(recomputed, affected_set)
    if recomputed_set is None:
        return None
    tally = {kind: 0 for kind in _KINDS}
    for name in affected_set:
        tally[kinds[name]] += 1
    tally["pending"] = len(affected_set - recomputed_set)
    tally["restored"] = len(recomputed_set)
    return tally
