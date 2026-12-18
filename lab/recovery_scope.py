"""Separate permanent withdrawals from per-reader visibility at query time."""

from current_basis import solve as classify


def scope(basis, actor):
    if not isinstance(basis, dict) or not basis:
        return None
    permanent, hidden = [], []
    for name, source in basis.items():
        if not isinstance(source, dict) or "actor" in source:
            return None
        label = classify(source | {"actor": actor})
        if label is None:
            return None
        # Access denial masks the classification even for a removed source.
        if source["removed"]:
            permanent.append(name)
        if label != "current":
            hidden.append(name)
    return permanent, hidden
