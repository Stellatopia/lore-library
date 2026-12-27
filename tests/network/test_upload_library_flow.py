"""Cross-flow verification of the default upload library and unanimous release (issue #461).

Reuses the synthetic harness of the admission (#358) and rebuild (#150) suites: real isolated
PostgreSQL (a temporary database and least-privilege login per test), real ``files`` storage in
a temporary directory and the local HTTP stand-in for the LightRAG public API. Synthetic text
only; no real LightRAG, model, Docker service or production data. The default upload library is
driven through its public page routes so the automatic incremental update after the last
approval is the production one. The two networks share one LightRAG namespace in the stand-in,
so each scripted query answer names only documents of the queried network's own build — and the
queries are fed for real: a pending, expired or foreign answer is served and must be refused by
the product, never assumed away with an empty response.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from uuid import UUID

import pytest
from fastapi.testclient import TestClient
from test_admission import COLLECTION, OCTET, SOURCE_EXPIRE, SOURCE_ITEM, SOURCES, original_files
from test_rebuild import TEST_KEY, fake_lightrag, network_db  # noqa: F401 - pytest fixtures

from lore_library.app import create_app
from lore_library.config import FILES
from lore_library.network.lightrag import LightRAGClient, LightRAGError
from lore_library.network.page_runtime import NetworkRuntime
from lore_library.network.query import NetworkQueryService
from lore_library.network.rebuild import NetworkIndexService
from lore_library.network.service import NetworkError

SAME = {"Sec-Fetch-Site": "same-origin"}
ORIGINAL_MARKER = "sundial9"
REPLACEMENT_MARKER = "orbit31"
ORIGINAL_BODY = f"# Report\n\n{ORIGINAL_MARKER} original measurement record.\n"
REPLACEMENT_BODY = f"# Report\n\n{REPLACEMENT_MARKER} replacement measurement record.\n"


# -- synthetic world: one network, its default upload library and the index ----------------


@pytest.fixture
def upload_world(tmp_path, request):
    """One fresh world: page and API clients over one library root, index and network service."""
    db = request.getfixturevalue("network_db")
    fake = request.getfixturevalue("fake_lightrag")
    assert db.migrate() == [
        "0001_network",
        "0002_network_index",
        "0003_network_default_upload",
        "0004_network_source_pending",
        "0005_network_source_joined_via",
        "0006_network_source_approval",
        "0007_network_index_cleanup",
        "0008_network_source_rejection",
        "0009_incremental_submission",
        "0011_reinstated_admission",
        "0013_network_delete_cleanup",
        "0014_network_index_naming_version",
    ]
    (tmp_path / "libraries").mkdir()
    with TestClient(
        create_app(storage=FILES, library_root=tmp_path / "libraries", runtime_dir=tmp_path / "runtime"),
        base_url="http://127.0.0.1",
    ) as files:
        index = NetworkIndexService(
            db.runtime_dsn,
            files.app.state.libraries,
            LightRAGClient(fake.url, api_key=TEST_KEY, poll_interval=0.01, timeout=10),
        )
        service = index.network
        files.app.state.network = NetworkRuntime(service, index)
        network = service.create_network("alpha")["id"]
        yield files, index, service, network, fake


# -- helpers ----------------------------------------------------------------------------


def page_upload(files, network_id, filename, data):
    """One direct upload through the network page; asserts the redirect only."""
    response = files.post(
        f"/page/networks/{network_id}/upload",
        files={"file": (filename, data, "text/markdown")},
        headers=SAME,
        follow_redirects=False,
    )
    assert response.status_code == 303, response.text
    return response


def library_upload(files, library_id, filename, data):
    response = files.post(
        SOURCES.format(library_id=library_id), params={"filename": filename}, content=data, headers=OCTET
    )
    assert response.status_code == 201, response.text
    return response.json()


def approve_through_page(files, network_id, mapping):
    response = files.post(
        f"/page/networks/{network_id}/approve",
        data={
            "library_id": mapping["library_id"],
            "source_id": mapping["source_id"],
            "version": str(mapping["version"]),
        },
        headers=SAME,
        follow_redirects=False,
    )
    assert response.status_code == 303, response.text


def upload_library_id(service, network_id):
    pending = service.list_pending(network_id)
    assert len(pending) == 1 and pending[0]["joined_via"] == "direct-upload", pending
    library_id = pending[0]["library_id"]
    assert service.default_upload_library(network_id)["library_id"] == library_id
    return library_id, pending[0]


def scripted_query(fake, file_source):
    """Script one query answer that names exactly this one document of the stand-in."""
    doc = next(one for one in fake.docs.values() if one["file_source"] == file_source)
    content = doc["text"][:-1] if doc["text"].endswith("\n") else doc["text"]
    fake.script_query(
        {
            "chunks": [
                {
                    "chunk_id": f"{doc['id']}-chunk-000",
                    "content": content,
                    "file_path": doc["file_source"],
                    "reference_id": "1",
                }
            ],
            "references": [{"reference_id": "1", "file_path": doc["file_source"]}],
            "entities": [],
            "relationships": [],
        }
    )


def indexed_file_source(index, network_id, source_id):
    """The ``file_source`` this network's current build recorded for ``source_id``."""
    documents = index.status(network_id)["documents"]
    return next(doc["file_source"] for doc in documents if doc["source_id"] == source_id)


