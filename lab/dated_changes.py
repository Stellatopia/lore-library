"""Per-day projections of the reader question over a date range (LL #60).

For every queried day ``reader_entry.solve`` answers twice: once with the
recorded availability and once with every source available. No other field
changes between the two questions, so an ID listed only by the second
answer is missing solely because of a service outage.
"""

from dated_basis import bases
from reader_entry import solve as project


def changes(actor, entries, links, kinds, updates, days):
    """Return one row per queried day in query order, or None when rejected.

    Each row is exactly ``{eligible, incomplete, entered, exited}``.
    ``eligible`` is the actual answer, ``incomplete`` tells whether any ID
    is missing only due to an outage, and ``entered`` and ``exited`` list
    the IDs that appeared or disappeared since the previous row, which is
    empty before the first one. A repeated date reuses its computation.
    """
    question = {"actor": actor, "links": links, "kinds": kinds, "updates": updates}
    computed = {}
    rows = []
    previous = set()
    for day in days:
        if day not in computed:
            actual, ideal = bases(entries, day)
            eligible = project(question | {"basis": actual})
            if eligible is None:
                return None
            reachable = eligible if ideal == actual else project(question | {"basis": ideal})
            if reachable is None:
                return None
            incomplete = bool(set(reachable).difference(eligible))
            computed[day] = eligible, set(eligible), incomplete
        eligible, current, incomplete = computed[day]
        rows.append(
            {
                "eligible": list(eligible),
                "incomplete": incomplete,
                "entered": sorted(current - previous),
                "exited": sorted(previous - current),
            }
        )
        previous = current
    return rows
