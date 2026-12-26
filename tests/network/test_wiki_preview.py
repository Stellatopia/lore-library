"""Management-only previews of immutable Wiki batches, using a synthetic library and isolated votes."""

import re
from hashlib import sha256
from html import unescape
from urllib.parse import parse_qs, urlencode, urlsplit

import pytest
from fastapi.testclient import TestClient
from test_admission import attach_network, created_library, network_db  # noqa: F401

from files.test_wiki_candidates import DATA, PATHS, RAW, article, baseline
from files.test_wiki_generate import ATTENDANCE, SLUG, ScriptedModel, plan_reply, write_reply
from lore_library.app import create_app
from lore_library.config import FILES
from lore_library.network.service import NetworkError
from lore_library.wiki_candidates import WikiCandidates

SAME = {"Sec-Fetch-Site": "same-origin"}


@pytest.fixture
def world(tmp_path, network_db):  # noqa: F811
    network_db.migrate()
    model = ScriptedModel({})
    root = tmp_path / "libraries"
    root.mkdir()
    with TestClient(
        create_app(storage=FILES, library_root=root, runtime_dir=tmp_path / "runtime", model=model),
        base_url="http://127.0.0.1",
    ) as files:
        service = attach_network(files, network_db)
        key = created_library(files, "personal")["id"]
        a, b, outside = [service.create_network(name)["id"] for name in ("alpha", "beta", "outside")]
        yield files, service, key, a, b, outside, model


def test_compile_report_and_pending_page_read_the_same_progress(world):
    files, service, key, a, b, _, model = world
    upload = files.post(
        f"/v1/libraries/{key}/sources",
        params={"filename": "attendance.md"},
        content=ATTENDANCE.encode(),
        headers={"content-type": "application/octet-stream"},
    )
    assert upload.status_code == 201, upload.text
    paths = [upload.json()["path"]]
    for member in (a, b):
        service.select_library(member, key)
    model.replies = {"plan": plan_reply(paths), f"write:{SLUG}": write_reply(paths)}
    compile_url = f"/page/libraries/{key}/compile"
    report = files.post(compile_url, data={"scope": "all"}, headers=SAME)
    assert report.status_code == 200, report.text
    store = WikiCandidates(files.app.state.runtime_dir, service.libraries.get(key))
    batch = store.pending()
    change = batch["change_id"]
    service.approve_wiki(a, key, change, runtime_dir=store.runtime_dir)
    personal = f"/page/libraries/{key}/wiki-changes/{change}"
    assert personal in report.text
    refreshed = files.post(compile_url, data={"scope": "all"}, headers=SAME)
    for page in (
        refreshed,
        files.get(personal),
        files.get(f"/page/networks/{a}"),
        files.get(f"/page/networks/{b}"),
    ):
        assert page.status_code == 200, page.text
        assert change in page.text and "未正式发布" in page.text
        assert "alpha：已批准" in page.text and "beta：待批" in page.text
        assert all(SLUG not in href for href in re.findall(r'href="([^"]*/view\?[^"]*)"', page.text))
    assert not store.library.articles()


def test_eight_previews_and_current_membership(world):
    files, service, key, a, b, outside, _ = world
    library = service.libraries.get(key)
    library.apply(
        {RAW: DATA, PATHS[0]: article("Old text"), PATHS[1]: article("Retired text")},
        "compile",
        "Synthetic baseline",
    )
    for member in (a, b):
        service.select_library(member, key)
    store = WikiCandidates(files.app.state.runtime_dir, library)
    new = article("New <script>marker()</script>")
    changes = dict.fromkeys(PATHS, new)
    changes[PATHS[1]] = None
    batch = store.register(changes, baseline(library))
    change = batch["change_id"]
    url = f"/page/networks/{a}/libraries/{key}/wiki-changes/{change}"
    page = files.get(f"/page/networks/{a}")
    assert page.text.count('class="wiki-batch"') == 1 and "变更清单（8 篇）" in page.text
    assert sha256(new).hexdigest() in page.text and "建议移除" in page.text and "新增" in page.text
    for path in PATHS:
        assert url + "?" + urlencode({"path": path}) in page.text
    edited = files.get(url, params={"path": PATHS[0]})
    assert edited.status_code == 200 and "Old text" in edited.text and "New &lt;script&gt;" in edited.text
    assert "<script>marker()" not in edited.text and "Jade · orbits · Amber" in edited.text
    assert RAW in edited.text and "Jade orbits Amber." in edited.text
    dropped = files.get(url, params={"path": PATHS[1]}).text
    assert 'name="decision"' not in edited.text and 'name="decision"' not in dropped
    assert store.pending(change) == batch
    assert "Retired text" in dropped and "建议移除这篇文章" in dropped
    assert "marker()" not in files.get(f"/page/libraries/{key}/view", params={"path": PATHS[0]}).text
    assert files.get(f"/page/libraries/{key}/view", params={"path": PATHS[2]}).status_code == 404
    assert files.get(url, params={"path": "../private"}).status_code == 404
    assert files.get(url.replace(a, outside), params={"path": PATHS[0]}).status_code == 404
    assert change not in files.get(f"/page/networks/{outside}").text
    service.reject_wiki(b, key, change, "<img src=x>私密", runtime_dir=store.runtime_dir)
    refused = files.get(url, params={"path": PATHS[0]})
    assert "beta：已拒绝：&lt;img src=x&gt;私密" in refused.text and "<img src=x>" not in refused.text
    service.remove_library(a, key)
    assert files.get(url, params={"path": PATHS[0]}).status_code == 404


def test_saved_batch_link_binds_the_membership_seen_at_review(world):
    files, service, key, a, b, _, _ = world
    library = service.libraries.get(key)
    library.apply({RAW: DATA}, "upload", "Synthetic evidence")
    for member in (a, b):
        service.select_library(member, key)
    store = WikiCandidates(files.app.state.runtime_dir, library)
    change = store.register({PATHS[0]: article()}, baseline(library))["change_id"]
    listing = f"/page/networks/{a}"
    href = re.search(r'href="([^"]*/wiki-changes/[^"]+)"', files.get(listing).text)
    assert href
    old_url = unescape(href[1])
    since = parse_qs(urlsplit(old_url).query)["selected_at"][0]
    assert files.get(old_url).status_code == 200
    assert since == service.list_libraries(a)[0]["selected_at"]
    service.remove_library(a, key)
    assert files.get(old_url).status_code == 404
    new = service.select_library(a, key)["selected_at"]
    assert since != new and files.get(old_url).status_code == 409
    # The same snapshot is what the existing whole-batch decision service accepts.
    with pytest.raises(NetworkError, match="version-changed"):
        service.approve_wiki(a, key, change, runtime_dir=store.runtime_dir, selected_at=since)
    assert service.wiki_vote_progress(key, change, runtime_dir=store.runtime_dir)["approved"] == []
    new_href = re.search(r'href="([^"]*/wiki-changes/[^"]+)"', files.get(listing).text)
    assert new_href
    new_url = unescape(new_href[1])
    assert files.get(new_url).status_code == 200
    selected_at = parse_qs(urlsplit(new_url).query)["selected_at"][0]
    assert service.approve_wiki(a, key, change, runtime_dir=store.runtime_dir, selected_at=selected_at)[
        "waiting"
    ] == [b]
    revised = store.register({PATHS[0]: article("Revised")}, baseline(library))
    assert revised["change_id"] != change and files.get(new_url).status_code == 404
