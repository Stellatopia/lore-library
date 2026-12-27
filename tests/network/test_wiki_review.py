"""Whole-batch decisions from network management pages, with isolated memberships and originals."""

import re
from html import unescape
from unittest.mock import patch

import pytest
from test_admission import files as files
from test_admission import network_db as network_db
from test_rebuild import fake_lightrag as fake_lightrag
from test_wiki_preview import SAME
from test_wiki_preview import world as preview_world  # noqa: F401 - pytest fixture
from test_wiki_sync import make_flaky
from test_wiki_sync import world as indexed_world  # noqa: F401 - pytest fixture

from files.test_wiki_candidates import DATA, PATHS, RAW, article, baseline
from lore_library.library_disk import LibraryError
from lore_library.wiki_candidates import WikiCandidates

HEADERS = {**SAME, "Host": "127.0.0.1"}


def batch_url(network, library, change):
    return f"/page/networks/{network}/libraries/{library}/wiki-changes/{change}"


def form_for(client, network, action, decision):
    page = client.get(f"/page/networks/{network}", headers=HEADERS)
    assert page.status_code == 200, page.text
    forms = re.findall(
        r'<form method="post" action="' + re.escape(action) + r'"[^>]*>(.*?)</form>', page.text, re.S
    )
    fields = [dict(re.findall(r'name="([^"]+)" value="([^"]*)"', form)) for form in forms]
    matches = [values for values in fields if values.get("decision") == decision]
    assert len(matches) == 1
    return {k: unescape(v) for k, v in matches[0].items()}


@pytest.fixture
def proposed(preview_world):  # noqa: F811
    client, service, key, a, b, _, _model = preview_world
    library = service.libraries.get(key)
    library.apply({RAW: DATA, PATHS[0]: article("Old text")}, "compile", "Synthetic originals")
    for member in (a, b):
        service.select_library(member, key)
    store = WikiCandidates(client.app.state.runtime_dir, library)
    change = store.register(dict.fromkeys(PATHS, article("Proposed text")), baseline(library))["change_id"]
    return client, service, store, a, b, key, change


def test_vote_then_rejection_keeps_old_wiki_and_closes_both_forms(proposed):
    client, service, store, a, b, key, change = proposed
    a_url, b_url = (batch_url(member, key, change) for member in (a, b))
    approve = form_for(client, a, a_url, "approve")
    reject = form_for(client, b, b_url, "reject")
    old_head = store.library.git.head()
    page = client.get(a_url)
    assert "变更清单（8 篇）" in page.text and page.text.count('name="decision"') == 2
    assert 'name="decision"' not in client.get(a_url, params={"path": PATHS[0]}).text
    assert 'name="decision"' not in client.get(f"/page/libraries/{key}/wiki-changes/{change}").text
    for data, path, headers, status in (
        (approve, a_url, {"Sec-Fetch-Site": "cross-site"}, 403),
        (dict(approve, path=PATHS[0]), a_url, SAME, 422),
        (approve, a_url + "?path=" + PATHS[0], SAME, 422),
        ({"decision": "approve"}, a_url, SAME, 422),
        (dict(reject, reason="  "), b_url, SAME, 422),
    ):
        assert client.post(path, data=data, headers=headers).status_code == status
    assert service.wiki_vote_progress(key, change, runtime_dir=store.runtime_dir)["approved"] == []
    for _ in range(2):
        result = client.post(a_url, data=approve, headers=SAME, follow_redirects=False)
        assert result.status_code == 303
        seen = client.get(result.headers["location"])
        assert "alpha：已批准" in seen.text and "beta：待批" in seen.text
        assert 'name="decision"' not in seen.text
    refused = client.post(b_url, data=dict(reject, reason="<old> stays"), headers=SAME)
    assert refused.status_code == 200 and "beta：已拒绝：&lt;old&gt; stays" in refused.text
    assert store.library.git.head() == old_head and store.library.read_bytes(PATHS[0]) == article("Old text")
    for url in (a_url, b_url):
        assert 'name="decision"' not in client.get(url).text
    assert client.post(a_url, data=approve, headers=SAME).status_code == 409


