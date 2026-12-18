"""Owner-only simulation. A revision identifies a snapshot, never a date."""

from recovery_run import recover


def solve(x):
    if not isinstance(x, dict) or x.keys() != {"revision", "actor", "basis", "links", "resume", "budget"}:
        return None
    return recover(**x)
