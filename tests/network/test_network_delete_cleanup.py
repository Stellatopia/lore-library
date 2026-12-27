"""Targeted remote cleanup of a deleted network's pending index copies (issue #486).

After ``delete_network`` recorded every still undeleted index copy in ``network_index_cleanup``
(issue #485), the cleanup run deletes those copies from LightRAG one by one: only copies whose
recorded identity survives the remote verification are deleted, outcomes are recorded per item
(deleted rows leave the pending list, failures keep their reason in ``cleanup_error``), and a
rerun processes only what is still pending. Shared libraries of surviving networks and a
same-named recreated network are never touched. Real isolated PostgreSQL, real ``files``
storage and the local LightRAG HTTP stand-in only.
"""

from __future__ import annotations

import hashlib
import json
from uuid import uuid4

import pytest
from test_membership import network_db, world  # noqa: F401, F811 - pytest fixtures
from test_rebuild import TEST_KEY, fake_lightrag  # noqa: F401 - pytest fixtures

from lore_library.network.lightrag import LightRAGClient
from lore_library.network.rebuild import NetworkIndexService, file_source, index_header
from lore_library.network.service import NetworkError, NetworkService

SHA = "0" * 64
BODY = "被删网络的合成索引正文，内容足够长，截断后仍保留合成首行。" * 3


def make_index(database, storage, fake, *, poll_timeout=5):
    client = LightRAGClient(
        fake.url,
        api_key=TEST_KEY,
        timeout=5,
        poll_timeout=poll_timeout,
        poll_interval=0.01,
    )
    return NetworkIndexService(database.runtime_dsn, storage.client.app.state.libraries, client)


def seed_remote_copy(fake, file_source):
    """Put one named index document with the synthetic header into the LightRAG stand-in."""
    track_id = "t-" + hashlib.md5(file_source.encode()).hexdigest()[:10]
    doc_id = "doc-" + hashlib.md5(file_source.encode()).hexdigest()
    fake.docs[doc_id] = {
        "id": doc_id,
        "file_source": file_source,
        "text": index_header(file_source) + BODY,
        "track_id": track_id,
        "polls": 99,
        "processed": True,
    }
    fake.tracks[track_id] = doc_id
    return track_id, doc_id


def seed_document(
    conn,
    build_id,
    network_id,
    generation,
    item_key,
    *,
    file_source,
    track=None,
    doc=None,
    attempt=None,
    naming_version=None,
):
    """One undeleted recorded index copy of ``network_id`` in one existing build."""
    conn.execute(
        "INSERT INTO public.network_index_document (build_id, network_id, generation, item_key, "
        "kind, library_id, source_id, path, content_sha256, file_source, track_id, document_id, "
        "status, incremental_attempt, naming_version) VALUES (%s, %s, %s, %s, 'raw', "
        "'seed-library', %s, 'notes/seed.md', %s, %s, %s, %s, 'processed', %s::jsonb, %s)",
        (
            build_id,
            network_id,
            generation,
            item_key,
            f"src-{item_key}",
            SHA,
            file_source,
            track,
            doc,
            None if attempt is None else json.dumps(attempt),
            naming_version,
        ),
    )


def cleanup_rows(database, network_id):
    with database.admin_connect() as conn:
        return conn.execute(
            "SELECT item_key, cleanup_error FROM public.network_index_cleanup "
            "WHERE network_id = %s::uuid ORDER BY item_key",
            (network_id,),
        ).fetchall()


