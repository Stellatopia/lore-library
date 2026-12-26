"""The incremental Wiki release sync into each knowledge network (issue #544).

Real isolated PostgreSQL and a local HTTP stand-in for LightRAG, as in ``test_rebuild``. After
``publish_wiki`` commits a whole batch, ``sync_wiki_release`` brings one network's derived
documents to the released set: changed articles and the relations document are submitted once,
removed articles are deleted remotely and retired, and unchanged articles are never resubmitted.
Failures are per item and a retry only retries what failed.
"""

import pytest
from test_admission import created_library
from test_admission import files as files
from test_admission import network_db as network_db
from test_rebuild import TEST_KEY
from test_rebuild import fake_lightrag as fake_lightrag  # noqa: F401

from files.test_wiki_candidates import DATA, PATHS, RAW, article, baseline
from lore_library.network.lightrag import LightRAGClient, LightRAGError
from lore_library.network.page_runtime import NetworkRuntime
from lore_library.network.rebuild import NetworkIndexService
from lore_library.wiki_candidates import WikiCandidates


@pytest.fixture
def sync(files, network_db, fake_lightrag):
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
    store = WikiCandidates(files.app.state.runtime_dir, library)
    batch = store.register(dict.fromkeys(PATHS, article()), baseline(library))
    assert len(batch["items"]) == 8
    for network in (a, b):
        # The network indexes the pre-release state: raw sources only, no articles yet.
        assert index.rebuild(network)["status"] == "succeeded"
        service.approve_wiki(network, key, batch["change_id"], runtime_dir=store.runtime_dir)
    published = service.publish_wiki(key, batch["change_id"], runtime_dir=store.runtime_dir)
    assert published["commit"] == library.git.head()
    yield files, index, service, store, fake_lightrag, a, b, key, batch
    files.app.state.network = None


def live_documents(index, network, library_id):
    return [
        doc
        for doc in index.status(network)["documents"]
        if doc["library_id"] == library_id and doc["kind"] != "raw" and not doc["deleted_at"]
    ]


def test_sync_feeds_each_network_once_and_a_retry_resubmits_nothing(sync):
    files, index, service, store, fake, a, b, key, batch = sync
    for network in (a, b):
        result = index.sync_wiki_release(network, key)
        assert [item["state"] for item in result["items"]] == ["synced"] * len(result["items"])
        live = live_documents(index, network, key)
        assert {doc["path"] for doc in live if doc["kind"] == "wiki"} == set(PATHS)
        assert any(doc["kind"] == "relations" for doc in live)
        assert all(doc["status"] == "processed" for doc in live)
    submitted = len(fake.inserted)
    for network in (a, b):
        again = index.sync_wiki_release(network, key)
        assert all(item["state"] == "unchanged" for item in again["items"])
    assert len(fake.inserted) == submitted  # a synced network is never resubmitted


def test_sync_is_independent_and_a_failure_keeps_the_other_network_serving(sync, monkeypatch):
    files, index, service, store, fake, a, b, key, batch = sync
    assert index.sync_wiki_release(b, key)["items"]
    assert index.status(b)["state"] == "ready"
    # Every submission reaches the stand-in but its response is lost: the items stay pending.
    original = index.lightrag.insert_text

    def lost(*params):
        original(*params)
        raise LightRAGError("lost insert response")

    monkeypatch.setattr(index.lightrag, "insert_text", lost)
    result = index.sync_wiki_release(a, key)
    failed = [item for item in result["items"] if item["state"] == "failed"]
    assert len(failed) == 9 and all(item["error"] for item in failed)
    submitted = len(fake.inserted)
    monkeypatch.undo()
    # The other network is untouched and still queryable while the failed one retries.
    again = index.sync_wiki_release(b, key)
    assert all(item["state"] == "unchanged" for item in again["items"])
    # The retry recognises the already accepted submissions and confirms them, it does not
    # resubmit them; a done item of the first pass is left alone as well.
    retried = index.sync_wiki_release(a, key)
    assert sum(item["state"] == "synced" for item in retried["items"]) == 9
    assert len(fake.inserted) == submitted
    assert all(doc["status"] == "processed" for doc in live_documents(index, a, key))


def test_next_release_updates_changed_and_withdraws_removed_without_resubmitting(sync):
    files, index, service, store, fake, a, b, key, batch = sync
    for network in (a, b):
        assert index.sync_wiki_release(network, key)["items"]
    before = len(fake.inserted)
    dropped = PATHS[1]
    library = store.library
    changes = dict.fromkeys(PATHS, article("Second batch"))
    changes[dropped] = None
    second = store.register(changes, baseline(library))["change_id"]
    for network in (a, b):
        service.approve_wiki(network, key, second, runtime_dir=store.runtime_dir)
    service.publish_wiki(key, second, runtime_dir=store.runtime_dir)
    for network in (a, b):
        result = index.sync_wiki_release(network, key)
        updated = {item["path"]: item["state"] for item in result["items"]}
        assert len(updated) == 9 and set(updated.values()) == {"synced"}
        assert updated[dropped] == "synced"  # the removal ran through the same flow
        live = live_documents(index, network, key)
        assert dropped not in {doc["path"] for doc in live if doc["kind"] == "wiki"}
        # exactly the derived set moved: seven rewritten articles and the relations document;
        # the removal is a deletion, and the already indexed raw sources are not touched
        assert len(fake.inserted) - before == 8
        before = len(fake.inserted)
    # The old versions were withdrawn, not served beside the new ones.
    for network in (a, b):
        status = index.status(network)
        assert not [
            doc
            for doc in status["documents"]
            if doc["kind"] == "wiki" and doc["path"] == dropped and not doc["deleted_at"]
        ]


def test_pages_present_the_release_per_network_and_retry_failed_items(sync):
    files, index, service, store, fake, a, b, key, batch = sync
    change = batch["change_id"]
    loopback = {"Host": "127.0.0.1"}
    commit = store.preview(change)["published"]["commit"]
    page = files.get(f"/page/libraries/{key}/wiki-changes/{change}", headers=loopback)
    assert page.status_code == 200
    assert commit[:12] in page.text
    assert "待同步" in page.text and "已发布" in page.text
    assert index.sync_wiki_release(a, key)["items"]
    page = files.get(f"/page/libraries/{key}/wiki-changes/{change}", headers=loopback)
    assert "已索引" in page.text and "待同步" in page.text  # alpha indexed, beta still waiting
    response = files.post(
        f"/page/networks/{b}/wiki-sync",
        data={"library_id": key, "change_id": change},
        headers={"Host": "127.0.0.1", "Sec-Fetch-Site": "same-origin"},
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert all(doc["status"] == "processed" for doc in live_documents(index, b, key))
    page = files.get(f"/page/libraries/{key}/wiki-changes/{change}")
    assert "待同步" not in page.text
