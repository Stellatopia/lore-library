"""Query-time citation decision (LL #60): the ``solve(x)`` entry point."""

from citation_decision import decide
from citation_input import validate


def solve(x):
    """Return ``{decision, refs}`` for ``x``, or ``None`` when malformed.

    ``citation_input`` states the contract and validates every field
    before ``citation_decision`` resolves the answer. ``refs`` is empty
    except for a supported answer and the caller's data is never modified.
    """
    parsed = validate(x)
    if parsed is None:
        return None
    decision, refs = decide(parsed)
    return {"decision": decision, "refs": refs}
