"""Withdrawal plan for owner-only derived data (LL #60); nothing is deleted.

Pure functions over decoded JSON data: no I/O, no imports, no mutation of
caller data, no recursion. build validates the input object, the graph and
the removal set, then returns the affected closure and the ordered plan.
Malformed input yields None instead of raising.
"""

_INPUT_KEYS = frozenset(("sources", "links", "removed", "journal", "budget"))


def _is_name(value):
    """True for an opaque ID: a nonempty, nonblank string."""
    return isinstance(value, str) and bool(value.strip())


def _names(value, allow_empty):
    """Return the set of IDs in a duplicate-free list of IDs, or None.

    An empty list is accepted only when allow_empty is true.
    """
    if not isinstance(value, list) or (not value and not allow_empty):
        return None
    if not all(_is_name(item) for item in value):
        return None
    if len(set(value)) != len(value):
        return None
    return set(value)


def _topological_order(links):
    """Return every derived ID with its dependencies first, or None on a cycle."""
    pending = {item: 0 for item in links}
    dependents = {item: [] for item in links}
    for item, deps in links.items():
        for dep in deps:
            if dep in links:
                pending[item] += 1
                dependents[dep].append(item)
    order = []
    ready = [item for item, count in pending.items() if count == 0]
    while ready:
        item = ready.pop()
        order.append(item)
        for dependent in dependents[item]:
            pending[dependent] -= 1
            if pending[dependent] == 0:
                ready.append(dependent)
    return order if len(order) == len(links) else None


def _affected(order, links, removed):
    """Return the derived IDs that transitively depend on a removed original."""
    affected = set()
    for item in order:
        if any(dep in removed or dep in affected for dep in links[item]):
            affected.add(item)
    return affected


def _waves(affected, links):
    """Order the affected derived IDs downstream copies first, wave by wave.

    A wave holds every remaining item that no remaining item depends on,
    sorted by ID. The wave is removed before new leaves are considered, so
    items never join a wave in progress.
    """
    remaining = set(affected)
    blockers = {item: 0 for item in remaining}
    for item in remaining:
        for dep in links[item]:
            if dep in remaining:
                blockers[dep] += 1
    plan = []
    while remaining:
        wave = sorted(item for item in remaining if blockers[item] == 0)
        for item in wave:
            remaining.discard(item)
            for dep in links[item]:
                if dep in remaining:
                    blockers[dep] -= 1
        plan.extend(wave)
    return plan


def build(x):
    """Validate x and return (derived, affected, plan), or None when malformed.

    x has exactly the keys sources, links, removed, journal and budget. This
    function checks the graph parts: sources is a nonempty list of unique
    original IDs, removed a duplicate-free list of original IDs (it may be
    empty), and links maps each derived ID, never an original, to a nonempty
    list of unique dependency IDs that are original or derived. Unknown
    references and any cycle, even among unaffected items, are rejected;
    journal and budget are checked by withdraw_log.

    derived is the set of all derived IDs, affected the subset that depends
    transitively on a removed original, and plan the affected IDs in
    withdrawal order.
    """
    if not isinstance(x, dict) or x.keys() != _INPUT_KEYS:
        return None
    sources = _names(x["sources"], False)
    removed = _names(x["removed"], True)
    links = x["links"]
    if sources is None or removed is None or not isinstance(links, dict):
        return None
    if not removed <= sources:
        return None
    derived = set(links)
    if not all(_is_name(item) for item in derived) or derived & sources:
        return None
    known = sources | derived
    for deps in links.values():
        if not isinstance(deps, list) or not deps:
            return None
        if not all(isinstance(dep, str) and dep in known for dep in deps):
            return None
        if len(set(deps)) != len(deps):
            return None
    order = _topological_order(links)
    if order is None:
        return None
    affected = _affected(order, links, removed)
    return derived, affected, _waves(affected, links)
