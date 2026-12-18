"""Durable journal checkpoint for the withdrawal plan (LL #60); nothing is deleted.

Pure functions over decoded JSON data: no I/O, no imports, no mutation of
caller data. records validates the budget and the journal, then issues at
most budget further records. Malformed input yields None instead of raising.
"""

_MAX_BUDGET = 100


def _is_int(value):
    """True for a strict int; bool and float are rejected."""
    return type(value) is int


def records(plan, journal, budget):
    """Return the full journal after issuing at most budget records, or None.

    The supplied journal is not trusted: it must be a list of [seq, item]
    pairs whose seq is the strict int 1, 2, 3, ... and whose items are
    exactly the leading plan items in order. budget must be a strict int in
    0..100. The result holds the verified prefix followed by the next plan
    items, at most budget of them, each as a fresh [seq, item] pair. A
    journal longer than the plan, a gap, or any other item is a mismatch.
    """
    if not _is_int(budget) or not 0 <= budget <= _MAX_BUDGET:
        return None
    if not isinstance(journal, list) or len(journal) > len(plan):
        return None
    for index, entry in enumerate(journal, 1):
        if not isinstance(entry, list) or len(entry) != 2:
            return None
        seq, item = entry
        if not _is_int(seq) or seq != index or item != plan[index - 1]:
            return None
    issued = min(len(plan), len(journal) + budget)
    return [[seq, plan[seq - 1]] for seq in range(1, issued + 1)]
