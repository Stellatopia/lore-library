"""Explicit steps and bounded shortest paths (issues #421, #422).

Pure synthetic inputs only: no library, database, index, HTTP endpoint or model is opened or
called. Every assertion goes through the public ``one_hop`` or ``shortest_paths`` entry of
``lore_library.network.paths``.
"""

from __future__ import annotations

from collections.abc import Mapping

import pytest

from lore_library.network.paths import one_hop, shortest_paths

A, B, C, D = "lib:甲", "lib:乙", "lib:丙", "lib:丁"


def evidence(source_id="sha-a", path="raw/articles/notes.md", start_line=3, end_line=4, **extra):
    return {
        "key": "k1",
        "path": path,
        "start_line": start_line,
        "end_line": end_line,
        "quote": "A 与 B 的合成原文。",
        "source_id": source_id,
        "source_status": "current",
        **extra,
    }


def relation(
    subject_id="lib:甲",
    object_id="lib:乙",
    *,
    library_id="lib-a",
    subject="甲",
    subject_type="concept",
    verb="part-of",
    object="乙",
    object_type="concept",
    qualifiers=None,
    evidence_list=None,
    **extra,
):
    item = {
        "kind": "concept-relation",
        "article": "wiki/concepts/synthetic.md",
        "n": 0,
        "library_id": library_id,
        "subject_id": subject_id,
        "subject": subject,
        "subject_type": subject_type,
        "verb": verb,
        "object_id": object_id,
        "object": object,
        "object_type": object_type,
        "evidence": [evidence()] if evidence_list is None else evidence_list,
        **extra,
    }
    if qualifiers is not None:
        item["qualifiers"] = qualifiers
    return item


def test_one_hop_returns_the_target_with_original_direction_and_provenance():
    qualifiers = {"effective": "2026", "scope": "夜间"}
    relations = [
        relation(qualifiers=qualifiers),
        relation(subject_id="lib:丙", object_id="lib:丁", subject="丙", object="丁"),
    ]

    steps = one_hop("lib:甲", relations)

    assert steps == [
        {
            "library_id": "lib-a",
            "subject_id": "lib:甲",
            "subject": "甲",
            "subject_type": "concept",
            "verb": "part-of",
            "object_id": "lib:乙",
            "object": "乙",
            "object_type": "concept",
            "qualifiers": qualifiers,
            "evidence": [
                {
                    "key": "k1",
                    "path": "raw/articles/notes.md",
                    "start_line": 3,
                    "end_line": 4,
                    "quote": "A 与 B 的合成原文。",
                    "source_id": "sha-a",
                    "source_status": "current",
                }
            ],
        }
    ]


def test_an_isolated_node_has_no_step():
    assert one_hop("lib:孤立", [relation()]) == []
    assert one_hop("lib:孤立", []) == []


def test_duplicate_edges_are_returned_once_and_their_evidence_is_deduped():
    duplicate = relation(
        evidence_list=[
            evidence(),
            evidence(),  # same source location twice inside one relation
            evidence(path="raw/articles/second.md", start_line=8, end_line=9, source_id="sha-b"),
            evidence(path="raw/articles/second.md", start_line=8, end_line=9, source_id="sha-b"),
        ]
    )
    repeated_with_other_source = relation(
        evidence_list=[
            evidence(),
            evidence(path="raw/articles/third.md", start_line=12, end_line=12, source_id="sha-c"),
        ]
    )

    steps = one_hop("lib:甲", [duplicate, relation(), repeated_with_other_source])

    assert len(steps) == 1
    assert steps[0]["evidence"] == [
        {
            "key": "k1",
            "path": "raw/articles/notes.md",
            "start_line": 3,
            "end_line": 4,
            "quote": "A 与 B 的合成原文。",
            "source_id": "sha-a",
            "source_status": "current",
        },
        {
            "key": "k1",
            "path": "raw/articles/second.md",
            "start_line": 8,
            "end_line": 9,
            "quote": "A 与 B 的合成原文。",
            "source_id": "sha-b",
            "source_status": "current",
        },
        {
            "key": "k1",
            "path": "raw/articles/third.md",
            "start_line": 12,
            "end_line": 12,
            "quote": "A 与 B 的合成原文。",
            "source_id": "sha-c",
            "source_status": "current",
        },
    ]


