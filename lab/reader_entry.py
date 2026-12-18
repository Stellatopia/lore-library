"""Reader-facing ID filter after verified rewrites (LL #60): the ``solve(x)`` entry point."""

from reader_filter import visible
from rebuild_entry import solve as rebuild
from recovery_scope import scope

_KEYS = frozenset(("basis", "actor", "links", "kinds", "updates"))


def solve(x):
    """Return the sorted derived IDs this reader may see at query time, or ``None``.

    x is exactly ``{basis, actor, links, kinds, updates}``. ``scope`` splits
    the originals into the permanently withdrawn ones and the ones hidden for
    this reader at query time. ``rebuild`` decides, against the original links, which
    derived IDs regained support after the verified rewrites; ``visible``
    decides which derived IDs avoid all currently hidden originals once the
    rewrites are applied. Only IDs in both sets are returned, as a sorted
    list: an old downstream summary does not become valid merely because its
    upstream wiki was rewritten. No removal is issued, no count is exposed,
    nothing is mutated and any invalid data or delegated rejection yields
    ``None``.
    """
    if not isinstance(x, dict) or x.keys() != _KEYS:
        return None
    scoped = scope(x["basis"], x["actor"])
    if scoped is None:
        return None
    permanent, hidden = scoped
    sources = list(x["basis"])
    rebuilt = rebuild(
        {
            "sources": sources,
            "links": x["links"],
            "removed": permanent,
            "kinds": x["kinds"],
            "updates": x["updates"],
        }
    )
    if rebuilt is None:
        return None
    unaffected = visible(sources, x["links"], x["updates"], hidden)
    if unaffected is None:
        return None
    return sorted(set(rebuilt["eligible"]) & unaffected)
