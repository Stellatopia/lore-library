"""Per-path first-inference markers on already chosen paths (issue #520).

Pure synthetic inputs only: no library, database, index, HTTP endpoint or model is opened or
called. Every assertion goes through ``lore_library.network.paths.path_inference``.
"""

from __future__ import annotations

from lore_library.network.paths import path_inference

A, B, C, D, E = "lib:甲", "lib:乙", "lib:丙", "lib:丁", "lib:戊"


def relation(subject_id=A, object_id=B):
    return {
        "library_id": "lib-a",
        "subject_id": subject_id,
        "verb": "part-of",
        "object_id": object_id,
        "evidence": [
            {
                "path": "raw/articles/notes.md",
                "start_line": 3,
                "end_line": 4,
                "source_id": "sha-a",
            }
        ],
    }


def chain(*ids):
    return [relation(left, right) for left, right in zip(ids, ids[1:], strict=False)]


def explicit():
    return {"inferred_here": False}


def inferred(basis="model 配对 乙 与 乙'"):
    return {"inferred_here": True, "basis": basis}


def test_first_inference_at_second_hop_marks_it_and_later_inference_again():
    path = chain(A, B, C, D, E)

    marks = path_inference(
        path,
        [explicit(), inferred(), explicit(), inferred("model 配对 丁 与 丁'")],
    )

    assert marks == [
        {"hop": 1, "inferred_here": False, "first_inferred_hop": None},
        {"hop": 2, "inferred_here": True, "first_inferred_hop": 2},
        {"hop": 3, "inferred_here": False, "first_inferred_hop": 2},
        {"hop": 4, "inferred_here": True, "first_inferred_hop": 2},
    ]
    assert [mark["first_inferred_hop"] for mark in marks] == [None, 2, 2, 2]
    assert [mark["inferred_here"] for mark in marks] == [False, True, False, True]


def test_first_hop_inference_marks_the_whole_path_from_hop_one():
    path = chain(A, B, C)

    marks = path_inference(path, [inferred(), explicit()])

    assert marks == [
        {"hop": 1, "inferred_here": True, "first_inferred_hop": 1},
        {"hop": 2, "inferred_here": False, "first_inferred_hop": 1},
    ]


def test_all_explicit_path_has_no_inferred_origin():
    path = chain(A, B, C)

    marks = path_inference(path, [explicit(), explicit()])

    assert marks == [
        {"hop": 1, "inferred_here": False, "first_inferred_hop": None},
        {"hop": 2, "inferred_here": False, "first_inferred_hop": None},
    ]


def test_empty_path_and_missing_path_have_no_prefix_marks():
    assert path_inference([], []) == []
    assert path_inference(None, None) == []


def test_two_paths_to_the_same_target_are_marked_independently():
    first = path_inference(chain(A, B, D), [explicit(), inferred()])
    second = path_inference(chain(A, C, D), [explicit(), explicit()])
    explicit_then_inferred = path_inference(chain(A, B, D), [explicit(), inferred()])

    assert first == [
        {"hop": 1, "inferred_here": False, "first_inferred_hop": None},
        {"hop": 2, "inferred_here": True, "first_inferred_hop": 2},
    ]
    assert second == [
        {"hop": 1, "inferred_here": False, "first_inferred_hop": None},
        {"hop": 2, "inferred_here": False, "first_inferred_hop": None},
    ]
    assert explicit_then_inferred == first


def test_inferred_step_without_pairing_basis_truncates_and_keeps_only_retained_prefixes():
    path = chain(A, B, C, D)

    no_basis_key = path_inference(path, [explicit(), {"inferred_here": True}, explicit(), explicit()])
    empty_basis = path_inference(path, [explicit(), inferred(""), explicit(), explicit()])
    blank_evidence = path_inference(path, [explicit(), inferred([]), explicit(), explicit()])
    plain_boolean = path_inference(path, [explicit(), True, explicit(), explicit()])

    expected = [{"hop": 1, "inferred_here": False, "first_inferred_hop": None}]
    assert no_basis_key == expected
    assert empty_basis == expected
    assert blank_evidence == expected
    assert plain_boolean == expected