def test_distinct_relations_between_the_same_ends_are_not_merged():
    relations = [
        relation(),
        relation(verb="related-to"),
        relation(qualifiers={"scope": "夜间"}),
    ]

    steps = one_hop("lib:甲", relations)

    assert [(step["verb"], step.get("qualifiers")) for step in steps] == [
        ("part-of", None),
        ("related-to", None),
        ("part-of", {"scope": "夜间"}),
    ]


def test_relation_without_its_own_evidence_is_refused_even_with_endpoint_or_article_data():
    no_evidence = relation(article="wiki/concepts/synthetic.md")
    no_evidence.pop("evidence")
    none_evidence = relation(object_id="lib:丁", object="丁")
    none_evidence["evidence"] = None
    relations = [
        no_evidence,
        relation(object_id="lib:丙", object="丙", evidence_list=[]),
        none_evidence,
        relation(
            object_id="lib:戊",
            object="戊",
            subject_sources=[{"source_id": "sha-endpoint", "path": "raw/s.md"}],
            object_sources=[{"source_id": "sha-endpoint", "path": "raw/s.md"}],
            endpoint_evidence=[evidence(source_id="sha-endpoint")],
            evidence_list=[],
        ),
        relation(object_id="lib:己", object="己", evidence_list="not-a-list"),
    ]

    assert one_hop("lib:甲", relations) == []


def test_evidence_without_source_or_line_range_cannot_form_an_edge():
    broken = [
        evidence(source_id=""),
        evidence(source_id=None),
        evidence(path=""),
        evidence(start_line=None),
        evidence(start_line=0),
        evidence(start_line=True),
        evidence(start_line=5, end_line=4),
        "not-an-object",
    ]

    assert one_hop("lib:甲", [relation(evidence_list=broken)]) == []
    kept = one_hop("lib:甲", [relation(evidence_list=[*broken, evidence()])])
    assert len(kept) == 1
    assert [entry["source_id"] for entry in kept[0]["evidence"]] == ["sha-a"]


def test_other_relations_evidence_does_not_fill_a_missing_edge():
    missing = relation(object_id="lib:乙", object="乙", evidence_list=[])
    unrelated = relation(object_id="lib:丙", object="丙")
    node_evidenced = relation(subject_id="lib:乙", object_id="lib:丁", subject="乙", object="丁")

    assert one_hop("lib:甲", [missing, unrelated, node_evidenced]) == [{**one_hop("lib:甲", [unrelated])[0]}]


def test_same_name_with_a_different_identifier_is_never_the_start_or_the_target():
    relations = [
        relation(subject_id="lib-a:甲", object_id="lib-a:乙", subject="甲", object="乙"),
        relation(
            subject_id="lib-b:甲",
            object_id="lib-b:乙",
            library_id="lib-b",
            subject="甲",
            object="乙",
        ),
    ]

    assert one_hop("甲", relations) == []
    from_a = one_hop("lib-a:甲", relations)
    from_b = one_hop("lib-b:甲", relations)

    assert len(from_a) == 1 and len(from_b) == 1
    assert from_a[0]["object_id"] == "lib-a:乙"
    assert from_b[0]["object_id"] == "lib-b:乙"
    assert from_a[0]["library_id"] == "lib-a"
    assert from_b[0]["library_id"] == "lib-b"


def test_target_with_the_same_name_in_another_library_is_not_substituted():
    relations = [
        relation(
            subject_id="lib-a:甲",
            object_id="lib-a:乙",
            library_id="lib-a",
            subject="甲",
            object="乙",
        ),
        relation(
            subject_id="lib-b:甲",
            object_id="lib-b:乙",
            library_id="lib-b",
            subject="甲",
            object="乙",
        ),
    ]

    steps = one_hop("lib-a:甲", relations)

    assert len(steps) == 1
    assert steps[0]["library_id"] == "lib-a"
    assert steps[0]["object_id"] == "lib-a:乙"


