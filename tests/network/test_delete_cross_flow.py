"""Cross-flow proof of a knowledge network delete (issue #488).

One candidate network goes through the whole flow on one synthetic state: it shares a
personal library with other networks, holds its own default upload library with a still
pending direct upload, completes an approval, builds its index and answers a query. The
delete then has to leave every original in place, every other network in whatever state it
was (fully approved, holding a pending admission, zero associations, holding a rejection),
and clean only the candidate's own remote index copies. A second scenario blocks the
cleanup while another network keeps querying, rebuilds a network under the same name and
retries the old cleanup: old links, old approvals and an in-flight result of the deleted
network become unusable, the survivor's and the recreated network's remote documents stay
verifiable against their originals. Every claim is checked on three separate layers: the
page is inaccessible, the backend refuses the old id, and the remote deletion is observed
on the LightRAG stand-in. Real isolated PostgreSQL, real ``files`` storage and local
stand-ins only; no model, real LightRAG or production data.
"""

from __future__ import annotations

import hashlib
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient
from test_membership import network_db, uploaded, world  # noqa: F401 - pytest fixtures
from test_rebuild import TEST_KEY, fake_lightrag  # noqa: F401 - pytest fixtures

from lore_library.network.lightrag import LightRAGClient
from lore_library.network.page_runtime import NetworkRuntime
from lore_library.network.query import NetworkQueryService
from lore_library.network.rebuild import NetworkIndexService, indexed_text, strip_index_header
from lore_library.network.service import NetworkError, NetworkService

QUESTION_A = "velunara7 的合成盘点结果是什么？"
QUESTION_B = "brimselk4 的合成盘点结果是什么？"
EXTRA_BODY = "# 批准件\n\nzelthin5 的合成预算是 8 卷。\n"
OWN_BODY = "# 直传件\n\nmyrdin6 的合成航线是 3 条。\n"
HELD_BODY = "# 待批件\n\ntolvane2 的合成台数是 5 台。\n"
REFUSED_BODY = "# 拒绝件\n\nfavrel0 的合成温度是负 2 度。\n"
REJECT_REASON = "联验：该件不进入知识网"


def remote_doc_id(file_source_name):
    """The document id the stand-in derives from one flat ``file_source``."""
    return "doc-" + hashlib.md5(file_source_name.encode()).hexdigest()


def page_client(env):
    """A loopback-host client over the already running app, without rerunning its startup."""
    return TestClient(env.client.app, base_url="http://127.0.0.1")


def page_get(env, path):
    return page_client(env).get(path)


def make_index(database, env, fake, *, poll_timeout=10):
    client = LightRAGClient(
        fake.url, api_key=TEST_KEY, timeout=5, poll_timeout=poll_timeout, poll_interval=0.01
    )
    return NetworkIndexService(database.runtime_dsn, env.client.app.state.libraries, client)


def make_query(database, env, fake):
    client = LightRAGClient(fake.url, api_key=TEST_KEY, timeout=5, poll_timeout=10, poll_interval=0.01)
    return NetworkQueryService(database.runtime_dsn, env.client.app.state.libraries, client)


def library_snapshot(env, library_id):
    library = env.client.app.state.libraries.get(library_id)
    return {
        "revision": library.revision(),
        "sources": {record["source_id"]: dict(record) for record in library.sources()},
    }


def assert_snapshot_untouched(env, library_id, snapshot):
    library = env.client.app.state.libraries.get(library_id)
    assert library.revision() == snapshot["revision"]
    assert {record["source_id"]: dict(record) for record in library.sources()} == snapshot["sources"]


def accepted_of(found):
    return [item for item in found["items"] if item["status"] == "accepted"]


def accepted_chunks_of(found, documents):
    """The (library_id, source_id) of every accepted chunk that traces to one raw source.

    A chunk proven from the hand-written Wiki article carries no raw source id and is left
    out; every raw chunk must cite exactly one document of the querying build itself.
    """
    names = {document["file_source"] for document in documents}
    results = []
    for item in found["items"]:
        if item["section"] == "chunks" and item["status"] == "accepted":
            assert len(item["file_sources"]) == 1 and item["file_sources"][0] in names, item
            provenance = item["provenance"][0]
            if provenance["source_id"] is not None:
                results.append((provenance["library_id"], provenance["source_id"]))
    return results