def test_missing_or_unreadable_judgement_does_not_return_the_step_as_explicit():
    path = chain(A, B, C)

    assert path_inference(path, [explicit()]) == [
        {"hop": 1, "inferred_here": False, "first_inferred_hop": None}
    ]
    assert path_inference(path, [explicit(), None]) == [
        {"hop": 1, "inferred_here": False, "first_inferred_hop": None}
    ]
    assert path_inference(path, [explicit(), {"inferred_here": "yes"}]) == [
        {"hop": 1, "inferred_here": False, "first_inferred_hop": None}
    ]


def test_judgement_without_explicit_boolean_determination_truncates_at_that_step():
    path = chain(A, B, C)

    empty_judgement = path_inference(path, [explicit(), {}])
    none_determination = path_inference(path, [explicit(), {"inferred_here": None}])
    other_flag_alias = path_inference(path, [explicit(), {"inferred": True, "basis": "配对"}])

    expected = [{"hop": 1, "inferred_here": False, "first_inferred_hop": None}]
    assert empty_judgement == expected
    assert none_determination == expected
    assert other_flag_alias == expected


def test_blank_or_truthy_non_string_basis_is_not_a_valid_pairing_basis():
    path = chain(A, B, C)

    whitespace = path_inference(path, [explicit(), {"inferred_here": True, "basis": "   "}, explicit()])
    boolean = path_inference(path, [explicit(), {"inferred_here": True, "basis": True}, explicit()])
    number = path_inference(path, [explicit(), {"inferred_here": True, "basis": 0}, explicit()])
    mapping = path_inference(path, [explicit(), {"inferred_here": True, "basis": {"note": "x"}}, explicit()])

    expected = [{"hop": 1, "inferred_here": False, "first_inferred_hop": None}]
    assert whitespace == expected
    assert boolean == expected
    assert number == expected
    assert mapping == expected


def test_relation_provenance_is_never_used_as_the_pairing_basis():
    path = chain(A, B, C)

    edge_with_own_evidence = path_inference(path, [explicit(), {"inferred_here": True}])
    basis_named_like_evidence_field = path_inference(
        path,
        [explicit(), {"inferred_here": True, "evidence": "edge evidence 不是配对依据"}],
    )

    expected = [{"hop": 1, "inferred_here": False, "first_inferred_hop": None}]
    assert edge_with_own_evidence == expected
    assert basis_named_like_evidence_field == expected


def test_word_sense_display_adds_no_hop_and_is_not_an_inference_continuation():
    display = {"kind": "word-sense-display", "label": "甲（词义）"}
    path = [relation(A, B), display, relation(B, C)]

    marks = path_inference(path, [explicit(), inferred(), inferred()])

    assert marks == [
        {"hop": 1, "inferred_here": False, "first_inferred_hop": None},
        {"hop": 1, "inferred_here": False, "first_inferred_hop": None},
        {"hop": 2, "inferred_here": True, "first_inferred_hop": 2},
    ]


def test_word_sense_display_after_inference_inherits_without_marking_again():
    display = {"kind": "word-sense-display", "label": "乙（词义）"}
    path = [relation(A, B), display, relation(B, C)]

    marks = path_inference(path, [inferred(), inferred(), explicit()])

    assert marks == [
        {"hop": 1, "inferred_here": True, "first_inferred_hop": 1},
        {"hop": 1, "inferred_here": False, "first_inferred_hop": 1},
        {"hop": 2, "inferred_here": False, "first_inferred_hop": 1},
    ]


def test_marking_does_not_mutate_the_chosen_path_or_judgements():
    path = chain(A, B)
    judgements = [explicit(), inferred()]
    before_path = [dict(step) for step in path]
    before_judgements = [dict(judgement) for judgement in judgements]

    path_inference(path, judgements)

    assert path == before_path
    assert judgements == before_judgements