def test_cleanup_deletes_only_proven_copies_and_keeps_everything_else(world, network_db, fake_lightrag):  # noqa: F811
    """One provable copy is deleted remotely and leaves the pending list; a copy with no
    recorded remote identity is refused without any delete request and keeps its failure
    reason. The surviving network sharing the library keeps its own copy, and a network
    recreated under the same name is unaffected."""
    assert network_db.migrate()[-1] == "0014_network_index_naming_version"
    service = NetworkService(network_db.runtime_dsn, world.client.app.state.libraries)
    doomed = service.create_network("cleanup-run-net")
    kept = service.create_network("cleanup-kept-net")
    library_id = world.libraries["a"]["id"]
    service.select_library(doomed["id"], library_id)
    service.select_library(kept["id"], library_id)

    deletable = file_source(doomed["id"], "raw:deletable", 1)
    unknown = file_source(doomed["id"], "raw:unknown", 1)
    kept_source = file_source(kept["id"], "raw:kept-copy", 1)
    track, doc_id = seed_remote_copy(fake_lightrag, deletable)
    seed_remote_copy(fake_lightrag, unknown)
    kept_track, kept_doc = seed_remote_copy(fake_lightrag, kept_source)
    build = uuid4()
    with network_db.admin_connect() as conn:
        conn.execute(
            "INSERT INTO public.network_index_build (id, network_id, generation, status, finished_at) "
            "VALUES (%s, %s, 1, 'succeeded', now())",
            (build, doomed["id"]),
        )
        seed_document(
            conn, build, doomed["id"], 1, "raw:deletable", file_source=deletable, track=track, doc=doc_id
        )
        seed_document(conn, build, doomed["id"], 1, "raw:unknown", file_source=unknown, attempt={})
        # The kept network's own copy of the shared library, recorded on its own build.
        kept_build = uuid4()
        conn.execute(
            "INSERT INTO public.network_index_build (id, network_id, generation, status, finished_at) "
            "VALUES (%s, %s, 1, 'succeeded', now())",
            (kept_build, kept["id"]),
        )
        seed_document(
            conn,
            kept_build,
            kept["id"],
            1,
            "raw:kept",
            file_source=kept_source,
            track=kept_track,
            doc=kept_doc,
        )

    # A live network refuses the cleanup run: the pending list belongs to a deleted network.
    index = make_index(network_db, world, fake_lightrag)
    with pytest.raises(NetworkError) as live:
        index.cleanup_deleted_network(doomed["id"])
    assert live.value.reason == "network-not-deleted"

    assert service.delete_network(doomed["id"]) == {"network_id": doomed["id"], "deleted": True}
    with pytest.raises(Exception) as gone:
        service.get_network(doomed["id"])
    assert gone.value.reason == "network-not-found"

    result = index.cleanup_deleted_network(doomed["id"])
    assert result["network_id"] == doomed["id"]
    by_key = {item["item_key"]: item for item in result["items"]}
    assert set(by_key) == {"raw:deletable", "raw:unknown"}
    deleted = by_key["raw:deletable"]
    assert deleted["status"] == "deleted"
    assert isinstance(deleted["elapsed_ms"], int)
    assert deleted["error"] is None
    # The unidentifiable copy is refused: no delete request may be sent for it.
    assert by_key["raw:unknown"]["status"] == "failed"
    assert "cannot be proven" in by_key["raw:unknown"]["error"]
    assert by_key["raw:unknown"]["elapsed_ms"] >= 0

    # Exactly one remote deletion happened: the provable copy, never the unproven one.
    assert fake_lightrag.deleted == [doc_id]
    assert unknown in {row["file_source"] for row in fake_lightrag.docs.values()}

    # The deleted copy left the pending list; the refused copy keeps its failure reason.
    remaining = dict(cleanup_rows(network_db, doomed["id"]))
    assert set(remaining) == {"raw:unknown"}
    assert "cannot be proven" in remaining["raw:unknown"]
    pending = index.pending_cleanup(doomed["id"])
    assert [row["item_key"] for row in pending] == ["raw:unknown"]

    # The surviving network's copy is untouched and still remotely present.
    assert kept_doc in fake_lightrag.docs
    with network_db.admin_connect() as conn:
        assert conn.execute(
            "SELECT count(*) FROM public.network_index_document WHERE network_id = %s::uuid",
            (kept["id"],),
        ).fetchone() == (1,)

    # A network recreated under the same name gets a new id and is unaffected.
    recreated = service.create_network("cleanup-run-net")
    assert recreated["id"] != doomed["id"]
    assert [row["id"] for row in service.list_networks()] == [kept["id"], recreated["id"]]


