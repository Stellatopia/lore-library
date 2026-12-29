"""Isolated pre-grouping input, real rebuild generations and HTTP readback from the local graph fixture."""

from datetime import date

import pytest
from network.test_entity_decision import company as company_reply
from network.test_entity_decision import fixed
from network.test_entity_mentions import BODY, COMPANY, FIRST, FRUIT, LINE, SECOND, wiki
from network.test_entity_mentions import build as build
from network.test_membership import network_db as network_db
from network.test_rebuild import TEST_KEY, FakeLightRAG

from lore_library.library_disk import raw_file
from lore_library.network.entity_graph import collect_entity_graph
from lore_library.network.lightrag import LightRAGClient
from lore_library.network.rebuild import NetworkIndexService, file_source, strip_index_header
from lore_library.network.service import NetworkError


class Decisions:
    """In-memory #526 boundary. Tests use only the default 0001 and 0002 migrations."""

    def __init__(self):
        self.rows = []

    def get(self, network, left, right):
        for net, row in self.rows:
            if net != network:
                continue
            a, b = row["left"], row["right"]
            if (left, right) == (a["mention"], b["mention"]):
                return row
            if (right, left) == (a["mention"], b["mention"]):
                return {**row, "left": b, "right": a}
        return None

    def affected(self, network, library_id, source_id, version):
        # A stale cache deliberately does not know that an original has exited.
        for net, row in self.rows:
            if net != network:
                continue
            for side in ("left", "right"):
                hit = row[side]["mention"]
                if (hit["library_id"], hit["source_id"], hit["version"]) == (library_id, source_id, version):
                    yield row
                    break

    def register(self, network, result):
        row = {**result, "may_link": result["decision"] == "same"}
        self.rows.append((network, row))
        return row


class KeyedGraph(FakeLightRAG):
    """Ingest keyed records only when their original reaches processed. Deletion drops them too."""

    def _track(self, request, track_id):
        super()._track(request, track_id)
        doc = self.docs.get(self.tracks.get(track_id))
        if doc and doc.get("processed") and "nodes" not in doc:
            doc["nodes"], doc["edges"] = self.extraction[doc["file_source"]]

    def _graph(self, request):
        nodes, edges = {}, []
        for doc in self.docs.values():
            for node in doc.get("nodes", []):
                nodes[node["id"]] = node
            edges.extend(doc.get("edges", []))
        self.graph_nodes = list(nodes.values())
        self.graph_edges = edges
        super()._graph(request)


@pytest.fixture
def backend():
    server = KeyedGraph().start()
    try:
        yield server
    finally:
        server.close()


class FixtureIndex(NetworkIndexService):
    """The fixture supports keyed extraction, unlike the whole-document API."""

    def _collect(self, network_id):
        items, skipped, nodes, edges = collect_entity_graph(
            self, network_id, self.names, self.store, self.model, pairs=self.pairs
        )
        last = self.status(network_id)["latest_build"]
        generation = last["generation"] + 1 if last else 1
        self.backend.extraction = {}
        for item in items:

            def belongs(hit, item=item):
                return hit["library_id"] == item.library_id and hit["source_id"] == item.source_id

            self.backend.extraction[file_source(network_id, item.item_key, generation)] = (
                [n for n in nodes if any(belongs(m["mention"]) for m in n["properties"]["mentions"])],
                [e for e in edges if belongs(e["properties"]["subject"]["mention"])],
            )
        return items, skipped

    def publish(self, net, generation):
        report = self.rebuild(net)
        assert report["generation"] == generation and report["status"] == "succeeded"
        # Match the graph to documents actually stored by the HTTP fixture for this generation.
        chunks = self.lightrag.query_data("stellatopia")["data"]["chunks"]
        bodies = {c["file_path"]: strip_index_header(c["content"], c["file_path"]) for c in chunks}
        docs = self.status(net)["documents"]
        self.originals = {(d["library_id"], d["path"]): bodies[d["file_source"]] for d in docs}
        graph = self.lightrag.graph_data()
        for node in graph["nodes"]:
            for member in node["properties"]["mentions"]:
                hit = member["mention"]
                line = self.originals[hit["library_id"], hit["path"]].splitlines()[hit["line"] - 1]
                assert line[hit["column"] - 1 : hit["end_column"] - 1] == hit["name"]
        ids = {node["id"] for node in graph["nodes"]}
        assert all(edge["source"] in ids and edge["target"] in ids for edge in graph["edges"])
        return graph


