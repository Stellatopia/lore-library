"""Entity review actions on the knowledge-network management page and their refresh effects."""

import html as html_lib
import re

import pytest
from network.test_entity_decision import fixed
from network.test_entity_decisions_store import schema as schema
from network.test_entity_decisions_store import verdict
from network.test_entity_graph import FixtureIndex, node_for
from network.test_entity_graph import backend as backend
from network.test_entity_mentions import FIRST, FRUIT, SECOND, wiki
from network.test_entity_mentions import build as build
from network.test_membership import created_library, uploaded
from network.test_membership import network_db as network_db
from network.test_pages import files_service
from network.test_rebuild import TEST_KEY

from lore_library.network.entity_decision import decide_mentions
from lore_library.network.entity_decisions_store import EntityDecisionStore, pair_key, review_state
from lore_library.network.entity_refresh import read_entity_graph
from lore_library.network.lightrag import LightRAGClient
from lore_library.network.page_runtime import NetworkRuntime
from lore_library.network.rebuild import NetworkIndexService

SAME = {"Sec-Fetch-Site": "same-origin"}


@pytest.fixture
def review(tmp_path, network_db, schema):
    with files_service(tmp_path / "libraries", tmp_path / "runtime") as client:
        index = NetworkIndexService(network_db.runtime_dsn, client.app.state.libraries, None)
        client.app.state.network = NetworkRuntime(index.network, None)
        net = index.network.create_network("当前网")["id"]
        libraries = {}
        for name, body in (("east", f"{FIRST}，{SECOND}。"), ("west", "苹果属于另一个库")):
            key = created_library(client, name)["id"]
            libraries[name] = key
            uploaded(client, key, "notes.md", f"合成记录\n{body}\n".encode())
            index.network.select_library(net, key)
        hits, _ = index._prepare_mentions(net, "苹果")
        a, b, c = sorted(hits, key=lambda hit: hit["library_id"] == libraries["west"])
        yield client, EntityDecisionStore(index), net, a, b, c


@pytest.fixture
def graph(network_db, build, backend, schema):
    client = LightRAGClient(backend.url, api_key=TEST_KEY, poll_interval=0.01, timeout=10)
    index = FixtureIndex(network_db.runtime_dsn, build.libraries, client)
    index.backend = backend
    index.store = EntityDecisionStore(index)
    index.names = ["苹果"]
    index.model = fixed()
    index.pairs = []
    net = index.network.create_network("合成图")["id"]
    for key in ("east", "west"):
        index.network.select_library(net, key)
    hits, _ = index._prepare_mentions(net, "苹果")
    return index, net, hits


def post(client, path, data):
    return client.post(path, data=data, headers=SAME, follow_redirects=False)


def forms(page):
    section = page.split('<section class="entity-actions">', 1)[1].split("</section>", 1)[0]
    return [
        (match.group(1), match.group(2))
        for match in re.finditer(r'<form[^>]*action="([^"]*)"[^>]*>(.*?)</form>', section, re.S)
    ]


def hidden(form, name):
    match = re.search(rf'name="{re.escape(name)}" value="([^"]*)"', form)
    assert match, (name, form)
    return html_lib.unescape(match.group(1))


def action_form(page, key, ending):
    for action, form in forms(page):
        pair = re.search(r'name="pair" value="([^"]*)"', form)
        if action.endswith(ending) and pair and html_lib.unescape(pair.group(1)) == key:
            return action, form
    raise AssertionError((key, ending, page))


def turn(client, action, form, **extra):
    data = {"pair": hidden(form, "pair"), "state": hidden(form, "state"), **extra}
    return post(client, action, data)


def expected(store, net, left, right):
    row = store.get(net, left, right)
    assert row is not None
    return review_state(row)