def foreign_rejected(found, documents):
    """The remote names that rejected chunks cite which the querying build does not hold."""
    names = {document["file_source"] for document in documents}
    return {
        source
        for item in found["items"]
        if item["section"] == "chunks" and item["status"] == "rejected"
        for source in item["file_sources"]
        if source not in names
    }


def provenance_of(found, library_id, source_id):
    """The single accepted provenance naming this library and source, or a failing lookup."""
    matches = [
        item["provenance"][0]
        for item in found["items"]
        if item["section"] == "chunks"
        and item["status"] == "accepted"
        and item["provenance"]
        and item["provenance"][0]["library_id"] == library_id
        and item["provenance"][0]["source_id"] == source_id
    ]
    assert len(matches) == 1, found
    return matches[0]


def build_candidate(env, database, fake, name):
    """The candidate of the card: shared library a, an approved upload, an own default upload
    library with a still pending direct upload, a finished index build and a working query."""
    service = NetworkService(database.runtime_dsn, env.client.app.state.libraries)
    network = service.create_network(name)
    library_a = env.libraries["a"]["id"]
    assert service.select_library(network["id"], library_a)["first"] is True

    extra = uploaded(env.client, library_a, "extra-notes.md", EXTRA_BODY.encode())
    added = service.refresh(network["id"])
    assert [mapping["source_id"] for mapping in added] == [extra["id"]]
    assert all(mapping["status"] == "pending" for mapping in added)
    approved = service.approve(network["id"], library_a, extra["id"], extra["version"])
    assert approved["status"] == "approved"

    default = service.ensure_default_upload_library(network["id"])
    index = make_index(database, env, fake)
    # The direct upload goes through the network page, like a user's upload: it lands in the
    # default upload library and enters the pending list as a direct upload.
    env.client.app.state.network = NetworkRuntime(service, index)
    pages = page_client(env)
    direct = pages.post(
        f"/page/networks/{network['id']}/upload",
        files={"file": ("own-notes.md", OWN_BODY.encode(), "text/markdown")},
        headers={"Sec-Fetch-Site": "same-origin"},
        follow_redirects=False,
    )
    assert direct.status_code == 303, direct.text
    pending = service.list_pending(network["id"])
    assert [row["joined_via"] for row in pending] == ["direct-upload"]
    entry = pending[0]
    assert entry["library_id"] == default["library_id"]
    own = {"id": entry["source_id"], "sha256": entry["content_sha256"], "path": entry["path"]}

    assert index.rebuild(network["id"])["status"] == "succeeded"
    return service, network, index, default, own, extra


# -- acceptance 1: the delete of one candidate spares originals and every survivor state ---