@pytest.fixture
def graph(network_db, build, backend):
    assert network_db.migrate() == ["0001_network", "0002_network_index", "0010_network_wiki_file_sha256"]
    client = LightRAGClient(backend.url, api_key=TEST_KEY, poll_interval=0.01, timeout=10)
    index = FixtureIndex(network_db.runtime_dsn, build.libraries, client)
    index.backend = backend
    index.store = Decisions()
    index.names = ["苹果"]
    index.model = fixed()
    index.pairs = []
    net = index.network.create_network("合成图")["id"]
    for key, library in index.libraries.items():
        wiki(library, {"k1": FIRST, "k2": SECOND}, [FRUIT, COMPANY])
        index.network.select_library(net, key)
    hits, _ = index._prepare_mentions(net, "苹果")
    return index, net, hits


def node_for(graph, hit):
    (node,) = [n for n in graph["nodes"] if any(m["mention"] == hit for m in n["properties"]["mentions"])]
    return node


def test_two_occurrences_split_both_roles_and_rebuild_reuses_decision(graph):
    index, net, (fruit, company, west, _) = graph
    before = [lib.git.head() for lib in index.libraries.values()]
    index.pairs = [(fruit, company), (company, fruit)]
    first = index.publish(net, 1)
    assert len(first["nodes"]) == 8 and len(first["edges"]) == 4
    apple, firm = node_for(first, fruit), node_for(first, company)
    assert len({apple["id"], firm["id"], node_for(first, west)["id"]}) == 3
    assert apple["properties"]["mentions"][0]["alias"] == "苹果（水果）"
    assert firm["properties"]["mentions"][0]["alias"] == "苹果（公司）"
    east = [e for e in first["edges"] if e["properties"]["evidence"][0]["library_id"] == "east"]
    grows, published = east
    assert grows["source"] == apple["id"] and published["target"] == firm["id"]
    assert grows["properties"]["object"]["name"] == "果园"
    assert published["properties"]["subject"]["name"] == "财报"
    for edge in first["edges"]:
        for role, end in (("subject", "source"), ("object", "target")):
            ref = edge["properties"][role]
            assert ref["role"] == role and ref["status"] == "located"
            assert node_for(first, ref["mention"])["id"] == edge[end]
            assert ref["citations"] == [edge["properties"]["evidence"][0]["citation"]]
    index.pairs = [(company, fruit)]
    assert index.publish(net, 2) == first
    index.model.complete.assert_called_once()
    assert len(index.store.rows) == 1 and before == [lib.git.head() for lib in index.libraries.values()]
    assert len(index.backend.graph_requests) == 2


def manual(index, net, a, b, decision="same"):
    index.store.register(
        net,
        {
            "source": "user",
            "decision": decision,
            "left": {"mention": a, "alias": "相同显示名"},
            "right": {"mention": b, "alias": "相同显示名"},
        },
    )


