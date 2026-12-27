"""Read old #527 records from the loopback fixture after an original has left. No rebuild."""

import json
from copy import deepcopy
from datetime import date
from types import SimpleNamespace

import psycopg
import pytest
from network.test_entity_graph import backend as backend
from network.test_entity_graph import graph as graph
from network.test_entity_graph import node_for
from network.test_entity_mentions import PATH
from network.test_entity_mentions import build as build
from network.test_membership import network_db as network_db

from lore_library import frontmatter
from lore_library.files_versions import expire_source_with
from lore_library.library_disk import raw_file
from lore_library.network.entity_refresh import read_entity_graph
from lore_library.network.rebuild import file_source
from lore_library.network.service import NetworkError


def remember(index, net, a, b, label, decision="same"):
    index.store.register(
        net,
        {
            "source": "user" if decision != "pending" else "model",
            "decision": decision,
            "left": {"mention": a, "alias": label},
            "right": {"mention": b, "alias": label},
        },
    )
    index.pairs.append((a, b))


def unlink(db, net):
    with db.admin_connect() as conn:
        assert (
            conn.execute(
                "DELETE FROM network_library WHERE network_id=%s AND library_id='west'", (net,)
            ).rowcount
            == 1
        )


INVALID = {"decision": "invalid", "may_link": False, "may_infer": False}


@pytest.mark.parametrize("change", ["delete", "expire", "unlink", "readd"])
def test_invalid_side_removes_link_and_alias_but_keeps_independent_support(graph, network_db, change):
    index, net, (a, b, c, d) = graph
    path, data = raw_file("extra.md", "苹果生长在南边果园".encode(), ingested=date(2026, 1, 2))
    index.libraries["east"].apply({path: data}, "upload", "independent original")
    (new,) = index.network.refresh(net, "east")
    index.network.approve(net, "east", new["source_id"], new["version"])
    hits, _ = index._prepare_mentions(net, "苹果")
    (extra,) = [h for h in hits if h["path"] == path]
    remember(index, net, a, extra, "独立依据")
    remember(index, net, a, c, "退出水果")
    remember(index, net, extra, c, "退出水果")
    remember(index, net, b, d, "退出公司", "different")
    old = index.publish(net, 1)
    assert node_for(old, a) == node_for(old, c) == node_for(old, extra)
    assert "退出水果" in node_for(old, a)["labels"]
    assert "退出公司" in node_for(old, b)["labels"]
    west = index.libraries["west"]
    if change == "unlink":
        unlink(network_db, net)
    elif change == "expire":
        request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(hooks=None)))
        expire_source_with(request, "west", c["source_id"], west)
    else:
        content = west.read_bytes(c["path"])
        west.apply({c["path"]: None}, "update", "delete")
        if change == "readd":
            west.apply({c["path"]: content}, "upload", "same bytes at the same path")
    before = [lib.git.head() for lib in index.libraries.values()]
    cached = deepcopy(index.store.rows)
    remote = index.lightrag.graph_data()
    assert remote == old
    pairs = [(c, a), (extra, c), (b, d), (a, extra), (a, b)]
    result = read_entity_graph(index, net, remote, index.store, generation=1, pairs=pairs)
    assert result["decisions"][:3] == [INVALID] * 3
    assert result["decisions"][3] == {"decision": "same", "may_link": True, "may_infer": False}
    assert result["decisions"][4] == {"decision": "unjudged", "may_link": False, "may_infer": True}
    assert node_for(result, a) == node_for(result, extra)
    assert node_for(result, a)["labels"] == ["独立依据"]
    assert len(node_for(result, a)["properties"]["links"]) == 1
    assert node_for(result, b)["labels"] == ["苹果"]
    assert len(result["edges"]) == 2
    assert {e["properties"]["verb"] for e in result["edges"]} == {"grows-in", "published-by"}
    assert all(e["properties"]["evidence"][0]["library_id"] == "east" for e in result["edges"])
    assert "退出" not in json.dumps(result, ensure_ascii=False) and "west" not in json.dumps(result)
    assert old == remote == index.lightrag.graph_data()
    assert index.store.rows == cached and before == [lib.git.head() for lib in index.libraries.values()]
    assert index.status(net)["generation"] == 1 and not index.backend.deleted
    index.model.complete.assert_not_called()