def test_page_actions_confirm_same_and_different_and_override_the_model(review):
    client, store, net, a, b, c = review
    (auto,) = decide_mentions(store.index, net, [(a, b)], fixed())
    store.register(net, auto)
    store.register(net, verdict(a, c, "pending", None))
    page = client.get(f"/page/networks/{net}")
    assert page.status_code == 200, page.text
    read_only = page.text.split('<section class="entity-pairs">', 1)[1].split("</section>", 1)[0]
    assert "<form" not in read_only
    assert "不同实体 · 自动" in page.text and "待确认 · 自动" in page.text

    key_ab = pair_key(a, b)
    action, form = action_form(page.text, key_ab, "/same")
    assert hidden(form, "state") == expected(store, net, a, b)
    result = turn(client, action, form)
    assert result.status_code == 303, result.text
    assert result.headers["location"] == f"/page/networks/{net}"
    saved = store.get(net, a, b)
    assert saved["decision"] == "same" and saved["source"] == "user" and saved["may_link"]
    assert saved["left"]["alias"] == auto["left"]["alias"]
    assert saved["right"]["alias"] == auto["right"]["alias"]
    (retry,) = decide_mentions(store.index, net, [(a, b)], fixed())
    again = store.register(net, retry)
    assert again["decision"] == "same" and again["source"] == "user"
    assert "同一实体 · 人工" in client.get(f"/page/networks/{net}").text

    page = client.get(f"/page/networks/{net}")
    key_ac = pair_key(a, c)
    action, form = action_form(page.text, key_ac, "/different")
    assert turn(client, action, form).status_code == 303
    saved = store.get(net, a, c)
    assert saved["decision"] == "different" and saved["source"] == "user" and not saved["may_link"]
    page = client.get(f"/page/networks/{net}")
    assert "不同实体 · 人工" in page.text
    # 改判：人工决定之后仍可从不同的新页面改回同一。
    action, form = action_form(page.text, key_ac, "/same")
    assert turn(client, action, form).status_code == 303
    saved = store.get(net, a, c)
    assert saved["decision"] == "same" and saved["source"] == "user"
    # 撤销：从管理页表单撤回人工判定，其他配对不受影响。
    page = client.get(f"/page/networks/{net}")
    action, form = action_form(page.text, key_ac, "/withdraw")
    assert turn(client, action, form).status_code == 303
    withdrawn = store.get(net, a, c)
    assert withdrawn["decision"] == "pending" and withdrawn["source"] == "user"
    assert not withdrawn["may_link"]
    assert store.get(net, a, b)["decision"] == "same" and store.get(net, a, b)["source"] == "user"
    page = client.get(f"/page/networks/{net}")
    assert "待确认 · 人工" in page.text


def test_form_from_one_network_cannot_apply_the_same_pair_to_another(review):
    client, store, net, a, b, c = review
    store.register(net, verdict(a, c, "pending", None))
    page = client.get(f"/page/networks/{net}")
    action, form = action_form(page.text, pair_key(a, c), "/same")
    other = store.index.network.create_network("同库对照网")["id"]
    for library_id in (a["library_id"], c["library_id"]):
        store.index.network.select_library(other, library_id)
    other_a, other_c = sorted(
        store.index._prepare_mentions(other, "苹果")[0],
        key=lambda hit: hit["library_id"] == c["library_id"],
    )[::2]
    store.register(other, verdict(other_a, other_c, "pending", None))
    before_other = store.get(other, other_a, other_c)
    before_net = store.get(net, a, c)
    assert before_other["decision"] == before_net["decision"] == "pending"
    assert before_other["source"] == before_net["source"] == "model"
    # X 的确认同一表单只改提交地址为 Y：隐藏字段和同源头都不动，也必须拒绝。
    data = {"pair": hidden(form, "pair"), "state": hidden(form, "state")}
    cross = post(client, action.replace(net, other), data)
    assert cross.status_code == 409 and "version-changed" in cross.text
    assert store.get(other, other_a, other_c) == before_other
    assert store.get(net, a, c) == before_net
    # 同一网络里状态相同但规范配对不同的表单也不能互换。
    store.register(net, verdict(b, c, "pending", None))
    before_bc = store.get(net, b, c)
    page = client.get(f"/page/networks/{net}")
    _, other_form = action_form(page.text, pair_key(b, c), "/same")
    swapped = post(
        client,
        action,
        {"pair": hidden(other_form, "pair"), "state": hidden(form, "state")},
    )
    assert swapped.status_code == 409 and "version-changed" in swapped.text
    assert store.get(net, b, c) == before_bc
    assert store.get(net, a, c) == before_net


