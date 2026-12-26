"""Explicit #558 probe. Run with pytest -s -n 0 on an isolated test server."""

import hashlib
import json
import threading
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict

import pytest
from test_rebuild import (
    COLLECTION,
    approval_post,
    created_library,
    fake_lightrag,  # noqa: F401
    incremental,  # noqa: F401
    network_db,  # noqa: F401
    uploaded,
)

from lore_library.network.query import NetworkQueryService
from lore_library.network.service import NetworkError


def readback(index, network):
    query = NetworkQueryService(index.conninfo, index.libraries, index.lightrag)
    try:
        found = query.materials(network, "rain558")
    except NetworkError as error:
        assert error.reason == "index-paused"
        return {"error": error.reason}
    refs = []
    for kind, entry in found["evidence"]:
        assert kind == "E"
        ref = entry.excerpt
        raw = index.libraries.get(ref["library_id"]).source(ref["source_id"])
        assert hashlib.sha256(raw).hexdigest() == ref["content_sha256"]
        lines = raw.decode().splitlines()
        assert "\n".join(lines[ref["start_line"] - 1 : ref["end_line"]]) == ref["text"]
        refs.append(ref)
    return {"refs": refs, "items": found["items"]}


@pytest.mark.parametrize("window", ["snapshot", "running", "retry"])
@pytest.mark.parametrize("change", ["approve", "unlink", "expire"])
def test_concurrent_rebuild_snapshot(incremental, fake_lightrag, monkeypatch, change, window):  # noqa: F811
    files, index, a, b, lib = incremental
    fake = fake_lightrag
    service = index.network
    calls = Counter()
    request = index.lightrag._request

    def counted(method, path, *args, **kwargs):
        endpoint = "/documents/track_status" if path.startswith("/documents/track_status/") else path
        calls[method + " " + endpoint] += 1
        return request(method, path, *args, **kwargs)

    monkeypatch.setattr(index.lightrag, "_request", counted)

    def upload(library, name):
        src = uploaded(files, library, name + ".md", f"rain558 {name} observation.\n".encode())
        return {"library_id": library, "source_id": src["id"], "version": src["version"]}

    y = upload(lib, "anchor")
    for net in (a, b):
        assert approval_post(files, net, y).status_code == 303
    if change == "unlink":
        lib = created_library(files, "ordinary")["id"]
        for net in (a, b):
            assert approval_post(files, net, {"library_id": lib}, "libraries").status_code == 303
    x = upload(lib, "target")
    assert approval_post(files, a, x).status_code == 303
    if change != "approve":
        assert approval_post(files, b, x).status_code == 303

    def record(phase, **extra):
        data = {"case": change, "window": window, "phase": phase, **extra}
        for label, net in (("A", a), ("B", b)):
            data[label] = {
                "status": index.status(net),
                "libraries": service.list_libraries(net),
                "mappings": service.list_mappings(net),
                "query": readback(index, net),
            }
        data.update(
            approval=service.source_approval(**x),
            source_status=index.libraries.get(lib).record(x["source_id"])["status"],
            calls=calls,
            remote=fake.docs,
            inserts=fake.inserted,
            deletes=fake.deleted,
        )
        print("\nTRACE558", json.dumps(data, ensure_ascii=False), flush=True)
        visible = {}
        for label in ("A", "B"):
            query = data[label]["query"]
            visible[label] = None if "error" in query else sorted(r["source_id"] for r in query["refs"])
        return visible

    def mutate():
        if change == "approve":
            response = approval_post(files, b, x)
        elif change == "unlink":
            response = approval_post(files, a, {}, f"libraries/{lib}/remove")
        else:
            response = files.post(f"{COLLECTION}/{lib}/sources/{x['source_id']}/expire", json={})
        result = record("operation", http=response.status_code, body=response.text)
        if change == "unlink" and window == "running":
            assert response.status_code == 409 and "build-in-progress" in response.text
        else:
            assert response.status_code == (200 if change == "expire" else 303)
        if change == "approve":
            assert service.source_approval(**x) == {"effective": True, "network_ids": sorted([a, b])}
        return result

    snapshot = threading.Event()
    proceed = threading.Event()
    collect = index._collect

    def paused(network):
        items, skipped = collect(network)
        before = record("snapshot", items=[asdict(i) for i in items], skipped=skipped, x=x, y=y)
        expected = [y["source_id"]] if change == "approve" else sorted([y["source_id"], x["source_id"]])
        assert sorted(i.source_id for i in items) == before["A"] == before["B"] == expected
        snapshot.set()
        assert proceed.wait(20)
        return items, skipped

    monkeypatch.setattr(index, "_collect", paused)
    with ThreadPoolExecutor(1) as pool:
        build = pool.submit(approval_post, files, a, {}, "rebuild")
        try:
            assert snapshot.wait(15)
            if window != "running":
                changed = mutate()
            if window == "retry":
                fake.fail_processing_if_text_contains = "anchor"
            # Hold the first track of generation 2 until the other network was queried.
            fake.block_track = f"insert_{len(fake.inserted) + 1:04d}"
            proceed.set()
            assert fake.track_entered.wait(10)
            assert index.status(a)["latest_build"]["status"] == "running"
            if window == "running":
                changed = mutate()
            running = record("running")
        finally:
            proceed.set()
            fake.release_track.set()
        assert build.result(20).status_code == 303

    monkeypatch.setattr(index, "_collect", collect)
    if window == "retry":
        failed = record("failed")
        assert index.status(a)["latest_build"]["status"] == "failed"
        assert failed["A"] is None and failed["B"] == changed["B"]
        fake.fail_processing_if_text_contains = None
        assert approval_post(files, a, {}, "rebuild").status_code == 303

    final = record("final")
    assert index.status(a)["latest_build"]["status"] == "succeeded"
    assert running["A"] is None and running["B"] == changed["B"]
    for label, net in (("B", b), ("A", a)):
        expected = [y["source_id"]]
        if change == "approve" or (change == "unlink" and (label == "B" or window == "running")):
            expected.append(x["source_id"])
        if label == "A" and window == "running":
            assert changed[label] is None
        else:
            assert changed[label] == sorted(expected)
        assert final[label] == sorted(expected), (change, window, label, final)
        # A reader may deduplicate multiple copies. Also check each expected physical receipt.
        active = [d for d in index.status(net)["documents"] if not d["deleted_at"]]
        for source_id in expected:
            (doc,) = [d for d in active if d["source_id"] == source_id]
            assert fake.docs[doc["document_id"]]["file_source"] == doc["file_source"]
