"""Whole-text refusal and the opt-in pre-group binding path, using synthetic originals."""

from unittest.mock import MagicMock, Mock

import pytest
from network.test_entity_decisions_store import schema as schema
from network.test_entity_mentions import FRUIT, LINE, NET, OTHER, wiki
from network.test_membership import network_db as network_db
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


def test_hook_needs_one_literal_and_both_roles(tmp_path, monkeypatch):
    from lore_library.network.rebuild import indexed_text
    from lore_library.network.record_binding import for_source, offer, prefix

    monkeypatch.setenv("LORE_LIBRARY_BINDING_DIR", str(tmp_path))
    plan = {
        "records": [
            {"names": ["苹果"], "keys": ["fruit"], "quotes": ["苹果生长在果园"]},
            {"names": ["苹果"], "keys": ["company"], "quotes": ["苹果发布财报"]},
            {"names": ["苹果", "果园"], "keys": ["fruit", "orchard"], "quotes": ["苹果生长在果园"]},
        ]
    }
    source = prefix(NET, "raw:a", plan) + "-g1"
    assert not for_source(source)("苹果生长在果园", "苹果")
    with offer(source, plan) as receipt:
        assert not receipt.exists()
        bind = for_source(source)
        assert receipt.exists()
        assert bind("苹果生长在果园", "苹果") == ("fruit",)
        assert bind("苹果发布财报", "苹果") == ("company",)
        assert bind("苹果生长在果园", "苹果", "果园") == ("fruit", "orchard")
        assert not bind("苹果生长在果园", "果园", "苹果")
        assert not bind("苹果生长在果园。苹果发布财报。", "苹果", "果园")
        assert not bind("生长在果园的苹果", "苹果")
        assert not for_source(prefix(OTHER, "raw:a", plan) + "-g1")("苹果发布财报", "苹果")
    assert not list(tmp_path.iterdir())
    changed = prefix(NET, "raw:a", {"records": []}) + "-g2"
    assert source != changed and indexed_text(LINE, source) == indexed_text(LINE, changed)
    with offer(changed, plan), pytest.raises(ValueError, match="wrong source"):
        for_source(changed)
    assert not list(tmp_path.iterdir())


def test_discovered_decision_rebinds_only_affected_originals(index, network_db, schema):
    from network.test_entity_decision import fixed
    from network.test_network_consistency_1 import same_reply

    from lore_library.network.entity_decisions_store import EntityDecisionStore
    from lore_library.network.record_binding import prefix

    register(index, "east", "北京研究院", "东岸")
    register(index, "west", "北京研究所", "西岸")
    upload(index, "third", LINE)
    wiki(index.libraries["third"], {"k1": LINE}, [FRUIT])
    service = rebuild.NetworkIndexService(network_db.runtime_dsn, index.libraries, None, fixed(same_reply))
    net = service.network.create_network("合成测试")["id"]
    for key in index.libraries:
        service.network.select_library(net, key)
    store = EntityDecisionStore(service)
    assert store.review(net, list(index.libraries)) == []

    def collect():
        items, skipped, plans = service._collect(net, bind=True, register=True)
        assert any(row["reason"] == "unlocated_endpoint" for row in skipped)
        return {item.library_id: plans[item.item_key] for item in items if item.kind == "raw"}

    initial = collect()
    (row,) = store.review(net, list(index.libraries))
    assert row["decision"] == "same" and row["source"] == "model"
    assert not any(len(r["keys"]) == 2 for r in initial["third"]["records"])
    assert initial["third"]["text"]

    def subject(plan):
        (edge,) = [r for r in plan["records"] if len(r["keys"]) == 2]
        return edge["keys"][0]

    assert subject(initial["east"]) == subject(initial["west"])
    store.withdraw(net, row["left"]["mention"], row["right"]["mention"])
    split = collect()
    assert subject(split["east"]) != subject(split["west"])
    assert prefix(net, "third", initial["third"]) == prefix(net, "third", split["third"])
    assert all(prefix(net, k, initial[k]) != prefix(net, k, split[k]) for k in ("east", "west"))
    service.model.complete.assert_called_once()


def test_readback_requires_the_same_chunk_owner_direction_and_both_positions():
    from lore_library.network.bound_index import resolve

    proof = {"subject": {"name": "苹果"}, "object": {"name": "果园"}}
    record = {"keys": ["fruit", "orchard"], "quotes": ["苹果生长在果园"], "proof": proof}
    verified = {"doc": {"document_id": "owner", "records": [record]}}
    data = {"description": "苹果生长在果园", "source_id": "owner-chunk-000"}
    for keys in (("fruit", "orchard"), ("orchard", "fruit")):
        assert resolve(verified, ["doc"], data, *keys)["evidence"] == [proof]
    assert not resolve(verified, ["doc"], data, "company", "orchard")
    assert not resolve(verified, ["doc", "unknown"], data, "fruit", "orchard")
    for changed in ({"source_id": "other-chunk-000"}, {"description": "苹果发布财报"}):
        assert not resolve(verified, ["doc"], {**data, **changed}, "fruit", "orchard")