def served_document_of(index, fake, network_id, file_source):
    """``index.query`` answered by a real answer naming ``file_source`` of this network."""
    scripted_query(fake, file_source)
    return index.query(network_id, REPLACEMENT_MARKER)


def materials_of(query, fake, network_id, file_source):
    """``materials`` answered by a real answer naming ``file_source`` of this network."""
    scripted_query(fake, file_source)
    materials = query.materials(network_id, REPLACEMENT_MARKER)
    cited = [entry.excerpt["source_id"] for _, entry in materials["evidence"]]
    return cited, [item["reason"] for item in materials["rejected"]]


# -- acceptance: the upload library is an ordinary personal library, released unanimously ----


@pytest.mark.parametrize("last_voter", ["b", "a"], ids=["a-first", "b-first"])
def test_upload_library_is_ordinary_and_releases_only_after_every_network_approves(upload_world, last_voter):
    files, index, service, a, fake = upload_world
    query = NetworkQueryService(index.conninfo, index.libraries, index.lightrag)
    first_voter = "b" if last_voter == "a" else "a"

    # A's first direct upload creates the default upload library and one pending source.
    page_upload(files, a, "first.md", ORIGINAL_BODY.encode())
    library_id, first = upload_library_id(service, a)
    library = files.get(f"{COLLECTION}/{library_id}").json()
    assert library["name"] == f"upload-{UUID(a).hex}"

    # The library is entered, viewed and read like any ordinary personal library.
    listing = files.get("/page/libraries")
    assert listing.status_code == 200, listing.text
    assert f'href="/page/libraries/{library_id}"' in listing.text
    assert files.get(f"/page/libraries/{library_id}").status_code == 200
    assert files.get(f"/page/libraries/{library_id}/sources").status_code == 200

    # B explicitly associates the same library; the source A has not approved yet joins as
    # pending for B too, under the all-networks approval rule.
    b = service.create_network("beta")["id"]
    joined = service.select_library(b, library_id)
    assert joined["first"] is True
    assert [mapping["status"] for mapping in joined["added"]] == ["pending"]
    first_b = joined["added"][0]
    assert first_b["source_id"] == first["source_id"]
    mappings = {"a": first, "b": first_b}

    voter = {"a": a, "b": b}
    # The first voter's approval alone releases nothing: the unanimous rule holds the source
    # for the other network, nothing is indexed anywhere and nothing reached the stand-in.
    approve_through_page(files, voter[first_voter], mappings[first_voter])
    assert service.list_pending(voter[first_voter]) == []
    pending = service.list_pending(voter[last_voter])
    assert [mapping["source_id"] for mapping in pending] == [first["source_id"]]
    assert index.status(a)["latest_build"] is None and index.status(b)["latest_build"] is None
    assert fake.inserted == []

    # The last approval releases the original for both networks through the automatic update.
    approve_through_page(files, voter[last_voter], mappings[last_voter])
    assert service.list_pending(a) == [] and service.list_pending(b) == []
    assert len(fake.inserted) == 2  # exactly one document per network, for the released source
    for network in (a, b):
        docs = served_document_of(
            index, fake, network, indexed_file_source(index, network, first["source_id"])
        )["documents"]
        assert len(docs) == 1 and docs[0]["source_id"] == first["source_id"]

    # A second direct upload lands in the same library and goes pending on each network alone.
    page_upload(files, a, "second.md", REPLACEMENT_BODY.encode())
    pending_a = service.list_pending(a)
    pending_b = service.list_pending(b)
    assert len(pending_a) == 1 and pending_a[0]["joined_via"] == "direct-upload"
    assert len(pending_b) == 1 and pending_b[0]["joined_via"] == "library"
    target = pending_a[0]
    assert pending_b[0]["source_id"] == target["source_id"]
    assert pending_b[0]["library_id"] == library_id

    # The personal library can still manage and preview the pending source.
    listed = files.get(SOURCES.format(library_id=library_id)).json()["items"]
    assert target["source_id"] in {item["id"] for item in listed}
    assert (
        files.get(SOURCE_ITEM.format(library_id=library_id, source_id=target["source_id"])).status_code == 200
    )

    # While any approval is missing, neither build holds the source, nothing else is fed to
    # the stand-in, and the released original keeps serving each network under its own name.
    fed_before = len(fake.inserted)
    for network in (a, b):
        approval = service.source_approval(library_id, target["source_id"], target["version"])
        assert approval["effective"] is False
        assert all(doc["source_id"] != target["source_id"] for doc in index.status(network)["documents"])
        released = indexed_file_source(index, network, first["source_id"])
        docs = served_document_of(index, fake, network, released)["documents"]
        assert len(docs) == 1 and docs[0]["source_id"] == first["source_id"]
        cited, rejected = materials_of(query, fake, network, released)
        assert cited == [first["source_id"]] and rejected == []
    assert len(fake.inserted) == fed_before

    # The first voter approves the target; the other network still holds it back, so neither
    # build gains it and nothing new is uploaded.
    approve_through_page(files, voter[first_voter], target)
    assert service.list_pending(voter[first_voter]) == []
    held = service.list_pending(voter[last_voter])
    assert [mapping["source_id"] for mapping in held] == [target["source_id"]]
    assert service.source_approval(library_id, target["source_id"], target["version"])["effective"] is False
    for network in (a, b):
        assert all(doc["source_id"] != target["source_id"] for doc in index.status(network)["documents"])
    assert len(fake.inserted) == fed_before

    # The last approval releases it everywhere, and both networks reach the same original.
    approve_through_page(files, voter[last_voter], {"a": pending_a[0], "b": pending_b[0]}[last_voter])
    assert service.list_pending(a) == [] and service.list_pending(b) == []
    for network in (a, b):
        approval = service.source_approval(library_id, target["source_id"], target["version"])
        assert approval["effective"] is True
        file_source = indexed_file_source(index, network, target["source_id"])
        docs = served_document_of(index, fake, network, file_source)["documents"]
        assert len(docs) == 1
        # Both networks reach the same original: same library, source, path and content.
        identity = (docs[0]["library_id"], docs[0]["source_id"], docs[0]["path"], docs[0]["content_sha256"])
        assert identity == (
            library_id,
            target["source_id"],
            target["path"],
            target["content_sha256"],
        )
        # Each network names the original under its own network-unique file_source of
        # generation 1, and a real answer citing it is accepted for that network alone.
        assert file_source.endswith("-g1")
    cited, rejected = materials_of(query, fake, b, indexed_file_source(index, b, target["source_id"]))
    assert cited == [target["source_id"]] and rejected == []
    # The other network's copy stays outside this build: feeding it is refused wholesale.
    other_copy = indexed_file_source(index, a, target["source_id"])
    scripted_query(fake, other_copy)
    with pytest.raises(NetworkError, match="index-untrusted"):
        index.query(b, REPLACEMENT_MARKER)


