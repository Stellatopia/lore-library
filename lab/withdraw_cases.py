"""Regression examples for the withdrawal planner (LL #60).

Nothing runs on import. run(solve) feeds synthetic inputs to the passed
function and asserts its outputs: a fresh start, restarts from a checkpoint,
a final replay, refusal of invalid journals and malformed graphs, and that
the caller's input is never modified. All values are synthetic.
"""

_REFERENCE = {
    "analysis": ["summary", "edge"],
    "edge": ["wiki"],
    "peer": ["B"],
    "summary": ["wiki", "B"],
    "wiki": ["A"],
}
_HIDDEN = ["analysis", "edge", "summary", "wiki"]
_PLAN = ["analysis", "edge", "summary", "wiki"]


def _input(budget=0, journal=(), links=None, removed=("A",), sources=("A", "B")):
    """Build one fresh input object; the defaults use the reference graph."""
    graph = _REFERENCE if links is None else links
    return {
        "budget": budget,
        "journal": [list(entry) for entry in journal],
        "links": {item: list(deps) for item, deps in graph.items()},
        "removed": list(removed),
        "sources": list(sources),
    }


def _journal(count):
    """Return the first count records of the reference plan."""
    return [[seq, _PLAN[seq - 1]] for seq in range(1, count + 1)]


def _expected(actions, journal, pending):
    """Build the expected result for the reference graph."""
    return {
        "actions": actions,
        "hidden": list(_HIDDEN),
        "journal": journal,
        "pending": pending,
        "status": "pending" if pending else "done",
        "visible": ["peer"],
    }


def run(solve):
    """Assert the behavior of the passed solve function; return the check count."""
    checks = 0

    def check(actual, expected):
        """Compare one actual output with its expectation."""
        nonlocal checks
        checks += 1
        assert actual == expected, f"check {checks}: {actual!r} != {expected!r}"

    # Fresh start: the first wave is one item, the second wave two items.
    check(
        solve(_input(budget=2)),
        _expected([[1, "analysis"], [2, "edge"]], _journal(2), 2),
    )
    # Restart from a durable checkpoint recorded on the same graph.
    check(
        solve(_input(budget=1, journal=_journal(2))),
        _expected([[3, "summary"]], _journal(3), 1),
    )
    # A budget larger than the remainder never overshoots the plan.
    check(
        solve(_input(budget=10, journal=_journal(3))),
        _expected([[4, "wiki"]], _journal(4), 0),
    )
    # Replay with the final journal issues nothing.
    check(
        solve(_input(budget=1, journal=_journal(4))),
        _expected([], _journal(4), 0),
    )
    # Zero budget records nothing and stays pending.
    check(solve(_input(budget=0)), _expected([], [], 4))
    # Nothing removed: every derived item stays visible.
    check(
        solve(_input(budget=3, removed=())),
        {
            "actions": [],
            "hidden": [],
            "journal": [],
            "pending": 0,
            "status": "done",
            "visible": ["analysis", "edge", "peer", "summary", "wiki"],
        },
    )

    # Invalid prefixes: wrong item, wrong order, gaps, overshoot, bad shapes.
    for journal in (
        [[1, "summary"]],
        [[1, "analysis"], [2, "summary"]],
        [[2, "edge"]],
        [[1, "analysis"], [1, "edge"]],
        _journal(4) + [[5, "peer"]],
        [[True, "analysis"]],
        [[1.0, "analysis"]],
        [[1, "analysis", "extra"]],
        ["analysis"],
        "journal",
    ):
        check(solve(_input(budget=1, journal=journal)), None)

    # Diamonds are withdrawn one wave at a time; unrelated items stay visible.
    diamond = {"w": ["A"], "x": ["A"], "y": ["w", "x"], "z": ["y"], "p": ["B"]}
    check(
        solve(_input(budget=100, links=diamond)),
        {
            "actions": [[1, "z"], [2, "y"], [3, "w"], [4, "x"]],
            "hidden": ["w", "x", "y", "z"],
            "journal": [[1, "z"], [2, "y"], [3, "w"], [4, "x"]],
            "pending": 0,
            "status": "done",
            "visible": ["p"],
        },
    )
    # A cycle anywhere, even among unaffected items, is refused.
    check(solve(_input(budget=1, links=dict(diamond, u=["v"], v=["u"]))), None)
    check(solve(_input(budget=1, links={"a": ["b"], "b": ["a"]})), None)
    check(solve(_input(budget=1, links={"a": ["a"]})), None)

    # A deep chain is planned iteratively, downstream end first.
    chain = {"c00": ["A"]}
    for depth in range(1, 60):
        chain[f"c{depth:02d}"] = [f"c{depth - 1:02d}"]
    whole = solve(_input(budget=100, links=chain))
    check(whole["actions"][:2], [[1, "c59"], [2, "c58"]])
    check(whole["actions"][-1], [60, "c00"])
    check((whole["pending"], whole["status"]), (0, "done"))
    resumed = solve(_input(budget=7, links=chain, journal=whole["journal"][:55]))
    check(
        (len(resumed["actions"]), resumed["actions"][0], resumed["pending"]),
        (5, [56, "c04"], 0),
    )

    # Malformed graphs, removal sets and budgets are refused.
    bad = [
        _input(links={"edge": ["ghost"]}),
        _input(links={"wiki": ["A"], "A": ["B"]}),
        _input(links={"w": []}),
        _input(links={"w": ["A", "A"]}),
        _input(links={"w": ["A"], "": ["A"]}),
        _input(sources=("A", "A", "B")),
        _input(sources=()),
        _input(sources=("A", " ")),
        _input(removed=("ghost",)),
        _input(removed=("A", "A")),
        _input(budget=True),
        _input(budget=1.0),
        _input(budget=-1),
        _input(budget=101),
        _input(budget="2"),
    ]
    for case in bad:
        check(solve(case), None)
    # Malformed shapes: wrong root, extra or missing keys, non-list arrays.
    for shape in (
        None,
        [],
        dict(_input(), extra=1),
        {key: value for key, value in _input().items() if key != "links"},
        dict(_input(), sources=("A", "B")),
        dict(_input(), links=[]),
        dict(_input(), journal=None),
    ):
        check(solve(shape), None)

    # The caller's input is never modified.
    case = _input(budget=2, journal=_journal(2))
    pristine = _input(budget=2, journal=_journal(2))
    result = solve(case)
    check(case == pristine, True)
    check(result["journal"][:2] == case["journal"], True)
    return checks
