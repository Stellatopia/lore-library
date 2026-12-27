"""Read-only network index status against isolated PostgreSQL and the existing LightRAG fake."""

# ruff: noqa: F811 - pytest injects the imported fixtures by name.

from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import jsonschema
import pytest
from psycopg.types.json import Jsonb
from test_rebuild import (
    fake_lightrag,  # noqa: F401
    incremental,  # noqa: F401
    network_db,  # noqa: F401
    submit_source,
    uploaded,
)

from lore_library.network.lightrag import LightRAGError
from lore_library.network.page_runtime import NetworkRuntime
from lore_library.network.query import NetworkQueryService


def read(files, net, **locator):
    response = files.get(f"/v1/networks/{net}/index", params=locator)
    assert response.status_code == 200, response.text
    operation = files.app.openapi()["paths"]["/v1/networks/{network_id}/index"]["get"]
    schema = operation["responses"]["200"]["content"]["application/json"]["schema"]
    jsonschema.validate(response.json(), schema)
    return response.json()


def test_admission_and_network_local_receipts(incremental):
    files, index, a, b, lib = incremental
    item = uploaded(files, lib, "draft.md", b"A private observation")
    locator = {"library_id": lib, "source_id": item["id"]}
    assert read(files, a) == {
        "network_id": a,
        "state": "paused",
        "available": False,
        "generation": None,
        "build_status": None,
    }
    assert read(files, a, **locator)["source"] == {
        **locator,
        "version": item["version"],
        "state": "pending",
        "available": False,
    }
    key = lib, item["id"], item["version"]
    snapshot = index.network.approve(a, *key)
    assert read(files, a, **locator)["source"]["state"] == "pending_votes"
    assert read(files, b, **locator)["source"]["state"] == "pending"
    index.network.approve(b, *key)
    index.index_source(a, lib, item["id"], snapshot)
    state = read(files, a, **locator)
    assert state["available"] and state["source"]["available"] and state["source"]["state"] == "indexed"
    other = read(files, b, **locator)["source"]
    assert other["state"] == "waiting" and not other["available"]
    denied = uploaded(files, lib, "denied.md", b"Private body")
    index.network.reject(b, lib, denied["id"], denied["version"], "/private/diagnostics")
    for member in (a, b):
        result = read(files, member, library_id=lib, source_id=denied["id"])["source"]
        assert result == {
            "library_id": lib,
            "source_id": denied["id"],
            "version": denied["version"],
            "state": "rejected",
            "available": False,
        }
    url = f"/v1/libraries/{lib}/sources/{item['id']}"
    assert files.post(url + "/expire", json={}).status_code == 200
    expired = read(files, a, **locator)["source"]
    assert expired["state"] == "not_current" and not expired["available"]
    assert expired["version"] == files.get(url).json()["version"]
    index.network.remove_library(a, lib)
    assert files.get(f"/v1/networks/{a}/index", params=locator).status_code == 404


def test_blocked_and_failed_increment_leave_previous_source_available(incremental, fake_lightrag):
    files, index, a, b, lib = incremental
    old = submit_source(files, index, a, b, lib, "older")
    index.index_source(*old)
    new = submit_source(files, index, a, b, lib, "newer")
    fake_lightrag.block_track = "insert_0002"
    fake_lightrag.fail_processing_if_text_contains = "Measure newer rainwater."
    with ThreadPoolExecutor(1) as pool:
        job = pool.submit(index.index_source, *new)
        try:
            assert fake_lightrag.track_entered.wait(5)
            blocked = read(files, a, library_id=lib, source_id=new[2])
            assert blocked["available"] and blocked["source"]["state"] == "processing"
            assert not blocked["source"]["available"]
            assert read(files, a, library_id=lib, source_id=old[2])["source"]["available"]
        finally:
            fake_lightrag.release_track.set()
        with pytest.raises(LightRAGError):
            job.result(timeout=10)
    before = index.status(a)
    failed = read(files, a, library_id=lib, source_id=new[2])
    assert failed["available"] and failed["source"]["state"] == "failed" and not failed["source"]["available"]
    assert read(files, a, library_id=lib, source_id=old[2])["source"]["available"]
    assert index.status(a) == before and len(fake_lightrag.inserted) == 2


def test_rebuild_pauses_previous_generation(incremental, fake_lightrag):
    files, index, a, b, lib = incremental
    old = submit_source(files, index, a, b, lib, "older")
    index.index_source(*old)
    fake_lightrag.block_track = "insert_0002"
    fake_lightrag.fail_processing_if_text_contains = "Measure older rainwater."
    with ThreadPoolExecutor(1) as pool:
        job = pool.submit(index.rebuild, a)
        try:
            assert fake_lightrag.track_entered.wait(5)
            running = read(files, a, library_id=lib, source_id=old[2])
            assert running["build_status"] == "running" and running["generation"] is None
            assert not running["available"] and not running["source"]["available"]
        finally:
            fake_lightrag.release_track.set()
        assert job.result(timeout=10)["status"] == "failed"
    failed = read(files, a, library_id=lib, source_id=old[2])
    assert failed["build_status"] == "failed" and failed["generation"] is None
    assert (
        not failed["available"]
        and failed["source"]["state"] == "failed"
        and not failed["source"]["available"]
    )


