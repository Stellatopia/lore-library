"""Read-only entity pairs on the management page. Temporary #526 schema and synthetic originals."""

import re
from html import unescape
from urllib.parse import urlsplit

import pytest
from network.test_entity_decision import answer, fixed
from network.test_entity_decisions_store import schema as schema
from network.test_entity_decisions_store import verdict
from network.test_entity_mentions import FIRST, SECOND
from network.test_membership import created_library, uploaded
from network.test_membership import network_db as network_db
from network.test_pages import files_service
from psycopg import sql

from lore_library.network.entity_decision import decide_mentions
from lore_library.network.entity_decisions_store import EntityDecisionStore
from lore_library.network.page_runtime import NetworkRuntime
from lore_library.network.rebuild import NetworkIndexService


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


def pairs(client, net):
    page = client.get(f"/page/networks/{net}")
    assert page.status_code == 200, page.text
    assert '<section class="entity-pairs">' in page.text
    section = page.text.split('<section class="entity-pairs">', 1)[1].split("</section>", 1)[0]
    assert "<form" not in section
    return section


def test_both_occurrences_on_one_line_link_back_to_the_exact_original(review):
    client, store, net, a, b, _ = review
    assert "没有待确认" in pairs(client, net)
    (auto,) = decide_mentions(store.index, net, [(a, b)], fixed())
    store.register(net, auto)
    head = store.index.libraries.get(a["library_id"]).git.head()
    html = pairs(client, net)
    assert "已处理（1）" in html and "自动" in html and "不同实体" in html
    assert "类别 水果" in html and "类别 公司" in html
    assert "苹果（水果）" in html and "苹果（公司）" in html and "east" in html
    assert FIRST in unescape(re.sub("<[^>]+>", "", html))
    links = [unescape(url) for url in re.findall('href="([^"]+)"', html)]
    assert len(links) == 2 and links[0] != links[1]
    for url, hit in zip(links, (a, b), strict=True):
        assert urlsplit(url).path == f"/page/libraries/{hit['library_id']}/view"
        response = client.get(url)
        assert response.status_code == 200
        assert f'class="source-line highlight" id="{urlsplit(url).fragment}"' in response.text
        start = hit["context_offset"]
        text = hit["context"]
        assert text[:start] + "<mark>苹果</mark>" + text[start + 2 :] in response.text
    assert store.get(net, a, b)["source"] == "model"
    assert store.index.libraries.get(a["library_id"]).git.head() == head


def test_pending_pair_opens_each_library_and_is_local_to_the_network(review):
    client, store, net, a, b, c = review
    store.register(net, verdict(a, c, "pending", None))
    html = pairs(client, net)
    assert "待确认（1）" in html and "只暂停这对实体之间的连接" in html
    assert "east" in html and "west" in html and "类别 未记录" in html
    assert html.count("<p>释义 未记录</p>") == 2 and html.count("<p>原文 ") == 2
    links = [unescape(url) for url in re.findall('href="([^"]+)"', html)]
    assert len(links) == 2
    for hit in (a, c):
        (link,) = [url for url in links if urlsplit(url).path == f"/page/libraries/{hit['library_id']}/view"]
        response = client.get(link)
        assert response.status_code == 200
        assert hit["context"].replace("苹果", "<mark>苹果</mark>", 1) in response.text
    other = store.index.network.create_network("另一网")["id"]
    for hit in (a, c):
        store.index.network.select_library(other, hit["library_id"])
    assert "没有待确认" in pairs(client, other) and "苹果" not in pairs(client, other)
    assert pairs(client, net) == html
    store.register(net, verdict(a, c))
    manual = pairs(client, net)
    assert "同一实体 · 人工" in manual and "没有待确认" in manual


def test_pending_meanings_survive_reversal_and_manual_rename(review, network_db):
    client, store, net, a, b, _ = review

    def pending(request):
        row = answer(request)
        row["pairs"][0]["decision"] = "pending"
        return row

    model = fixed(pending)
    (row,) = decide_mentions(store.index, net, [(a, b)], model)
    fruit, company = row["left"]["meaning"], row["right"]["meaning"]
    reverse = {**row, "left": row["right"], "right": row["left"]}
    saved = store.register(net, reverse)
    assert not saved["may_link"] and saved["left"]["meaning"] == company
    assert store.get(net, b, a) == saved
    forward = store.get(net, a, b)
    assert forward["left"] == saved["right"] and forward["right"] == saved["left"]
    assert store.affected(net, a["library_id"], a["source_id"], a["version"]) == [forward]

    left, right = re.findall('<div class="entity-side">(.*?)</div>', pairs(client, net))
    for side, hit, meaning, other in ((left, a, fruit, company), (right, b, company, fruit)):
        assert f"<p>释义 {meaning}</p>" in side and other not in side
        assert f"column={hit['column']}&" in side and "<p>原文 " in side
    assert model.complete.call_count == 1

    manual = verdict(b, a, "different")
    manual["left"].update(meaning="冒充说明", quote=SECOND, label="企业")
    renamed = store.register(net, manual)
    assert renamed["source"] == "user" and renamed["left"]["alias"] == "甲"
    assert renamed["left"]["meaning"] == company and renamed["right"]["meaning"] == fruit
    assert store.register(net, reverse) == renamed
    with network_db.admin_connect() as conn:
        ((left_ref, right_ref),) = conn.execute(
            "SELECT left_ref,right_ref FROM network_entity_decision"
        ).fetchall()
        assert all("meaning" not in ref and "quote" not in ref for ref in (left_ref, right_ref))
        conn.execute("UPDATE network_source SET status='pending' WHERE network_id=%s", (net,))
    html = pairs(client, net)
    assert fruit not in html and company not in html and "没有待确认" in html


