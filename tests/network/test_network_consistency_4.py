"""Exercise collection and cached reads with real file libraries and synthetic admissions."""

from contextlib import nullcontext
from datetime import date
from unittest.mock import Mock

import pytest
from network.test_entity_mentions import FIRST, NET, OTHER, PATH, SECOND, wiki
from network.test_entity_mentions import build as build

from lore_library.network import entity_graph, entity_refresh
from lore_library.network.entity_decisions_store import _Snapshot
from lore_library.network.service import NetworkError

SCOPE = {"qualifier.period": "2025", "qualifier.unique": "true", "qualifier.scope": "年度"}
BASE = {"subject": "苹果", "subject_type": "organization", "object_type": "organization", **SCOPE}
LEFT = {**BASE, "verb": "belongs-to", "object": "果园", "evidence": "k1"}
RIGHT = {**BASE, "verb": "belongs-to", "object": "财报", "evidence": "k2"}


def write(lib, row):
    return wiki(lib, {"k1": FIRST, "k2": SECOND}, [row])


def verdict(a, b, decision):
    return {
        "source": "user",
        "decision": decision,
        "may_link": decision == "same",
        "left": {"mention": a, "alias": a["name"]},
        "right": {"mention": b, "alias": b["name"]},
    }


@pytest.fixture
def projection(build, monkeypatch):
    conn = Mock()
    conn.execute.return_value.fetchone.return_value = (1,)
    store = Mock()
    rows = []
    store.affected.side_effect = lambda *args: rows
    store.get.side_effect = lambda net, a, b: next(
        (r for r in rows if r["left"]["mention"] == a and r["right"]["mention"] == b), None
    )

    def snapshot(index, network):
        return nullcontext((conn, _Snapshot(network, date(2026, 12, 29), {})))

    def approved(index, conn, snapshot, mapping):
        snapshot.admissions[mapping["library_id"], mapping["source_id"]] = "stamp"
        return None, mapping

    monkeypatch.setattr(entity_graph, "_approved_source", approved)
    monkeypatch.setattr(entity_graph, "_snapshot", snapshot)
    monkeypatch.setattr(entity_refresh, "_snapshot", snapshot)
    return store, rows, conn


def publish(build, store, rows, same_target=False):
    _, edges = build._prepare_mentions(NET, "苹果")
    subjects = [row["subject"]["mention"] for row in edges]
    targets = [row["object"]["mention"] for row in edges]
    rows.append(verdict(*subjects, "same"))
    pairs = [subjects]
    if same_target:
        rows.append(verdict(*targets, "same"))
        pairs.append(targets)
    _, _, nodes, edges = entity_graph.collect_entity_graph(build, NET, ["苹果"], store, None, pairs=pairs)
    return {"nodes": nodes, "edges": edges, "truncated": False}, targets


def read(build, graph, store):
    return entity_refresh.read_entity_graph(build, NET, graph, store, generation=7)


def test_exclusive_affiliation_withdrawal(build, projection):
    store, rows, conn = projection
    digests = [write(lib, row) for lib, row in zip(build.libraries.values(), [LEFT, RIGHT], strict=True)]
    graph, targets = publish(build, store, rows)
    before = [lib.git.head() for lib in build.libraries.values()]
    assert read(build, graph, store)["facts"][0]["status"] == "pending"
    rows.append(verdict(*targets, "different"))
    (fact,) = read(build, graph, store)["facts"]
    assert fact["status"] == "potential-conflict"
    assert fact["generation"] == 7
    assert {fact[k]["properties"]["evidence"][0]["quote"] for k in ("left", "right")} == {FIRST, SECOND}
    assert {fact[k]["properties"]["article_sha256"] for k in ("left", "right")} == set(digests)
    assert all(fact[k]["properties"]["article"] == PATH for k in ("left", "right"))
    rows.append(verdict(*targets, "pending"))
    assert read(build, graph, store)["facts"][0]["status"] == "pending"
    rows.pop()
    rows.pop()
    # A failed collection cannot publish a replacement for generation 7.
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(build, "_collect_library", Mock(side_effect=NetworkError("version-changed", "west")))
        with pytest.raises(NetworkError, match="west"):
            entity_graph.collect_entity_graph(build, NET, ["苹果"], store, None)
    result = read(build, graph, store)
    assert result["facts"][0]["status"] == "pending"
    assert result["facts"][0]["reason"] == "unresolved affiliation target"
    assert result["edges"] == graph["edges"]
    assert before == [lib.git.head() for lib in build.libraries.values()]
    assert not entity_refresh.read_entity_graph(build, OTHER, graph, store, generation=7)["facts"]
    rows.clear()
    assert not read(build, graph, store)["facts"]
    rows.append(verdict(*(e["properties"]["subject"]["mention"] for e in graph["edges"]), "same"))
    build.network.list_mappings.return_value[0]["status"] = "revoked"
    assert not read(build, graph, store)["facts"]
    conn.execute.return_value.fetchone.return_value = None
    assert not read(build, graph, store)["edges"]


def test_measure_correction_and_legacy_projection(build, projection):
    store, rows, _ = projection
    east, west = build.libraries.values()
    measure = {**LEFT, "verb": "reports", "note": "合计", "unit": "万元", "value": "1"}
    other = {**measure, "unit": "元", "value": "9999"}
    write(east, measure)
    write(west, other)
    graph, _ = publish(build, store, rows, same_target=True)
    (fact,) = read(build, graph, store)["facts"]
    assert fact["status"] == "potential-conflict"
    assert {fact[k]["properties"]["value"] for k in ("left", "right")} == {"1", "9999"}
    for edge in graph["edges"]:
        props = edge["properties"]
        assert props["qualifiers"] == {"period": "2025", "unique": "true", "scope": "年度"}
        assert props["note"] == "合计"
        for key in ("qualifiers", "unit", "note", "value"):
            del props[key]
    assert read(build, graph, store)["facts"] == [fact]
    graph["edges"][0]["properties"]["value"] = "0"
    assert not read(build, graph, store)["facts"]
    del graph["edges"][0]["properties"]["value"]
    write(west, {**other, "value": "10000"})
    stale = read(build, graph, store)
    assert not stale["facts"] and len(stale["edges"]) == 1
    rows.clear()
    corrected, _ = publish(build, store, rows, same_target=True)
    assert read(build, corrected, store)["facts"][0]["status"] == "consistent"
    write(west, {**other, "value": "10000", "qualifier.scope": "季度"})
    rows.clear()
    changed, _ = publish(build, store, rows, same_target=True)
    assert read(build, changed, store)["facts"][0]["reason"] == "different scope or definition"


@pytest.mark.parametrize("change", ["delete", "unlink", "revoke"])
def test_lost_support(build, projection, change):
    store, rows, _ = projection
    for lib, row in zip(build.libraries.values(), [LEFT, RIGHT], strict=True):
        write(lib, row)
    graph, targets = publish(build, store, rows)
    rows.append(verdict(*targets, "different"))
    assert read(build, graph, store)["facts"][0]["status"] == "potential-conflict"
    mapping = build.network.list_mappings.return_value[0]
    if change == "delete":
        build.libraries["east"].apply({mapping["path"]: None}, "update", "delete")
    elif change == "unlink":
        build.network.list_libraries.return_value.pop(0)
    else:
        mapping["status"] = "revoked"
    result = read(build, graph, store)
    assert not result["facts"]
    assert len(result["edges"]) == 1
    assert result["edges"][0]["properties"]["evidence"][0]["library_id"] == "west"
