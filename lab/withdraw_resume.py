"""Restartable removal planner for owner-only derived data (LL #60).

Pure orchestration over decoded JSON data: no I/O, no mutation of caller
data. Malformed input, or a journal that is not the exact prefix of the
plan, yields None instead of raising. Only derived IDs are echoed; removed
originals, dependencies and sources never appear in the result.
"""

import withdraw_log
import withdraw_plan


def solve(x):
    """Return the removal state for x, or None when x is malformed or mismatches.

    x has exactly the keys sources, links, removed, journal and budget, as
    validated by withdraw_plan.build and withdraw_log.records. The result
    holds:
      - hidden: sorted IDs of every affected derived item (removed originals
        are hidden as well but never echoed);
      - visible: sorted IDs of every other derived item;
      - actions: only the new [seq, item] records, at most budget of them;
      - journal: the verified journal extended with the new records;
      - pending: the number of plan items not yet recorded;
      - status: 'pending' while items remain, else 'done'.
    A replay with the final journal yields no actions.
    """
    resolved = withdraw_plan.build(x)
    if resolved is None:
        return None
    derived, affected, plan = resolved
    journal = x["journal"]
    extended = withdraw_log.records(plan, journal, x["budget"])
    if extended is None:
        return None
    pending = len(plan) - len(extended)
    return {
        "hidden": sorted(affected),
        "visible": sorted(derived - affected),
        "actions": extended[len(journal) :],
        "journal": extended,
        "pending": pending,
        "status": "pending" if pending else "done",
    }
