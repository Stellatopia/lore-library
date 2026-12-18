"""Use the query boundary and track actual resolutions, not dictionary key order."""

import pytest
from query import query

LID, A, B, ELSEWHERE = (f"00000000-0000-0000-0000-{n:012}" for n in range(4))


def ref(sid):
    return dict(library_id=LID, source_id=sid, version=1, content_sha256="a" * 64, start_line=3, end_line=3)


def ask(groups, condition, *, hidden=False, seen=None, pages=None, at="2024-03-01"):
    hits = [
        {"document": {"filename": f"{index:02}-note.md"}, "source_refs": refs}
        for index, refs in enumerate(groups, 1)
    ]

    def request(path, data=None, text=False):
        if path.endswith("/search"):
            return {"hits": hits}
        if path.endswith("/resolve"):
            sid = data["source_ref"]["source_id"]
            if seen is not None:
                seen.append(sid)
            if hidden and sid == B:
                return {"status": "removed", "text": "secret"}
            return ref(sid) | dict(status="resolved", content_hash_verified=True, text="answer-" + sid)
        if path.endswith("/provenance"):
            sid = path.split("/")[-2]
            start = "2024-01-01" if sid == A else "2024-03-01"
            return dict(source_id=sid, sha256="a" * 64, published_at=None, valid_from=start, valid_until=None)
        if "/wiki/" in path:
            return (pages or {}).get(path.split("/")[-1], "# No citation\n")
        if "/sources?" in path:
            return dict(items=[dict(id=B, version=1, sha256="a" * 64)], next_offset=None)
        raise AssertionError(path)

    return query(
        request,
        LID,
        "rules",
        lambda s: s.startswith("answer-"),
        as_of=at,
        rule_case=dict(general_id=A, exception_id=B, condition=condition),
    )


@pytest.mark.parametrize(
    "groups",
    [
        [[ref(A)], [ref(B)]],
        [[ref(B)], [ref(A)]],
        [[ref(A), ref(B)]],
        [[ref(B)], [ref(A)], [ref(A)]],
    ],
)
def test_role_resolution(groups):
    for condition, expected in [(True, B), (False, A), (None, None)]:
        seen = []
        answer = ask(groups, condition, seen=seen)
        assert sorted(seen) == [A, B]
        if expected is None:
            assert answer == {"path": "clarify", "reference": None}
        else:
            assert answer["reference"]["source_id"] == expected
            assert answer["text"] == "answer-" + expected
    assert ask(groups, True, at="2024-02-29")["reference"]["source_id"] == A
    for condition in (True, False, None):
        assert ask(groups, condition, hidden=True) == {"path": "insufficient", "reference": None}


@pytest.mark.parametrize(
    "other",
    [
        [],
        [ref(B) | {"library_id": ELSEWHERE}],
        [ref(B) | {"version": True}],
        [ref(B), ref(B) | {"version": 2}],
        [ref(B) | {"content_sha256": "broken"}],
    ],
)
def test_unsafe_pair_never_falls_back_to_general(other):
    assert ask([[ref(A)], other], False) == {"path": "insufficient", "reference": None}


def test_page_outside_the_snippet_can_supply_the_other_role():
    pages = {"02-note.md": f"# Exception\nSee [[src:{B}#L3]]\n"}
    result = ask([[ref(A)], []], True, pages=pages)
    assert result["path"] == "page"
    assert result["reference"]["source_id"] == B