def test_cleanup_failure_is_recorded_and_the_retry_after_a_restart_succeeds(world, network_db, fake_lightrag):  # noqa: F811
    """A busy remote records the failure instead of claiming success; after the remote
    recovers, a restarted service retries and deletes the one remaining copy."""
    assert network_db.migrate()[-1] == "0014_network_index_naming_version"
    service = NetworkService(network_db.runtime_dsn, world.client.app.state.libraries)
    doomed = service.create_network("cleanup-retry-net")
    library_id = world.libraries["a"]["id"]
    service.select_library(doomed["id"], library_id)

    name = file_source(doomed["id"], "raw:retry", 1)
    track, doc_id = seed_remote_copy(fake_lightrag, name)
    build = uuid4()
    with network_db.admin_connect() as conn:
        conn.execute(
            "INSERT INTO public.network_index_build (id, network_id, generation, status, finished_at) "
            "VALUES (%s, %s, 1, 'succeeded', now())",
            (build, doomed["id"]),
        )
        seed_document(conn, build, doomed["id"], 1, "raw:retry", file_source=name, track=track, doc=doc_id)
    assert service.delete_network(doomed["id"]) == {"network_id": doomed["id"], "deleted": True}

    # The remote keeps answering busy past the client's deadline: a recorded failure.
    fake_lightrag.busy_delete_responses = 10_000
    index = make_index(network_db, world, fake_lightrag, poll_timeout=0.3)
    result = index.cleanup_deleted_network(doomed["id"])
    assert [item["status"] for item in result["items"]] == ["failed"]
    assert "busy" in result["items"][0]["error"]
    assert fake_lightrag.deleted == []
    remaining = dict(cleanup_rows(network_db, doomed["id"]))
    assert set(remaining) == {"raw:retry"}
    assert "busy" in remaining["raw:retry"]
    # The stale failure basis is never read as a completed deletion.
    assert all(row["cleanup_error"] for row in index.pending_cleanup(doomed["id"]))

    # After the remote recovers, a restarted service retries the remaining item only.
    fake_lightrag.busy_delete_responses = 0
    world.restart()
    index = make_index(network_db, world, fake_lightrag)
    result = index.cleanup_deleted_network(doomed["id"])
    assert [item["status"] for item in result["items"]] == ["deleted"]
    assert fake_lightrag.deleted == [doc_id]
    assert cleanup_rows(network_db, doomed["id"]) == []
    assert index.pending_cleanup(doomed["id"]) == []
    # A further rerun has nothing left to process and sends no delete request.
    again = index.cleanup_deleted_network(doomed["id"])
    assert again["items"] == []
    assert fake_lightrag.deleted == [doc_id]


def test_a_copy_a_live_network_still_records_is_refused_without_a_delete(world, network_db, fake_lightrag):  # noqa: F811
    """When a surviving network's recorded index document claims the same remote identity,
    the pending copy is refused: attribution is unclear, so no delete request is sent and
    the surviving network stays searchable."""
    assert network_db.migrate()[-1] == "0014_network_index_naming_version"
    service = NetworkService(network_db.runtime_dsn, world.client.app.state.libraries)
    doomed = service.create_network("cleanup-claimed-net")
    kept = service.create_network("cleanup-holder-net")
    library_id = world.libraries["a"]["id"]
    service.select_library(doomed["id"], library_id)
    service.select_library(kept["id"], library_id)

    name = file_source(doomed["id"], "raw:claimed", 1)
    track, doc_id = seed_remote_copy(fake_lightrag, name)
    build = uuid4()
    with network_db.admin_connect() as conn:
        conn.execute(
            "INSERT INTO public.network_index_build (id, network_id, generation, status, finished_at) "
            "VALUES (%s, %s, 1, 'succeeded', now())",
            (build, doomed["id"]),
        )
        seed_document(conn, build, doomed["id"], 1, "raw:claimed", file_source=name, track=track, doc=doc_id)
        kept_build = uuid4()
        conn.execute(
            "INSERT INTO public.network_index_build (id, network_id, generation, status, finished_at) "
            "VALUES (%s, %s, 1, 'succeeded', now())",
            (kept_build, kept["id"]),
        )
        # The live network's record claims the same remote track and document identity
        # under its own recorded filename (the filename itself is unique per network).
        seed_document(
            conn,
            kept_build,
            kept["id"],
            1,
            "raw:holder",
            file_source=file_source(kept["id"], "raw:holder", 1),
            track=track,
            doc=doc_id,
        )
    assert service.delete_network(doomed["id"]) == {"network_id": doomed["id"], "deleted": True}

    index = make_index(network_db, world, fake_lightrag)
    result = index.cleanup_deleted_network(doomed["id"])
    assert [item["status"] for item in result["items"]] == ["failed"]
    assert fake_lightrag.deleted == []
    assert doc_id in fake_lightrag.docs
    # The copy stays pending with its reason; the live network's record is untouched.
    remaining = dict(cleanup_rows(network_db, doomed["id"]))
    assert set(remaining) == {"raw:claimed"}
    assert remaining["raw:claimed"]
    with network_db.admin_connect() as conn:
        assert conn.execute(
            "SELECT count(*) FROM public.network_index_document WHERE network_id = %s::uuid",
            (kept["id"],),
        ).fetchone() == (1,)


# -- rework: binding, acknowledged deletions and the post-commit entry --------------------