def test_direction_is_not_reversed():
    relations = [
        relation(subject_id="lib:甲", object_id="lib:乙", subject="甲", object="乙"),
        relation(
            subject_id="lib:乙",
            object_id="lib:丙",
            subject="乙",
            object="丙",
            verb="feeds",
        ),
    ]

    assert one_hop("lib:乙", relations[:1]) == []
    steps = one_hop("lib:乙", relations)
    assert len(steps) == 1
    assert steps[0]["subject_id"] == "lib:乙"
    assert steps[0]["object_id"] == "lib:丙"
    assert steps[0]["verb"] == "feeds"
    assert one_hop("lib:丙", relations) == []


def edge(subject_id, object_id, **extra):
    return relation(
        subject_id=subject_id,
        object_id=object_id,
        subject=subject_id,
        object=object_id,
        **extra,
    )


def test_shortest_paths_cover_zero_to_three_hops_without_skipping_a_step():
    relations = [edge(A, B), edge(B, C), edge(C, D)]

    for max_hops, targets in [(0, [A]), (1, [A, B]), (2, [A, B, C]), (3, [A, B, C, D])]:
        result = shortest_paths([A], relations, max_hops=max_hops, expansion_budget=100, result_budget=100)

        assert [item["target_id"] for item in result["paths"]] == targets
        assert [item["hops"] for item in result["paths"]] == list(range(len(targets)))
        assert result["checked_candidates"] == max_hops
        assert result["truncated"] is False
        assert result["truncated_by"] is None

    full = shortest_paths([A], relations, max_hops=3, expansion_budget=100, result_budget=100)
    path = full["paths"][-1]["path"]
    assert [item["subject_id"] for item in path] == [A, B, C]
    assert [item["object_id"] for item in path] == [B, C, D]
    assert all(item["evidence"] for item in path)


def test_a_shortcut_sets_the_shorter_hop_count_and_never_invents_a_direct_edge():
    relations = [edge(A, B), edge(B, C), edge(C, D), edge(B, D, verb="feeds")]

    result = shortest_paths([A], relations, max_hops=3, expansion_budget=100, result_budget=100)
    by_target = {item["target_id"]: item for item in result["paths"]}

    assert by_target[D]["hops"] == 2
    assert [item["subject_id"] for item in by_target[D]["path"]] == [A, B]
    assert [item["object_id"] for item in by_target[D]["path"]] == [B, D]
    assert by_target[D]["path"][-1]["verb"] == "feeds"
    assert by_target[C]["hops"] == 2
    assert all(
        (item["subject_id"], item["object_id"]) != (A, D) for path in result["paths"] for item in path["path"]
    )
    assert result["checked_candidates"] == 4


def test_multiple_starts_take_the_nearest_and_keep_input_order_on_ties():
    first, second = "lib:起一", "lib:起二"
    tie, near, relay = "lib:并", "lib:近", "lib:中"
    relations = [
        edge(first, relay),
        edge(relay, near),
        edge(second, near),
        edge(first, tie),
        edge(second, tie),
        edge(second, near),
    ]

    result = shortest_paths(
        [first, second, first], relations, max_hops=2, expansion_budget=100, result_budget=100
    )

    assert [(item["target_id"], item["start_id"], item["hops"]) for item in result["paths"]] == [
        (first, first, 0),
        (second, second, 0),
        (relay, first, 1),
        (tie, first, 1),
        (near, second, 1),
    ]
    assert result["checked_candidates"] == 6
    assert result["truncated"] is False


def test_cycles_duplicate_edges_and_repeated_starts_terminate():
    duplicate_one = edge(A, B, evidence_list=[evidence(path="raw/one.md", source_id="sha-1")])
    duplicate_two = edge(A, B, evidence_list=[evidence(path="raw/two.md", source_id="sha-2")])
    relations = [duplicate_one, duplicate_two, edge(B, A), edge(B, C), edge(C, B), edge(C, C)]

    result = shortest_paths([A, A], relations, max_hops=10, expansion_budget=100, result_budget=100)

    assert [(item["target_id"], item["hops"]) for item in result["paths"]] == [
        (A, 0),
        (B, 1),
        (C, 2),
    ]
    assert [entry["source_id"] for entry in result["paths"][1]["path"][0]["evidence"]] == [
        "sha-1",
        "sha-2",
    ]
    assert result["checked_candidates"] == 6
    assert result["truncated"] is False
    assert result["truncated_by"] is None


