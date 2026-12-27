"""Fixed #527 inputs. No database, model or engine."""

from contextlib import ExitStack
from copy import deepcopy
from datetime import date
from unittest.mock import Mock

import pytest
from network.test_entity_mentions import NET, OTHER, wiki

from lore_library.library_disk import DiskLibrary, raw_file
from lore_library.network.comparable_facts import compare_facts
from lore_library.network.entity_graph import _key, _project
from lore_library.network.rebuild import NetworkIndexService


def edge(library, verb, target, *, period="2020", scope="全机构", unique="true", value=None, unit=None):
    ref = {
        "network_id": NET,
        "library_id": library,
        "source_id": library,
        "version": 1,
        "path": "raw/a.md",
        "content_sha256": "a" * 64,
    }
    quote = f"甲机构 {verb} {target} {value} {unit}"

    def endpoint(name, kind):
        return {"status": "located", "type": kind, "name": name, "mention": {**ref, "line": 1}}

    row = {
        "verb": verb,
        "subject": endpoint("甲机构", "organization"),
        "object": endpoint(target, "item"),
        "value": value,
        "unit": unit,
        "qualifiers": {"period": period, "scope": scope, "unique": unique},
        "evidence": [{**ref, "quote": quote, "start_line": 1, "end_line": 1}],
    }
    return {"source": "confirmed", "target": target, "properties": row}


def different(a, b):
    return [(a["properties"]["object"]["mention"], b["properties"]["object"]["mention"], "different")]


@pytest.mark.parametrize(
    "verb,targets,changes,status,reason",
    [
        ("founded-in", ("1998", "2001"), {}, "potential-conflict", "different founding years"),
        ("founded-in", ("1998", "1998"), {}, "consistent", "same founding year"),
        ("belongs-to", ("甲局", "乙局"), {}, "potential-conflict", "exclusive affiliation"),
        ("belongs-to", ("甲局", "乙局"), {"period": "2021"}, "explainable", "different periods"),
        ("belongs-to", ("甲局", "乙局"), {"period": None}, "pending", "period"),
        ("belongs-to", ("甲局", "乙局"), {"unique": None}, "pending", "exclusivity"),
        ("belongs-to", ("甲局", "乙局"), {"scope": "分部"}, "pending", "scope"),
        ("partner-of", ("甲局", "乙局"), {"unique": None}, "explainable", "coexist"),
    ],
)
def test_relationships(verb, targets, changes, status, reason):
    a = edge("east", verb, targets[0])
    b = edge("west", verb, targets[1], **changes)
    original = deepcopy([a, b])
    decisions = different(a, b) if verb == "belongs-to" else []
    (result,) = compare_facts(NET, [a, b], target_decisions=decisions)
    assert compare_facts(NET, [b, a], target_decisions=decisions) == [result]
    assert result["status"] == status and reason in result["reason"]
    assert result["left"] == a and result["right"] == b
    assert [a, b] == original
    assert compare_facts(OTHER, [a, b]) == []
    b["source"] = "unconfirmed"
    assert compare_facts(NET, [a, b], target_decisions=decisions) == []


@pytest.mark.parametrize(
    "changes,status",
    [
        ({"value": "0.0123", "unit": "万元"}, "consistent"),
        ({"value": "124"}, "potential-conflict"),
        ({"unit": "kg"}, "pending"),
        ({"unit": None}, "pending"),
        ({"value": "约123"}, "pending"),
        ({"scope": None}, "pending"),
        ({"period": None}, "pending"),
    ],
)
def test_measure(changes, status):
    a = edge("east", "income", "收入", value="123", unit="元")
    b = edge("west", "income", "收入", **({"value": "123", "unit": "元"} | changes))
    (result,) = compare_facts(NET, [a, b])
    assert result["status"] == status and result["reason"]
    assert result["left"] == a and result["right"] == b
    assert compare_facts(NET, [b, a]) == [result]


def test_alias_decisions_on_same_originals():
    a = edge("east", "belongs-to", "甲局")
    b = edge("west", "belongs-to", "甲局全称")
    pair = [e["properties"]["object"]["mention"] for e in (a, b)]
    (unjudged,) = compare_facts(NET, [a, b])
    assert unjudged["status"] == "pending"
    for decision, expected in (("pending", "pending"), ("different", "potential-conflict")):
        decisions = [(*pair, decision)]
        (result,) = compare_facts(NET, [a, b], target_decisions=decisions)
        assert result["status"] == expected and result["reason"]
        assert result["left"] == a and result["right"] == b
        assert compare_facts(NET, [b, a, a], target_decisions=decisions) == [result]
    assert compare_facts(NET, [a, b], target_decisions=[*decisions, (*pair, "pending")]) == [unjudged]
    stale = {**pair[0], "version": 2}
    assert compare_facts(NET, [a, b], target_decisions=[(stale, pair[1], "different")]) == [unjudged]
    b["target"] = a["target"]
    assert compare_facts(NET, [a, b])[0]["status"] == "consistent"