def test_only_verified_meanings_are_saved_even_for_pending(review):
    client, store, net, a, b, _ = review
    (row,) = decide_mentions(store.index, net, [(a, b)], fixed())
    row.update(decision="pending", source=None)
    for invalid in ({"quote": SECOND}, {"quote": None}, {"meaning": "长" * 81}, {"label": ""}):
        saved = store.register(net, {**row, "left": {**row["left"], **invalid}})
        assert saved["decision"] == "pending" and not saved["may_link"]
        assert saved["left"]["meaning"] is None
        assert saved["right"]["meaning"] == row["right"]["meaning"]
    assert pairs(client, net).count("<p>释义 未记录</p>") == 1


def test_model_alias_and_label_are_plain_text(review):
    client, store, net, a, b, _ = review

    def hostile(request):
        result = answer(request)
        left = result["pairs"][0]["left"]
        result["mentions"][left]["meaning"] = "<script>合成说明</script>"
        result["mentions"][left]["label"] = '<img src="x">&'
        return result

    (auto,) = decide_mentions(store.index, net, [(a, b)], fixed(hostile))
    store.register(net, auto)
    html = pairs(client, net)
    assert "苹果（&lt;img src=&quot;x&quot;&gt;&amp;）" in html
    assert "&lt;script&gt;合成说明&lt;/script&gt;" in html and "<script>" not in html
    assert "类别 &lt;img src=&quot;x&quot;&gt;&amp;" in html and "<img" not in html


@pytest.mark.parametrize("loss", ["permission", "expired", "removed", "unlinked"])
def test_one_unavailable_side_hides_both_aliases_but_keeps_other_pairs(review, network_db, loss):
    client, store, net, a, b, c = review
    pending = verdict(a, c, "pending", None)
    pending["left"]["alias"], pending["right"]["alias"] = "隐藏甲", "隐藏乙"
    store.register(net, pending)
    store.register(net, verdict(a, b, "different"))
    assert "隐藏甲" in pairs(client, net)
    key = c["library_id"]
    if loss == "permission":
        with network_db.admin_connect() as conn:
            conn.execute("UPDATE network_source SET status='pending' WHERE library_id=%s", (key,))
    elif loss == "unlinked":
        with network_db.admin_connect() as conn:
            conn.execute("DELETE FROM network_library WHERE library_id=%s AND network_id=%s", (key, net))
    elif loss == "expired":
        assert client.post(f"/v1/libraries/{key}/sources/{c['source_id']}/expire", json={}).status_code == 200
    else:
        store.index.libraries.get(key).apply({c["path"]: None}, "update", "Synthetic removal")
    html = pairs(client, net)
    assert "隐藏甲" not in html and "隐藏乙" not in html and key not in html
    assert "另一个库" not in html and "没有待确认" in html
    assert "不同实体 · 人工" in html and html.count("href=") == 2


def test_management_hides_pairs_without_read_access_to_decisions(review, network_db):
    client, store, net, a, b, _ = review
    store.register(net, verdict(a, b))
    with network_db.admin_connect() as conn:
        conn.execute(
            sql.SQL("REVOKE SELECT ON network_entity_decision FROM {}").format(
                sql.Identifier(network_db.role)
            )
        )
    page = client.get(f"/page/networks/{net}")
    assert page.status_code == 200 and "当前网" in page.text and "实体配对" not in page.text


def test_management_still_works_without_staged_table(tmp_path, network_db):
    network_db.migrate()
    with files_service(tmp_path / "libraries", tmp_path / "runtime") as client:
        index = NetworkIndexService(network_db.runtime_dsn, client.app.state.libraries, None)
        client.app.state.network = NetworkRuntime(index.network, None)
        net = index.network.create_network("原有网络")["id"]
        page = client.get(f"/page/networks/{net}")
        assert page.status_code == 200 and "原有网络" in page.text and "实体配对" not in page.text
