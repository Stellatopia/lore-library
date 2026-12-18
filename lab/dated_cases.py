"""Independent checks for the dated reader question (LL #60).

``run(solve)`` feeds ``solve`` hand-built questions and compares the rows
with expectations derived by hand from the contract. The number of passed
assertions is returned; nothing runs at import and a failing assertion
names its case without echoing any input.
"""

_DATES = ["2024-02-28", "2024-02-29", "2024-03-01"]
_WINDOW = {"from": "2024-02-29", "until": "2024-03-01"}
_REWRITE = [["w", ["replacement"]]]
_CHAIN = [["w", ["replacement"]], ["s", ["w"]]]


def _clone(value):
    if isinstance(value, dict):
        return {key: _clone(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_clone(item) for item in value]
    return value


def _source(**fields):
    source = {
        "readers": ["a", "b"],
        "excluded": [],
        "removed": False,
        "available": True,
        "window": None,
        "published": None,
        "ingested": "2026-12-18",
    }
    source.update(fields)
    return source


def _question(dates, updates=_REWRITE, **sources):
    """Return a valid question: ``old`` is withdrawn and ``w`` may be rewritten."""
    merged = {
        "old": _source(removed=True),
        "other": _source(),
        "replacement": _source(window=_WINDOW),
    }
    merged.update(sources)
    return {
        "actor": "a",
        "sources": merged,
        "links": {"w": ["old"], "s": ["w"], "ind": ["other"]},
        "kinds": {"w": "wiki", "s": "summary", "ind": "edge"},
        "updates": updates,
        "dates": dates,
    }


def _row(eligible, incomplete, entered, exited):
    return {
        "eligible": eligible,
        "incomplete": incomplete,
        "entered": entered,
        "exited": exited,
    }


def run(solve):
    passed = 0

    def expect(actual, wanted, label):
        nonlocal passed
        passed += 1
        if actual != wanted:
            raise AssertionError(label)

    # The rewritten wiki is eligible only on the leap day; the exclusive
    # until bound removes it again on 2024-03-01.
    leap = [
        _row(["ind"], False, ["ind"], []),
        _row(["ind", "w"], False, ["w"], []),
        _row(["ind"], False, [], ["w"]),
    ]
    expect(solve(_question(_DATES)), leap, "leap day inside an end-exclusive window")

    # The summary follows the rewritten wiki and rows keep the query order.
    expect(
        solve(_question(["2024-02-29", "2024-03-01", "2024-02-29"], _CHAIN)),
        [
            _row(["ind", "s", "w"], False, ["ind", "s", "w"], []),
            _row(["ind"], False, [], ["s", "w"]),
            _row(["ind", "s", "w"], False, ["s", "w"], []),
        ],
        "release chain on a repeated date",
    )

    # An unavailable source is an outage; a denied source is not.
    for label, fields, incomplete in (
        ("unavailable source is an outage", {"available": False}, True),
        ("excluded source is not an outage", {"excluded": ["a"]}, False),
        ("unread source is not an outage", {"readers": ["b"]}, False),
    ):
        replacement = _source(window=_WINDOW, **fields)
        rows = solve(_question(["2024-02-29"], replacement=replacement))
        expect(rows, [_row(["ind"], incomplete, ["ind"], [])], label)

    # A withdrawn original without a rewrite stays hidden even with an
    # unavailable replacement: nothing is missing only due to an outage.
    replacement = _source(window=_WINDOW, available=False)
    expect(
        solve(_question(_DATES, [], replacement=replacement)),
        [
            _row(["ind"], False, ["ind"], []),
            _row(["ind"], False, [], []),
            _row(["ind"], False, [], []),
        ],
        "withdrawal is not an outage",
    )

    # Metadata never changes an answer, not on hidden sources either.
    stamped = _question(
        _DATES,
        old=_source(removed=True, published="1999-12-31", ingested=None),
        other=_source(published="2020-01-01", ingested="2020-01-02"),
        replacement=_source(window=_WINDOW, published="2024-02-28", ingested="2099-06-06"),
    )
    expect(solve(stamped), leap, "metadata independent")

    # The caller's data is left untouched.
    question = _question(_DATES)
    before = _clone(question)
    rows = solve(question)
    expect(question == before, True, "input left untouched")
    expect(rows, leap, "rows from an untouched input")

    # Malformed input is rejected, hidden sources included.
    base = _question(_DATES)

    def altered(**fields):
        question = _clone(base)
        question.update(fields)
        return question

    def sourced(name, **fields):
        question = _clone(base)
        question["sources"][name].update(fields)
        return question

    def dropped(*path):
        question = _clone(base)
        for key in path[:-1]:
            question = question[key]
        del question[path[-1]]
        return question

    def extended(path, key, value):
        question = _clone(base)
        for part in path:
            question = question[part]
        question[key] = value
        return question

    invalid = [
        (altered(actor=""), "blank actor"),
        (altered(actor=7), "numeric actor"),
        (altered(sources={}), "empty sources"),
        (altered(sources=[]), "sources not an object"),
        (altered(links={"w": ["missing"], "s": ["w"], "ind": ["other"]}), "unknown reference"),
        (altered(links={"w": ["old", "old"], "s": ["w"], "ind": ["other"]}), "duplicate dependency"),
        (altered(kinds={"w": "wiki", "ind": "edge"}), "kind missing"),
        (altered(kinds={"w": "wiki", "s": "page", "ind": "edge"}), "unknown kind"),
        (altered(updates=[["w", []]]), "empty replacement"),
        (altered(updates=[["ind", ["other"]]]), "rewrite outside the affected closure"),
        (altered(dates=[]), "no dates"),
        (altered(dates=["2024-02-29"] * 33), "too many dates"),
        (altered(dates="2024-02-29"), "dates not a list"),
        (altered(dates=["2023-02-29"]), "non-leap day"),
        (altered(dates=["2024-2-9"]), "loose date"),
        (altered(dates=[20240229]), "numeric date"),
        (altered(dates=["2024-02-29", None]), "null date"),
        (altered(dates=["2024-02-29", "2024-02-29", "2024-13-01"]), "late invalid date"),
        (dropped("dates"), "missing dates"),
        (dropped("updates"), "missing updates"),
        (dropped("sources", "old", "ingested"), "missing ingested"),
        (dropped("sources", "old", "window"), "missing window"),
        (extended((), "extra", None), "extra key"),
        (extended(("sources", "old"), "extra", 1), "extra source key"),
        (extended(("sources",), " ", _source()), "blank source ID"),
        (extended(("sources",), "old", None), "source not an object"),
        (sourced("old", window={"from": "2024-03-01", "until": "2024-03-01"}), "empty window"),
        (sourced("old", window={"from": "2024-03-01", "until": "2024-02-28"}), "inverted window"),
        (sourced("old", window={"since": "2024-03-01"}), "unknown window key"),
        (sourced("old", window="2024-03-01"), "window not an object"),
        (sourced("old", window={"until": "2024-3-1"}), "loose window bound"),
        (sourced("old", window={"from": True}), "boolean bound"),
        (sourced("old", published="yesterday"), "published not a date"),
        (sourced("old", ingested=20240229), "ingested not a date"),
        (sourced("old", available=1), "available not strict"),
        (sourced("old", removed=None), "removed not strict"),
        (sourced("old", readers="a"), "readers not a list"),
        (sourced("old", excluded=["a", "a"]), "duplicate exclusion"),
        (sourced("replacement", excluded=["a"], published="2024-13-01"), "hidden source still validated"),
        (sourced("other", window={"from": "2024-02-29", "until": "2024-02-29"}), "equal window bounds"),
    ]
    for question, label in invalid:
        if solve(question) is not None:
            raise AssertionError(label)
    passed += 1

    # Up to 32 dates are accepted and unbounded windows agree.
    rows = solve(_question(["2024-02-29"] * 32))
    steady = _row(["ind", "w"], False, [], [])
    expect(
        rows is not None
        and len(rows) == 32
        and rows[0] == _row(["ind", "w"], False, ["ind", "w"], [])
        and all(row == steady for row in rows[1:]),
        True,
        "32 repeated dates",
    )
    first = _row(["ind", "w"], False, ["ind", "w"], [])
    for label, window in (
        ("null window", None),
        ("empty window", {}),
        ("null from bound", {"from": None, "until": "2024-03-01"}),
    ):
        replacement = _source(window=window)
        expect(solve(_question(["2024-02-28"], replacement=replacement)), [first], label)
    return passed