def test_stale_batch_or_membership_cannot_decide(proposed):
    client, service, store, a, _b, key, change = proposed
    old = batch_url(a, key, change)
    form = form_for(client, a, old, "approve")
    service.remove_library(a, key)
    assert client.post(old, data=form, headers=SAME).status_code == 409
    service.select_library(a, key)
    assert client.post(old, data=form, headers=SAME).status_code == 409
    fresh = form_for(client, a, old, "approve")
    newer = store.register({PATHS[0]: article("Another proposal")}, baseline(store.library))["change_id"]
    assert newer != change and client.post(old, data=fresh, headers=SAME).status_code == 409
    assert service.wiki_vote_progress(key, newer, runtime_dir=store.runtime_dir)["approved"] == []
    assert store.library.read_bytes(PATHS[0]) == article("Old text")


@pytest.mark.parametrize("edited", [False, True], ids=["recover", "changed-article"])
def test_publication_retry_keeps_votes_and_rechecks_article_version(proposed, edited):
    client, _, store, a, b, key, change = proposed
    a_url, b_url = (batch_url(member, key, change) for member in (a, b))
    first = form_for(client, a, a_url, "approve")
    last = form_for(client, b, b_url, "approve")
    assert client.post(a_url, data=first, headers=SAME).status_code == 200
    head = store.library.git.head()
    with patch.object(store.library, "apply", side_effect=LibraryError("io-failure", "synthetic failure")):
        assert client.post(b_url, data=last, headers=SAME).status_code == 409
    retry = client.get(b_url)
    assert "重试整批发布" in retry.text and "拒绝整批" not in retry.text
    assert set(store.pending(change)["approvals"]) == {a, b} and store.library.git.head() == head
    if edited:
        store.library.apply({PATHS[0]: article("Concurrent edit")}, "compile", "Synthetic edit")
        assert client.post(b_url, data=last, headers=SAME).status_code == 409
        assert store.library.read_bytes(PATHS[0]) == article("Concurrent edit") and store.pending(change)
    else:
        published = client.post(b_url, data=form_for(client, b, b_url, "approve"), headers=SAME)
        assert published.status_code == 200 and "未正式发布" not in published.text
        assert published.text.count("索引未配置") == 2
        assert store.preview(change)["published"]["commit"] == store.library.git.head()
        assert store.library.history()[1]["commit"] == head


def test_last_vote_publishes_once_and_shows_real_per_network_sync(indexed_world):  # noqa: F811
    client, index, _, store, fake, a, b, key, library = indexed_world
    change = store.register(dict.fromkeys(PATHS, article()), baseline(library))["change_id"]
    a_url, b_url = (batch_url(member, key, change) for member in (a, b))
    first = form_for(client, a, a_url, "approve")
    last = form_for(client, b, b_url, "approve")
    head, uploaded = library.git.head(), len(fake.inserted)
    assert client.post(a_url, data=first, headers=HEADERS).status_code == 200
    assert library.git.head() == head and len(fake.inserted) == uploaded
    restore = make_flaky(index, a)
    try:
        done = client.post(b_url, data=last, headers=HEADERS)
    finally:
        restore()
    assert done.status_code == 200, done.text
    commit = store.preview(change)["published"]["commit"]
    assert commit != head and commit == library.git.head() and all(library.read_bytes(p) for p in PATHS)
    assert commit in done.text and "未正式发布" not in done.text
    assert "同步失败" in done.text and "已索引" in done.text
    assert f"/page/networks/{a}/wiki-sync" in done.text and f"/page/networks/{b}/wiki-sync" not in done.text
    assert 'name="decision"' not in done.text
    sent = len(fake.inserted)
    assert client.post(b_url, data=last, headers=HEADERS).status_code == 200
    assert client.get(b_url, headers=HEADERS).status_code == 200
    assert len(fake.inserted) == sent and library.git.head() == commit
    retried = client.post(
        f"/page/networks/{a}/wiki-sync", data={"library_id": key, "change_id": change}, headers=HEADERS
    )
    assert retried.status_code == 200 and "同步失败" not in retried.text
    assert len(fake.inserted) == sent and library.git.head() == commit