@pytest.mark.parametrize(
    "target,unit,status",
    [
        ("收入", None, "pending"),
        ("收入", "kg", "pending"),
        ("支出", "元", "pending"),
        ("收入", "万元", "explainable"),
    ],
)
def test_cross_year_measure(target, unit, status):
    a = edge("east", "income", "收入", value="1", unit="元")
    b = edge("west", "income", target, value="2", unit=unit, period="2021")
    (result,) = compare_facts(NET, [a, b])
    assert result["status"] == status and result["reason"]
    assert result["left"] == a and result["right"] == b
    assert compare_facts(NET, [b, a]) == [result]


def test_unresolved_target_and_inconsistent_year_fields():
    a = edge("east", "belongs-to", "甲局")
    b = edge("west", "belongs-to", "甲局")
    b["target"] = "unresolved"
    assert compare_facts(NET, [a, b])[0]["status"] == "pending"
    a = edge("east", "founded-in", "1998", value="2001")
    b = edge("west", "founded-in", "1998")
    assert compare_facts(NET, [a, b])[0]["status"] == "pending"


def test_missing_basis_on_both_sides_and_foreign_evidence():
    a = edge("east", "belongs-to", "甲局", scope=None)
    b = edge("west", "belongs-to", "乙局", scope=None)
    (result,) = compare_facts(NET, [a, b], target_decisions=different(a, b))
    assert result["status"] == "pending" and "scope" in result["reason"]
    for row in (a, b):
        row["properties"]["qualifiers"]["scope"] = "全机构"
    assert compare_facts(NET, [a, b], target_decisions=different(a, b))[0]["status"] == "potential-conflict"
    b["properties"]["evidence"][0]["network_id"] = OTHER
    assert compare_facts(NET, [a, b]) == []


@pytest.fixture
def build(tmp_path):
    with ExitStack() as stack:
        libs = {
            key: stack.enter_context(DiskLibrary.create(tmp_path / key, name=key)) for key in ("east", "west")
        }
        service = NetworkIndexService(None, libs, Mock())
        service.network = Mock()
        service.network.list_libraries.return_value = [{"network_id": NET, "library_id": key} for key in libs]
        service.network.list_mappings.return_value = []
        yield service
        assert not service.lightrag.mock_calls


def test_current_graph_retraction_and_network_boundary(build):
    # Use the real library reader and projection, with fixed decisions and no graph service.
    for (key, library), year in zip(build.libraries.items(), ("1998", "2001"), strict=True):
        path, data = raw_file(
            "history.md", f"记录\n甲机构成立于{year}年\n".encode(), ingested=date(2026, 1, 1)
        )
        library.apply({path: data}, "upload", "synthetic history")
        (source,) = library.sources()
        build.network.list_mappings.return_value.append(
            {
                "network_id": NET,
                "library_id": key,
                "status": "approved",
                "path": path,
                "source_id": source["source_id"],
                "version": library.source_versions()[path],
                "content_sha256": source["content_sha256"],
            }
        )
        wiki(
            library,
            {"k1": f"甲机构成立于{year}年"},
            [
                {
                    "subject": "甲机构",
                    "subject_type": "organization",
                    "object": year,
                    "object_type": "year",
                    "verb": "founded-in",
                    "evidence": "k1",
                }
            ],
        )

    def project(decision):
        _, rows = build._prepare_mentions(NET, "甲机构")
        hits = [row[role]["mention"] for row in rows for role in ("subject", "object")]
        admissions = {(hit["library_id"], hit["source_id"]): "approved" for hit in hits}
        decisions = []
        if len(rows) == 2:
            left, right = [row["subject"] for row in rows]
            decisions.append(
                {
                    "source": "user",
                    "decision": decision,
                    "may_link": decision == "same",
                    "left": {**left, "alias": "甲机构"},
                    "right": {**right, "alias": "甲机构"},
                }
            )
        _, edges = _project({_key(hit): hit for hit in hits}, rows, decisions, admissions)
        return edges

    before = [lib.git.head() for lib in build.libraries.values()]
    for decision in ("pending", "different"):
        assert compare_facts(NET, project(decision)) == []
    edges = project("same")
    (conflict,) = compare_facts(NET, edges)
    assert conflict["status"] == "potential-conflict"
    assert {e["properties"]["evidence"][0]["quote"] for e in edges} == {
        "甲机构成立于1998年",
        "甲机构成立于2001年",
    }
    assert compare_facts(OTHER, edges) == []
    assert compare_facts(NET, project("pending")) == []
    build.network.list_mappings.return_value[0]["status"] = "revoked"
    remaining = project("same")
    assert len(remaining) == 1 and compare_facts(NET, remaining) == []
    assert before == [lib.git.head() for lib in build.libraries.values()]
