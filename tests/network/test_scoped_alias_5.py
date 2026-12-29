import re
from dataclasses import asdict
from unittest.mock import Mock

import pytest
from network.test_home import create_library, post, upload
from network.test_home import env as env
from network.test_query_confirmation_2 import LEFT, QUESTION, RIGHT
from network.test_query_confirmation_3 import NET
from network.test_query_confirmation_5 import (
    NETWORK_QUESTION,
    fields,
    submit,
)
from network.test_query_confirmation_5 import (
    case as case,
)
from network.test_query_confirmation_5 import (
    network as network,
)

from lore_library import files_ask
from lore_library.files_decisions import alias_matches
from lore_library.files_mentions import library_mentions
from lore_library.files_search import SearchOutcome
from lore_library.page.alias_actions import PageAliases


@pytest.mark.parametrize("action", ["local", "close", "network", "partial", "denied", "other", "hidden"])
def test_page(env, monkeypatch, action):
    client = env["client"]
    a, first = create_library(client, "alpha", "甲库")
    b, second = create_library(client, "beta", "乙库")
    hits, approved = {}, {}
    names = ("星河院", "远山社")
    for lib, name, text in zip((first, second), names, (LEFT, RIGHT), strict=True):
        upload(client, lib.wiki_id, "note.md", text)
        (hit,) = library_mentions(lib, name)[0]
        approved[lib.wiki_id] = {hit.source}
        excerpt = dict(
            asdict(hit.source),
            title="记录",
            type="notes",
            status="current",
            text=text,
            start_line=1,
            end_line=1,
            page=None,
            file_line_start=1,
        )
        hits[lib.wiki_id] = [dict(layer="raw", source_refs=[excerpt])]
    monkeypatch.setattr(
        files_ask, "search_library", lambda lib, *_: SearchOutcome(hits[lib.wiki_id], {}, True, [])
    )
    store = Mock()
    store.get.return_value = None
    if action in ("network", "partial", "hidden"):
        store.get.side_effect = lambda key, left, right: dict(
            left=dict(mention=left, alias=names[0], meaning=None, admission="a"),
            right=dict(mention=right, alias=names[1], meaning=None, admission="b"),
            decision="same",
            source="user",
            searchable=False,
            alias_revision=0,
        )
        store.act.return_value = dict(searchable=True)
    allowed = {a, NET}
    visible = {key: dict(scope=key, object=names[0], reason="本次确认") for key in allowed}

    def session():
        return PageAliases(
            client.app.state.libraries,
            approved=approved.get,
            authorize=lambda key, pair: key in allowed and pair == names,
            visible=lambda: visible,
            networks={NET: store},
        )

    original = owner = session()
    client.app.state.alias_owner = lambda _: owner
    before = first.git.head(), second.git.head()
    question = "@alpha @beta " + QUESTION
    form = fields(submit(client, message=question))
    if action == "local":
        for owner in (session(), None):
            client.app.state.alias_owner = lambda _, current=owner: current
            assert "确认已失效" in submit(client, **form, choice="same")
        owner = original
        client.app.state.alias_owner = lambda _: owner
    page = submit(client, **form, choice="same")
    assert "本次用户确认" in page
    ref = re.search('name="ref" value="([^"]+)"', page)[1]
    assert ref != form["pair_ref"]
    boxes = re.findall('type="checkbox" name="alias_targets" value="([^"]+)"', page)
    assert boxes == ([a, NET] if action in ("network", "partial", "hidden") else [a])
    assert before == (first.git.head(), second.git.head())
    if action == "close":
        assert "pair_ref" in submit(client, message=question)
        assert before == (first.git.head(), second.git.head())
        return
    if action == "denied":
        allowed.clear()
    if action == "other":
        owner = session()
    keys = boxes if action in ("partial", "hidden") else [NET] if action == "network" else [a]
    if action == "partial":
        store.act.return_value = dict(searchable=False)
    if action == "hidden":
        allowed.remove(NET)
        visible.pop(NET)
    result = post(client, "/page/aliases", dict(ref=ref, alias_targets=keys)).text
    assert second.git.head() == before[1]
    if action in ("other", "denied"):
        assert "目标不可用" in result and names[1] not in result
        assert first.git.head() == before[0]
        return
    assert "已保存" in result
    if action == "network":
        store.act.assert_called_once()
        assert first.git.head() == before[0]
        return
    assert alias_matches(first, names[1])
    if action == "hidden":
        assert NET not in result and names[1] not in result
        store.act.assert_not_called()
        return
    if action == "partial":
        assert "保存失败" in result and f'value="{NET}"' in result
        saved = first.git.head()
        store.act.return_value = dict(searchable=True)
        assert "已保存" in post(client, "/page/aliases", dict(ref=ref, alias_targets=NET)).text
        assert first.git.head() == saved
        return
    path = f"/page/libraries/{a}/entities"
    review = client.get(path).text
    assert names[1] in review
    fields_to_remove = dict(re.findall('type="hidden" name="([^"]+)" value="([^"]+)"', review))
    owner = None
    assert post(client, path, dict(fields_to_remove, action="remove_alias")).status_code == 422
    assert alias_matches(first, names[1])
    del client.app.state.alias_owner
    assert post(client, path, dict(fields_to_remove, action="remove_alias")).status_code == 422
    assert alias_matches(first, names[1])
    owner = original
    client.app.state.alias_owner = lambda _: owner
    post(client, path, dict(fields_to_remove, action="remove_alias"))
    assert not alias_matches(first, names[1])
    assert library_mentions(first, names[0])[0]
    assert second.git.head() == before[1]


def test_owner_confirmation(network):
    client, _ = network

    def session():
        return PageAliases({}, approved=lambda _: (), authorize=lambda *_: False, visible=lambda: {})

    original = owner = session()
    client.app.state.alias_owner = lambda _: owner
    message = "#alpha " + NETWORK_QUESTION
    form = fields(submit(client, message=message, effort="medium"))
    for owner in (session(), None):
        client.app.state.alias_owner = lambda _, current=owner: current
        assert "确认已失效" in submit(client, **form, choice="same")
    owner = original
    client.app.state.alias_owner = lambda _: owner
    assert "本次用户确认" in submit(client, **form, choice="same")