# -- acceptance: same name with other bytes replaces nothing; expired content is not cited ---


@pytest.mark.parametrize("busy", [False, True], ids=["deleted", "busy"])
def test_same_name_other_bytes_stays_independent_and_expired_content_is_not_cited(upload_world, busy):
    files, index, service, a, fake = upload_world
    query = NetworkQueryService(index.conninfo, index.libraries, index.lightrag)

    page_upload(files, a, "report.md", ORIGINAL_BODY.encode())
    library_id, first = upload_library_id(service, a)
    b = service.create_network("beta")["id"]
    first_b = service.select_library(b, library_id)["added"][0]
    approve_through_page(files, a, first)
    approve_through_page(files, b, first_b)
    original = first
    own_file_source = {
        network: indexed_file_source(index, network, original["source_id"]) for network in (a, b)
    }

    # The same filename with other bytes enters the library as its own source: nothing is
    # replaced, the original mapping keeps its identity, content and approval.
    replacement = library_upload(files, library_id, "report.md", REPLACEMENT_BODY.encode())
    assert replacement["id"] != original["source_id"]
    located = service.locate(a, library_id, source_id=original["source_id"])
    assert located["content_sha256"] == original["content_sha256"]
    assert located["path"] == original["path"]
    assert located["version"] == original["version"]
    assert {mapping["source_id"] for mapping in service.list_mappings(a, status="approved")} == {
        original["source_id"]
    }

    # Each associated network already holds its own pending mapping for the new upload: any
    # upload into the shared library registers with every network associated with it.
    pending_a = service.list_pending(a)
    pending_b = service.list_pending(b)
    assert [mapping["source_id"] for mapping in pending_a] == [replacement["id"]]
    assert [mapping["source_id"] for mapping in pending_b] == [replacement["id"]]
    assert {mapping["status"] for mapping in pending_a + pending_b} == {"pending"}
    assert {mapping["joined_via"] for mapping in pending_a + pending_b} == {"library"}

    # Nothing is expired: each network serves and cites the original under its own name, and
    # the two raw files on disk carry the two unique markers.
    assert service.source_approval(library_id, original["source_id"], original["version"])["effective"]
    old_hits = {}
    for network in (a, b):
        docs = served_document_of(index, fake, network, own_file_source[network])["documents"]
        assert len(docs) == 1 and docs[0]["source_id"] == original["source_id"]
        cited, rejected = materials_of(query, fake, network, own_file_source[network])
        assert cited == [original["source_id"]] and rejected == []
        # Capture each network's response while its physical copy still exists.
        scripted_query(fake, own_file_source[network])
        old_hits[network] = index.lightrag.query_data(ORIGINAL_MARKER)["data"]
    raw_paths = original_files(files, files.get(f"{COLLECTION}/{library_id}").json())
    raw_bodies = [path.read_bytes().decode() for path in raw_paths]
    assert any(ORIGINAL_MARKER in body for body in raw_bodies)
    assert any(REPLACEMENT_MARKER in body for body in raw_bodies)

    # The user expires the old source; while the replacement is still pending neither the
    # expired content nor the pending replacement may be cited, proven by the two markers.
    original_ids = set(fake.docs)
    assert len(original_ids) == 2
    if busy:
        fake.busy_delete_responses = 2
    expired = files.post(
        SOURCE_EXPIRE.format(library_id=library_id, source_id=original["source_id"]), json={}
    )
    assert expired.status_code == 200, expired.text
    approval = service.source_approval(library_id, original["source_id"], original["version"])
    assert approval["effective"] is False
    assert set(fake.deleted) == (set() if busy else original_ids)
    assert set(fake.docs) == (original_ids if busy else set())

    # The pending upload has no index receipt. Inject its own path and bytes as a separate
    # untrusted hit so a rejection of the stale original cannot mask a pending-source leak.
    pending_hit = {
        "chunks": [
            {"chunk_id": replacement["id"], "file_path": replacement["path"], "content": REPLACEMENT_BODY}
        ]
    }
    for network in (a, b):
        assert all(doc["source_id"] != replacement["id"] for doc in index.status(network)["documents"])
        for marker, hit in ((ORIGINAL_MARKER, old_hits[network]), (REPLACEMENT_MARKER, pending_hit)):
            fake.script_query(hit)
            if busy and marker == ORIGINAL_MARKER:
                served = index.query(network, REPLACEMENT_MARKER)
                assert served["documents"] == []
                assert {item["reason"] for item in served["rejected"]} == {"document-unverified"}
            else:
                with pytest.raises(NetworkError, match="index-untrusted"):
                    index.query(network, REPLACEMENT_MARKER)
            assert not fake.scripted_queries

            fake.script_query(hit)
            materials = query.materials(network, REPLACEMENT_MARKER)
            assert not fake.scripted_queries
            assert any(marker in item["text"] for item in materials["rejected"])
            cited = [entry.excerpt["source_id"] for _, entry in materials["evidence"]]
            rejected = [item["reason"] for item in materials["rejected"]]
            if busy and marker == ORIGINAL_MARKER:
                assert cited == [] and set(rejected) == {"source-not-current"}
            else:
                assert cited == [] and set(rejected) == {"mapping-missing"}
    # The original raw file itself is untouched by the expiry.
    assert any(ORIGINAL_MARKER in path.read_bytes().decode() for path in raw_paths)


