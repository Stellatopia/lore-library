"""Read the published document bindings through the same entry used by both consumers."""

from copy import deepcopy
from hashlib import sha256
from unittest.mock import Mock

import pytest
from network import test_entity_mentions as mentions
from network.test_entity_mentions import FIRST, NET, OTHER, SECOND
from network.test_il643 import QUOTES
from network.test_network_consistency_4 import LEFT, RIGHT, verdict, write

from lore_library.network import bound_index, entity_graph, entity_refresh
from lore_library.network.record_binding import prefix
from lore_library.network.service import NetworkError

pytest_plugins = ("network.test_network_consistency_4",)


@pytest.fixture
def build(tmp_path, monkeypatch, request):
    if getattr(request, "param", False):
        monkeypatch.setattr(mentions, "BODY", "合成记录\n苹果成立于2001年，苹果成立于2002年。\n")
    yield from mentions.build.__wrapped__(tmp_path)


@pytest.fixture
def published(build, projection, monkeypatch):
    store, rows, _ = projection
    monkeypatch.setattr(bound_index, "_snapshot", entity_refresh._snapshot)
    monkeypatch.setattr(bound_index, "_approved_source", entity_graph._approved_source)
    monkeypatch.setattr(bound_index, "EntityDecisionStore", lambda index: store)
    store.review.side_effect = lambda *args: rows
    founding = mentions.BODY.startswith("合成记录\n苹果成立")
    for key, row in zip(build.libraries, [LEFT, RIGHT], strict=True):
        lib = build.libraries[key]
        if founding:
            sentence = QUOTES[key]
            relation = {
                "subject": "苹果",
                "subject_type": "organization",
                "verb": "founded-in",
                "object": sentence[-5:-1],
                "object_type": "year",
                "qualifier.period": "2020",
                "evidence": "k1",
            }
            mentions.wiki(lib, {"k1": sentence}, [relation])
        else:
            write(lib, row)
    _, relations = build._prepare_mentions(NET, "苹果")
    for role, decision in [("subject", "same"), ("object", "different")]:
        rows.append(verdict(*(r[role]["mention"] for r in relations), decision))
    items, skipped, plans = build._collect(NET, bind=True, register=False)
    assert not skipped
    identity = dict(network_id=NET, build_id="seven", generation=7)
    docs = [
        dict(
            identity,
            item_key=i.item_key,
            kind=i.kind,
            library_id=i.library_id,
            source_id=i.source_id,
            path=i.path,
            content_sha256=sha256(i.text.encode()).hexdigest(),
            file_source=prefix(NET, i.item_key, plans[i.item_key]) + "-g6",
            document_id="doc-" + i.item_key,
            status="processed",
            deleted_at=None,
        )
        for i in items
    ]
    status = dict(
        network_id=NET,
        state="ready",
        generation=7,
        documents=docs,
        latest_build=dict(
            identity,
            status="succeeded",
            documents_total=len(docs),
            documents_succeeded=len(docs),
            documents_failed=0,
            skipped=[],
        ),
    )
    build.status = Mock(return_value=status)
    yield build, store, rows, status
    assert not store.register.called


def read(published):
    build, store, _, _ = published
    return bound_index.read_bound_graph(build, NET, "seven", 7, store)


def test_current_pair_and_withdrawal(published):
    build, _, rows, status = published
    before = deepcopy(status)
    heads = [lib.git.head() for lib in build.libraries.values()]
    result = read(published)
    assert not result["incomplete"] and not result["truncated"]
    assert (result["network_id"], result["build_id"], result["generation"]) == (NET, "seven", 7)
    (fact,) = result["facts"]
    assert fact["status"] == "potential-conflict" and fact["generation"] == 7
    assert {edge["properties"]["evidence"][0]["quote"] for edge in result["edges"]} == {FIRST, SECOND}
    assert all("endpoints" not in edge["properties"] for edge in result["edges"])
    rows.pop()
    assert read(published)["incomplete"] and not read(published)["facts"]
    assert status == before and heads == [lib.git.head() for lib in build.libraries.values()]