def test_alias_edit_changes_display_only_and_keeps_decision_and_source(review):
    client, store, net, a, b, c = review
    (auto,) = decide_mentions(store.index, net, [(a, b)], fixed())
    store.register(net, auto)
    store.register(net, verdict(a, c, "pending", None))
    page = client.get(f"/page/networks/{net}")
    action, form = action_form(page.text, pair_key(a, c), "/same")
    assert turn(client, action, form).status_code == 303
    page = client.get(f"/page/networks/{net}")
    action, form = action_form(page.text, pair_key(a, b), "/aliases")
    result = turn(client, action, form, left_alias="同名显示", right_alias="同名显示")
    assert result.status_code == 303, result.text
    saved = store.get(net, a, b)
    assert saved["decision"] == "different" and saved["source"] == "model"
    assert saved["left"]["alias"] == saved["right"]["alias"] == "同名显示"
    assert not saved["may_link"]
    page = client.get(f"/page/networks/{net}")
    assert "不同实体 · 自动" in page.text and "同名显示" in page.text
    action, form = action_form(page.text, pair_key(a, c), "/aliases")
    assert turn(client, action, form, left_alias="人工甲", right_alias="人工乙").status_code == 303
    saved = store.get(net, a, c)
    assert saved["decision"] == "same" and saved["source"] == "user"
    ids = [row["library_id"] for row in store.index.network.list_libraries(net)]
    stored = next(
        pair
        for pair in store.review(net, ids)
        if pair_key(pair["left"]["mention"], pair["right"]["mention"]) == pair_key(a, c)
    )
    first, second = ("人工甲", "人工乙") if stored["left"]["mention"] == a else ("人工乙", "人工甲")
    assert (saved["left"]["alias"], saved["right"]["alias"]) == (first, second)


def test_stale_forged_and_other_network_actions_are_refused_without_side_effects(review, network_db):
    client, store, net, a, b, c = review
    store.register(net, verdict(a, c, "pending", None))
    libraries = {
        library_id: store.index.libraries.get(library_id) for library_id in (a["library_id"], c["library_id"])
    }
    heads = [library.git.head() for library in libraries.values()]
    before = {
        (row["library_id"], row["source_id"]): (row["status"], row["version"])
        for row in store.index.network.list_mappings(net)
    }
    page = client.get(f"/page/networks/{net}")
    key = pair_key(a, c)
    action, alias_form = action_form(page.text, key, "/aliases")
    saved = turn(client, action, alias_form, left_alias="第一次", right_alias="第一次")
    assert saved.status_code == 303
    # 同一份旧表单带着旧状态重放，不能覆盖第一次保存的显示名。
    stale = turn(client, action, alias_form, left_alias="过期甲", right_alias="过期乙")
    assert stale.status_code == 409 and "version-changed" in stale.text
    current = store.get(net, a, c)
    assert current["left"]["alias"] == current["right"]["alias"] == "第一次"
    # 过期决定表单同样被拒绝，状态保持人工待确认。
    _, old_same = action_form(page.text, key, "/same")
    stale = turn(client, f"/page/networks/{net}/entity-pairs/same", old_same)
    assert stale.status_code == 409 and "version-changed" in stale.text
    assert store.get(net, a, c)["decision"] == "pending"

    # 伪造配对键与状态都不能写入任何行。
    with network_db.admin_connect() as conn:
        rows = conn.execute(
            "SELECT decision, source, left_alias, right_alias FROM network_entity_decision"
        ).fetchall()
    forged = post(
        client,
        f"/page/networks/{net}/entity-pairs/same",
        {"pair": "00" * 32, "state": expected(store, net, a, c)},
    )
    assert forged.status_code == 422 and "invalid-input" in forged.text
    bad_state = post(
        client,
        f"/page/networks/{net}/entity-pairs/different",
        {"pair": key, "state": "stale"},
    )
    assert bad_state.status_code == 409 and "version-changed" in bad_state.text
    with network_db.admin_connect() as conn:
        assert (
            conn.execute(
                "SELECT decision, source, left_alias, right_alias FROM network_entity_decision"
            ).fetchall()
            == rows
        )

    # 另一个网络里的配对不能借当前网络的地址操作。
    other = store.index.network.create_network("另一网")["id"]
    for library_id in (a["library_id"], c["library_id"]):
        store.index.network.select_library(other, library_id)
    other_a, other_b, other_c = sorted(
        store.index._prepare_mentions(other, "苹果")[0],
        key=lambda hit: hit["library_id"] == c["library_id"],
    )
    store.register(other, verdict(other_b, other_c, "pending", None))
    other_row = store.get(other, other_b, other_c)
    other_key = pair_key(other_b, other_c)
    foreign = post(
        client,
        f"/page/networks/{net}/entity-pairs/same",
        {"pair": other_key, "state": review_state(other_row)},
    )
    assert foreign.status_code == 422 and "invalid-input" in foreign.text
    assert store.get(other, other_b, other_c) == other_row
    assert store.get(net, b, c) is None
    # 两个网络都有的配对只改当前网。
    store.register(other, verdict(other_a, other_c, "pending", None))
    assert store.get(other, other_a, other_c)["left"]["mention"]["network_id"] == other
    page = client.get(f"/page/networks/{net}")
    action, form = action_form(page.text, key, "/same")
    assert turn(client, action, form).status_code == 303
    assert store.get(net, a, c)["source"] == "user"
    assert store.get(other, other_a, other_c)["source"] == "model"
    after = {
        (row["library_id"], row["source_id"]): (row["status"], row["version"])
        for row in store.index.network.list_mappings(net)
    }
    assert after == before and heads == [library.git.head() for library in libraries.values()]