# -- acceptance: a blocked incremental write hides only the new document; retry recovers -----


def test_blocked_write_keeps_effective_document_and_retry_needs_no_full_rebuild(upload_world):
    files, index, service, a, fake = upload_world
    query = NetworkQueryService(index.conninfo, index.libraries, index.lightrag)

    page_upload(files, a, "first.md", ORIGINAL_BODY.encode())
    library_id, first = upload_library_id(service, a)
    approve_through_page(files, a, first)
    # B joins while A has already approved: the release is claimed at once, and the page flow
    # then indexes the just-selected sources; update_selected is that page's background task.
    b = service.create_network("beta")["id"]
    joined = service.select_library(b, library_id)
    assert joined["first"] is True
    assert [mapping["status"] for mapping in joined["added"]] == ["approved"]
    index.update_selected(joined["added"])
    old_id = first["source_id"]
    old_b_file_source = indexed_file_source(index, b, old_id)

    # The second upload is approved on both networks, then network B's incremental write is
    # blocked inside the stand-in while it is in flight.
    page_upload(files, a, "second.md", REPLACEMENT_BODY.encode())
    pending_a = service.list_pending(a)
    pending_b = service.list_pending(b)
    # Approve through the service here so the release does not run the page's automatic
    # update: this test drives the incremental write itself in order to block and retry it.
    service.approve(a, library_id, pending_a[0]["source_id"], pending_a[0]["version"])
    service.approve(b, library_id, pending_b[0]["source_id"], pending_b[0]["version"])
    new_id = pending_a[0]["source_id"]
    snapshot_b = service.locate(b, library_id, source_id=new_id)
    assert len(fake.inserted) == 2  # one document per network so far, both for the old source

    fake.block_track = f"insert_{len(fake.inserted) + 1:04d}"
    try:
        with ThreadPoolExecutor(2) as workers:
            writing = workers.submit(index.index_source, b, library_id, new_id, snapshot_b)
            try:
                assert fake.track_entered.wait(5)
                # The write is genuinely in flight: its document already reached the stand-in.
                in_flight = next(
                    one["file_source"]
                    for one in fake.docs.values()
                    if one["file_source"] not in {indexed_file_source(index, a, old_id), old_b_file_source}
                )
                assert index.status(b)["state"] == "ready"
                # The other effective document stays answerable and citable.
                docs = served_document_of(index, fake, b, old_b_file_source)["documents"]
                assert [d["source_id"] for d in docs] == [old_id]
                cited, rejected = materials_of(query, fake, b, old_b_file_source)
                assert cited == [old_id] and rejected == []
                # Feeding the in-flight document for real: the build refuses it as pending and
                # the citation layer refuses it as outside the processed build.
                served = served_document_of(index, fake, b, in_flight)
                assert served["documents"] == []
                assert {item["reason"] for item in served["rejected"]} == {"document-pending"}
                cited, rejected = materials_of(query, fake, b, in_flight)
                assert cited == [] and set(rejected) == {"mapping-missing"}
            finally:
                fake.release_track.set()
            writing.result(timeout=10)
    finally:
        fake.block_track = None
        fake.release_track.set()
    new_b_file_source = indexed_file_source(index, b, new_id)
    assert len(served_document_of(index, fake, b, new_b_file_source)["documents"]) == 1

    # A single lost insert response is retried on its own: no full rebuild and no unrelated
    # upload. The injection answers the insert successfully but loses the response, as the
    # incremental suite's ``lost-response`` interruption does.
    before_failure = len(fake.inserted)
    original_insert = index.lightrag.insert_text

    def lost_insert(text, name):
        original_insert(text, name)
        raise LightRAGError("lost insert response")

    index.lightrag.insert_text = lost_insert
    with pytest.raises(LightRAGError):
        index.index_source(a, library_id, new_id, service.locate(a, library_id, source_id=new_id))
    index.lightrag.insert_text = original_insert
    restarted = NetworkIndexService(index.conninfo, index.libraries, index.lightrag)
    retried = restarted.index_source(a, library_id, new_id, service.locate(a, library_id, source_id=new_id))
    assert len(fake.inserted) == before_failure + 1  # exactly one upload succeeded, nothing else
    assert fake.deleted == []
    assert fake.inserted[-1]["file_source"] == retried["file_source"]
    for network in (a, b):
        report = index.status(network)["latest_build"]
        assert report["generation"] == 1  # incremental updates stayed inside the first generation
        assert report["documents_total"] == report["documents_succeeded"] == 2
    assert len({doc["file_source"] for doc in fake.inserted}) == 4  # old/new per network, no repeats


