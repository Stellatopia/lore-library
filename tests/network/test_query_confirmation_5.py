"""#651. Submit the actual home forms against #650 with synthetic local sources."""

import re
from dataclasses import replace
from html import unescape
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from network.test_home import create_library, post, reference_links, upload
from network.test_home import env as env
from network.test_query_confirmation_3 import NET, OTHER
from network.test_query_confirmation_3 import QUESTION as NETWORK_QUESTION
from network.test_query_confirmation_3 import case as case
from network.test_query_confirmation_4 import DUAL, LINES

from lore_library import files_ask
from lore_library.files_search import SearchOutcome
from lore_library.page import routes

FACT = "青松社成立于1998年。"
QUESTION = DUAL + "青松社哪年成立？"


def submit(client, **fields):
    response = post(client, "/page/ask", data=fields)
    assert response.status_code == 200, response.text
    return response.text


def fields(page):
    (form,) = re.findall(r'<form [^>]*>(?:(?!</form>).)*name="pair_ref".*?</form>', page, re.S)
    assert form.count('name="pair_ref"') == 1
    assert re.findall(r'name="choice" value="([^"]+)"', form) == ["same", "different", "uncertain", "cancel"]
    return {
        key: unescape(value)
        for key, value in re.findall(r'type="hidden" name="([^"]+)" value="([^"]*)"', form)
    }


@pytest.fixture
def local(env, monkeypatch, request):
    client = env["client"]
    key, library = create_library(client, "alpha", "甲库")
    other, second = create_library(client, "beta", "乙库")
    hits = []
    lines = getattr(request, "param", [*LINES, FACT])
    split = lines == "split"
    if split:
        lines = [*LINES, FACT]
    for i, text in enumerate(lines):
        target = second if split and i == 1 else library
        path = upload(client, target.wiki_id, f"note{i}.md", text)
        record = next(r for r in target.sources() if r["path"] == path)
        excerpt = dict(
            library_id=target.wiki_id,
            path=path,
            source_id=record["source_id"],
            content_sha256=record["content_sha256"],
            text=text,
            title=f"记录{i}",
            type="notes",
            status="current",
            start_line=1,
            end_line=1,
            page=None,
            file_line_start=1,
        )
        hits.append(dict(layer="raw", source_refs=[excerpt]))
    before = library.git.head(), second.git.head()

    def retrieve(lib, *_):
        visible = [hit for hit in hits if hit["source_refs"][0]["library_id"] == lib.wiki_id]
        return SearchOutcome(visible, {}, True, [])

    search = Mock(side_effect=retrieve)
    monkeypatch.setattr(files_ask, "search_library", search)
    ask = Mock(wraps=routes.ask_libraries_route)
    monkeypatch.setattr(routes, "ask_libraries_route", ask)
    yield SimpleNamespace(client=client, key=key, other=other, hits=hits, ask=ask, search=search)
    assert not env["model"].requests and (library.git.head(), second.git.head()) == before


@pytest.mark.parametrize("local", ["split"], indirect=True)
def test_two_library_retry(local):
    first = fields(submit(local.client, message="@alpha @beta " + QUESTION))
    assert first["second_scope"] == "library:" + local.other
    assert "本次用户确认" in submit(local.client, **first, choice="same")
    page = submit(local.client, **first, choice="same")
    assert "确认已失效" in page and "pair_ref" not in page
    retry = dict(re.findall(r'type="hidden" name="([^"]+)" value="([^"]*)"', page))
    assert retry == {key: value for key, value in first.items() if key != "pair_ref"}
    fresh = fields(submit(local.client, **retry))
    assert fresh["pair_ref"] != first["pair_ref"]
    assert local.ask.call_args.args[1] == dict(question=QUESTION, library_ids=[local.key, local.other])


@pytest.mark.parametrize("local", [[LINES[0] + LINES[1]]], indirect=True)
def test_same_line_distinct_mentions(local):
    page = submit(local.client, message="@alpha " + DUAL.split("？")[0] + "？")
    assert re.findall(r"<blockquote>(.*?)</blockquote>", page) == LINES[:2]
    assert "第 1 行，第 1 列" in page and f"第 1 行，第 {len(LINES[0]) + 1} 列" in page
    check_links(local.client, page, LINES[:2])
    final = submit(local.client, **fields(page), choice="different")
    assert "不同对象" in final and "pair_ref" not in final
    check_links(local.client, final, LINES[:2])


@pytest.mark.parametrize(
    "local", [[LINES[0][:-1] + "<b>原文</b>" + "甲" * 155 + "尾段。", LINES[1]]], indirect=True
)
def test_bounded_text_is_literal(local):
    page = submit(local.client, message="@alpha " + DUAL.split("？")[0] + "？")
    assert "尾段" not in page and "片段" in page
    assert "&lt;b&gt;原文&lt;/b&gt;" in page and "<b>原文</b>" not in page
    assert "<strong>甲院</strong>" in page and "<strong>乙社</strong>" in page
    assert local.search.call_count == 1
    final = submit(local.client, **fields(page), choice="uncertain")
    assert "尾段" not in final and "证据不足" in final and "pair_ref" not in final
    assert local.search.call_count == 2


