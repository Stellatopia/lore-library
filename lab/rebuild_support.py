"""Release order of the rewritten derivatives after a withdrawal (LL #60).

``release`` decides which verified rewrites regain support, without
recursion and independent of the proposal order. A rewritten item is
released only once every one of its new dependencies is supported: a
retained original, an initially unaffected derivative or another released
rewrite. A dependency on a removed original, or on an affected item that was
never rewritten, never becomes supported, so the item stays hidden. The
released IDs are returned in release order: an item always follows every
rewrite it relies on.
"""


def release(supported, rewrites):
    """Return the rewritten IDs that regain support, in release order.

    ``supported`` holds the IDs trusted before any release and ``rewrites``
    maps each rewritten affected ID to its replacement dependencies.
    """
    order = sorted(rewrites)
    waiting = {}
    dependents = {item: [] for item in order}
    for item in order:
        blocked = 0
        for dep in rewrites[item]:
            if dep not in supported:
                blocked += 1
                if dep in rewrites:
                    dependents[dep].append(item)
        waiting[item] = blocked
    released = [item for item in order if waiting[item] == 0]
    cursor = 0
    while cursor < len(released):
        for dependent in dependents[released[cursor]]:
            waiting[dependent] -= 1
            if waiting[dependent] == 0:
                released.append(dependent)
        cursor += 1
    return released
