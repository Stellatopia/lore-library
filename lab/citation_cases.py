"""Independent checks for the citation decision (LL #60).

``run(solve)`` feeds ``solve`` hand-built questions and compares the
answers with expectations derived by hand from the contract. The number of
passed assertions is returned; nothing runs at import and a failing
assertion names its case without echoing any input.
"""

_EXCEPTION = {"from": "2024-02-29", "until": "2024-04-01"}


def _clone(value):
    if isinstance(value, dict):
        return {key: _clone(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_clone(item) for item in value]
    return value


def _fragment(name, **fields):
    row = {
        "id": name,
        "window": None,
        "readers": ["r"],
        "excluded": [],
        "removed": False,
        "available": True,
        "verified": True,
        "line": [2, 4],
    }
    row.update(fields)
    return row


def _exception(**fields):
    """Return the exception fragment ``b``, active from 2024-02-29 to 2024-03-31."""
    fields.setdefault("window", _EXCEPTION)
    fields.setdefault("line", [5, 5])
    return _fragment("b", **fields)


def _question(at="2024-02-29", condition=True, **rows):
    """Return a valid question with the general rule ``a`` and the exception ``b``."""
    merged = {"A": _fragment("a"), "B": _exception()}
    merged.update(rows)
    return {"at": at, "actor": "r", "condition": condition, "A": merged["A"], "B": merged["B"]}


def _answer(decision, refs=()):
    return {"decision": decision, "refs": [list(ref) for ref in refs]}


def run(solve):
    passed = 0

    def expect(actual, wanted, label):
        nonlocal passed
        passed += 1
        if actual != wanted:
            raise AssertionError(label)

    rule = ("a", 2, 4)
    both = (rule, ("b", 5, 5))

    # Both boundaries: the exception starts on its from day and ends
    # before its until day.
    days = ("2024-02-28", "2024-02-29", "2024-03-31", "2024-04-01")
    expect(
        [solve(_question(at)) for at in days],
        [_answer("A", (rule,)), _answer("B", both), _answer("B", both), _answer("A", (rule,))],
        "both window boundaries",
    )

    # A is always required: service failure, inactivity, removal, denial
    # and unverified evidence each block the answer.
    expect(
        [
            solve(_question(A=_fragment("a", available=False))),
            solve(_question(A=_fragment("a", window={"from": "2024-03-01"}))),
            solve(_question(A=_fragment("a", removed=True))),
            solve(_question(A=_fragment("a", excluded=["r"]))),
            solve(_question(A=_fragment("a", verified=False))),
        ],
        [_answer("unavailable")] + [_answer("insufficient")] * 4,
        "general rule not resolved",
    )

    # An unknown condition asks for clarification once the exception is
    # required and resolved; the earlier rules decide otherwise.
    expect(
        [
            solve(_question(condition=None)),
            solve(_question("2024-02-28", None)),
            solve(_question(condition=None, B=_exception(available=False))),
            solve(_question(condition=None, B=_exception(removed=True))),
            solve(_question(condition=None, B=_exception(verified=False))),
        ],
        [
            _answer("clarify"),
            _answer("A", (rule,)),
            _answer("unavailable"),
            _answer("A", (rule,)),
            _answer("insufficient"),
        ],
        "unknown condition",
    )

    # Restrictions unrelated to the needed evidence never block the answer.
    expect(
        [
            solve(_question(condition=False, B=_exception(excluded=["r"]))),
            solve(_question(condition=False, B=_exception(readers=[]))),
            solve(_question(condition=False, B=_exception(available=False, verified=False))),
            solve(_question(A=_fragment("a", excluded=["s"]), B=_exception(excluded=["s"]))),
        ],
        [_answer("A", (rule,))] * 3 + [_answer("B", both)],
        "unrelated restrictions",
    )

    # An active exception with a true or unknown condition is required:
    # access loss and unverified evidence never fall back to A.
    expect(
        [
            solve(_question(B=_exception(readers=["s"]))),
            solve(_question(B=_exception(excluded=["r"]))),
            solve(_question(B=_exception(verified=False))),
            solve(_question(condition=None, B=_exception(verified=False))),
        ],
        [_answer("insufficient")] * 4,
        "required exception not resolved",
    )

    # A service failure of a required exception is reported as such, a
    # removed exception leaves A, and B follows A with its own lines.
    expect(
        [
            solve(_question(B=_exception(available=False))),
            solve(_question(B=_exception(removed=True, available=False, verified=False))),
            solve(_question(A=_fragment("a", line=[1, 1]), B=_exception(line=[7, 9]))),
        ],
        [_answer("unavailable"), _answer("A", (rule,)), _answer("B", (("a", 1, 1), ("b", 7, 9)))],
        "service failure and removed exception",
    )

    # The fragments must have distinct IDs.
    expect(
        [solve(_question(B=_exception(id="a"))), solve(_question(A=_fragment("x"), B=_exception(id="x")))],
        [None, None],
        "same-id rejection",
    )

    # Malformed input is rejected before deciding, inactive rows included.
    def altered(base, **fields):
        base.update(fields)
        return base

    def faulty(base, key, field, value):
        base[key][field] = value
        return base

    def dropped(base, *path):
        for key in path[:-1]:
            base = base[key]
        del base[path[-1]]
        return base

    def extended(base, path, key, value):
        for part in path:
            base = base[part]
        base[key] = value
        return base

    invalid = [
        (altered(_question(), at="2023-02-29"), "non-leap day"),
        (altered(_question(), at="2024-2-9"), "loose day"),
        (altered(_question(), at=20240229), "numeric day"),
        (altered(_question(), at=None), "null day"),
        (altered(_question(), actor=""), "blank actor"),
        (altered(_question(), actor=7), "numeric actor"),
        (altered(_question(), condition=1), "numeric condition"),
        (altered(_question(), condition="true"), "text condition"),
        (altered(_question(), A=None), "missing general rule"),
        (altered(_question(), B=[]), "exception not an object"),
        (dropped(_question(), "at"), "missing at"),
        (dropped(_question(), "condition"), "missing condition"),
        (dropped(_question(), "B"), "missing exception"),
        (extended(_question(), (), "extra", None), "extra key"),
        (extended(_question(), ("B",), "extra", 1), "extra row key"),
        (dropped(_question(), "A", "line"), "missing line"),
        (dropped(_question(), "B", "verified"), "missing verified"),
        (dropped(_question(), "B", "window"), "missing window"),
        (faulty(_question(), "A", "id", " "), "blank ID"),
        (faulty(_question(), "A", "id", 5), "numeric ID"),
        (faulty(_question(), "A", "line", [0, 2]), "line from zero"),
        (faulty(_question(), "A", "line", [3, 2]), "inverted line"),
        (faulty(_question(), "A", "line", [1, 2, 3]), "line not a pair"),
        (faulty(_question(), "A", "line", [1.0, 2]), "float line"),
        (faulty(_question(), "A", "line", [True, 2]), "boolean line"),
        (faulty(_question(), "A", "line", "2-4"), "line not a list"),
        (faulty(_question(), "A", "verified", 1), "verified not strict"),
        (faulty(_question(), "A", "removed", "no"), "removed not strict"),
        (faulty(_question(), "A", "available", None), "available not strict"),
        (faulty(_question(), "A", "readers", "r"), "readers not a list"),
        (faulty(_question(), "A", "excluded", ["r", "r"]), "duplicate exclusion"),
        (faulty(_question(), "A", "window", {"from": "2024-03-01", "until": "2024-03-01"}), "empty window"),
        (
            faulty(_question(), "A", "window", {"from": "2024-04-01", "until": "2024-03-01"}),
            "inverted window",
        ),
        (faulty(_question(), "A", "window", {"since": "2024-03-01"}), "unknown window key"),
        (faulty(_question(), "A", "window", "2024-03-01"), "window not an object"),
        (faulty(_question(), "A", "window", {"until": "2024-3-1"}), "loose window bound"),
        (faulty(_question(), "A", "window", {"from": True}), "boolean bound"),
        (faulty(_question("2024-02-28"), "B", "readers", "r"), "inactive exception still validated"),
        (
            faulty(_question(condition=False), "B", "window", {"from": "yesterday"}),
            "unused exception still validated",
        ),
        (faulty(_question(condition=False), "B", "verified", "yes"), "unused exception still strict"),
    ]
    for question, label in invalid:
        if solve(question) is not None:
            raise AssertionError(label)
    passed += 1

    # The caller's data is left untouched.
    question = _question()
    before = _clone(question)
    answer = solve(question)
    expect(question == before, True, "input left untouched")
    expect(answer, _answer("B", both), "answer from an untouched input")
    return passed
