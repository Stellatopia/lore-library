"""Reader-facing exclusions after verified rewrites (LL #60).

``visible`` applies every validated update to a copy of the original links
and asks ``withdraw_plan.build`` which derived IDs depend, directly or not,
on an original hidden at question time. It returns the derived IDs the
reader is not excluded from, or ``None`` when the overridden graph is
invalid. The caller's data is never modified.
"""

from withdraw_plan import build


def visible(sources, links, updates, hidden):
    """Return the derived IDs unaffected by the ``hidden`` originals, or ``None``.

    ``updates`` are the validated ``[affected_id, replacement_dependencies]``
    proposals; they override ``links`` for this computation only.
    """
    overridden = dict(links)
    overridden.update(dict(updates))
    plan = build(
        {
            "sources": sources,
            "links": overridden,
            "removed": hidden,
            "journal": [],
            "budget": 0,
        }
    )
    if plan is None:
        return None
    derived, affected, _ = plan
    return derived - affected