def count_remote_deletes(fake):
    """Count DELETE requests the stand-in receives, without changing its answers."""
    counter = {"deletes": 0}
    original = fake.handle

    def counting(request, method):
        if method == "DELETE" and request.path.split("?")[0] == "/documents/delete_document":
            counter["deletes"] += 1
        return original(request, method)

    fake.handle = counting
    return counter


def seed_network_and_copy(database, storage, fake, *, item_key="raw:seed", generation=1):
    """One network whose build holds one undeleted recorded copy of its own item."""
    service = NetworkService(database.runtime_dsn, storage.client.app.state.libraries)
    doomed = service.create_network(f"cleanup-{uuid4().hex[:8]}")
    service.select_library(doomed["id"], storage.libraries["a"]["id"])
    name = file_source(doomed["id"], item_key, generation)
    track, doc_id = seed_remote_copy(fake, name)
    build = uuid4()
    with database.admin_connect() as conn:
        conn.execute(
            "INSERT INTO public.network_index_build (id, network_id, generation, status, finished_at) "
            "VALUES (%s, %s, %s, 'succeeded', now())",
            (build, doomed["id"], generation),
        )
        seed_document(
            conn,
            build,
            doomed["id"],
            generation,
            item_key,
            file_source=name,
            track=track,
            doc=doc_id,
        )
    return service, doomed, track, doc_id


def test_incremental_named_copies_delete_but_same_generation_foreign_names_are_refused(
    world,  # noqa: F811 - pytest fixtures
    network_db,  # noqa: F811 - pytest fixtures
    fake_lightrag,  # noqa: F811 - pytest fixtures
):
    """A copy whose flat name is the exact incremental derivation of this network's own
    item key, version basis and content digest still gets its delete request. A name that
    differs only in the network UUID — same generation, same key, same digest, remote
    identity fully matching, no live conflict — is refused: it is not this item's."""
    assert network_db.migrate()[-1] == "0014_network_index_naming_version"
    service = NetworkService(network_db.runtime_dsn, world.client.app.state.libraries)
    doomed = service.create_network("cleanup-binding-net")
    service.select_library(doomed["id"], world.libraries["a"]["id"])

    shifted = file_source(doomed["id"], f"raw:shifted:7:{SHA}", 1)
    foreign = file_source(uuid4(), f"raw:shifted:7:{SHA}", 1)
    shifted_track, shifted_doc = seed_remote_copy(fake_lightrag, shifted)
    foreign_track, foreign_doc = seed_remote_copy(fake_lightrag, foreign)
    build = uuid4()
    with network_db.admin_connect() as conn:
        conn.execute(
            "INSERT INTO public.network_index_build (id, network_id, generation, status, finished_at) "
            "VALUES (%s, %s, 1, 'succeeded', now())",
            (build, doomed["id"]),
        )
        seed_document(
            conn,
            build,
            doomed["id"],
            1,
            "raw:shifted",
            file_source=shifted,
            track=shifted_track,
            doc=shifted_doc,
            naming_version=7,
        )
        seed_document(
            conn,
            build,
            doomed["id"],
            1,
            "raw:foreign",
            file_source=foreign,
            track=foreign_track,
            doc=foreign_doc,
            naming_version=7,
        )
    assert service.delete_network(doomed["id"]) == {"network_id": doomed["id"], "deleted": True}

    index = make_index(network_db, world, fake_lightrag)
    counter = count_remote_deletes(fake_lightrag)
    result = index.cleanup_deleted_network(doomed["id"])
    by_key = {item["item_key"]: item for item in result["items"]}
    # The exactly derived copy of this item is proven and deleted.
    assert by_key["raw:shifted"]["status"] == "deleted"
    assert counter["deletes"] == 1
    assert fake_lightrag.deleted == [shifted_doc]
    # Only the network UUID differs: still refused, zero requests, still remote.
    assert by_key["raw:foreign"]["status"] == "failed"
    assert "not derived" in by_key["raw:foreign"]["error"]
    assert foreign_doc in fake_lightrag.docs
    remaining = dict(cleanup_rows(network_db, doomed["id"]))
    assert set(remaining) == {"raw:foreign"}
    assert counter["deletes"] == 1


