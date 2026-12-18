"""Independent checks for the safe public failure (LL PR 112).

``run(solve)`` feeds ``solve`` hand-built event lists and compares the
answers with expectations derived by hand from the contract. The number of
passed assertions is returned; nothing runs at import and a failing
assertion names its case without echoing any input.
"""

_BASE = {"path": "insufficient", "reference": None}
_REMOVED = {"path": "insufficient", "reference": None, "reason": "source_removed", "review_required": True}
_EXCLUDED = {
    "path": "insufficient",
    "reference": None,
    "reason": "source_removed_from_scope",
    "review_required": True,
}
_UNAVAILABLE = {"path": "insufficient", "reference": None, "reason": "service_unavailable"}
_ANSWERS = (_BASE, _REMOVED, _EXCLUDED, _UNAVAILABLE)
_ORDER = (
    ("resolved", _BASE),
    ("removed", _REMOVED),
    ("excluded", _EXCLUDED),
    ("expired", _BASE),
    ("unavailable", _UNAVAILABLE),
    ("unresolved", _BASE),
    ("invalid", _BASE),
)


def _clone(value):
    if isinstance(value, dict):
        return {key: _clone(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_clone(item) for item in value]
    return value


def _event(status, same_scope=True, identified=True):
    return {"status": status, "same_scope": same_scope, "identified": identified}


def _question(*events):
    return {"events": list(events)}


def run(solve):
    passed = 0

    def expect(actual, wanted, label):
        nonlocal passed
        passed += 1
        if actual != wanted:
            raise AssertionError(label)

    # A trusted removal is the strongest evidence, a foreign removal is no
    # evidence and a trusted exclusion is reported as its own reason.
    expect(
        [
            solve(_question(_event("removed"))),
            solve(_question(_event("removed", identified=False))),
            solve(_question(_event("removed", same_scope=False))),
            solve(_question(_event("excluded"))),
        ],
        [_REMOVED, _BASE, _BASE, _EXCLUDED],
        "trusted removal versus foreign or excluded",
    )

    # Every status alone: three carry evidence, the rest are silence.
    expect(
        [solve(_question(_event(status))) for status, _ in _ORDER],
        [answer for _, answer in _ORDER],
        "every status alone",
    )

    # Removal beats exclusion beats service outage, whatever the order
    # and whichever events are foreign.
    expect(
        [
            solve(_question(_event("unavailable"), _event("excluded"), _event("removed"))),
            solve(_question(_event("removed"), _event("excluded"), _event("unavailable"))),
            solve(_question(_event("excluded"), _event("unavailable"))),
            solve(_question(_event("unavailable"), _event("excluded"))),
            solve(_question(_event("unavailable"), _event("removed"))),
            solve(_question(_event("unavailable"), _event("removed", same_scope=False))),
            solve(_question(_event("excluded"), _event("unavailable", identified=False))),
        ],
        [_REMOVED, _REMOVED, _EXCLUDED, _EXCLUDED, _REMOVED, _UNAVAILABLE, _EXCLUDED],
        "status priorities",
    )

    # The same events in any order give the same answer.
    mixed = [
        _event("unavailable"),
        _event("resolved"),
        _event("expired"),
        _event("excluded"),
        _event("unresolved"),
        _event("invalid"),
    ]
    expect(
        [
            solve(_question(*mixed)),
            solve(_question(*reversed(mixed))),
            solve(_question(mixed[3], mixed[0], mixed[4], mixed[2], mixed[5], mixed[1])),
            solve(_question(mixed[5], mixed[2], mixed[4], mixed[1], mixed[0], mixed[3])),
        ],
        [_EXCLUDED] * 4,
        "deterministic under reordering",
    )

    # No trusted evidence: empty, silent statuses or foreign events never
    # imply a removal.
    expect(
        [
            solve(_question()),
            solve(_question(_event("resolved"), _event("expired"), _event("unresolved"), _event("invalid"))),
            solve(
                _question(
                    _event("removed", same_scope=False),
                    _event("excluded", identified=False),
                    _event("unavailable", same_scope=False),
                )
            ),
            solve(_question(_event("removed", same_scope=False, identified=False))),
        ],
        [_BASE] * 4,
        "no evidence and no removal from silence",
    )

    # Privacy: every answer is one of the constant objects; no status,
    # ID, count or detail of any event reaches the output.
    answers = [
        solve(_question(_event("removed", identified=False), _event("expired"))),
        solve(_question(_event("unavailable"), _event("resolved"), _event("invalid"))),
        solve(_question(_event("excluded"), _event("unavailable", same_scope=False))),
        solve(_question(*_ORDER and [_event(status) for status, _ in _ORDER])),
    ]
    expect(
        all(answer in _ANSWERS for answer in answers)
        and answers == [_BASE, _UNAVAILABLE, _EXCLUDED, _REMOVED],
        True,
        "only constant answers",
    )

    # Strict types and exact keys: invalid anywhere, even after a removal.
    def altered(question, **fields):
        question.update(fields)
        return question

    def event_with(status="removed", **fields):
        return dict(_event(status), **fields)

    invalid = [
        (altered(_question(), events="removed"), "events not a list"),
        (altered(_question(), events=None), "null events"),
        (altered(_question(), events={"status": "removed"}), "events not a list object"),
        (altered(_question(), extra=1), "extra key"),
        ({}, "missing events"),
        ([], "input not an object"),
        (None, "null input"),
        (_question("removed"), "event not an object"),
        (_question(None), "null event"),
        (_question(["removed"]), "event not an object list"),
        (_question({"status": "removed", "same_scope": True}), "missing identified"),
        (_question({"status": "removed", "identified": True}), "missing same_scope"),
        (_question({"same_scope": True, "identified": True}), "missing status"),
        (_question(event_with(payload="secret")), "extra event key"),
        (_question(_event("delete")), "unknown status"),
        (_question(_event("")), "blank status"),
        (_question(_event("Removed")), "case sensitive status"),
        (_question(_event(1)), "numeric status"),
        (_question(_event(None)), "null status"),
        (_question(_event(True)), "boolean status"),
        (_question(_event(["removed"])), "list status"),
        (_question(_event("removed", same_scope=1)), "same_scope not strict"),
        (_question(_event("removed", same_scope=0)), "zero same_scope"),
        (_question(_event("removed", same_scope="true")), "text same_scope"),
        (_question(_event("removed", same_scope=None)), "null same_scope"),
        (_question(_event("removed", identified=1)), "identified not strict"),
        (_question(_event("removed", identified="yes")), "text identified"),
        (_question(_event("removed", identified=None)), "null identified"),
        (_question(_event("removed"), {"status": "removed", "same_scope": True}), "malformed after removed"),
        (_question(_event("removed"), _event("removed", same_scope=1)), "untyped after removed"),
        (_question(_event("removed"), None), "null after removed"),
        (
            _question(_event("removed"), _event("excluded", same_scope=False, identified="no")),
            "foreign malformed after removed",
        ),
        (
            _question(
                _event("resolved"), _event("expired"), _event("unavailable", identified=False, same_scope=0)
            ),
            "late malformed",
        ),
    ]
    for question, label in invalid:
        if solve(question) is not None:
            raise AssertionError(label)
    passed += 1

    # The caller's data is left untouched.
    question = _question(_event("removed"), _event("excluded", same_scope=False), _event("unavailable"))
    before = _clone(question)
    answer = solve(question)
    expect(question == before, True, "input left untouched")
    expect(answer, _REMOVED, "answer from an untouched input")
    return passed