def test_invalid_unlink_only_affects_one_network_even_after_reselection(graph, network_db):
    index, net, (a, _, c, _) = graph
    remember(index, net, a, c, "首网别名")
    first = index.publish(net, 1)
    other = index.network.create_network("仍然有效")["id"]
    for key in ("east", "west"):
        index.network.select_library(other, key)
    (x, _, y, _), _ = index._prepare_mentions(other, "苹果")
    index.pairs = []
    remember(index, other, x, y, "二网别名")
    second = index.publish(other, 1)
    unlink(network_db, net)
    for reselect in (False, True):
        if reselect:
            index.network.select_library(net, "west")
        view = read_entity_graph(index, net, first, index.store, generation=1, pairs=[(a, c)])
        assert view["decisions"] == [INVALID]
        assert "首网别名" not in json.dumps(view, ensure_ascii=False)
        good = read_entity_graph(index, other, second, index.store, generation=1, pairs=[(y, x), (a, c)])
        assert good["decisions"][0]["may_link"] and good["decisions"][1] == INVALID
        assert node_for(good, x) == node_for(good, y)
        assert node_for(good, x)["labels"] == ["二网别名"]
        assert len(good["edges"]) == 4
    index.model.complete.assert_not_called()


def test_invalid_reselection_transaction_started_before_publication(graph, network_db, monkeypatch):
    index, net, (a, _, c, _) = graph
    remember(index, net, a, c, "重接前")
    execute = psycopg.Connection.execute

    def before_insert(conn, query, *args, **kwargs):
        if isinstance(query, str) and query.startswith("INSERT INTO public.network_library "):
            assert conn.info.transaction_status == psycopg.pq.TransactionStatus.INTRANS
            old = index.publish(net, 1)
            assert node_for(old, a) == node_for(old, c)
            unlink(network_db, net)
        return execute(conn, query, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(psycopg.Connection, "execute", before_insert)
        assert index.network.select_library(net, "west")["first"]
    old = index.lightrag.graph_data()
    view = read_entity_graph(index, net, old, index.store, generation=1, pairs=[(c, a)])
    assert view["decisions"] == [INVALID]
    assert "重接前" not in json.dumps(view, ensure_ascii=False)
    assert len(view["edges"]) == 2
    index.model.complete.assert_not_called()


def test_invalid_wiki_checks_background_original_without_a_graph_mention(graph, network_db):
    index, net, (a, b, _, _) = graph
    east = index.libraries["east"]
    background = "本页引用的独立背景资料。"
    extra, data = raw_file("background.md", background.encode(), ingested=date(2026, 1, 3))
    east.apply({extra: data}, "upload", "background")
    (new,) = index.network.refresh(net, "east")
    index.network.approve(net, "east", new["source_id"], new["version"])
    text = frontmatter.replace(east.read_bytes(PATH).decode(), {"sources": [a["path"], extra]})
    text = text.replace("[^k1][^k2]", "[^k1][^k2][^k3]").replace("[^k1]:", f"- [背景](../../{extra})\n[^k1]:")
    text += f'[^k3]: "{background}" — [背景](../../{extra}#L1)\n'
    east.apply({PATH: text.encode()}, "compile", "include background")
    remember(index, net, a, b, "东库区分", "different")
    old = index.publish(net, 1)
    assert len(old["edges"]) == 4
    assert len(read_entity_graph(index, net, old, index.store, generation=1)["edges"]) == 4
    unlink(network_db, net)
    assert len(read_entity_graph(index, net, old, index.store, generation=1)["edges"]) == 2
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(hooks=None)))
    expire_source_with(request, "east", new["source_id"], east)
    view = read_entity_graph(index, net, old, index.store, generation=1, pairs=[(a, b)])
    assert not view["edges"] and view["decisions"][0]["decision"] == "different"
    index.model.complete.assert_not_called()


def test_invalid_missing_decision_cannot_fall_back_to_inference_or_stale_alias(graph):
    index, net, (a, b, c, d) = graph
    remember(index, net, a, c, "旧连接")
    remember(index, net, b, d, "人工待定", "pending")
    remember(index, net, a, b, "明确区分", "different")
    old = index.publish(net, 1)
    index.store.rows.pop(0)
    view = read_entity_graph(
        index,
        net,
        old,
        index.store,
        generation=1,
        pairs=[(a, c), (b, d), (b, a), (a, {**b, "context": "伪造"})],
    )
    assert view["decisions"] == [
        INVALID,
        {"decision": "pending", "may_link": False, "may_infer": False},
        {"decision": "different", "may_link": False, "may_infer": False},
        INVALID,
    ]
    assert node_for(view, a)["id"] != node_for(view, c)["id"]
    assert "旧连接" not in json.dumps(view, ensure_ascii=False)
    assert len(view["edges"]) == 4
    index.store.rows.clear()
    for cached in (old, view):
        pairs = [(d, b), (b, a), (c, a), (c, d)]
        reread = read_entity_graph(index, net, cached, index.store, generation=1, pairs=pairs)
        assert reread["decisions"][:3] == [INVALID] * 3
        assert reread["decisions"][3] == {"decision": "unjudged", "may_link": False, "may_infer": True}
        assert all(node_for(reread, hit)["labels"] == ["苹果"] for hit in (a, b, c, d))
    legacy = deepcopy(old)
    for node in legacy["nodes"]:
        for member in node["properties"]["mentions"]:
            member.pop("decided_with")
    missing = read_entity_graph(index, net, legacy, index.store, generation=1, pairs=[(d, b)])
    assert missing["decisions"] == [INVALID] and not missing["nodes"] and not missing["edges"]
    index.model.complete.assert_not_called()