def test_delete_candidate_spares_originals_and_every_state_of_the_survivors(
    world,  # noqa: F811 - pytest fixtures
    network_db,  # noqa: F811 - pytest fixtures
    fake_lightrag,  # noqa: F811 - pytest fixtures
):
    """After the full flow (associate, upload, approve, index, query) the delete of the
    candidate leaves every original's bytes, digests, library ids and commits untouched,
    keeps the survivor approved, the pending admission pending, the zero-association network
    intact and the rejection saved, and deletes exactly the candidate's own remote copies."""
    assert network_db.migrate()[-1] == "0014_network_index_naming_version"
    library_a = world.libraries["a"]["id"]
    library_b = world.libraries["b"]["id"]
    notes_a = world.sources["a"]["shared-notes.md"]
    notes_b = world.sources["b"]["shared-notes.md"]

    service, doomed, index, default, own, extra = build_candidate(
        world, network_db, fake_lightrag, "candidate-a"
    )
    doomed_id = doomed["id"]

    # Survivors in the four states the card names, all on the shared library.
    approved_net = service.create_network("survivor-approved")
    assert service.select_library(approved_net["id"], library_a)["first"] is True
    assert service.select_library(approved_net["id"], library_b)["first"] is True
    assert index.rebuild(approved_net["id"])["status"] == "succeeded"

    pending_net = service.create_network("survivor-pending")
    assert service.select_library(pending_net["id"], library_a)["first"] is True
    held = uploaded(world.client, library_a, "held-notes.md", HELD_BODY.encode())
    # The upload itself registers the source as pending in every associated network; a
    # repeated read of the library adds nothing.
    assert service.refresh(pending_net["id"]) == []
    pending = service.list_mappings(pending_net["id"], status="pending")
    assert [mapping["source_id"] for mapping in pending] == [held["id"]]
    assert all(mapping["status"] == "pending" for mapping in pending)

    zero_net = service.create_network("survivor-zero")

    rejected_net = service.create_network("survivor-rejected")
    assert service.select_library(rejected_net["id"], library_a)["first"] is True
    refused = uploaded(world.client, library_a, "refused-notes.md", REFUSED_BODY.encode())
    assert {mapping["source_id"] for mapping in service.refresh(rejected_net["id"])} == set()
    saved = service.reject(rejected_net["id"], library_a, refused["id"], refused["version"], REJECT_REASON)
    assert saved["network_id"] == rejected_net["id"]

    # Both networks answer from their own index before the delete.
    query = make_query(network_db, world, fake_lightrag)
    found_doomed = query.materials(doomed_id, QUESTION_A)
    assert found_doomed["status"] == "mapped", found_doomed
    assert accepted_chunks_of(found_doomed, index.status(doomed_id)["documents"]) == [
        (library_a, notes_a["id"])
    ]
    found_b = query.materials(approved_net["id"], QUESTION_B)
    assert found_b["status"] == "mapped", found_b
    assert accepted_chunks_of(found_b, index.status(approved_net["id"])["documents"]) == [
        (library_b, notes_b["id"])
    ]
    # No rejected chunk names a document outside the querying network's own build: nothing
    # of another network is ever used, whatever the shared index returns.
    assert foreign_rejected(found_b, index.status(approved_net["id"])["documents"]) == set()

    doomed_documents = index.status(doomed_id)["documents"]
    # Three raw documents, the Wiki article and its relations document; the pending direct
    # upload is never fed to the index.
    assert len(doomed_documents) == 5
    assert all(document["source_id"] != own["id"] for document in doomed_documents)
    doomed_remotes = {remote_doc_id(document["file_source"]) for document in doomed_documents}
    assert doomed_remotes <= set(fake_lightrag.docs)

    before = {
        library_id: library_snapshot(world, library_id)
        for library_id in (library_a, library_b, default["library_id"])
    }

    result = index.delete_network(doomed_id)
    assert result["network_id"] == doomed_id and result["deleted"] is True
    assert {item["item_key"]: item["status"] for item in result["cleanup"]} == {
        document["item_key"]: "deleted" for document in doomed_documents
    }
    assert index.pending_cleanup(doomed_id) == []

    # Layer 1: the candidate's page is inaccessible.
    gone_page = page_get(world, f"/page/networks/{doomed_id}")
    assert gone_page.status_code == 404 and "network-not-found" in gone_page.text

    # Layer 2, the backend: every service call for the old id refuses.
    with pytest.raises(NetworkError) as backend:
        service.get_network(doomed_id)
    assert backend.value.reason == "network-not-found"
    with pytest.raises(NetworkError) as old_query:
        query.materials(doomed_id, QUESTION_A)
    assert old_query.value.reason == "network-not-found"
    assert [row["id"] for row in service.list_networks() if row["id"] == doomed_id] == []

    # Layer 3, the remote: exactly the candidate's copies are deleted, nothing else.
    assert doomed_remotes <= set(fake_lightrag.deleted)
    assert doomed_remotes.isdisjoint(set(fake_lightrag.docs))
    assert set(fake_lightrag.deleted) == doomed_remotes

    # The originals: bytes, digests, library ids and commits are untouched everywhere.
    for library_id, snapshot in before.items():
        assert_snapshot_untouched(world, library_id, snapshot)
    for _filename, record in world.sources["a"].items():
        body = world.client.app.state.libraries.get(library_a).source(record["id"]).decode("utf-8")
        assert hashlib.sha256(body.encode("utf-8")).hexdigest() == record["sha256"]
    own_body = world.client.app.state.libraries.get(default["library_id"]).source(own["id"]).decode("utf-8")
    assert hashlib.sha256(own_body.encode("utf-8")).hexdigest() == own["sha256"]
    assert "myrdin6" in own_body

    # The approved survivor: mappings, membership and query are all still there.
    assert service.get_network(approved_net["id"])["id"] == approved_net["id"]
    assert [row["library_id"] for row in service.list_libraries(approved_net["id"])] == [
        library_a,
        library_b,
    ]
    mappings = service.list_mappings(approved_net["id"])
    by_source = {mapping["source_id"]: mapping for mapping in mappings}
    # The releases the shared library carried before the delete stay approved; the later
    # pending admission and the rejection belong to their own networks and are untouched.
    for source_id in (notes_a["id"], world.sources["a"]["common-glossary.md"]["id"], extra["id"]):
        assert by_source[source_id]["status"] == "approved"
    assert by_source[notes_a["id"]]["library_id"] == library_a
    assert by_source[notes_a["id"]]["content_sha256"] == notes_a["sha256"]
    assert by_source[notes_b["id"]]["library_id"] == library_b
    assert by_source[extra["id"]]["content_sha256"] == extra["sha256"]
    after_b = query.materials(approved_net["id"], QUESTION_B)
    assert after_b["status"] == "mapped"
    assert accepted_chunks_of(after_b, index.status(approved_net["id"])["documents"]) == [
        (library_b, notes_b["id"])
    ]
    assert foreign_rejected(after_b, index.status(approved_net["id"])["documents"]) == set()

    # The pending survivor: the unapproved admission stays pending, nothing activated.
    assert service.get_network(pending_net["id"])["id"] == pending_net["id"]
    pending = service.list_mappings(pending_net["id"], status="pending")
    assert [mapping["source_id"] for mapping in pending] == [held["id"]]
    assert "tolvane2" not in "\n".join(doc["text"] for doc in fake_lightrag.docs.values())

    # The zero-association survivor: created, empty, untouched.
    assert service.get_network(zero_net["id"])["id"] == zero_net["id"]
    assert service.list_libraries(zero_net["id"]) == []
    assert service.list_mappings(zero_net["id"]) == []

    # The rejected survivor: the rejection survives with its network and reason, the source
    # stays out of every index, and its original stays in the personal library.
    assert service.get_network(rejected_net["id"])["id"] == rejected_net["id"]
    rejection = service.source_rejection(library_a, refused["id"])
    assert rejection["network_id"] == rejected_net["id"] and rejection["reason"] == REJECT_REASON
    assert (
        next(
            mapping["status"]
            for mapping in service.list_mappings(rejected_net["id"])
            if mapping["source_id"] == refused["id"]
        )
        == "rejected"
    )
    assert "favrel0" not in "\n".join(doc["text"] for doc in fake_lightrag.docs.values())
    refused_body = world.client.app.state.libraries.get(library_a).source(refused["id"]).decode("utf-8")
    assert "favrel0" in refused_body

    # The default upload library is an ordinary personal library again: the original stays,
    # the pending admission is not carried over as an approval and nothing was auto-indexed.
    assert world.client.get(f"/v1/libraries/{default['library_id']}").status_code == 200
    heir = service.create_network("heir-of-upload")
    joined = service.select_library(heir["id"], default["library_id"])
    heir_mapping = next(mapping for mapping in joined["added"] if mapping["source_id"] == own["id"])
    # The pending direct upload was released to the personal library by the delete itself,
    # so a later network receives it as already approved (待审件在个人库自动生效).
    assert heir_mapping["status"] == "approved"
    assert "myrdin6" not in "\n".join(doc["text"] for doc in fake_lightrag.docs.values())
    with pytest.raises(NetworkError) as still_gone:
        service.get_network(doomed_id)
    assert still_gone.value.reason == "network-not-found"


