"""Independent regression cases for the rebuild after a withdrawal (LL #60).

``run(solve)`` checks synthetic proposals against hand-derived publications
and a naive sweep reference written here, independent of the implementation
modules, asserts every rejection and that the input is never modified, and
returns the number of cases. Nothing runs at import.
"""

_SOURCES = ["o1", "o2", "o3"]
_LINKS = {
    "a": ["e", "w"],
    "e": ["s", "x", "o3"],
    "m": ["n", "o3"],
    "n": ["x"],
    "s": ["w"],
    "w": ["o1"],
    "w2": ["o1"],
    "x": ["o2"],
}
_KINDS = {
    "a": "analysis",
    "e": "edge",
    "m": "summary",
    "n": "analysis",
    "s": "summary",
    "w": "wiki",
    "w2": "wiki",
    "x": "wiki",
}
_ALL = ["a", "e", "m", "n", "s", "w", "w2", "x"]
_VISIBLE = ["m", "n", "x"]
_HIDDEN = ["a", "e", "s", "w", "w2"]


def _clone(value):
    """Return a deep copy of the JSON ``value``."""
    if isinstance(value, list):
        return [_clone(item) for item in value]
    if isinstance(value, dict):
        return {key: _clone(item) for key, item in value.items()}
    return value


def _input(updates, removed=("o1",)):
    """Return a fresh valid input carrying the given proposals and removal."""
    return {
        "sources": list(_SOURCES),
        "links": _clone(_LINKS),
        "removed": list(removed),
        "kinds": dict(_KINDS),
        "updates": _clone(updates),
    }


def _counts(pending, restored):
    """Return the expected tally of ``restored`` among the affected IDs."""
    counts = {kind: 0 for kind in ("wiki", "summary", "analysis", "edge")}
    for item in pending + restored:
        counts[_KINDS[item]] += 1
    counts["pending"] = len(pending)
    counts["restored"] = len(restored)
    return counts


def _oracle(links, removed, updates):
    """Return ``(eligible, pending)`` by naive repeated sweeps until stable."""
    gone = set(removed)
    affected = set()
    stable = False
    while not stable:
        stable = True
        for item, deps in links.items():
            if item not in affected and any(dep in gone or dep in affected for dep in deps):
                affected.add(item)
                stable = False
    restored = set()
    stable = False
    while not stable:
        stable = True
        for item, deps in updates:
            if item not in restored and all(
                dep not in gone and (dep not in affected or dep in restored) for dep in deps
            ):
                restored.add(item)
                stable = False
    return sorted((set(links) - affected) | restored), sorted(affected - restored)


def _accepted(solve, x, eligible, pending, restored):
    """Assert that ``solve(x)`` publishes exactly the given eligibility."""
    assert _oracle(x["links"], x["removed"], x["updates"]) == (eligible, pending), "reference disagreement"
    before = _clone(x)
    result = solve(x)
    assert x == before, "solve modified its input"
    assert result == {
        "eligible": eligible,
        "pending": pending,
        "counts": _counts(pending, restored),
    }, "rebuild publication mismatch"
    assert isinstance(result, dict) and set(result) == {"eligible", "pending", "counts"}, "output keys"
    assert set(_SOURCES).isdisjoint(eligible) and set(_SOURCES).isdisjoint(pending), "source id published"
    assert set(eligible).isdisjoint(pending), "an item is both visible and hidden"
    return 1


def _rejected(solve, x):
    """Assert that ``solve(x)`` rejects ``x`` with ``None``."""
    before = _clone(x)
    assert solve(x) is None, "malformed input accepted"
    assert x == before, "solve modified its input"
    return 1


def _orders(solve, x, eligible, pending, restored):
    """Assert the same publication for the reversed and the rotated proposals."""
    updates = x["updates"]
    half = len(updates) // 2
    count = 0
    for order in (updates[::-1], updates[half:] + updates[:half]):
        if order != updates:
            count += _accepted(solve, dict(x, updates=_clone(order)), eligible, pending, restored)
    return count


def run(solve):
    """Run every case against ``solve`` and return the number of cases."""
    return _publications(solve) + _rejections(solve)


