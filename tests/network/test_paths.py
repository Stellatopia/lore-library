"""One explicit step out of a confirmed concept (issue #421).

Pure synthetic inputs only: no library, database, index, HTTP endpoint or model is opened or
called. Every assertion goes through the public ``one_hop`` entry of ``lore_library.network.paths``.
"""

from __future__ import annotations

from lore_library.network.paths import one_hop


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