# -- acceptance: unbinding is refused; deleting network A keeps library, original and B ------


def test_unbind_refused_and_simulated_deletion_of_a_keeps_library_original_and_b(upload_world, request):
    db = request.getfixturevalue("network_db")
    files, index, service, a, fake = upload_world

    page_upload(files, a, "first.md", ORIGINAL_BODY.encode())
    library_id, first = upload_library_id(service, a)
    approve_through_page(files, a, first)
    b = service.create_network("beta")["id"]
    joined = service.select_library(b, library_id)
    assert [mapping["status"] for mapping in joined["added"]] == ["approved"]
    index.update_selected(joined["added"])
    b_file_source = indexed_file_source(index, b, first["source_id"])
    library_revision = files.get(f"{COLLECTION}/{library_id}").json()["revision"]

    # A cannot unbind its own default upload library.
    with pytest.raises(NetworkError) as refused:
        service.remove_library(a, library_id)
    assert refused.value.reason == "default-upload-library"
    assert service.default_upload_library(a)["library_id"] == library_id

    # In the isolated database only, the whole network A is deleted; nothing outside that
    # database is touched. The real user-facing deletion page is another ticket's (#482) work.
    with db.admin_connect() as conn:
        conn.execute("DELETE FROM public.network WHERE id = %s", (UUID(a),))
        assert conn.execute("SELECT count(*) FROM public.network").fetchone()[0] == 1

    # The library keeps its id, its list entry and its untouched original file.
    library = files.get(f"{COLLECTION}/{library_id}").json()
    assert library["revision"] == library_revision
    assert files.get(f"/page/libraries/{library_id}").status_code == 200
    raw_paths = original_files(files, library)
    assert any(ORIGINAL_MARKER in path.read_bytes().decode() for path in raw_paths)

    # B keeps its approval rows, its effective gate and its citation of the same original.
    assert service.list_pending(b) == []
    approved = service.list_mappings(b, status="approved")
    assert [mapping["source_id"] for mapping in approved] == [first["source_id"]]
    assert service.locate(b, library_id, source_id=first["source_id"]) == approved[0]
    assert service.source_approval(library_id, first["source_id"], first["version"])["effective"]
    docs = served_document_of(index, fake, b, b_file_source)["documents"]
    assert len(docs) == 1 and docs[0]["source_id"] == first["source_id"]
    # Calling on the deleted network fails instead of resolving to B's data.
    with pytest.raises(NetworkError, match="network-not-found"):
        service.remove_library(a, library_id)