def _publications(solve):
    """Success cases: which rewritten derivatives regain support."""

    def published(updates, eligible, pending, restored, removed=("o1",)):
        x = _input(updates, removed)
        return _accepted(solve, x, eligible, pending, restored) + _orders(
            solve, x, eligible, pending, restored
        )

    # No proposal: the affected closure stays hidden and the rest is visible.
    count = published([], _VISIBLE, _HIDDEN, [])

    # Multi-hop with only the root rewritten: a dependent that was never
    # rewritten stays hidden.
    count += published([["w", ["o2"]]], ["m", "n", "w", "x"], ["a", "e", "s", "w2"], ["w"])

    # Multi-hop with the whole chain rewritten, proposals last dependency first.
    count += published(
        [["a", ["e", "w"]], ["e", ["s", "x", "o3"]], ["s", ["w"]], ["w", ["o2"]], ["w2", ["x"]]],
        _ALL,
        [],
        ["a", "e", "s", "w", "w2"],
    )

    # Fan-in: a needs both e and w2; w2 is missing, then rewritten.
    count += published(
        [["a", ["e", "w2"]], ["e", ["x"]]],
        ["e", "m", "n", "x"],
        ["a", "s", "w", "w2"],
        ["e"],
    )
    count += published(
        [["a", ["e", "w2"]], ["e", ["x"]], ["w2", ["o2"]]],
        ["a", "e", "m", "n", "w2", "x"],
        ["s", "w"],
        ["a", "e", "w2"],
    )

    # Stale dependencies: the removed original, and a dependency that was
    # never rewritten.
    count += published([["w", ["o1"]], ["s", ["w"]]], _VISIBLE, _HIDDEN, [])
    count += published([["e", ["s", "x", "o3"]], ["a", ["e", "w"]]], _VISIBLE, _HIDDEN, [])

    # Unrelated evidence: e drops its stale dependency for unaffected support.
    count += published([["e", ["x", "n", "m", "o2"]]], ["e", "m", "n", "x"], ["a", "s", "w", "w2"], ["e"])

    # Empty removal: nothing is affected and nothing can be proposed.
    count += published([], _ALL, [], [], removed=())

    # A second removal hides m as well; every hidden item is then rewritten.
    both = ("o1", "o3")
    count += published([], ["n", "x"], ["a", "e", "m", "s", "w", "w2"], [], removed=both)
    count += published(
        [["m", ["n"]], ["w", ["o2"]], ["w2", ["x"]], ["s", ["w"]], ["e", ["s", "x"]], ["a", ["e", "w"]]],
        _ALL,
        [],
        ["a", "e", "m", "s", "w", "w2"],
        removed=both,
    )
    return count


def _rejections(solve):
    """Failure cases: every malformed or inconsistent input is rejected."""

    def rejected(updates, **fields):
        x = _input(updates)
        x.update(fields)
        return _rejected(solve, x)

    # Cycles among hidden items, through a replacement and by self reference.
    count = rejected([["a", ["e"]], ["e", ["a"]]])
    count += rejected([["a", ["e"]], ["e", ["s"]], ["s", ["a"]]])
    count += rejected([["w", ["w"]]])
    count += rejected([["w", ["o2"]], ["s", ["w"]], ["e", ["s", "x", "a"]]])

    # Malformed proposals: the container, the row, the identifier, the dependencies.
    for bad in (None, {}, "w", 7, True, [("w", ["o2"])]):
        count += rejected(bad)
    for bad in (None, "w", 7, ["w"], ["w", ["o2"], 1], {"w": ["o2"]}):
        count += rejected([bad])
    for bad in (7, None, ["w"], "x", "n", "m", "o1", "o3", "zz", "", " "):
        count += rejected([[bad, ["o2"]]])
    count += rejected([["w", ["o2"]], ["w", ["o3"]]])
    for bad in (
        None,
        "o2",
        7,
        {"o2": 1},
        ("o2",),
        [],
        ["o2", "o2"],
        ["nope"],
        [7],
        ["o2", 7],
        ["o2", "nope"],
    ):
        count += rejected([["w", bad]])
    count += rejected([["w", ["o2"]], ["s", ["nope"]]])

    # The graph, as validated by the withdrawal plan.
    links = dict(_LINKS, n=["x", "m"])
    count += rejected([], links=links)
    links = dict(_LINKS, n=["zz"])
    count += rejected([], links=links)
    links = dict(_LINKS, n=[])
    count += rejected([], links=links)
    count += rejected([], sources=[])
    count += rejected([], sources=["o1", "o1", "o2", "o3"])
    count += rejected([], removed=["o9"])
    count += rejected([], removed=["o1", "o1"])
    count += rejected([], removed="o1")
    count += rejected([], links=None)
    count += rejected([["w", ["o2"]]], removed="o1")

    # Kinds: wrong container, missing, extra or invalid entries.
    for bad in (None, [], "wiki"):
        count += rejected([], kinds=bad)
    count += rejected([], kinds={name: kind for name, kind in _KINDS.items() if name != "w"})
    for extra in ({"o1": "wiki"}, {"zz": "edge"}):
        count += rejected([], kinds=dict(_KINDS, **extra))
    for kind in ("report", None, 7, True, "Wiki", ""):
        count += rejected([], kinds=dict(_KINDS, w=kind))
    count += rejected([["w", ["o2"]]], kinds=dict(_KINDS, w="report"))

    # The input object itself.
    baseline = _input([])
    for bad in (None, [], "input", 7, True, [baseline]):
        count += _rejected(solve, bad)
    for key in baseline:
        count += _rejected(solve, {name: value for name, value in baseline.items() if name != key})
    for extra in ({"journal": []}, {"budget": 0}, {"extra": None}):
        count += _rejected(solve, dict(baseline, **extra))
    return count
