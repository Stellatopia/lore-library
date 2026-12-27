"""Normal rebuild stops before the whole-text boundary. No engine, model or database."""

from unittest.mock import MagicMock, Mock

import pytest
from network.test_entity_mentions import FRUIT, LINE, NET, OTHER, wiki
from network.test_network_consistency_1 import index as index
from network.test_network_consistency_1 import snapshot, upload

from lore_library.network import entity_decisions_store, entity_graph, rebuild
from lore_library.network.service import NetworkError


def register(index, key, name, place, code="BJ-37"):
    text = f"{name}，机构代码：{code}。坐落于{place}。"
    mapping = upload(index, key, text)
    wiki(
        index.libraries[key],
        {"k1": text},
        [
            {
                "subject": name,
                "subject_type": "organization",
                "verb": "located-in",
                "object": place,
                "object_type": "place",
                "evidence": "k1",
            }
        ],
    )
    return mapping


@pytest.fixture
def review(index, monkeypatch):
    # Keep the real snapshot exit checks. Replace only persistence and admission locks.
    def approve(service, conn, state, mapping):
        key = mapping["library_id"]
        assert mapping["network_id"] == str(state.network) and mapping["status"] == "approved"
        state.admissions[key, mapping["source_id"]] = "stamp-" + key
        return service.libraries[key], mapping, mapping["version"]

    monkeypatch.setattr(entity_decisions_store, "connect_database", MagicMock())
    monkeypatch.setattr(entity_graph, "_approved_source", approve)
    read = Mock(return_value=None)
    monkeypatch.setattr(entity_graph.EntityDecisionStore, "review", read)
    write = Mock(side_effect=AssertionError("started a generation without keyed endpoints"))
    monkeypatch.setattr(rebuild, "connect_database", write)
    yield read
    write.assert_not_called()


def blocked(index, net=NET):
    before = snapshot(index)
    with pytest.raises(entity_graph.UnsupportedEndpoints, match="entity-endpoints-unsupported") as err:
        index.rebuild(net)
    assert snapshot(index) == before
    assert "BJ-37" not in str(err.value)
    return err.value


def verdict(pair, decision):
    left, right = pair
    return {
        "source": "user",
        "decision": decision,
        "may_link": decision == "same",
        "left": {"mention": left, "alias": left["name"]},
        "right": {"mention": right, "alias": right["name"]},
    }


def test_rebuild_discovers_candidates_before_generation(index, review):
    east = register(index, "east", "北京研究院", "东岸")
    west = register(index, "west", "北京研究所", "西岸")
    first = blocked(index)
    assert not first.decisions and not first.candidates.truncated
    (pair,) = first.candidates.ambiguous
    assert [(h["source_id"], h["line"], h["column"]) for h in pair] == [
        (east["source_id"], 2, 1),
        (west["source_id"], 2, 1),
    ]
    assert len(first.nodes) == 4 and len(first.edges) == 2
    assert first.candidates.evidence[0].reasons == ("identifier:bj-37",)
    review.return_value = [verdict(pair, "same")]
    joined = blocked(index)
    assert joined.decisions == review.return_value
    assert len(joined.nodes) == 3
    a, b = joined.edges
    assert a["source"] == b["source"] and a["target"] != b["target"]
    for edge, hit, place in zip(joined.edges, pair, ("东岸", "西岸"), strict=True):
        row = edge["properties"]
        assert row["subject"]["mention"] == hit
        assert row["object"]["mention"]["name"] == place
        assert row["evidence"][0]["source_id"] == hit["source_id"]
        assert row["article_sources"] == {hit["source_id"]: "stamp-" + hit["library_id"]}
    review.return_value = [verdict(pair, "pending")]
    revoked = blocked(index)
    assert revoked.edges == first.edges and len(revoked.nodes) == 4
    west["status"] = "pending"
    items, _ = index._collect(NET)
    assert [(i.library_id, i.kind) for i in items] == [("east", "raw"), ("east", "wiki")]


def test_same_name_and_another_network_cannot_supply_a_link(index, review):
    east = register(index, "east", "青湾", "东岸")
    register(index, "west", "青湾", "西岸")
    third = register(index, "third", "青湾", "北岸")
    third["network_id"] = OTHER
    index.network.list_mappings.return_value.append({**east, "network_id": OTHER})
    first = blocked(index)
    (pair,) = first.candidates.pairs
    assert len(first.nodes) == 4
    review.return_value = [verdict(pair, "same")]
    other = blocked(index, OTHER)
    review.assert_called_with(OTHER, ["east", "third"])
    assert not other.decisions and len(other.nodes) == 4
    assert {e["properties"]["object"]["name"] for e in other.edges} == {"东岸", "北岸"}


def test_two_confirmations_cannot_bypass_a_negative_decision(index, review):
    for key, place in (("east", "东岸"), ("west", "西岸"), ("third", "北岸")):
        register(index, key, "青湾", place)
    ab, ac, bc = blocked(index).candidates.pairs
    review.return_value = [verdict(ab, "same"), verdict(ac, "different"), verdict(bc, "same")]
    result = blocked(index)
    assert len(result.decisions) == 3
    assert len({edge["source"] for edge in result.edges}) == 3
    assert all(not node["properties"]["links"] for node in result.nodes)


def test_changed_admission_aborts_without_publication(index, review, monkeypatch):
    register(index, "east", "北京研究院", "东岸")
    register(index, "west", "北京研究所", "西岸")
    monkeypatch.setattr(entity_graph, "_approved_source", lambda *args: None)
    with pytest.raises(NetworkError, match="version-changed"):
        index.rebuild(NET)
    review.assert_not_called()


def test_ambiguous_quote_cannot_supply_an_endpoint(index, review):
    upload(index, "east", LINE)
    wiki(index.libraries["east"], {"k1": LINE}, [FRUIT])
    result = blocked(index)
    assert not result.edges and not result.decisions
    assert len(result.unlocated) == 1
    assert result.unlocated[0]["subject"]["status"] == "undetermined"
    assert result.unlocated[0]["object"]["mention"]["name"] == "果园"


def test_no_collision_keeps_the_ordinary_document_inputs(index, review):
    register(index, "east", "北京研究院", "东岸")
    register(index, "west", "另一家机构", "西岸", "SH-12")
    before = snapshot(index)
    items, skipped = index._collect(NET)
    assert not skipped
    assert [(item.library_id, item.kind) for item in items] == [
        ("east", "raw"),
        ("east", "wiki"),
        ("west", "raw"),
        ("west", "wiki"),
    ]
    review.assert_called_once_with(NET, ["east", "west"])
    assert snapshot(index) == before