def test_locator_errors_and_unconfigured_runtime(incremental, monkeypatch):
    files, index, a, _, lib = incremental
    path = f"/v1/networks/{a}/index"
    for locator in ({"library_id": lib}, {"source_id": "x"}, {"library_id": "", "source_id": "x"}):
        response = files.get(path, params=locator)
        assert response.status_code == 422 and response.json()["type"].endswith(":invalid-input")
    missing = files.get(path, params={"library_id": "/private/unknown", "source_id": "x"})
    assert missing.status_code == 404 and missing.json()["type"].endswith(":source-not-found")
    assert "/private/" not in missing.text
    assert files.get(f"/v1/networks/{uuid4()}/index").status_code == 404
    assert files.get("/v1/networks/not-a-uuid/index").status_code == 422
    files.app.state.network = NetworkRuntime(index.network, None, "/private/lightrag/config")
    unavailable = files.get(path)
    assert unavailable.status_code == 503 and unavailable.json()["type"].endswith(":runtime-unavailable")
    assert "/private/" not in unavailable.text
    del files.app.state.network
    monkeypatch.delenv("LORE_LIBRARY_NETWORK_DATABASE_URL", raising=False)
    assert files.get(path).json()["type"].endswith(":persistence-unavailable")


def test_reinstated_source_keeps_its_verified_processed_copy(incremental, fake_lightrag):
    files, index, a, b, lib = incremental
    x = submit_source(files, index, a, b, lib, "xret")
    kept = submit_source(files, index, a, b, lib, "ykept")
    index.index_source(*x)
    index.index_source(*kept)
    locator = {"library_id": lib, "source_id": x[2]}
    url = f"/v1/libraries/{lib}/sources/{x[2]}"

    # A busy cleanup once leaves the historical cleanup failure on the processed row.
    fake_lightrag.fail_delete = True
    result = files.post(url + "/expire", json={}).json()
    fake_lightrag.fail_delete = False
    assert result["warnings"]
    doc = next(d for d in index.status(a)["documents"] if d["source_id"] == x[2])
    assert doc["cleanup_error"] and doc["deleted_at"] is None and doc["status"] == "processed"

    # The same version is reinstated and the processed copy is verified and reused, so the
    # material is actually queryable again in this network.
    assert files.post(url + "/reinstate", json={}).status_code == 200
    version = files.get(url).json()["version"]
    query = NetworkQueryService(index.conninfo, index.libraries, index.lightrag)
    fake_lightrag.script_query(
        {
            "chunks": [
                {
                    "file_path": d["file_source"],
                    "content": library_text["text"],
                    "chunk_id": d["item_key"],
                }
                for d in index.status(a)["documents"]
                if not d["deleted_at"] and (library_text := fake_lightrag.docs.get(d["document_id"]))
            ]
        }
    )
    assert {e.excerpt["source_id"] for _, e in query.materials(a, "rainwater")["evidence"]} == {
        x[2],
        kept[2],
    }

    # Reinstate dispatches the network-local retry: it verifies and reuses the processed
    # copy, so the status must report the source as queryable instead of repeating the
    # historical cleanup failure.
    again = read(files, a, **locator)
    assert again["available"] and again["source"]["state"] == "indexed"
    assert again["source"]["available"] and again["source"]["version"] == version

    # An explicit retry reuses the same verified copy without resubmitting anything.
    files.app.state.network.retry_update(a, lib, x[2], version)
    again = read(files, a, **locator)
    assert again["available"] and again["source"]["state"] == "indexed"
    assert again["source"]["available"]
    other = read(files, a, library_id=lib, source_id=kept[2])["source"]
    assert other["state"] == "indexed" and other["available"]
    assert all(d["file_source"] != doc["file_source"] for d in fake_lightrag.inserted[2:])


def expire_with_unconfirmed_cleanup(files, index, a, fake_lightrag, url, source_id):
    fake_lightrag.fail_delete = True
    result = files.post(url + "/expire", json={}).json()
    fake_lightrag.fail_delete = False
    assert result["warnings"]
    doc = next(d for d in index.status(a)["documents"] if d["source_id"] == source_id)
    assert doc["cleanup_error"] and doc["deleted_at"] is None and doc["status"] == "processed"
    return doc