@pytest.mark.parametrize("kind", ["raw", "wiki", "background"])
@pytest.mark.parametrize("when", ["never", "retrieval", "before_send", "answer", "retry"])
def test_same_generation_admission_before_and_after_model(
    index, network_db, schema, tmp_path, monkeypatch, kind, when
):
    """The approved bytes do not change. Only the timing of withdrawal differs."""
    from datetime import date

    from network.test_entity_decision import fixed
    from network.test_entity_mentions import PATH

    from lore_library.config import connect_database
    from lore_library.library_disk import raw_file
    from lore_library.network.query import NetworkQueryService
    from lore_library.network.record_binding import for_source

    folder = tmp_path / "bindings"
    folder.mkdir(mode=0o700)
    monkeypatch.setenv("LORE_LIBRARY_BINDING_DIR", str(folder))
    west = upload(index, "west", "合成西岸资料。")
    background = "合成背景原件。"
    support, body = raw_file("background.md", background.encode(), ingested=date(2026, 1, 1))
    wiki(index.libraries["west"], {"k1": "合成西岸资料。"}, [], sources=[west["path"], support])
    lib = index.libraries["west"]
    article = lib.read_bytes(PATH).decode().replace("记录[^k1]", "记录[^k1][^k2]")
    article = article.replace("[^k1]:", f"- [背景](../../{support})\n[^k1]:")
    article += f'[^k2]: "{background}" — [背景](../../{support}#L1)\n'
    lib.apply({support: body, PATH: article.encode()}, "upload", "synthetic background")
    upload(index, "east", "独立东岸资料。")
    client = Mock()
    service = rebuild.NetworkIndexService(network_db.runtime_dsn, index.libraries, client)
    net = service.network.create_network("同代准入")["id"]
    for lib in ("east", "west"):
        service.network.select_library(net, lib)
    texts = {}

    def insert(text, name):
        for_source(name)
        texts[name] = text
        return name

    client.insert_text.side_effect = insert
    client.wait_processed.side_effect = lambda name: dict(status="processed", document_id=name)
    report = service.rebuild(net)
    assert report["status"] == "succeeded"
    docs = service.status(net)["documents"]
    (target,) = [
        d["file_source"]
        for d in docs
        if d["library_id"] == "west" and (d["path"] == west["path"] if kind == "raw" else d["kind"] == "wiki")
    ]
    (east,) = [d["file_source"] for d in docs if d["library_id"] == "east"]

    def revoke():
        with connect_database(network_db.runtime_dsn) as conn:
            changed = conn.execute(
                "UPDATE public.network_source SET status='pending' WHERE network_id=%s "
                "AND library_id='west' AND path=%s",
                (net, support if kind == "background" else west["path"]),
            )
            assert changed.rowcount == 1

    def retrieve(*args, **kwargs):
        if when == "retrieval":
            revoke()
        names = [target] if when == "retrieval" else [target, east]
        return {"data": {"chunks": [{"file_path": name, "content": texts[name]} for name in names]}}

    def respond(request):
        assert "合成西岸资料" in request.prompt and "独立东岸资料" in request.prompt
        if when in ("answer", "retry"):
            revoke()
        if when == "retry":
            return {}
        return {"status": "answered", "answer": "合成西岸资料。[E1]", "missing": None}

    client.query_data.side_effect = retrieve
    model = fixed(respond)
    query = NetworkQueryService(network_db.runtime_dsn, index.libraries, client, model)
    if when == "before_send":
        materials = query.materials

        def revoke_after_lookup(*args, **kwargs):
            result = materials(*args, **kwargs)
            assert result["evidence"]
            revoke()
            return result

        monkeypatch.setattr(query, "materials", revoke_after_lookup)
    result = query.ask(net, "合成问题")
    assert result["build_id"] == report["build_id"]
    assert model.complete.call_count == (0 if when in ("retrieval", "before_send") else 1)
    if when == "never":
        assert result["references"] and result["grounding_status"] == "grounded"
    else:
        assert not result["references"] and not result["evidence"] and not result["articles"]
        assert "合成西岸资料" not in str(result)
        if when != "retrieval":
            assert any(
                "独立东岸资料" in item["text"] and item["status"] == "accepted" for item in result["items"]
            )
