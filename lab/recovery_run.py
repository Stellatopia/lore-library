"""Only permanent actions advance the trusted owner's journal."""

from recovery_scope import scope
from withdraw_resume import solve as plan


def _identifier(value):
    return isinstance(value, str) and bool(value.strip())


def recover(revision, actor, basis, links, resume, budget):
    groups = scope(basis, actor)
    if groups is None or not _identifier(revision):
        return None
    removed, hidden = groups
    args = dict(sources=list(basis), removed=removed, links=links, journal=[], budget=budget)
    cleanup = plan(args)
    if cleanup is None:
        return None
    if resume is not None:
        if (
            not isinstance(resume, dict)
            or resume.keys() != {"revision", "journal"}
            or not _identifier(resume["revision"])
            or not isinstance(resume["journal"], list)
        ):
            return None
        if resume["revision"] != revision:
            return {"state": "stale"}
        cleanup = plan(args | {"journal": resume["journal"]})
        if cleanup is None:
            return None
    visible = plan(args | {"removed": hidden, "budget": 0})
    return dict(
        state=cleanup["status"],
        eligible=visible["visible"],
        actions=cleanup["actions"],
        resume=dict(revision=revision, journal=cleanup["journal"]),
        pending=cleanup["pending"],
    )