def test_withdraw_after_first_selection(local):
    first = fields(submit(local.client, message="@alpha " + QUESTION))
    second = fields(submit(local.client, **first, choice="same"))
    local.hits.pop(0)
    page = submit(local.client, **second, choice="different")
    assert "确认已失效" in page and "pair_ref" not in page and not reference_links(page)
    assert not any(text in page for text in [*LINES, FACT])


def check_links(client, page, lines):
    links = reference_links(page)
    assert len(links) == len(lines)
    for href, text in zip(links, lines, strict=True):
        source = client.get(href)
        assert source.status_code == 200 and text in source.text
        assert 'class="source-line highlight"' in source.text


def test_two_pairs_with_fact(local):
    client = local.client
    first = submit(client, message="@alpha " + QUESTION)
    one = fields(first)
    assert one["question"] == QUESTION and one["scope"] == "library:" + local.key
    assert all(text in first for text in LINES[:2]) and not any(text in first for text in LINES[2:])
    assert "仅本次" in first and "合并归属" in first
    check_links(client, first, LINES[:2])
    second = submit(client, **one, choice="same")
    two = fields(second)
    assert two["pair_ref"] != one["pair_ref"]
    assert two["question"] == QUESTION and two["scope"] == one["scope"]
    assert "本次用户确认" in second and FACT in second
    assert re.findall(r"<blockquote>(.*?)</blockquote>", second) == LINES[2:]
    assert re.findall(r'class="reference-where">\[(E\d+)\]', second) == ["E1", "E2", "E3"]
    check_links(client, second, [*LINES[2:], *LINES[:2], FACT])
    final = submit(client, **two, choice="different")
    assert "本次用户确认" in final and "不同对象" in final and "pair_ref" not in final
    assert all(text in final for text in [*LINES, FACT])
    assert re.findall(r'class="reference-where">\[(E\d+)\]', final) == ["E1", "E2", "E3", "E4", "E5"]
    check_links(client, final, [*LINES, FACT])
    assert local.search.call_count == 3
    assert [call.args[1] for call in local.ask.call_args_list] == [
        dict(question=QUESTION, library_ids=[local.key]),
        dict(
            question=QUESTION,
            library_ids=[local.key],
            selection=dict(pair_ref=one["pair_ref"], choice="same"),
        ),
        dict(
            question=QUESTION,
            library_ids=[local.key],
            selection=dict(pair_ref=two["pair_ref"], choice="different"),
        ),
    ]
    fresh = submit(client, message="@alpha " + DUAL)
    assert fields(fresh)["pair_ref"] != one["pair_ref"] and "本次用户确认" not in fresh


@pytest.mark.parametrize("choice, label", [("uncertain", "暂不确定"), ("cancel", "取消确认")])
def test_stop_with_gap(local, choice, label):
    form = fields(submit(local.client, message="@alpha " + QUESTION))
    page = submit(local.client, **form, choice=choice)
    assert label in page and "证据不足" in page and "pair_ref" not in page
    assert FACT in page and not any(text in page for text in LINES[2:])
    check_links(local.client, page, [*LINES[:2], FACT])
    assert local.search.call_count == 2


@pytest.mark.parametrize("change", ["withdraw", "question", "scope", "replay"])
def test_expired_can_recheck(local, change):
    form = fields(submit(local.client, message="@alpha " + QUESTION))
    request = dict(form, choice="same")
    if change == "withdraw":
        local.hits.pop(1)
    elif change == "question":
        request["question"] = DUAL
    elif change == "scope":
        request["scope"] = "library:" + local.other
    else:
        assert "本次用户确认" in submit(local.client, **request)
    page = submit(local.client, **request)
    assert "确认已失效" in page and "pair_ref" not in page and not reference_links(page)
    assert not any(text in page for text in [*LINES, FACT])
    assert "本次用户确认" not in page
    retry = dict(re.findall(r'type="hidden" name="([^"]+)" value="([^"]*)"', page))
    assert retry == {"question": request["question"], "scope": request["scope"]}
    fresh = submit(local.client, **retry)
    assert local.ask.call_args.args[1].get("selection") is None
    if change in ("withdraw", "scope"):
        assert "证据不足" in fresh and LINES[1] not in fresh
    else:
        assert fields(fresh)["pair_ref"] != form["pair_ref"]


def test_limited_budget(local, monkeypatch):
    monkeypatch.setattr(files_ask, "ask_settings", lambda: (5, 5000))
    local.hits[-1]["source_refs"][0]["text"] += "未入选" * 2000
    one = fields(submit(local.client, message="@alpha " + QUESTION))
    second = submit(local.client, **one, choice="same")
    assert "证据不足" in second and "青松社" in second and "1998" not in second
    assert "未入选" not in second and local.search.call_count == 2
    check_links(local.client, second, [*LINES[2:], *LINES[:2]])