def test_missing_or_invalid_original_refuses_every_action(review, network_db):
    client, store, net, a, b, c = review
    store.register(net, verdict(a, c, "pending", None))
    page = client.get(f"/page/networks/{net}")
    key = pair_key(a, c)
    action, form = action_form(page.text, key, "/same")
    heads = [
        store.index.libraries.get(library_id).git.head() for library_id in (a["library_id"], c["library_id"])
    ]
    with network_db.admin_connect() as conn:
        conn.execute("UPDATE network_source SET status='pending' WHERE library_id=%s", (c["library_id"],))
    refused = turn(client, action, form)
    assert refused.status_code == 422 and "invalid-input" in refused.text
    assert store.get(net, a, c) is None
    with network_db.admin_connect() as conn:
        row = conn.execute(
            "SELECT decision, source, left_alias, right_alias FROM network_entity_decision"
        ).fetchone()
    assert row[:2] == ("pending", "model")
    assert [
        store.index.libraries.get(library_id).git.head() for library_id in (a["library_id"], c["library_id"])
    ] == heads


def test_withdraw_returns_to_pending_and_blocks_chaining(graph):
    index, net, hits = graph
    a, b, c, _ = hits
    index.store.register(net, verdict(a, b, "pending", None))
    index.store.register(net, verdict(b, c, "pending", None))
    index.store.act(
        net,
        pair_key(a, b),
        "same",
        expected=expected(index.store, net, a, b),
    )
    index.store.act(
        net,
        pair_key(b, c),
        "same",
        expected=expected(index.store, net, b, c),
    )
    withdrawn = index.store.act(
        net,
        pair_key(b, c),
        "withdraw",
        expected=expected(index.store, net, b, c),
    )
    assert withdrawn["decision"] == "pending" and withdrawn["source"] == "user"
    assert not withdrawn["may_link"]
    # 撤销后的用户待确认挡住模型重试，也不把同一的连接串到第三处。
    retry = index.store.register(net, verdict(b, c, "pending", None))
    assert retry["decision"] == "pending" and retry["source"] == "user"
    wiki(index.libraries["east"], {"k1": FIRST, "k2": SECOND}, [FRUIT])
    wiki(index.libraries["west"], {"k1": FIRST, "k2": SECOND}, [FRUIT])
    index.pairs = [(a, b), (b, c)]
    data = index.publish(net, 1)
    assert node_for(data, a) == node_for(data, b)
    assert node_for(data, c)["id"] != node_for(data, a)["id"]
    assert not node_for(data, c)["properties"]["links"]
    index.model.complete.assert_not_called()


def test_confirmed_different_also_prevents_an_indirect_bridge(graph):
    index, net, hits = graph
    a, b, c, _ = hits
    index.store.register(net, verdict(a, b, "pending", None))
    index.store.register(net, verdict(b, c, "pending", None))
    index.store.act(net, pair_key(a, b), "same", expected=expected(index.store, net, a, b))
    index.store.act(net, pair_key(b, c), "different", expected=expected(index.store, net, b, c))
    index.pairs = [(a, b), (b, c)]
    data = index.publish(net, 1)
    merged, separate = node_for(data, a), node_for(data, c)
    assert merged == node_for(data, b)
    assert merged["id"] != separate["id"] and not separate["properties"]["links"]
    assert len(merged["properties"]["links"]) == 1
    index.model.complete.assert_not_called()


