"""Citation decision for one query date (LL #60).

``decide`` turns the parsed question into ``(decision, refs)``. A must be
current and verified first. With a false condition only A is needed, and
an exception that is removed or outside its window also leaves A. An
active exception with a true or unknown condition is required: access
loss, service failure or unverified evidence never falls back to A. Only
a supported answer carries refs, A first and then B; a nonselected ID is
never output.
"""

from select_rule import solve as select


def decide(parsed):
    """Return ``(decision, refs)`` for the parsed ``(at, condition, A, B)``."""
    at, condition, first, second = parsed
    if first["label"] == "unavailable":
        return "unavailable", []
    if first["label"] != "current" or not first["verified"]:
        return "insufficient", []
    general = [[first["id"], *first["line"]]]
    if condition is False:
        return "A", general
    if second["label"] == "restricted":
        return "insufficient", []
    if second["removed"] or not second["applicable"]:
        return "A", general
    if second["label"] == "unavailable":
        return "unavailable", []
    if second["label"] != "current" or not second["verified"]:
        return "insufficient", []
    decision = select(
        {
            "at": at,
            "general": first["window"],
            "exception": second["window"],
            "withdrawn": second["removed"],
            "condition": condition,
        }
    )
    if decision == "B":
        return "B", general + [[second["id"], *second["line"]]]
    return decision, []
