"""The incremental Wiki release sync into each knowledge network (issue #544).

Real isolated PostgreSQL and a local HTTP stand-in for LightRAG, as in ``test_rebuild``. When
``publish_wiki`` commits a whole batch it then syncs every approving network once, past the
transaction and isolated per network: changed articles and the relations document are submitted
once, removed articles are deleted remotely and retired, and an article whose recorded digest
still matches the released text is never resubmitted. A failure is reported on the publish
result and a retry — service call or page action — only retries what failed. The page judges
each item against the released texts, never against an earlier version.
"""

from types import SimpleNamespace

import pytest
from test_admission import created_library
from test_admission import files as files
from test_admission import network_db as network_db
from test_rebuild import TEST_KEY
from test_rebuild import fake_lightrag as fake_lightrag  # noqa: F401

from files.test_wiki_candidates import DATA, PATHS, RAW, article, baseline
from lore_library.network.lightrag import LightRAGClient, LightRAGError
from lore_library.network.page_runtime import NetworkRuntime, network_runtime
from lore_library.network.rebuild import NetworkIndexService
from lore_library.wiki_candidates import WikiCandidates

LOOPBACK = {"Host": "127.0.0.1"}


@pytest.fixture
def world(files, network_db, fake_lightrag):
    network_db.migrate()
    remote = LightRAGClient(fake_lightrag.url, api_key=TEST_KEY, poll_interval=0.01, timeout=10)
    index = NetworkIndexService(network_db.runtime_dsn, files.app.state.libraries, remote)
    service = index.network
    files.app.state.network = NetworkRuntime(service, index)
    key = created_library(files, "personal")["id"]
    library = service.libraries.get(key)
    library.apply({RAW: DATA}, "upload", "Synthetic evidence")
    a, b = (service.create_network(name)["id"] for name in ("alpha", "beta"))
    for network in (a, b):
        service.select_library(network, key)
        assert not service.list_pending(network)
        # The network indexes the pre-release state: raw sources only, no articles yet.
        assert index.rebuild(network)["status"] == "succeeded"
    store = WikiCandidates(files.app.state.runtime_dir, library)
    yield files, index, service, store, fake_lightrag, a, b, key, library
    files.app.state.network = None


def release(world, changes, *, flaky=None):
    """Approve the registered batch unanimously, publish it, and return the publish result.

    ``flaky`` names a network whose submissions lose their responses during this release's
    automatic sync, without touching the other network.
    """
    files, index, service, store, _fake, a, b, key, _library = world
    change = store.register(changes, baseline(store.library))["change_id"]
    for network in (a, b):
        service.approve_wiki(network, key, change, runtime_dir=store.runtime_dir)
    undo = make_flaky(index, flaky) if flaky else None
    try:
        published = service.publish_wiki(key, change, runtime_dir=store.runtime_dir)
    finally:
        if undo:
            undo()
    assert published["commit"] == store.library.git.head()
    return published


def make_flaky(index, network):
    """Every submission of one network reaches the stand-in but its response is lost."""
    original = index.lightrag.insert_text

    def lost(*params):
        original(*params)
        raise LightRAGError("lost insert response")

    def flaky(network_id, library_id):
        if str(network_id) != str(network):
            return NetworkIndexService.sync_wiki_release(index, network_id, library_id)
        index.lightrag.insert_text = lost
        try:
            return NetworkIndexService.sync_wiki_release(index, network_id, library_id)
        finally:
            index.lightrag.insert_text = original

    index.sync_wiki_release = flaky
    return lambda: setattr(index, "sync_wiki_release", NetworkIndexService.sync_wiki_release.__get__(index))


def live_documents(index, network, library_id):
    return [
        doc
        for doc in index.status(network)["documents"]
        if doc["library_id"] == library_id and doc["kind"] != "raw" and not doc["deleted_at"]
    ]


def test_publish_auto_syncs_each_member_network_once(world):
    files, index, service, store, fake, a, b, key, _library = world
    changes = {path: article() for path in PATHS[:3]}
    submitted = len(fake.inserted)
    published = release(world, changes)
    assert len(fake.inserted) - submitted == 8  # three articles and the relations, twice
    for network in (a, b):
        result = published["sync"][network]
        assert [item["state"] for item in result["items"]] == ["synced"] * 4
        live = live_documents(index, network, key)
        assert {doc["path"] for doc in live if doc["kind"] == "wiki"} == set(PATHS[:3])
        assert any(doc["kind"] == "relations" for doc in live)
        assert all(doc["status"] == "processed" for doc in live)
    submitted = len(fake.inserted)
    assert service.publish_wiki(key, published["change_id"], runtime_dir=store.runtime_dir)
    assert len(fake.inserted) == submitted  # the release is not published or synced twice
    for network in (a, b):
        assert all(item["state"] == "unchanged" for item in index.sync_wiki_release(network, key)["items"])
    assert len(fake.inserted) == submitted  # a synced network is never resubmitted


def test_a_failing_network_reports_on_the_publish_and_retries_without_resubmitting(world, monkeypatch):
    files, index, service, store, fake, a, b, key, _library = world
    published = release(world, dict.fromkeys(PATHS, article()), flaky=a)
    assert all(item["state"] == "failed" for item in published["sync"][a]["items"])
    assert all(item["state"] == "synced" for item in published["sync"][b]["items"])
    assert all(doc["status"] == "processed" for doc in live_documents(index, b, key))
    submitted = len(fake.inserted)
    # The retry recognises the already accepted submissions and confirms them; it does not
    # resubmit them and it never touches the other network.
    retried = index.sync_wiki_release(a, key)
    assert sum(item["state"] == "synced" for item in retried["items"]) == 9
    assert len(fake.inserted) == submitted
    assert all(doc["status"] == "processed" for doc in live_documents(index, a, key))