def test_same_across_libraries_joins_neighbors_and_keeps_both_origins(graph):
    index, net, (fruit, firm, west_fruit, west_firm) = graph
    manual(index, net, fruit, west_fruit)
    manual(index, net, firm, west_firm, "different")
    index.pairs = [(west_fruit, fruit), (firm, west_firm)]
    data = index.publish(net, 1)
    assert len(data["nodes"]) == 7 and len(data["edges"]) == 4
    joined = node_for(data, fruit)
    assert node_for(data, west_fruit) == joined
    assert joined["labels"] == ["相同显示名"]
    assert node_for(data, firm)["labels"] == node_for(data, west_firm)["labels"] == joined["labels"]
    assert len({joined["id"], node_for(data, firm)["id"], node_for(data, west_firm)["id"]}) == 3
    (link,) = joined["properties"]["links"]
    assert link["source"] == "user"
    assert {link["left"], link["right"]} == {m["key"] for m in joined["properties"]["mentions"]}
    outgoing = [e for e in data["edges"] if e["source"] == joined["id"]]
    assert len({e["target"] for e in outgoing}) == 2
    assert {e["properties"]["subject"]["mention"]["library_id"] for e in outgoing} == {"east", "west"}
    assert {e["properties"]["evidence"][0]["quote"] for e in outgoing} == {FIRST}
    index.model.complete.assert_not_called()


def test_pending_keeps_originals_and_local_edges_but_unlocated_roles_are_not_traversable(graph):
    index, net, (a, b, c, _) = graph
    wiki(
        index.libraries["east"],
        {"k1": FIRST, "k2": SECOND, "k3": LINE},
        [FRUIT, COMPANY, {**FRUIT, "evidence": "k3"}, {**COMPANY, "evidence": "k3"}],
    )
    index.pairs = [(a, c)]
    index.model = fixed(lambda _: {})
    data = index.publish(net, 1)
    assert index.store.get(net, a, c)["decision"] == "pending"
    assert set(index.originals.values()) == {BODY.rstrip()} and len(index.originals) == 2
    assert len(data["edges"]) == 4
    assert {e["properties"]["position"] for e in data["edges"]} == {0, 1}
    assert len({node_for(data, h)["id"] for h in (a, b, c)}) == 3
    assert all(not n["properties"]["links"] for n in data["nodes"])
    assert {e["source"] for e in data["edges"] if e["properties"]["verb"] == "grows-in"} == {
        node_for(data, a)["id"],
        node_for(data, c)["id"],
    }
    assert index.publish(net, 2) == data
    index.model.complete.assert_called_once()


def test_conflicting_decisions_do_not_create_an_indirect_bridge(graph):
    index, net, (a, b, c, _) = graph
    manual(index, net, a, b)
    manual(index, net, b, c)
    manual(index, net, a, c, "different")
    index.pairs = [(a, b), (c, b), (a, c)]
    data = index.publish(net, 1)
    assert len({node_for(data, h)["id"] for h in (a, b, c)}) == 3
    assert all(not n["properties"]["links"] for n in data["nodes"])
    index.model.complete.assert_not_called()


@pytest.mark.parametrize("reason", ["pending", "expired", "readded"])
def test_stale_decision_never_recovers_a_missing_endpoint(graph, network_db, reason):
    index, net, (a, _, c, _) = graph
    manual(index, net, a, c)
    index.pairs = [(a, c)]
    west = index.libraries["west"]
    path = c["path"]
    if reason == "pending":
        with network_db.admin_connect() as conn:
            conn.execute("UPDATE network_source SET status='pending' WHERE library_id='west'")
    elif reason == "expired":
        _, data = raw_file(
            "notes.md", BODY.encode(), ingested=date(2026, 1, 1), lore={"lore_valid_until": "2000-01-01"}
        )
        west.apply({path: data}, "update", "expired source")
    else:
        data = west.read_bytes(path)
        west.apply({path: None}, "update", "remove")
        west.apply({path: data}, "upload", "re-add")
    graph_data = index.publish(net, 1)
    assert list(index.originals) == [("east", a["path"])]
    assert len(graph_data["nodes"]) == 4 and len(graph_data["edges"]) == 2
    assert all(
        m["mention"]["library_id"] == "east" for n in graph_data["nodes"] for m in n["properties"]["mentions"]
    )
    assert not node_for(graph_data, a)["properties"]["links"]
    index.model.complete.assert_not_called()