def remote_evidence(index, fake_lightrag, a, net, document_ids):
    query = NetworkQueryService(index.conninfo, index.libraries, index.lightrag)
    fake_lightrag.script_query(
        {
            "chunks": [
                {
                    "file_path": d["file_source"],
                    "content": library_text["text"],
                    "chunk_id": d["item_key"],
                }
                for d in index.status(net)["documents"]
                if not d["deleted_at"] and (library_text := fake_lightrag.docs.get(d["document_id"]))
            ]
        }
    )
    return {e.excerpt["source_id"] for _, e in query.materials(net, "rainwater")["evidence"]}


def test_unacknowledged_deletion_keeps_the_source_unavailable(incremental, fake_lightrag):
    files, index, a, b, lib = incremental
    x = submit_source(files, index, a, b, lib, "xgone")
    kept = submit_source(files, index, a, b, lib, "ykept")
    index.index_source(*x)
    index.index_source(*kept)
    url = f"/v1/libraries/{lib}/sources/{x[2]}"
    doc = expire_with_unconfirmed_cleanup(files, index, a, fake_lightrag, url, x[2])

    # The remote copy is actually gone although its deletion was never acknowledged.
    del fake_lightrag.docs[doc["document_id"]]
    assert files.post(url + "/reinstate", json={}).status_code == 200
    version = files.get(url).json()["version"]
    files.app.state.network.retry_update(a, lib, x[2], version)
    assert remote_evidence(index, fake_lightrag, a, a, [doc["document_id"]]) == {kept[2]}
    state = read(files, a, library_id=lib, source_id=x[2])["source"]
    assert state["state"] == "failed" and not state["available"]
    other = read(files, a, library_id=lib, source_id=kept[2])["source"]
    assert other["state"] == "indexed" and other["available"]


def test_replaced_remote_copy_keeps_the_source_unavailable(incremental, fake_lightrag):
    files, index, a, b, lib = incremental
    x = submit_source(files, index, a, b, lib, "xswap")
    kept = submit_source(files, index, a, b, lib, "ykept")
    index.index_source(*x)
    index.index_source(*kept)
    url = f"/v1/libraries/{lib}/sources/{x[2]}"
    doc = expire_with_unconfirmed_cleanup(files, index, a, fake_lightrag, url, x[2])

    # The same-name remote copy now holds unrelated text and refuses deletion.
    fake_lightrag.docs[doc["document_id"]]["text"] = "unrelated document with the same filename"
    assert files.post(url + "/reinstate", json={}).status_code == 200
    version = files.get(url).json()["version"]
    with pytest.raises(LightRAGError):
        files.app.state.network.retry_update(a, lib, x[2], version)
    assert remote_evidence(index, fake_lightrag, a, a, [doc["document_id"]]) == {kept[2]}
    state = read(files, a, library_id=lib, source_id=x[2])["source"]
    assert state["state"] == "failed" and not state["available"]
    other = read(files, a, library_id=lib, source_id=kept[2])["source"]
    assert other["state"] == "indexed" and other["available"]


def test_pending_deletion_keeps_the_source_unavailable(incremental, fake_lightrag):
    files, index, a, b, lib = incremental
    x = submit_source(files, index, a, b, lib, "xdelay")
    kept = submit_source(files, index, a, b, lib, "ykept")
    index.index_source(*x)
    index.index_source(*kept)
    url = f"/v1/libraries/{lib}/sources/{x[2]}"
    doc = expire_with_unconfirmed_cleanup(files, index, a, fake_lightrag, url, x[2])

    # A deletion_started acknowledgement arrived but its confirmation timed out: the recorded
    # attempt is deleting while the old copy is still visible on the remote.
    index._mark_document(
        doc["build_id"],
        doc["item_key"],
        incremental_attempt=Jsonb({"receipt": doc["track_id"], "deleting": doc["track_id"]}),
    )
    assert files.post(url + "/reinstate", json={}).status_code == 200
    version = files.get(url).json()["version"]
    files.app.state.network.retry_update(a, lib, x[2], version)
    pending = read(files, a, library_id=lib, source_id=x[2])["source"]
    assert pending["state"] == "failed" and not pending["available"]
    other = read(files, a, library_id=lib, source_id=kept[2])["source"]
    assert other["state"] == "indexed" and other["available"]

    # The original deletion then finishes; neither the status nor a retry may report it.
    del fake_lightrag.docs[doc["document_id"]]
    assert remote_evidence(index, fake_lightrag, a, a, [doc["document_id"]]) == {kept[2]}
    files.app.state.network.retry_update(a, lib, x[2], version)
    finished = read(files, a, library_id=lib, source_id=x[2])["source"]
    assert finished["state"] == "failed" and not finished["available"]
    other = read(files, a, library_id=lib, source_id=kept[2])["source"]
    assert other["state"] == "indexed" and other["available"]
