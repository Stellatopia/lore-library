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
from lore_library.network.rebuild import NetworkIndexService, index_header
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
    conn, build_id, network_id, generation, item_key, *, file_source, track=None, doc=None, attempt=None
):
    """One undeleted recorded index copy of ``network_id`` in one existing build."""
    conn.execute(
        "INSERT INTO public.network_index_document (build_id, network_id, generation, item_key, "
        "kind, library_id, source_id, path, content_sha256, file_source, track_id, document_id, "
        "status, incremental_attempt) VALUES (%s, %s, %s, %s, 'raw', 'seed-library', %s, "
        "'notes/seed.md', %s, %s, %s, %s, 'processed', %s::jsonb)",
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
    assert network_db.migrate()[-1] == "0013_network_delete_cleanup"
    service = NetworkService(network_db.runtime_dsn, world.client.app.state.libraries)
    doomed = service.create_network("cleanup-run-net")
    kept = service.create_network("cleanup-kept-net")
    library_id = world.libraries["a"]["id"]
    service.select_library(doomed["id"], library_id)
    service.select_library(kept["id"], library_id)

    deletable = "stellatopia-item-deletable0000000000000000-g1"
    unknown = "stellatopia-item-unknown00000000000000000-g1"
    kept_source = "stellatopia-item-keptdoc000000000000000000-g1"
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
    assert network_db.migrate()[-1] == "0013_network_delete_cleanup"
    service = NetworkService(network_db.runtime_dsn, world.client.app.state.libraries)
    doomed = service.create_network("cleanup-retry-net")
    library_id = world.libraries["a"]["id"]
    service.select_library(doomed["id"], library_id)

    name = "stellatopia-item-retrycopy00000000000000000-g1"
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
    assert network_db.migrate()[-1] == "0013_network_delete_cleanup"
    service = NetworkService(network_db.runtime_dsn, world.client.app.state.libraries)
    doomed = service.create_network("cleanup-claimed-net")
    kept = service.create_network("cleanup-holder-net")
    library_id = world.libraries["a"]["id"]
    service.select_library(doomed["id"], library_id)
    service.select_library(kept["id"], library_id)

    name = "stellatopia-item-claimed000000000000000000-g1"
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
            file_source="stellatopia-item-holderdoc00000000000000000-g1",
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