def test_second_release_judges_each_item_by_the_released_texts(world):
    files, index, service, store, fake, a, b, key, _library = world
    kept, dropped, rewritten = PATHS[0], PATHS[1], PATHS[2]
    release(world, {kept: article(), dropped: article(), rewritten: article()})
    loopback = {"Host": "127.0.0.1"}
    # The second release rewrites one article, removes one and leaves one standing; the network
    # alpha fails its automatic sync, beta completes.
    changes = {kept: article(), dropped: None, rewritten: article("Second batch")}
    second = release(world, changes, flaky=a)
    change = second["change_id"]
    page = files.get(f"/page/libraries/{key}/wiki-changes/{change}", headers=loopback)
    assert page.status_code == 200
    assert second["commit"][:12] in page.text
    assert "已移除" in page.text  # the removal is done in both networks
    assert "同步失败：" in page.text  # alpha's rewritten article and relations are not indexed
    assert "未变化 · 已索引" in page.text  # the kept article is indexed in both networks
    beta_sync = index.release_states(b, key, store.preview(change)["items"])["items"]
    assert not [item for item in beta_sync if item["state"] in ("waiting", "failed", "pending")]
    # The page retry belongs to alpha alone: it must not resubmit or touch beta.
    submitted = len(fake.inserted)
    response = files.post(
        f"/page/networks/{a}/wiki-sync",
        data={"library_id": key, "change_id": change},
        headers={"Host": "127.0.0.1", "Sec-Fetch-Site": "same-origin"},
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert len(fake.inserted) == submitted
    assert all(doc["status"] == "processed" for doc in live_documents(index, a, key))
    assert all(doc["status"] == "processed" for doc in live_documents(index, b, key))
    page = files.get(f"/page/libraries/{key}/wiki-changes/{change}", headers=loopback)
    assert "同步失败：" not in page.text and "待移除" not in page.text
    # The kept article is not a batch item at all; the rewritten one and the removal are.
    batch_items = store.preview(change)["items"]
    states = {item["path"]: item["state"] for item in index.release_states(a, key, batch_items)["items"]}
    assert states[dropped] == "removed" and states[rewritten] == "unchanged"
    assert states["lore/relations.jsonl"] == "unchanged"


def test_the_page_presents_the_released_state_of_a_completed_sync(world):
    files, index, service, store, fake, a, b, key, _library = world
    published = release(world, dict.fromkeys(PATHS, article()))
    change = published["change_id"]
    page = files.get(f"/page/libraries/{key}/wiki-changes/{change}", headers=LOOPBACK)
    assert page.status_code == 200
    assert published["commit"][:12] in page.text
    assert "已发布" in page.text and "已索引" in page.text
    assert "待同步" not in page.text and "同步失败：" not in page.text


def test_configured_runtime_binds_one_publishing_service_and_auto_syncs(
    files, network_db, fake_lightrag, monkeypatch
):
    """Through the real ``network_runtime`` assembly (issue #544 rework): the publisher and the
    sync share one bound service, so a release publishes and reaches every member in one call."""
    network_db.migrate()
    monkeypatch.setenv("LORE_LIBRARY_NETWORK_DATABASE_URL", network_db.runtime_dsn)
    monkeypatch.setenv("LORE_LIBRARY_LIGHTRAG_URL", fake_lightrag.url)
    monkeypatch.setenv("LORE_LIBRARY_LIGHTRAG_KEY", TEST_KEY)
    monkeypatch.setenv("LORE_LIBRARY_LIGHTRAG_TIMEOUT_S", "2")
    monkeypatch.setenv("LORE_LIBRARY_LIGHTRAG_POLL_TIMEOUT_S", "5")
    runtime = network_runtime(SimpleNamespace(app=files.app))
    assert runtime.index is not None and runtime.service is runtime.index.network
    key = created_library(files, "personal")["id"]
    library = runtime.service.libraries.get(key)
    library.apply({RAW: DATA}, "upload", "Synthetic evidence")
    a, b = (runtime.service.create_network(name)["id"] for name in ("alpha", "beta"))
    for network in (a, b):
        runtime.service.select_library(network, key)
        assert not runtime.service.list_pending(network)
        assert runtime.index.rebuild(network)["status"] == "succeeded"
    store = WikiCandidates(files.app.state.runtime_dir, library)
    change = store.register({path: article() for path in PATHS[:3]}, baseline(library))["change_id"]
    for network in (a, b):
        runtime.service.approve_wiki(network, key, change, runtime_dir=store.runtime_dir)
    submitted = len(fake_lightrag.inserted)
    published = runtime.service.publish_wiki(key, change, runtime_dir=store.runtime_dir)
    assert len(fake_lightrag.inserted) - submitted == 8  # three articles and the relations, twice
    for network in (a, b):
        assert [item["state"] for item in published["sync"][network]["items"]] == ["synced"] * 4
        assert len(live_documents(runtime.index, network, key)) == 4
    head = library.git.head()
    assert store.preview(change)["published"]["commit"] == head
    again = runtime.service.publish_wiki(key, change, runtime_dir=store.runtime_dir)
    assert again["sync"] is None and len(fake_lightrag.inserted) == submitted + 8
    assert library.git.head() == head  # nothing was published or synced twice