def test_scope_chooser_is_separate(local):
    page = submit(local.client, message=QUESTION)
    assert 'name="scope"' in page and "pair_ref" not in page and not local.search.called
    page = submit(local.client, scope="library:" + local.key, question=QUESTION)
    assert fields(page)["scope"] == "library:" + local.key


@pytest.fixture
def network(env, case, monkeypatch):
    client = env["client"]
    service = SimpleNamespace(
        conninfo=None,
        list_networks=lambda: [{"name": "alpha", "id": NET}, {"name": "beta", "id": OTHER}],
        list_libraries=lambda _: [{"library_id": key} for key in case.sources],
    )
    runtime = SimpleNamespace(service=service, index=SimpleNamespace(lightrag=case.service.lightrag))
    monkeypatch.setattr(routes, "network_runtime", lambda _: runtime)
    monkeypatch.setattr(routes, "library_labels", lambda *_: {})
    for name in ("_build", "_library_info", "_verified_document"):
        monkeypatch.setattr(routes.NetworkQueryService, name, staticmethod(getattr(case.service, name)))
    ask = Mock(side_effect=routes.NetworkQueryService.ask)
    monkeypatch.setattr(routes.NetworkQueryService, "ask", lambda *args, **kwargs: ask(*args, **kwargs))
    yield client, ask
    assert not env["model"].requests and case.row is None


def test_network_depth(network, case):
    client, ask = network
    case.sources["a"].body += "未入选。"
    page = submit(client, message="#alpha " + NETWORK_QUESTION, effort="medium")
    assert "未入选" not in page and "后文。" not in page
    assert "星河院" in page and "远山社" in page
    form = fields(page)
    assert form["effort"] == "medium" and form["scope"] == "network:" + NET
    assert ask.call_args.kwargs["max_hops"] == 2
    assert "本次用户确认" in submit(client, **form, choice="same")
    assert ask.call_args.kwargs["max_hops"] == 2
    form = fields(submit(client, message="#alpha " + NETWORK_QUESTION, effort="medium"))
    page = submit(client, **dict(form, effort="high"), choice="same")
    assert "确认已失效" in page and "星桥" not in page and "十万" not in page
    assert ask.call_args.kwargs["max_hops"] == 3


def test_network_chooser_and_fragment(network, case):
    client, ask = network
    case.data["chunks"].clear()
    case.data["entities"].clear()
    for key, line in zip("abcd", LINES, strict=True):
        case.add(key, line)
        case.data["entities"][-1]["entity_name"] = line[:2]
    case.data["chunks"][0]["content"] = "甲院编号A7"
    case.sources["a"].body = "前文：甲院编号A7，未入选资料。"
    chooser = submit(client, message=DUAL, effort="high")
    assert 'name="effort" value="high"' in chooser and not ask.called
    page = submit(client, scope="network:" + NET, effort="high", question=DUAL)
    assert "未入选资料" not in page and "证据不足" in page and "甲院" in page
    assert re.findall(r"<blockquote>(.*?)</blockquote>", page) == LINES[2:]
    assert len(reference_links(page)) == 3
    form = fields(page)
    assert form["effort"] == "high" and ask.call_args.kwargs["max_hops"] == 3
    final = submit(client, **form, choice="different")
    assert "未入选资料" not in final and "证据不足" in final and "不同对象" in final
    assert "pair_ref" not in final and ask.call_count == 2


def test_bad_depth_refused_before_query(network):
    client, ask = network
    response = post(client, "/page/ask", data={"message": "#alpha " + NETWORK_QUESTION, "effort": "invalid"})
    assert response.status_code == 422 and not ask.called


def test_changed_tier_even_at_same_cap(network, monkeypatch):
    client, ask = network
    state = client.app.state
    monkeypatch.setattr(state, "settings", replace(state.settings, network_max_hops=1))
    form = fields(submit(client, message="#alpha " + NETWORK_QUESTION, effort="medium"))
    assert ask.call_args.kwargs["max_hops"] == 1
    page = submit(client, **dict(form, effort="high"), choice="same")
    assert ask.call_args.kwargs["max_hops"] == 1 and "确认已失效" in page
    assert "星桥" not in page and "十万" not in page
    assert "本次用户确认" in submit(client, **form, choice="same")


def test_network_switch(network):
    client, _ = network
    form = fields(submit(client, message="#alpha " + NETWORK_QUESTION))
    page = submit(client, **dict(form, scope="network:" + OTHER), choice="different")
    assert "确认已失效" in page and not reference_links(page)
    assert "星桥" not in page and "十万" not in page


@pytest.mark.parametrize("key", ["confirmations", "independent"])
def test_scope_guard_checks_all_group_sources(local, monkeypatch, key):
    hit = dict(source=dict(library_id=local.other), context="越界原句")
    group = dict(status="insufficient", independent=[hit]) if key == "independent" else dict(left=hit)

    async def ask(*_):
        return dict(
            grounding_status="grounded", answer="越界原句", confirmations=[group, {}], confirmation={}
        )

    monkeypatch.setattr(routes, "ask_libraries_route", ask)
    response = post(local.client, "/page/ask", data=dict(message="@alpha " + QUESTION))
    assert response.status_code == 502 and "越界原句" not in response.text