def test_an_acknowledged_deletion_is_remembered_and_the_retry_finalizes_without_repeating(
    world,  # noqa: F811 - pytest fixtures
    network_db,  # noqa: F811 - pytest fixtures
    fake_lightrag,  # noqa: F811 - pytest fixtures
):
    """A delete that LightRAG acknowledged and then kept listing past the deadline is a
    recorded failure, and the acknowledgement is persisted on the pending row itself. A
    restarted retry verifies the remote is clean and finalizes the row without issuing a
    second delete request."""
    assert network_db.migrate()[-1] == "0014_network_index_naming_version"
    service, doomed, track, doc_id = seed_network_and_copy(network_db, world, fake_lightrag)
    assert service.delete_network(doomed["id"]) == {"network_id": doomed["id"], "deleted": True}

    # The remote acknowledges the deletion but keeps listing the document: the poll times out.
    sticky = {"on": True}
    original_delete = fake_lightrag._delete
    doc_row = dict(fake_lightrag.docs[doc_id])

    def sticky_delete(request):
        original_delete(request)
        if sticky["on"]:
            with fake_lightrag.lock:
                fake_lightrag.docs[doc_id] = dict(doc_row, polls=99, processed=True)
                fake_lightrag.tracks[track] = doc_id

    fake_lightrag._delete = sticky_delete
    counter = count_remote_deletes(fake_lightrag)
    index = make_index(network_db, world, fake_lightrag, poll_timeout=0.4)
    result = index.cleanup_deleted_network(doomed["id"])
    assert [item["status"] for item in result["items"]] == ["failed"]
    assert "timed out" in result["items"][0]["error"]
    assert counter["deletes"] == 1
    assert fake_lightrag.deleted == [doc_id]

    # The acknowledgement is durable on the pending row, not only in the vanished document.
    with network_db.admin_connect() as conn:
        attempt = conn.execute(
            "SELECT incremental_attempt FROM public.network_index_cleanup WHERE network_id = %s::uuid",
            (doomed["id"],),
        ).fetchone()[0]
    assert attempt == {"receipt": track, "deleting": track}

    # The restarted retry finds the remote clean and finalizes without repeating the delete.
    sticky["on"] = False
    with fake_lightrag.lock:
        fake_lightrag.docs.pop(doc_id)
        fake_lightrag.tracks.pop(track, None)
    world.restart()
    index = make_index(network_db, world, fake_lightrag)
    result = index.cleanup_deleted_network(doomed["id"])
    assert [item["status"] for item in result["items"]] == ["deleted"]
    assert counter["deletes"] == 1
    assert cleanup_rows(network_db, doomed["id"]) == []
    assert index.pending_cleanup(doomed["id"]) == []