# -- acceptance 2: blocked cleanup, same-name rebuild, retry -------------------------------


def test_blocked_cleanup_survives_a_same_named_rebuild_and_the_retry_keeps_only_live_copies(
    world,  # noqa: F811 - pytest fixtures
    network_db,  # noqa: F811 - pytest fixtures
    fake_lightrag,  # noqa: F811 - pytest fixtures
):
    """The delete commits while the remote refuses every deletion: the pending list records
    the copies, a survivor keeps answering queries, a network rebuilt under the same name
    serves verified material under new names, and the retried cleanup deletes only the old
    candidate's copies. The old id refuses everywhere, an in-flight result of the old
    network is unusable, and old remote links verify as unknown documents."""
    assert network_db.migrate()[-1] == "0014_network_index_naming_version"
    library_a = world.libraries["a"]["id"]
    library_b = world.libraries["b"]["id"]
    notes_a = world.sources["a"]["shared-notes.md"]
    notes_b = world.sources["b"]["shared-notes.md"]

    service = NetworkService(network_db.runtime_dsn, world.client.app.state.libraries)
    doomed = service.create_network("blocked-net")
    assert service.select_library(doomed["id"], library_a)["first"] is True
    keeper = service.create_network("blocked-keeper")
    assert service.select_library(keeper["id"], library_a)["first"] is True
    assert service.select_library(keeper["id"], library_b)["first"] is True

    index = make_index(network_db, world, fake_lightrag)
    assert index.rebuild(doomed["id"])["status"] == "succeeded"
    assert index.rebuild(keeper["id"])["status"] == "succeeded"
    keeper_documents = index.status(keeper["id"])["documents"]
    doomed_documents = index.status(doomed["id"])["documents"]
    keeper_a_notes_fs = next(d["file_source"] for d in keeper_documents if d["source_id"] == notes_a["id"])
    doomed_notes_fs = next(d["file_source"] for d in doomed_documents if d["source_id"] == notes_a["id"])
    query = make_query(network_db, world, fake_lightrag)
    assert query.materials(doomed["id"], QUESTION_A)["status"] == "mapped"
    found_before = query.materials(keeper["id"], QUESTION_B)
    assert found_before["status"] == "mapped"
    assert foreign_rejected(found_before, keeper_documents) == set()

    doomed_remotes = {remote_doc_id(d["file_source"]) for d in doomed_documents}
    assert doomed_remotes <= set(fake_lightrag.docs)

    # Commit the database deletion during the doomed network's in-flight query.
    world.client.app.state.network = NetworkRuntime(service, index)
    fake_lightrag.busy_delete_responses = 10_000
    fake_lightrag.on_query = lambda: service.delete_network(doomed["id"])
    with pytest.raises(NetworkError) as inflight:
        query.materials(doomed["id"], QUESTION_A)
    assert inflight.value.reason == "network-not-found"
    fake_lightrag.on_query = None

    # Layer 1: the page is gone. Layer 2: the backend refuses the old id. The in-flight
    # result never reached a model and cannot be completed either.
    gone_page = page_get(world, f"/page/networks/{doomed['id']}")
    assert gone_page.status_code == 404 and "network-not-found" in gone_page.text
    with pytest.raises(NetworkError) as backend:
        service.get_network(doomed["id"])
    assert backend.value.reason == "network-not-found"

    # Let B query while the index service is checking one of A's remote copies.
    cleanup = make_index(network_db, world, fake_lightrag, poll_timeout=0.1)
    fake_lightrag.block_track = index.pending_cleanup(doomed["id"])[-1]["track_id"]
    with ThreadPoolExecutor(max_workers=1) as pool:
        attempt = pool.submit(cleanup.cleanup_deleted_network, doomed["id"])
        try:
            assert fake_lightrag.track_entered.wait(5)
            live = query.materials(keeper["id"], QUESTION_B)
            assert live["status"] == "mapped"
            assert provenance_of(live, library_b, notes_b["id"])["content_sha256"] == notes_b["sha256"]
        finally:
            fake_lightrag.release_track.set()
        failed = attempt.result()["items"]

    assert 0 < fake_lightrag.busy_delete_responses < 10_000
    assert {item["item_key"] for item in failed} == {doc["item_key"] for doc in doomed_documents}
    assert all(item["status"] == "failed" and "busy" in item["error"] for item in failed)
    pending = index.pending_cleanup(doomed["id"])
    assert pending
    assert {row["document_id"] for row in pending} == doomed_remotes
    assert all(row["cleanup_error"] and "busy" in row["cleanup_error"] for row in pending)
    assert fake_lightrag.deleted == []
    assert doomed_remotes <= set(fake_lightrag.docs)

    # B still serves its own source while the failed items await retry.
    during = query.materials(keeper["id"], QUESTION_B)
    assert during["status"] == "mapped"
    assert foreign_rejected(during, keeper_documents) == set()
    assert provenance_of(during, library_b, notes_b["id"])["content_sha256"] == notes_b["sha256"]

    # A network rebuilt under the same name is a new network: new id, new index names.
    again = service.create_network("blocked-net")
    assert again["id"] != doomed["id"]
    assert service.select_library(again["id"], library_a)["first"] is True
    assert index.rebuild(again["id"])["status"] == "succeeded"

    # The recreated network serves verified material; the old candidate's still-uncleaned
    # remote copies surface as unknown documents and are rejected, never used.
    again_documents = index.status(again["id"])["documents"]
    found_new = query.materials(again["id"], QUESTION_A)
    assert found_new["status"] == "mapped", found_new
    assert accepted_chunks_of(found_new, again_documents) == [(library_a, notes_a["id"])]
    # The old candidate's still-uncleaned copy surfaces as an unknown document and is
    # rejected; the keeper's own copy of the shared notes is likewise never used.
    foreign_new = foreign_rejected(found_new, again_documents)
    assert {doomed_notes_fs, keeper_a_notes_fs} <= foreign_new
    assert foreign_new <= {doc["file_source"] for doc in fake_lightrag.docs.values()}

    # The old id is unusable everywhere, and a stale delete cannot touch the recreation.
    with pytest.raises(NetworkError) as old_mappings:
        service.list_mappings(doomed["id"])
    assert old_mappings.value.reason == "network-not-found"
    with pytest.raises(NetworkError) as old_locate:
        service.locate(doomed["id"], library_a, path=notes_a["path"])
    assert old_locate.value.reason == "network-not-found"
    with pytest.raises(NetworkError) as stale_delete:
        index.delete_network(doomed["id"])
    assert stale_delete.value.reason == "network-not-found"

    # The retry deletes exactly the old candidate's copies, nothing of the live networks.
    fake_lightrag.busy_delete_responses = 0
    retry = index.cleanup_deleted_network(doomed["id"])
    assert [item["status"] for item in retry["items"]] == ["deleted"] * len(pending)
    assert {item["item_key"] for item in retry["items"]} == {row["item_key"] for row in pending}
    assert index.pending_cleanup(doomed["id"]) == []
    assert set(fake_lightrag.deleted) == doomed_remotes
    assert doomed_remotes.isdisjoint(set(fake_lightrag.docs))

    # Every remaining remote document belongs to a live network and matches its original
    # byte for byte under the index header; the header itself is never part of the material.
    for network_id in (keeper["id"], again["id"]):
        documents = index.status(network_id)["documents"]
        assert documents
        for document in documents:
            remote = fake_lightrag.docs[remote_doc_id(document["file_source"])]
            assert remote["file_source"] == document["file_source"]
            if document["kind"] != "raw":
                # The Wiki article and its relations document are compiled kinds; the raw
                # originals below carry the byte comparison.
                continue
            body = (
                world.client.app.state.libraries.get(document["library_id"])
                .source(document["source_id"])
                .decode("utf-8")
            )
            assert hashlib.sha256(body.encode("utf-8")).hexdigest() == document["content_sha256"]
            assert remote["text"] == indexed_text(body, document["file_source"])
            assert strip_index_header(remote["text"], document["file_source"]) == body

    # With the old copies gone, only live networks' copies remain and are accepted; the old
    # candidate's name is no longer returned by the shared index at all.
    final = query.materials(again["id"], QUESTION_A)
    assert final["status"] == "mapped"
    assert accepted_chunks_of(final, again_documents) == [(library_a, notes_a["id"])]
    # The old candidate's names are gone from the shared index entirely; only the keeper's
    # own live copies (raw and compiled) are still returned and all of them are refused in
    # this network's build.
    assert foreign_rejected(final, again_documents) <= {keeper_a_notes_fs} | {
        d["file_source"] for d in keeper_documents if d["kind"] != "raw"
    }
    assert doomed_notes_fs not in foreign_rejected(final, again_documents)
    assert all(doomed_notes_fs not in item["file_sources"] for item in final["items"])
    assert "12 箱" in next(
        item["text"]
        for item in final["items"]
        if item["section"] == "chunks" and item["status"] == "accepted"
    )
    survivor = query.materials(keeper["id"], QUESTION_B)
    assert survivor["status"] == "mapped"
    assert foreign_rejected(survivor, keeper_documents) == set()