def test_zero_hops_does_not_expand_or_read_relations():
    class UnreadableRelations:
        def __iter__(self):
            raise AssertionError("a 0-hop search must not read relations")

    result = shortest_paths([A], UnreadableRelations(), max_hops=0, expansion_budget=0, result_budget=1)

    assert result == {
        "paths": [{"start_id": A, "target_id": A, "hops": 0, "path": []}],
        "checked_candidates": 0,
        "truncated": False,
        "truncated_by": None,
    }


def test_high_branching_stops_at_the_expansion_budget_without_enumerating_all_edges():
    root = "lib:根"
    relations = [edge(root, f"lib:叶{n}") for n in range(60)]
    relations.append(edge("lib:叶0", "lib:孙"))

    result = shortest_paths([root], relations, max_hops=2, expansion_budget=7, result_budget=1000)

    assert result["checked_candidates"] == 7
    assert result["truncated"] is True
    assert result["truncated_by"] == "expansion_budget"
    assert len(result["paths"]) == 8
    assert [item["target_id"] for item in result["paths"]] == [root] + [f"lib:叶{n}" for n in range(7)]
    assert "lib:孙" not in [item["target_id"] for item in result["paths"]]

    enough = shortest_paths([root], relations[:7], max_hops=1, expansion_budget=7, result_budget=1000)
    assert enough["checked_candidates"] == 7
    assert len(enough["paths"]) == 8
    assert enough["truncated"] is False
    assert enough["truncated_by"] is None


def test_result_budget_caps_returned_paths_and_marks_result_truncation():
    relations = [edge(A, B), edge(A, C), edge(A, D)]

    capped = shortest_paths([A], relations, max_hops=1, expansion_budget=100, result_budget=2)

    assert [item["target_id"] for item in capped["paths"]] == [A, B]
    assert capped["checked_candidates"] == 2
    assert capped["truncated"] is True
    assert capped["truncated_by"] == "result_budget"

    exact = shortest_paths([A], relations, max_hops=1, expansion_budget=100, result_budget=4)
    assert [item["target_id"] for item in exact["paths"]] == [A, B, C, D]
    assert exact["checked_candidates"] == 3
    assert exact["truncated"] is False
    assert exact["truncated_by"] is None

    starts_capped = shortest_paths([A, B], [], max_hops=1, expansion_budget=100, result_budget=1)
    assert [item["target_id"] for item in starts_capped["paths"]] == [A]
    assert starts_capped["truncated"] is True
    assert starts_capped["truncated_by"] == "result_budget"
    assert starts_capped["checked_candidates"] == 0


def test_result_budget_stops_as_soon_as_a_new_target_has_no_slot():
    root = "lib:根"
    branches = [edge(root, f"lib:叶{n}") for n in range(60)]

    capped = shortest_paths([root], branches, max_hops=1, expansion_budget=1000, result_budget=2)

    assert [item["target_id"] for item in capped["paths"]] == [root, "lib:叶0"]
    assert capped["checked_candidates"] == 2
    assert capped["truncated"] is True
    assert capped["truncated_by"] == "result_budget"

    one_slot = shortest_paths([root], branches, max_hops=1, expansion_budget=1000, result_budget=1)
    assert [item["target_id"] for item in one_slot["paths"]] == [root]
    assert one_slot["checked_candidates"] == 1
    assert one_slot["truncated"] is True
    assert one_slot["truncated_by"] == "result_budget"


def test_result_budget_wins_when_both_budgets_would_stop_on_the_same_target():
    relations = [edge(A, B), edge(A, C), edge(A, D)]

    both = shortest_paths([A], relations, max_hops=1, expansion_budget=2, result_budget=2)
    assert [item["target_id"] for item in both["paths"]] == [A, B]
    assert both["checked_candidates"] == 2
    assert both["truncated"] is True
    assert both["truncated_by"] == "result_budget"

    single = shortest_paths([A], relations[:2], max_hops=1, expansion_budget=1, result_budget=1)
    assert [item["target_id"] for item in single["paths"]] == [A]
    assert single["checked_candidates"] == 1
    assert single["truncated"] is True
    assert single["truncated_by"] == "result_budget"