def test_model_same_in_raw_before_wiki_and_only_unresolved_pairs_are_sent(graph):
    index, net, (fruit, firm, *_) = graph
    manual(index, net, fruit, firm, "different")
    for key, library in index.libraries.items():
        body = f"{key}的苹果登记企号Q742"
        path, data = raw_file("registration.md", body.encode(), ingested=date(2026, 1, 2))
        library.apply({path: data}, "upload", "synthetic identifier")
        (pending,) = index.network.refresh(net, key)
        index.network.approve(net, key, pending["source_id"], pending["version"])
    hits, _ = index._prepare_mentions(net, "苹果")
    east, west = [hit for hit in hits if "企号" in hit["context"]]
    index.model = fixed(company_reply)
    index.pairs = [(fruit, firm), (east, west)]
    first = index.publish(net, 1)
    joined = node_for(first, east)
    assert joined == node_for(first, west)
    assert joined["labels"] == ["苹果（公司）"]
    assert joined["properties"]["links"][0]["source"] == "model"
    assert node_for(first, fruit)["id"] != node_for(first, firm)["id"]
    assert LINE not in index.model.complete.call_args.args[0].prompt
    assert index.publish(net, 2) == first
    index.model.complete.assert_called_once()


def test_same_on_one_subject_and_one_object_joins_exactly_the_verified_edges(graph):
    index, net, (east, _, west, _) = graph
    inverse = {
        **FRUIT,
        "subject": "果园",
        "subject_type": "place",
        "verb": "grows",
        "object": "苹果",
        "object_type": "fruit",
    }
    wiki(index.libraries["west"], {"k1": FIRST, "k2": SECOND}, [inverse, COMPANY])
    manual(index, net, east, west)
    index.names = ["苹果", "果园", "财报"]
    index.pairs = [(east, west)]
    data = index.publish(net, 1)
    assert len(data["edges"]) == 4
    middle = node_for(data, east)["id"]
    (incoming,) = [edge for edge in data["edges"] if edge["target"] == middle]
    (outgoing,) = [edge for edge in data["edges"] if edge["source"] == middle]
    assert incoming["properties"]["object"]["mention"] == west
    assert outgoing["properties"]["subject"]["mention"] == east
    assert incoming["source"] != outgoing["target"]
    index.model.complete.assert_not_called()


def test_foreign_and_forged_candidates_cannot_supply_identity(graph):
    index, net, (a, b, c, _) = graph
    other = index.network.create_network("对照网")["id"]
    manual(index, other, a, c)
    index.pairs = [(a, {**c, "network_id": other}), (a, {**b, "context": "伪造"}), (a, a)]
    data = index.publish(net, 1)
    assert len(data["nodes"]) == 8 and not any(n["properties"]["links"] for n in data["nodes"])
    assert len(index.store.rows) == 1
    index.model.complete.assert_not_called()
    assert index.network.list_libraries(other) == []


def test_changed_library_rejects_the_mixed_view_before_insert(graph, monkeypatch):
    index, net, (a, _, c, _) = graph
    manual(index, net, a, c)
    index.pairs = [(a, c)]
    lookup = index.store.get

    def expire_first(*args):
        row = lookup(*args)
        if not index.backend.inserted and index.libraries["east"].sources():
            index.libraries["east"].apply({a["path"]: None}, "update", "synthetic removal")
        return row

    monkeypatch.setattr(index.store, "get", expire_first)
    with pytest.raises(NetworkError, match="version-changed"):
        index.rebuild(net)
    assert not index.backend.inserted and not index.backend.graph_nodes and not index.backend.graph_edges
    assert index.status(net)["generation"] is None


def test_failed_second_document_does_not_publish_partial_identity(graph):
    index, net, (a, _, c, _) = graph
    original = index.publish(net, 1)
    manual(index, net, a, c)
    index.pairs = [(a, c)]
    docs = index.status(net)["documents"]
    index.backend.fail_insert.add(file_source(net, docs[1]["item_key"], 2))
    report = index.rebuild(net)
    assert report["status"] == "failed" and report["documents_succeeded"] == 1
    assert index.lightrag.graph_data() == original
    assert len(index.backend.docs) == 2
