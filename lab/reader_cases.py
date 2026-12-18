"""Independent regression cases for the reader-facing ID filter (LL #60).

``run(solve)`` checks the derived IDs published to one reader of a synthetic
basis against hand-derived expectations, asserts every rejection and that the
input is never modified, and returns the number of cases. Nothing runs at
import.
"""

_CURRENT = {"readers": ["r1", "r2"], "excluded": [], "removed": False, "applicable": True, "available": True}
_BASIS = {
    "src-keep": dict(_CURRENT),
    "src-gone": dict(_CURRENT, removed=True),
    "src-private": dict(_CURRENT, readers=["r2"]),
    "src-excl": dict(_CURRENT, excluded=["r1"]),
    "src-old": dict(_CURRENT, applicable=False),
    "src-down": dict(_CURRENT, available=False),
}
_LINKS = {
    "a": ["s", "keep-note"],
    "d": ["src-down"],
    "keep-note": ["src-keep"],
    "o": ["src-old"],
    "p": ["src-private"],
    "q": ["src-excl"],
    "s": ["w"],
    "w": ["src-gone"],
}
_KINDS = {
    "a": "analysis",
    "d": "summary",
    "keep-note": "edge",
    "o": "edge",
    "p": "wiki",
    "q": "edge",
    "s": "summary",
    "w": "wiki",
}


def _clone(value):
    """Return a deep copy of the JSON ``value``."""
    if isinstance(value, list):
        return [_clone(item) for item in value]
    if isinstance(value, dict):
        return {key: _clone(item) for key, item in value.items()}
    return value


def _basis():
    """Return a fresh copy of the basis."""
    return {name: dict(source) for name, source in _BASIS.items()}


def _input(updates, actor="r1"):
    """Return a fresh valid input for ``actor`` with the given proposals."""
    return {
        "basis": _basis(),
        "actor": actor,
        "links": _clone(_LINKS),
        "kinds": dict(_KINDS),
        "updates": _clone(updates),
    }


def _published(solve, x, expected):
    """Assert that ``solve(x)`` returns exactly the sorted ``expected`` IDs."""
    before = _clone(x)
    result = solve(x)
    assert x == before, "solve modified its input"
    assert result == expected, "reader publication mismatch"
    assert isinstance(result, list) and set(result) <= set(x["links"]), "unexpected published ID"
    return 1


def _rejected(solve, x):
    """Assert that ``solve(x)`` rejects ``x`` with ``None``."""
    before = _clone(x)
    assert solve(x) is None, "invalid input accepted"
    assert x == before, "solve modified its input"
    return 1


def run(solve):
    """Run every case against ``solve`` and return the number of cases."""
    return _publications(solve) + _rejections(solve)


def _publications(solve):
    """Success cases: which derived IDs one reader may see today."""

    def published(updates, expected, actor="r1"):
        return _published(solve, _input(updates, actor), expected)

    # Nothing rewritten: only the note on the kept original survives, since
    # the private, excluded, expired and unavailable originals hide their own.
    count = published([], ["keep-note"])

    # Partial replacement: the rewritten wiki is published while the old
    # summary that was never rewritten is not, although nothing hides it today.
    count += published([["w", ["src-keep"]]], ["keep-note", "w"])

    # Full replacement: wiki, summary and the fan-in analysis are published.
    count += published(
        [["w", ["src-keep"]], ["s", ["w"]], ["a", ["s", "keep-note"]]],
        ["a", "keep-note", "s", "w"],
    )

    # A private replacement is eligible for the rebuild but not for this reader.
    count += published([["w", ["src-private"]]], ["keep-note"])
    count += published([["w", ["src-private"]]], ["keep-note", "p", "q", "w"], actor="r2")

    # Date expiry and an unavailable service hide the replacement as well.
    count += published([["w", ["src-old"]]], ["keep-note"])
    count += published([["w", ["src-down"]]], ["keep-note"])

    # Fan-in through a private dependency: published only for its reader.
    fan_in = [["w", ["src-keep"]], ["s", ["w"]], ["a", ["s", "p"]]]
    count += published(fan_in, ["keep-note", "s", "w"])
    count += published(fan_in, ["a", "keep-note", "p", "q", "s", "w"], actor="r2")

    # An actor who is no reader sees nothing at all.
    count += published([], [], actor="r3")
    count += published([["w", ["src-keep"]]], [], actor="r3")
    return count


def _rejections(solve):
    """Failure cases: every invalid input is rejected."""

    def rejected(updates, **fields):
        x = _input(updates)
        x.update(fields)
        return _rejected(solve, x)

    # Cycles through the rewrites.
    count = rejected([["w", ["s"]], ["s", ["w"]]])
    count += rejected([["w", ["w"]]])

    # Invalid updates: outside the closure, unknown, duplicated or malformed.
    count += rejected([["o", ["src-keep"]]])
    count += rejected([["w", ["nope"]]])
    count += rejected([["w", []]])
    count += rejected([["w", ["src-keep"], 1]])
    count += rejected([["w", ["src-keep"]], ["w", ["src-keep"]]])
    count += rejected([["w", "src-keep"]])
    count += rejected({"w": ["src-keep"]})

    # Invalid graph or kinds.
    count += rejected([], links=dict(_LINKS, w=[]))
    count += rejected([], links=dict(_LINKS, w=["nope"]))
    count += rejected([], kinds=dict(_KINDS, w="report"))
    count += rejected([], kinds={name: kind for name, kind in _KINDS.items() if name != "w"})

    # Invalid basis or actor.
    count += rejected([], basis={})
    count += rejected([], basis=None)
    count += rejected([], actor="")
    count += rejected([], actor=None)
    basis = _basis()
    basis["src-keep"]["actor"] = "r1"
    count += rejected([], basis=basis)
    basis = _basis()
    del basis["src-keep"]["readers"]
    count += rejected([], basis=basis)

    # Invalid top-level shape.
    baseline = _input([])
    for bad in (None, [], "input", 7, True, [baseline]):
        count += _rejected(solve, bad)
    for key in baseline:
        count += _rejected(solve, {name: value for name, value in baseline.items() if name != key})
    count += _rejected(solve, dict(baseline, extra=None))
    return count