def test_invalid_change_during_read_cannot_mix_originals(graph, monkeypatch):
    index, net, (a, _, c, _) = graph
    remember(index, net, a, c, "旧别名")
    old = index.publish(net, 1)
    original = index.store.affected

    def changed(*args):
        if index.libraries["east"].sources():
            index.libraries["east"].apply({a["path"]: None}, "update", "synthetic removal")
        return original(*args)

    monkeypatch.setattr(index.store, "affected", changed)
    with pytest.raises(NetworkError, match="version-changed"):
        read_entity_graph(index, net, old, index.store, generation=1, pairs=[(a, c)])
    assert index.lightrag.graph_data() == old
    index.model.complete.assert_not_called()


def overrule(index, net, a, b, decision):
    """Model the store's upsert on the in-memory double: a later user verdict replaces the row."""
    index.store.rows = [
        (n, row)
        for n, row in index.store.rows
        if n != net or (row["left"]["mention"], row["right"]["mention"]) not in ((a, b), (b, a))
    ]
    remember(index, net, a, b, "改判之后", decision)


def test_new_same_name_source_does_not_inherit_old_links(graph):
    index, net, (a, _, c, _) = graph
    remember(index, net, a, c, "旧连接依据")
    old = index.publish(net, 1)
    assert node_for(old, a) == node_for(old, c)
    east = index.libraries["east"]
    path, data = raw_file("extra.md", "苹果生长在南边果园".encode(), ingested=date(2026, 1, 2))
    east.apply({path: data}, "upload", "same-name material")
    (pending,) = index.network.refresh(net, "east")
    index.network.approve(net, "east", pending["source_id"], pending["version"])
    (new,) = [hit for hit in index._prepare_mentions(net, "苹果")[0] if hit["path"] == path]
    index.pairs = [(a, c)]
    rebuilt = index.publish(net, 2)
    joined = node_for(rebuilt, a)
    assert node_for(rebuilt, c) == joined and joined["labels"] == ["旧连接依据"]
    fresh = node_for(rebuilt, new)
    assert fresh["id"] != joined["id"] and fresh["labels"] == ["苹果"]
    assert not fresh["properties"]["links"]
    assert len(rebuilt["edges"]) == 4
    assert not any(
        new in (edge["properties"]["subject"]["mention"], edge["properties"]["object"]["mention"])
        for edge in rebuilt["edges"]
    )
    kept = read_entity_graph(index, net, old, index.store, generation=1, pairs=[(a, c), (new, a)])
    assert kept["decisions"][0] == {"decision": "same", "may_link": True, "may_infer": False}
    assert kept["decisions"][1] == INVALID
    assert node_for(kept, a) == node_for(kept, c)
    index.model.complete.assert_not_called()


def test_redecision_and_failed_rebuild_never_restore_the_old_link(graph):
    index, net, (a, _, c, _) = graph
    remember(index, net, a, c, "改前合并")
    old = index.publish(net, 1)
    assert node_for(old, a) == node_for(old, c)
    overrule(index, net, a, c, "different")
    docs = index.status(net)["documents"]
    index.backend.fail_insert.add(file_source(net, docs[0]["item_key"], 2))
    assert index.rebuild(net)["status"] == "failed"
    assert index.lightrag.graph_data() == old
    stale = read_entity_graph(index, net, old, index.store, generation=1, pairs=[(a, c)])
    assert stale["decisions"] == [{"decision": "different", "may_link": False, "may_infer": False}]
    assert node_for(stale, a)["id"] != node_for(stale, c)["id"]
    assert not node_for(stale, a)["properties"]["links"] and not node_for(stale, c)["properties"]["links"]
    index.backend.fail_insert.clear()
    rebuilt = index.publish(net, 3)
    assert node_for(rebuilt, a)["id"] != node_for(rebuilt, c)["id"]
    assert not node_for(rebuilt, a)["properties"]["links"]
    index.pairs = [(a, c)]
    assert index.publish(net, 4) == rebuilt
    index.model.complete.assert_not_called()


def test_invalid_generation_does_not_fall_back_to_a_current_pair(graph):
    index, net, (a, _, c, _) = graph
    remember(index, net, a, c, "有效决定")
    old = index.publish(net, 1)
    view = read_entity_graph(index, net, old, index.store, generation=9, pairs=[(a, c)])
    assert not view["nodes"] and not view["edges"] and view["decisions"] == [INVALID]
    assert index.status(net)["generation"] == 1
    index.model.complete.assert_not_called()