class CountingRelation(Mapping):
    """A relation that counts reads of fields other than the pre-grouping subject_id."""

    def __init__(self, data):
        self._data = data
        self.checked_reads = 0

    def __getitem__(self, key):
        if key != "subject_id":
            self.checked_reads += 1
        return self._data[key]

    def __iter__(self):
        return iter(self._data)

    def __len__(self):
        return len(self._data)


class CountingRelations:
    """An iterable that counts how many raw relations were read during input grouping."""

    def __init__(self, items):
        self.items = items
        self.grouped_reads = 0

    def __iter__(self):
        for item in self.items:
            self.grouped_reads += 1
            yield item


def test_candidate_checks_and_result_writes_are_bounded_independently():
    root = "lib:根"
    wrappers = [CountingRelation(edge(root, f"lib:叶{n}")) for n in range(60)]
    iterable = CountingRelations(wrappers)

    expanded = shortest_paths([root], iterable, max_hops=1, expansion_budget=2, result_budget=1000)

    assert expanded["checked_candidates"] == 2
    assert expanded["truncated"] is True
    assert expanded["truncated_by"] == "expansion_budget"
    assert [item["target_id"] for item in expanded["paths"]] == [root, "lib:叶0", "lib:叶1"]
    assert [index for index, item in enumerate(wrappers) if item.checked_reads] == [0, 1]
    assert all(item.checked_reads == 0 for item in wrappers[2:])
    assert iterable.grouped_reads == 60

    result_wrappers = [CountingRelation(edge(root, f"lib:叶{n}")) for n in range(60)]
    result_iterable = CountingRelations(result_wrappers)
    capped = shortest_paths([root], result_iterable, max_hops=1, expansion_budget=1000, result_budget=2)

    assert capped["checked_candidates"] == 2
    assert capped["truncated"] is True
    assert capped["truncated_by"] == "result_budget"
    assert [item["target_id"] for item in capped["paths"]] == [root, "lib:叶0"]
    assert [index for index, item in enumerate(result_wrappers) if item.checked_reads] == [0, 1]
    assert all(item.checked_reads == 0 for item in result_wrappers[2:])
    assert result_iterable.grouped_reads == 60


def test_refused_edges_are_checked_but_not_returned():
    relations = [relation(evidence_list=[])]

    result = shortest_paths([A], relations, max_hops=2, expansion_budget=10, result_budget=10)

    assert [item["target_id"] for item in result["paths"]] == [A]
    assert result["checked_candidates"] == 1
    assert result["truncated"] is False


@pytest.mark.parametrize("limit", [-1, 1.5, True, "2", None])
def test_negative_or_non_integer_limits_are_rejected(limit):
    with pytest.raises(ValueError):
        shortest_paths([A], [], max_hops=limit, expansion_budget=5, result_budget=5)
    with pytest.raises(ValueError):
        shortest_paths([A], [], max_hops=3, expansion_budget=limit, result_budget=5)
    with pytest.raises(ValueError):
        shortest_paths([A], [], max_hops=3, expansion_budget=5, result_budget=limit)


@pytest.mark.parametrize("start_ids", ["lib:甲", ["", A], [1], None, {"a": "b"}])
def test_invalid_start_ids_are_rejected(start_ids):
    with pytest.raises(ValueError):
        shortest_paths(start_ids, [], max_hops=1, expansion_budget=1, result_budget=1)


def test_empty_starts_and_unrelated_or_malformed_relations_have_clear_results():
    assert shortest_paths([], [edge(A, B)], max_hops=3, expansion_budget=10, result_budget=10) == {
        "paths": [],
        "checked_candidates": 0,
        "truncated": False,
        "truncated_by": None,
    }
    no_relations = shortest_paths([A], [], max_hops=3, expansion_budget=10, result_budget=10)
    assert no_relations == {
        "paths": [{"start_id": A, "target_id": A, "hops": 0, "path": []}],
        "checked_candidates": 0,
        "truncated": False,
        "truncated_by": None,
    }
    assert (
        shortest_paths([A], "not-relations", max_hops=3, expansion_budget=10, result_budget=10)
        == no_relations
    )
    assert shortest_paths([A], [None, "x"], max_hops=3, expansion_budget=10, result_budget=10) == no_relations