def test_delete_network_runs_the_cleanup_once_after_the_commit(world, network_db, fake_lightrag):  # noqa: F811
    """The service entry deletes the network and then runs its recorded cleanup once. A
    refused delete is rolled back and issues no remote request at all; a failed cleanup
    never revives the deleted network, and its items stay listed for the retry."""
    assert network_db.migrate()[-1] == "0014_network_index_naming_version"
    service = NetworkService(network_db.runtime_dsn, world.client.app.state.libraries)
    doomed = service.create_network("cleanup-entry-net")
    library_id = world.libraries["a"]["id"]
    service.select_library(doomed["id"], library_id)

    clean = file_source(doomed["id"], "raw:entry-clean", 1)
    busy = file_source(doomed["id"], "raw:entry-busy", 1)
    clean_track, clean_doc = seed_remote_copy(fake_lightrag, clean)
    busy_track, busy_doc = seed_remote_copy(fake_lightrag, busy)
    build = uuid4()
    with network_db.admin_connect() as conn:
        conn.execute(
            "INSERT INTO public.network_index_build (id, network_id, generation, status) "
            "VALUES (%s, %s, 1, 'running')",
            (build, doomed["id"]),
        )
        seed_document(
            conn,
            build,
            doomed["id"],
            1,
            "raw:entry-clean",
            file_source=clean,
            track=clean_track,
            doc=clean_doc,
        )
        seed_document(
            conn,
            build,
            doomed["id"],
            1,
            "raw:entry-busy",
            file_source=busy,
            track=busy_track,
            doc=busy_doc,
        )

    counter = count_remote_deletes(fake_lightrag)
    index = make_index(network_db, world, fake_lightrag, poll_timeout=0.3)
    # A still running build refuses the delete: rolled back, no remote request, no record.
    with pytest.raises(NetworkError) as running:
        index.delete_network(doomed["id"])
    assert running.value.reason == "build-in-progress"
    assert counter["deletes"] == 0
    assert cleanup_rows(network_db, doomed["id"]) == []
    assert service.get_network(doomed["id"])["id"] == doomed["id"]

    # The committed delete runs the cleanup once: the provable copy is deleted remotely,
    # the busy one fails into its pending row, and the network stays deleted either way.
    busy_state = {"on": True}
    counted_handle = fake_lightrag.handle
    original_body = fake_lightrag._body

    def caching_body(request):
        # The busy gate reads the body before the handler does; cache it per request.
        cached = getattr(request, "_cached_payload", None)
        if cached is None:
            cached = original_body(request)
            request._cached_payload = cached
        return cached

    fake_lightrag._body = caching_body

    def busy_only(request, method):
        if (
            busy_state["on"]
            and method == "DELETE"
            and request.path.split("?")[0] == "/documents/delete_document"
        ):
            if fake_lightrag._body(request).get("doc_ids") == [busy_doc]:
                fake_lightrag._send(request, 200, {"status": "busy", "message": "busy", "doc_id": busy_doc})
                return
        return counted_handle(request, method)

    fake_lightrag.handle = busy_only
    with network_db.admin_connect() as conn:
        conn.execute(
            "UPDATE public.network_index_build SET status = 'succeeded', finished_at = now() WHERE id = %s",
            (build,),
        )
    result = index.delete_network(doomed["id"])
    assert result["network_id"] == doomed["id"] and result["deleted"] is True
    assert {item["item_key"]: item["status"] for item in result["cleanup"]} == {
        "raw:entry-clean": "deleted",
        "raw:entry-busy": "failed",
    }
    assert fake_lightrag.deleted == [clean_doc]
    with pytest.raises(NetworkError) as gone:
        service.get_network(doomed["id"])
    assert gone.value.reason == "network-not-found"
    remaining = dict(cleanup_rows(network_db, doomed["id"]))
    assert set(remaining) == {"raw:entry-busy"}
    assert "busy" in remaining["raw:entry-busy"]

    # The retry finishes the remaining item; the deleted network itself is never revived.
    busy_state["on"] = False
    retry = index.cleanup_deleted_network(doomed["id"])
    assert [item["status"] for item in retry["items"]] == ["deleted"]
    assert cleanup_rows(network_db, doomed["id"]) == []
    with pytest.raises(NetworkError) as still_gone:
        service.get_network(doomed["id"])
    assert still_gone.value.reason == "network-not-found"


def test_a_genuine_incremental_copy_is_deleted_and_its_version_basis_is_preserved(
    world,  # noqa: F811 - pytest fixtures
    network_db,  # noqa: F811 - pytest fixtures
    fake_lightrag,  # noqa: F811 - pytest fixtures
):
    """A raw copy created by the real incremental flow is named from the approved version
    basis; that version is recorded with the copy, the deleting transaction keeps it on
    the pending row, and the cleanup recomputes the name exactly and deletes it."""
    assert network_db.migrate()[-1] == "0014_network_index_naming_version"
    service = NetworkService(network_db.runtime_dsn, world.client.app.state.libraries)
    doomed = service.create_network("cleanup-genuine-net")
    library_id = world.libraries["a"]["id"]
    service.select_library(doomed["id"], library_id)
    source = world.sources["a"]["shared-notes.md"]
    mapping = next(
        m
        for m in service.list_mappings(doomed["id"], library_id=library_id, status="approved")
        if m["source_id"] == source["id"]
    )

    index = make_index(network_db, world, fake_lightrag)
    published = index.index_source(doomed["id"], library_id, source["id"], mapping)
    assert published["status"] == "processed"
    name = published["file_source"]
    assert name == file_source(
        doomed["id"],
        f"raw:{library_id}:{source['id']}:{mapping['version']}:{mapping['content_sha256']}",
        published["generation"],
    )
    with network_db.admin_connect() as conn:
        recorded = conn.execute(
            "SELECT naming_version FROM public.network_index_document WHERE network_id = %s::uuid",
            (doomed["id"],),
        ).fetchone()
    assert recorded[0] == mapping["version"]

    assert service.delete_network(doomed["id"]) == {"network_id": doomed["id"], "deleted": True}
    pending = index.pending_cleanup(doomed["id"])
    assert [(row["item_key"], row["naming_version"]) for row in pending] == [
        (published["item_key"], mapping["version"])
    ]

    result = index.cleanup_deleted_network(doomed["id"])
    assert [item["status"] for item in result["items"]] == ["deleted"]
    assert fake_lightrag.deleted == ["doc-" + hashlib.md5(name.encode()).hexdigest()]
    assert cleanup_rows(network_db, doomed["id"]) == []
    assert index.pending_cleanup(doomed["id"]) == []