def test_alias_only_refresh_keeps_verdict_source_and_separate_nodes(graph):
    index, net, hits = graph
    a, b, _, _ = hits
    (auto,) = decide_mentions(index, net, [(a, b)], fixed())
    index.store.register(net, auto)
    wiki(index.libraries["east"], {"k1": FIRST, "k2": SECOND}, [FRUIT])
    wiki(index.libraries["west"], {"k1": FIRST, "k2": SECOND}, [FRUIT])
    index.pairs = [(a, b)]
    old = index.publish(net, 1)
    assert node_for(old, a)["id"] != node_for(old, b)["id"]
    heads = [library.git.head() for library in index.libraries.values()]
    renamed = index.store.act(
        net,
        pair_key(a, b),
        "aliases",
        expected=expected(index.store, net, a, b),
        left_alias="同名显示",
        right_alias="同名显示",
    )
    assert renamed["decision"] == auto["decision"] and renamed["source"] == "model"
    assert renamed["left"]["alias"] == renamed["right"]["alias"] == "同名显示"
    refreshed = read_entity_graph(index, net, old, index.store, generation=1, pairs=[(a, b)])
    assert refreshed["decisions"] == [{"decision": "different", "may_link": False, "may_infer": False}]
    assert node_for(refreshed, a)["id"] != node_for(refreshed, b)["id"]
    assert node_for(refreshed, a)["labels"] == node_for(refreshed, b)["labels"] == ["同名显示"]
    assert all(not node["properties"]["links"] for node in refreshed["nodes"])
    fresh = EntityDecisionStore(NetworkIndexService(index.conninfo, index.libraries, index.lightrag))
    saved = fresh.get(net, a, b)
    assert saved["decision"] == "different" and saved["source"] == "model"
    index.pairs = [(a, b)]
    rebuilt = index.publish(net, 2)
    assert node_for(rebuilt, a)["id"] != node_for(rebuilt, b)["id"]
    assert node_for(rebuilt, a)["labels"] == node_for(rebuilt, b)["labels"] == ["同名显示"]
    assert node_for(rebuilt, a)["properties"]["links"] == []
    index.model.complete.assert_not_called()
    assert heads == [library.git.head() for library in index.libraries.values()]


def test_confirmed_same_enables_relation_exploration_and_survives_rebuild(graph):
    index, net, hits = graph
    east_fruit, _, west_fruit, _ = hits
    for key in ("east", "west"):
        wiki(index.libraries[key], {"k1": FIRST, "k2": SECOND}, [FRUIT])
    index.store.register(net, verdict(east_fruit, west_fruit, "pending", None))
    index.store.act(
        net,
        pair_key(east_fruit, west_fruit),
        "same",
        expected=expected(index.store, net, east_fruit, west_fruit),
    )
    heads = [library.git.head() for library in index.libraries.values()]
    index.pairs = [(east_fruit, west_fruit)]
    first = index.publish(net, 1)
    merged = node_for(first, east_fruit)
    assert merged == node_for(first, west_fruit)
    assert {link["source"] for link in merged["properties"]["links"]} == {"user"}
    outgoing = [edge for edge in first["edges"] if edge["source"] == merged["id"]]
    assert len(outgoing) == 2
    assert {edge["properties"]["object"]["mention"]["library_id"] for edge in outgoing} == {"east", "west"}
    ids = {node["id"] for node in first["nodes"]}
    assert all(edge["target"] in ids for edge in outgoing)
    saved = index.store.get(net, east_fruit, west_fruit)
    assert saved["decision"] == "same" and saved["source"] == "user" and saved["may_link"]
    second = index.publish(net, 2)
    assert node_for(second, east_fruit) == node_for(second, west_fruit)
    assert {link["source"] for link in node_for(second, east_fruit)["properties"]["links"]} == {"user"}
    outgoing = [edge for edge in second["edges"] if edge["source"] == node_for(second, east_fruit)["id"]]
    assert len(outgoing) == 2
    assert index.store.get(net, east_fruit, west_fruit)["source"] == "user"
    index.model.complete.assert_not_called()
    assert heads == [library.git.head() for library in index.libraries.values()]