def test_revoked_source_and_failed_build(published):
    build, _, _, status = published
    build.network.list_mappings.return_value[0]["status"] = "revoked"
    result = read(published)
    assert result["incomplete"] and not result["facts"]
    assert FIRST not in str(result)
    _, admitted = bound_index.current_materials(build, NET, "seven", status["documents"])
    assert admitted == {d["file_source"] for d in status["documents"] if d["library_id"] == "west"}
    status["state"] = "paused"
    status["latest_build"]["status"] = "failed"
    with pytest.raises(NetworkError, match="index-paused"):
        read(published)


def test_new_generation_and_other_network(published):
    build, store, _, status = published
    with pytest.raises(NetworkError, match="index-paused"):
        bound_index.read_bound_graph(build, OTHER, "seven", 7, store)
    assert read(published)["facts"]
    newer = deepcopy(status)
    newer["generation"] = 8
    for row in [newer["latest_build"], *newer["documents"]]:
        row.update(generation=8, build_id="eight")
    build.status.return_value = newer
    with pytest.raises(NetworkError, match="index-paused"):
        read(published)
    assert bound_index.read_bound_graph(build, NET, "eight", 8, store)["facts"][0]["generation"] == 8
    build.status.side_effect = [status, status, status, newer]
    with pytest.raises(NetworkError, match="index-paused"):
        read(published)


@pytest.mark.parametrize(
    "field,value",
    [
        ("generation", 8),
        ("network_id", OTHER),
        ("build_id", "eight"),
        ("deleted_at", "now"),
        ("status", "pending"),
        ("document_id", None),
    ],
)
def test_invalid_document(published, field, value):
    published[3]["documents"][0][field] = value
    with pytest.raises(NetworkError, match="index-paused"):
        read(published)


@pytest.mark.parametrize(
    "field,value",
    [
        ("path", "other"),
        ("source_id", "different"),
        ("content_sha256", "bad"),
        ("file_source", "legacy"),
    ],
)
def test_unverified_document(published, field, value):
    published[3]["documents"][0][field] = value
    result = read(published)
    assert result["incomplete"] and not result["facts"]
    assert len(result["edges"]) == 1
    assert result["edges"][0]["properties"]["evidence"][0]["quote"] == SECOND


def test_truncated_and_changed_during_read(published):
    build, store, rows, status = published
    status["latest_build"]["skipped"] = [{"reason": "candidate_limit"}]
    result = read(published)
    assert result["truncated"] and result["incomplete"] and result["facts"]

    def withdraw(*args):
        if len(rows) == 2:
            rows.pop()
        return rows

    store.affected.side_effect = withdraw
    with pytest.raises(NetworkError, match="index-paused"):
        read(published)


@pytest.mark.parametrize("build", [True], indirect=True)
def test_founding_years(published):
    result = read(published)
    (fact,) = result["facts"]
    assert fact["reason"] == "different founding years"
    for side in ("left", "right"):
        props = fact[side]["properties"]
        evidence = props["evidence"][0]
        assert evidence["quote"] == QUOTES[evidence["library_id"]]
        assert props["subject"]["mention"]["line"] == 2
    published[0].network.list_mappings.return_value[0]["status"] = "revoked"
    result = read(published)
    assert result["incomplete"] and not result["facts"] and QUOTES["east"] not in str(result)
    (location,) = result["locations"]
    assert location["library_id"] == "west" and location["quote"] == QUOTES["west"]
    assert location["start_line"] == location["end_line"] == 2
    assert "2001" not in str(result)
    published[0].network.list_mappings.return_value[1]["status"] = "revoked"
    assert read(published)["locations"] == []


def test_stale_location_version(published):
    build = published[0]
    assert len(read(published)["locations"]) == 2
    build.network.list_mappings.return_value[0]["version"] += 1
    assert [loc["library_id"] for loc in read(published)["locations"]] == ["west"]
