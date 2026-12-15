"""LL-F18 raw source ingestion into managed local storage (CP2 T01/T02; SRC-01–08).

Original bytes live under the service-owned source root, keyed by library and source UUID;
PostgreSQL keeps metadata only. Fixtures are synthetic; nothing here reads an evaluation corpus.
"""

import json
import pathlib
import socket
import time
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from types import SimpleNamespace
from uuid import UUID, uuid4

import httpx
import jsonschema
import psycopg
import pytest
from fastapi.testclient import TestClient

from conftest import (
    PREFIX,
    ROOT,
    UPLOAD_MEDIA,
    Service,
    assert_problem,
    assert_refuses_startup,
    files_under,
)
from lore_library.migrate import MIGRATIONS, apply, migration_files

SPEC = json.loads((ROOT / "specs/contracts/raw-source-ingestion.openapi.json").read_text())
KIND = "urn:lorelibrary:problem:"
MAX_BYTES = 1048576
SOURCE_COLUMNS = {
    "id",
    "library_id",
    "filename",
    "format",
    "version",
    "byte_size",
    "line_count",
    "sha256",
    "created_at",
}
SAMPLES = [
    ("研究.MD", "# 原文\r\n第二行\n".encode(), "md"),
    ("rows.csv", b'id,note\r\n1,"two\nlines"\r\n', "csv"),
    ("records.jsonl", '{"id":1,"text":"资料"}\r\n{"id":2}\n'.encode(), "jsonl"),
]


def deref(node):
    if isinstance(node, dict):
        if set(node) == {"$ref"}:
            value = SPEC
            for key in node["$ref"][2:].split("/"):
                value = value[key]
            return deref(value)
        return {key: deref(item) for key, item in node.items()}
    if isinstance(node, list):
        return [deref(item) for item in node]
    return node


def collection(library_id):
    return f"/v1/libraries/{library_id}/sources"


def upload(client, library_id, name, content, headers=UPLOAD_MEDIA):
    return client.post(collection(library_id), params={"filename": name}, content=content, headers=headers)


def columns(db, table):
    return {
        row[0]
        for row in db.execute(
            "SELECT column_name FROM information_schema.columns "
            "WHERE table_schema = 'public' AND table_name = %s",
            (table,),
        )
    }


def row_count(db, library_id):
    return db.execute("SELECT count(*) FROM raw_source WHERE library_id = %s", (library_id,)).fetchone()[0]


def stored_file(root, meta):
    """The one managed file whose key contains the source UUID; it lies under the library UUID."""
    matching = [path for path in files_under(root) if meta["id"] in pathlib.Path(path).parts]
    assert len(matching) == 1, (meta["id"], files_under(root))
    assert meta["library_id"] in pathlib.Path(matching[0]).parts, matching[0]
    return pathlib.Path(root) / matching[0]


def assert_source(meta, library_id, name, content, fmt):
    jsonschema.validate(meta, deref(SPEC["components"]["schemas"]["Source"]))
    assert meta["library_id"] == library_id
    assert meta["filename"] == name and meta["format"] == fmt and meta["version"] == 1
    assert meta["byte_size"] == len(content) and meta["sha256"] == sha256(content).hexdigest()


def assert_read(client, library_id, meta, content):
    item = f"{collection(library_id)}/{meta['id']}"
    assert client.get(item).json() == meta
    response = client.get(item + "/content")
    assert response.status_code == 200, response.text
    assert response.headers["content-type"].split(";")[0] == "application/octet-stream"
    assert response.content == content


@pytest.fixture
def owned_sources(libraries, content_cleanup):
    """Rows of libraries created by a test are removed by the authorized cleanup."""
    before = libraries._ids()
    yield
    content_cleanup([i for i in libraries._ids() - before if i in libraries.created])


@pytest.fixture
def store(disposable, tmp_path):
    """A fresh database, its own managed source root and one served instance."""
    d = disposable()
    assert apply(d.admin_dsn) == [path.stem for path in migration_files()]
    root = tmp_path / "source-root"
    root.mkdir()
    service = Service(d.runtime_dsn, env_overrides={"LORE_LIBRARY_SOURCE_ROOT": str(root)})
    service.start()
    try:
        yield SimpleNamespace(d=d, service=service, root=root, base=service.base_url, area=tmp_path)
    finally:
        service.stop()


class CommitIsLost:
    """A real connection whose commit is interrupted, as happens when the connection drops."""

    def __init__(self, conn, *, committed=False):
        self._conn = conn
        self.committed = committed
        self.commits = 0

    def __getattr__(self, name):
        return getattr(self._conn, name)

    def commit(self):
        self.commits += 1
        if self.committed:
            self._conn.commit()
        else:
            self._conn.rollback()
        self._conn.close()
        raise psycopg.OperationalError("connection lost during commit")


def partial_upload(port, library_id, body, declared, keep_open=True):
    """Send an upload head and part of its body directly over TCP."""
    sock = socket.create_connection(("127.0.0.1", port), timeout=25)
    head = (
        f"POST {collection(library_id)}?filename=slow.md HTTP/1.1\r\nHost: 127.0.0.1\r\n"
        "Content-Type: application/octet-stream\r\n"
        f"Content-Length: {declared}\r\n\r\n"
    ).encode()
    sock.sendall(head + body)
    return sock


# ---- T01/T02: schema, managed files and exact bytes ----------------------------


def test_upload_keeps_exact_originals_as_managed_files_with_metadata_only(
    libraries, source_root, owned_sources
):
    client, db = libraries.c, libraries.conn
    assert columns(db, "raw_source") == SOURCE_COLUMNS  # no byte column: bytes are not in PostgreSQL
    assert (
        db.execute(
            "SELECT count(*) FROM information_schema.columns WHERE table_schema = 'public' "
            "AND data_type = 'bytea'"
        ).fetchone()[0]
        == 0
    )
    library = libraries.create(PREFIX + "sources", "ingestion").json()
    before = set(files_under(source_root))
    metas = []
    for name, content, fmt in SAMPLES:
        response = upload(client, library["id"], name, content)
        assert response.status_code == 201, response.text
        meta = response.json()
        assert_source(meta, library["id"], name, content, fmt)
        assert response.headers["Location"] == f"{collection(library['id'])}/{meta['id']}"
        assert_read(client, library["id"], meta, content)
        path = stored_file(source_root, meta)
        assert path.read_bytes() == content and not path.is_symlink()
        for part in ("研究", "rows", "records"):  # the original filename is display metadata only
            assert part not in str(path.relative_to(source_root))
        metas.append(meta)
    # Equal name and bytes are ingested again as a separate source with its own file.
    name, content, fmt = SAMPLES[0]
    duplicate = upload(client, library["id"], name, content)
    assert duplicate.status_code == 201, duplicate.text
    assert_source(duplicate.json(), library["id"], name, content, fmt)
    assert duplicate.json()["id"] != metas[0]["id"]
    assert stored_file(source_root, duplicate.json()).read_bytes() == content
    metas.append(duplicate.json())
    assert set(files_under(source_root)) - before == {
        str(stored_file(source_root, meta).relative_to(source_root)) for meta in metas
    }
    page = client.get(collection(library["id"])).json()
    jsonschema.validate(page, deref(SPEC["components"]["schemas"]["SourcePage"]))
    assert [item["id"] for item in page["items"]] == [meta["id"] for meta in metas]
    assert page["next_offset"] is None
    # Ingestion does not touch library metadata, revision or timestamps.
    assert client.get(f"/v1/libraries/{library['id']}").json() == library


def test_originals_survive_a_new_service_process_unchanged(libraries, server, source_root, owned_sources):
    client = libraries.c
    library = libraries.create(PREFIX + "durable-sources").json()
    records = []
    for name, content, _ in SAMPLES:
        meta = upload(client, library["id"], name, content).json()
        records.append((meta, content))
    before = set(files_under(source_root))
    listed = client.get(collection(library["id"])).json()
    server.restart()
    assert client.get(collection(library["id"])).json() == listed
    for meta, content in records:
        assert_read(client, library["id"], meta, content)
    assert set(files_under(source_root)) == before


@pytest.mark.parametrize(
    "name,content,headers,status,kind",
    [
        ("", b"x", UPLOAD_MEDIA, 422, "invalid-input"),
        ("../x.md", b"x", UPLOAD_MEDIA, 422, "invalid-input"),
        ("a\\b.md", b"x", UPLOAD_MEDIA, 422, "invalid-input"),
        (".md", b"x", UPLOAD_MEDIA, 422, "invalid-input"),
        ("..md", b"x", UPLOAD_MEDIA, 422, "invalid-input"),
        ("x\u0001.md", b"x", UPLOAD_MEDIA, 422, "invalid-input"),
        ("x" * 253 + ".md", b"x", UPLOAD_MEDIA, 422, "invalid-input"),  # 256 characters: one over the limit
        ("x.pdf", b"x", UPLOAD_MEDIA, 415, "unsupported-media-type"),
        ("x.txt", b"x", UPLOAD_MEDIA, 415, "unsupported-media-type"),
        ("x", b"x", UPLOAD_MEDIA, 415, "unsupported-media-type"),
        ("x.md", b"x", {"Content-Type": "text/plain"}, 415, "unsupported-media-type"),
        ("x.md", b"x", {**UPLOAD_MEDIA, "Content-Encoding": "gzip"}, 415, "unsupported-media-type"),
        ("x.md", b"x", {**UPLOAD_MEDIA, "Content-Encoding": "identity"}, 201, None),
        ("x.md", b"", UPLOAD_MEDIA, 422, "invalid-input"),
        ("x.md", b"  \n", UPLOAD_MEDIA, 422, "invalid-input"),
        ("x.md", b"\xff", UPLOAD_MEDIA, 422, "invalid-input"),
        ("x.md", b"\xef\xbb\xbfx", UPLOAD_MEDIA, 422, "invalid-input"),
        ("x.md", b"a\x00b", UPLOAD_MEDIA, 422, "invalid-input"),
        ("x.md", b"x" * (MAX_BYTES + 1), UPLOAD_MEDIA, 413, "source-too-large"),
    ],
)
def test_invalid_uploads_are_rejected_without_rows_or_files(
    libraries, source_root, owned_sources, name, content, headers, status, kind
):
    client, db = libraries.c, libraries.conn
    library = libraries.create(PREFIX + "invalid").json()
    before = set(files_under(source_root))
    response = upload(client, library["id"], name, content, headers)
    if kind is None:  # control: the same input without the rejected property is accepted
        assert response.status_code == status, response.text
    else:
        assert_problem(response, status, KIND + kind)
    kept = {
        str(stored_file(source_root, item).relative_to(source_root))
        for item in client.get(collection(library["id"])).json()["items"]
    }
    assert set(files_under(source_root)) - before == kept
    assert row_count(db, library["id"]) == (1 if kind is None else 0)


@pytest.mark.parametrize(
    "name,content,fmt",
    [
        ("x.csv", b"a,b\n1\n", "csv"),
        ("x.csv", b'a,b\n1,"unterminated\n', "csv"),
        ("x.jsonl", b'{"id":1}\n{', "jsonl"),
        ("x.jsonl", b"[]\n", "jsonl"),
        ("X.JSONL", b'{"a":1}\n\n{"a":2}', "jsonl"),
    ],
)
def test_csv_and_jsonl_are_plain_utf8_text_without_structural_parsing(
    libraries, owned_sources, name, content, fmt
):
    client = libraries.c
    library = libraries.create(PREFIX + "loose").json()
    response = upload(client, library["id"], name, content)
    assert response.status_code == 201, response.text
    assert_source(response.json(), library["id"], name, content, fmt)
    assert_read(client, library["id"], response.json(), content)


def test_size_cap_bounds_declared_and_streamed_bodies(libraries, source_root, owned_sources):
    client, db = libraries.c, libraries.conn
    library = libraries.create(PREFIX + "size-cap").json()
    before = set(files_under(source_root))
    exact = b"x" * MAX_BYTES
    meta = upload(client, library["id"], "max.md", exact).json()
    assert_source(meta, library["id"], "max.md", exact, "md")
    assert_read(client, library["id"], meta, exact)
    streamed = upload(client, library["id"], "over.md", iter([exact, b"x"]))  # no Content-Length
    assert_problem(streamed, 413, KIND + "source-too-large")
    # An unbounded stream is cut off: far less than everything the client could send is consumed.
    consumed = 0

    def unbounded():
        nonlocal consumed
        for _ in range(256):  # 16 MiB in 64 KiB chunks
            consumed += 1
            yield b"x" * 65536

    try:
        response = upload(client, library["id"], "flood.md", unbounded())
    except httpx.TransportError:
        response = None  # the service closed the connection once it had enough
    else:
        assert_problem(response, 413, KIND + "source-too-large")
    assert consumed < 256, consumed
    assert row_count(db, library["id"]) == 1
    assert set(files_under(source_root)) - before == {
        str(stored_file(source_root, meta).relative_to(source_root))
    }


def test_body_receipt_has_a_real_total_deadline(libraries, server, source_root, owned_sources):
    """A body that stops arriving is answered 408 after the 15-second deadline, with nothing stored."""
    db = libraries.conn
    library = libraries.create(PREFIX + "slow-body").json()
    before = set(files_under(source_root))
    started = time.monotonic()
    sock = partial_upload(server.port, library["id"], b"par", declared=10)
    try:
        head = sock.recv(1024)
    finally:
        sock.close()
    assert head.startswith(b"HTTP/1.1 408"), head
    assert 14 <= time.monotonic() - started <= 22
    assert row_count(db, library["id"]) == 0
    time.sleep(0.5)  # a late or discarded body leaves no temporary or final file behind
    assert set(files_under(source_root)) == before


def test_body_receipt_deadline_is_enforced_from_admission(disposable, monkeypatch, tmp_path):
    """The same deadline through a controlled clock seam: a slowly delivered body is not accepted."""
    d = disposable()
    apply(d.admin_dsn)
    root = tmp_path / "source-root"
    root.mkdir()
    monkeypatch.setenv("LORE_LIBRARY_DATABASE_URL", d.runtime_dsn)
    monkeypatch.setenv("LORE_LIBRARY_SOURCE_ROOT", str(root))
    from lore_library import knowledge_api
    from lore_library.app import create_app

    monkeypatch.setattr(knowledge_api, "UPLOAD_DEADLINE", 0.5, raising=False)

    def slow_body():
        yield b"first"
        time.sleep(2.0)
        yield b"second"

    with TestClient(create_app(knowledge=False)) as client:
        library = client.post("/v1/libraries", json={"name": "deadline"}).json()
        response = client.post(
            collection(library["id"]),
            params={"filename": "slow.md"},
            content=slow_body(),
            headers=UPLOAD_MEDIA,
        )
        assert_problem(response, 408, KIND + "upload-timeout")
        assert client.get(collection(library["id"])).json() == {"items": [], "next_offset": None}
    assert files_under(root) == []


def test_client_disconnect_leaves_no_source_or_temporary_file(libraries, server, source_root, owned_sources):
    client, db = libraries.c, libraries.conn
    library = libraries.create(PREFIX + "disconnect").json()
    meta = upload(client, library["id"], "keep.md", b"kept\n").json()
    before = set(files_under(source_root))
    sock = partial_upload(server.port, library["id"], b"dis", declared=100)
    sock.close()  # the client goes away mid-body
    time.sleep(1.0)
    assert row_count(db, library["id"]) == 1
    assert set(files_under(source_root)) == before
    assert_read(client, library["id"], meta, b"kept\n")


def test_sources_are_scoped_to_their_library_and_survive_archive(libraries, owned_sources):
    client = libraries.c
    first = libraries.create(PREFIX + "owner-a", "a").json()
    second = libraries.create(PREFIX + "owner-b", "b").json()
    meta = upload(client, first["id"], "a.md", b"x").json()
    foreign = f"{collection(second['id'])}/{meta['id']}"
    assert_problem(client.get(foreign), 404, KIND + "source-not-found")
    assert_problem(client.get(foreign + "/content"), 404, KIND + "source-not-found")
    assert client.get(collection(second["id"])).json() == {"items": [], "next_offset": None}
    assert_problem(client.get(f"{collection(first['id'])}/{uuid4()}"), 404, KIND + "source-not-found")
    assert_problem(client.get(f"{collection(first['id'])}/not-a-uuid"), 422, KIND + "invalid-input")
    unknown = str(uuid4())
    assert_problem(upload(client, unknown, "a.md", b"x"), 404, KIND + "library-not-found")
    assert_problem(client.get(collection(unknown)), 404, KIND + "library-not-found")
    url = f"/v1/libraries/{first['id']}"
    assert client.post(url + "/archive", headers={"If-Match": '"1"'}).status_code == 200
    assert_problem(upload(client, first["id"], "b.md", b"x"), 409, KIND + "library-archived")
    assert_read(client, first["id"], meta, b"x")
    assert client.get(collection(first["id"])).json()["items"] == [meta]
    assert client.post(url + "/restore", headers={"If-Match": '"2"'}).status_code == 200
    assert upload(client, first["id"], "b.md", b"x").status_code == 201


def test_source_listing_pages_in_creation_order(libraries, owned_sources):
    client = libraries.c
    library = libraries.create(PREFIX + "pages").json()
    ids = [upload(client, library["id"], f"f{index}.md", b"x").json()["id"] for index in range(3)]
    url = collection(library["id"])
    first = client.get(url, params={"limit": 2}).json()
    assert [item["id"] for item in first["items"]] == ids[:2] and first["next_offset"] == 2
    last = client.get(url, params={"limit": 2, "offset": 2}).json()
    assert [item["id"] for item in last["items"]] == ids[2:] and last["next_offset"] is None
    for params in ({"limit": 0}, {"limit": 101}, {"offset": -1}, {"limit": 1.5}):
        assert_problem(client.get(url, params=params), 422, KIND + "invalid-input")
    assert_problem(client.get(url + "?limit=1&limit=2"), 422, KIND + "invalid-input")


def test_concurrent_uploads_and_archive_are_all_or_nothing(libraries, source_root, owned_sources):
    """Upload serializes with archive on the library row: a source is either stored twice or never."""
    client, db = libraries.c, libraries.conn
    library = libraries.create(PREFIX + "race").json()
    url = f"/v1/libraries/{library['id']}"

    def archive_later():
        time.sleep(0.05)  # the uploads take the library row lock first
        return client.post(url + "/archive", headers={"If-Match": '"1"'})

    with ThreadPoolExecutor(max_workers=9) as pool:
        uploads = [
            pool.submit(upload, client, library["id"], f"r{index}.md", b"racing\n") for index in range(8)
        ]
        archive = pool.submit(archive_later)
        assert archive.result().status_code == 200
        responses = [future.result() for future in uploads]
    assert client.get(url).json()["status"] == "archived"
    assert {response.status_code for response in responses} <= {201, 409}
    stored = [response.json() for response in responses if response.status_code == 201]
    for response in responses:
        if response.status_code == 409:
            assert_problem(response, 409, KIND + "library-archived")
    listed = [item["id"] for item in client.get(collection(library["id"])).json()["items"]]
    assert sorted(listed) == sorted(meta["id"] for meta in stored)
    assert row_count(db, library["id"]) == len(stored)
    for meta in stored:  # each committed row has exactly its file
        assert stored_file(source_root, meta).read_bytes() == b"racing\n"
    assert sum(1 for path in files_under(source_root) if library["id"] in pathlib.Path(path).parts) == (
        len(stored)
    )


def test_orphan_bytes_are_never_a_source(libraries, source_root, owned_sources):
    client = libraries.c
    library = libraries.create(PREFIX + "orphan").json()
    meta = upload(client, library["id"], "real.md", b"real\n").json()
    final = stored_file(source_root, meta)
    (final.parent / f"{uuid4()}.md").write_bytes(b"unreferenced\n")  # left by a crash or failed cleanup
    (source_root / f"{uuid4()}.part").write_bytes(b"temporary\n")
    assert client.get(collection(library["id"])).json()["items"] == [meta]
    assert_problem(client.get(f"{collection(library['id'])}/{uuid4()}"), 404, KIND + "source-not-found")
    assert_read(client, library["id"], meta, b"real\n")


# ---- T02: storage integrity, path safety and failure outcomes -------------------


@pytest.mark.admin
def test_missing_altered_or_truncated_original_fails_closed_without_paths(store):
    c = httpx.Client(base_url=store.base, timeout=20)
    library = c.post("/v1/libraries", json={"name": "integrity"}).json()
    meta = upload(c, library["id"], "keep.md", b"kept bytes\n").json()
    item = f"{collection(library['id'])}/{meta['id']}"
    path = stored_file(store.root, meta)
    original = path.read_bytes()
    for damaged in (None, b"lost\n", b"kept bytez"):  # missing, truncated, altered at equal size
        saved = path.read_bytes()
        if damaged is None:
            path.unlink()
        else:
            path.write_bytes(damaged)
        response = c.get(item + "/content")
        assert_problem(response, 500, KIND + "source-integrity-failure")
        assert str(store.root) not in response.text and original not in response.content
        assert c.get(item).json() == meta  # metadata stays readable for diagnosis
        resolution = c.post(
            f"/v1/libraries/{library['id']}/sources/resolve",
            json={"source_ref": {"source_id": meta["id"], "start_line": 1, "end_line": 1}},
        )
        assert resolution.status_code == 200 and "text" not in resolution.json(), resolution.text
        assert resolution.json()["status"] == "failed" and resolution.json()["content_hash_verified"] is False
        path.write_bytes(saved)
    path.write_bytes(original)
    assert c.get(item + "/content").content == original


@pytest.mark.admin
def test_symlinked_storage_components_are_rejected(store):
    c = httpx.Client(base_url=store.base, timeout=20)
    library = c.post("/v1/libraries", json={"name": "symlink"}).json()
    meta = upload(c, library["id"], "a.md", b"original\n").json()
    final = stored_file(store.root, meta)
    if final.parent == store.root:
        pytest.skip("flat layout: no intermediate path component can be redirected")
    outside = store.area / "outside"
    final.parent.rename(outside)
    final.parent.symlink_to(outside, target_is_directory=True)
    response = c.get(f"{collection(library['id'])}/{meta['id']}/content")
    assert response.status_code == 500, response.text  # a redirected path is not trusted storage
    assert str(store.root) not in response.text
    again = upload(c, library["id"], "b.md", b"redirected\n")
    assert again.status_code >= 500, again.text  # nothing is published through the link
    assert sorted(path.name for path in outside.iterdir()) == [final.name]


@pytest.mark.admin
def test_existing_original_file_is_never_replaced(disposable, monkeypatch, tmp_path):
    """Even a colliding source identity cannot overwrite committed bytes."""
    d = disposable()
    apply(d.admin_dsn)
    root = tmp_path / "source-root"
    root.mkdir()
    monkeypatch.setenv("LORE_LIBRARY_DATABASE_URL", d.runtime_dsn)
    monkeypatch.setenv("LORE_LIBRARY_SOURCE_ROOT", str(root))
    from lore_library import sources
    from lore_library.app import create_app

    with TestClient(create_app(knowledge=False)) as client:
        library = client.post("/v1/libraries", json={"name": "collision"}).json()
        first = upload(client, library["id"], "same.md", b"first\n")
        assert first.status_code == 201, first.text
        monkeypatch.setattr(sources, "uuid4", lambda: UUID(first.json()["id"]))
        second = upload(client, library["id"], "same.md", b"second\n")
        assert second.status_code >= 400, second.text
        assert str(root) not in second.text
        item = f"{collection(library['id'])}/{first.json()['id']}"
        assert client.get(item + "/content").content == b"first\n"
        assert client.get(collection(library["id"])).json()["items"] == [first.json()]
    assert len(files_under(root)) == 1


@pytest.mark.admin
def test_failed_metadata_insert_rolls_back_without_file(store):
    c = httpx.Client(base_url=store.base, timeout=20)
    library = c.post("/v1/libraries", json={"name": "rollback"}).json()
    upload(c, library["id"], "keep.md", b"y")
    before = set(files_under(store.root))
    with store.d.admin_connect() as admin:
        admin.execute("ALTER TABLE raw_source ADD CONSTRAINT reject_name CHECK (filename <> 'reject.md')")
    try:
        assert_problem(upload(c, library["id"], "reject.md", b"z"), 500, KIND + "internal-error")
    finally:
        with store.d.admin_connect() as admin:
            admin.execute("ALTER TABLE raw_source DROP CONSTRAINT reject_name")
    assert set(files_under(store.root)) == before  # no final and no temporary file of the failed request
    assert len(c.get(collection(library["id"])).json()["items"]) == 1
    assert upload(c, library["id"], "recovery.md", b"z").status_code == 201


@pytest.mark.admin
@pytest.mark.parametrize("committed", [False, True])
def test_unknown_commit_outcome_retains_the_published_file_and_is_not_replayed(
    disposable, monkeypatch, tmp_path, committed
):
    d = disposable()
    apply(d.admin_dsn)
    root = tmp_path / "source-root"
    root.mkdir()
    monkeypatch.setenv("LORE_LIBRARY_DATABASE_URL", d.runtime_dsn)
    monkeypatch.setenv("LORE_LIBRARY_SOURCE_ROOT", str(root))
    from lore_library.app import create_app

    armed, lost = False, []

    def connect():
        conn = psycopg.connect(d.runtime_dsn)
        if armed:
            lost.append(CommitIsLost(conn, committed=committed))
            return lost[-1]
        return conn

    with TestClient(create_app(connect=connect, knowledge=False)) as client:
        library = client.post("/v1/libraries", json={"name": "unknown"}).json()
        armed = True
        response = upload(client, library["id"], "uncertain.md", b"maybe\n")
        armed = False
        problem = assert_problem(response, 503, KIND + "commit-outcome-unknown")
        assert problem["type"].endswith("commit-outcome-unknown")
        assert sum(wrapper.commits for wrapper in lost) == 1
        time.sleep(0.5)
        page = client.get(collection(library["id"])).json()
        assert page["next_offset"] is None
        if committed:
            assert len(page["items"]) == 1
            meta = page["items"][0]
            assert meta["filename"] == "uncertain.md"
            assert_read(client, library["id"], meta, b"maybe\n")
        else:
            assert page == {"items": [], "next_offset": None}
    # Both actual outcomes keep the one published file and never replay the insert.
    assert [path.read_bytes() for path in root.rglob("*") if not path.is_dir()] == [b"maybe\n"]
    with d.runtime_connect() as runtime:
        assert runtime.execute("SELECT count(*) FROM raw_source").fetchone()[0] == int(committed)


# ---- T02: configured root and F17-only operation --------------------------------


def test_without_source_root_f17_and_metadata_stay_available(disposable):
    d = disposable()
    apply(d.admin_dsn)
    service = Service(d.runtime_dsn)  # no LORE_LIBRARY_SOURCE_ROOT: nothing is chosen silently
    service.start()
    try:
        with httpx.Client(base_url=service.base_url, timeout=20) as c:
            library = c.post("/v1/libraries", json={"name": "f17-only"}).json()
            assert c.get(f"/v1/libraries/{library['id']}").json() == library
            assert c.get(collection(library["id"])).json() == {"items": [], "next_offset": None}
            url = f"/v1/libraries/{library['id']}"
            for response in (
                upload(c, library["id"], "a.md", b"x"),
                c.post(
                    url + "/sources/resolve",
                    json={"source_ref": {"source_id": str(uuid4()), "start_line": 1, "end_line": 1}},
                ),
                c.post(url + "/search", json={"query": "x"}),
            ):
                assert_problem(response, 503, KIND + "persistence-unavailable")
            assert c.get(url + "/wiki").json() == {"items": []}
            assert_problem(c.post(url + "/ask", json={"question": "who?"}), 503, None)
    finally:
        service.stop()


@pytest.mark.admin
@pytest.mark.parametrize("shape", ["file", "missing", "symlink", "unwritable"])
def test_invalid_configured_source_root_refuses_startup(disposable, tmp_path, shape):
    d = disposable()
    apply(d.admin_dsn)
    real = tmp_path / "real-root"
    real.mkdir()
    target = {
        "file": tmp_path / "not-a-directory",
        "missing": tmp_path / "absent",
        "symlink": tmp_path / "link",
        "unwritable": real,
    }[shape]
    if shape == "file":
        target.write_text("not a directory")
    if shape == "symlink":
        target.symlink_to(real, target_is_directory=True)
    if shape == "unwritable":
        real.chmod(0o500)
    try:
        service = Service(d.runtime_dsn, env_overrides={"LORE_LIBRARY_SOURCE_ROOT": str(target)})
        assert_refuses_startup(service)
        assert files_under(real) == []
    finally:
        real.chmod(0o700)
    control = Service(d.runtime_dsn, env_overrides={"LORE_LIBRARY_SOURCE_ROOT": str(real)})
    control.start()
    control.stop()


# ---- T01: migrations and least authority ----------------------------------------


def privileges(conn, table):
    return {
        privilege
        for privilege in ("SELECT", "INSERT", "UPDATE", "DELETE", "TRUNCATE")
        if conn.execute("SELECT has_table_privilege(%s, %s)", (f"public.{table}", privilege)).fetchone()[0]
    }


@pytest.mark.admin
def test_fresh_database_migrates_with_metadata_only_schema_and_least_authority(disposable):
    d = disposable()
    assert apply(d.admin_dsn) == [path.stem for path in migration_files()]
    assert apply(d.admin_dsn) == []  # repeated migration is a no-op
    with d.runtime_connect() as runtime:
        tables = {
            r[0] for r in runtime.execute("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")
        }
        assert {"library", "raw_source", "wiki_article", "schema_migration"} <= tables
        columns_ = dict(
            runtime.execute(
                "SELECT column_name, data_type FROM information_schema.columns "
                "WHERE table_schema = 'public' AND table_name = 'raw_source'"
            ).fetchall()
        )
        assert set(columns_) == SOURCE_COLUMNS and "bytea" not in columns_.values()
        assert privileges(runtime, "raw_source") == {"SELECT", "INSERT"}  # originals are immutable
        assert {"SELECT", "INSERT", "UPDATE", "DELETE"} <= privileges(runtime, "library")
        assert {"SELECT", "INSERT", "UPDATE", "DELETE"} <= privileges(runtime, "wiki_article")
        for statement in (
            "UPDATE raw_source SET filename = 'changed.md'",
            "DELETE FROM raw_source",
            "TRUNCATE raw_source",
            "ALTER TABLE raw_source ADD COLUMN forbidden int",
            "ALTER TABLE wiki_article ADD COLUMN forbidden int",
            "DELETE FROM schema_migration",
        ):
            with psycopg.connect(d.runtime_dsn) as denied:  # a real statement, not a privilege lookup
                with pytest.raises(psycopg.errors.InsufficientPrivilege):
                    denied.execute(statement)
    with d.admin_connect() as admin:
        admin.execute("ALTER TABLE raw_source DROP COLUMN line_count")
    assert_refuses_startup(Service(d.runtime_dsn))


@pytest.mark.admin
def test_upgrade_from_accepted_f17_preserves_library_and_history(disposable, tmp_path):
    d = disposable()
    initial = MIGRATIONS / "0001_library.sql"
    (tmp_path / initial.name).write_bytes(initial.read_bytes())
    assert apply(d.admin_dsn, migrations_dir=tmp_path) == ["0001_library"]
    library_id = uuid4()
    with d.admin_connect() as admin:
        admin.execute("INSERT INTO library (id, name) VALUES (%s,'existing')", (library_id,))
        before = admin.execute("SELECT * FROM library WHERE id = %s", (library_id,)).fetchone()
        ledger = admin.execute("SELECT * FROM schema_migration ORDER BY version").fetchall()
    upgraded = apply(d.admin_dsn)
    assert upgraded == ["0002_raw_source", "0003_wiki_article", "0004_personal_lifecycle"]
    assert apply(d.admin_dsn) == []
    with d.admin_connect() as admin:
        assert admin.execute("SELECT * FROM library WHERE id = %s", (library_id,)).fetchone() == before
        after = admin.execute(
            "SELECT * FROM schema_migration WHERE version = %s", ("0001_library",)
        ).fetchone()
    assert after == ledger[0]
    assert MIGRATIONS.joinpath("0001_library.sql").read_bytes() == initial.read_bytes()
    root = tmp_path / "source-root"
    root.mkdir()
    service = Service(d.runtime_dsn, env_overrides={"LORE_LIBRARY_SOURCE_ROOT": str(root)})
    service.start()
    try:
        with httpx.Client(base_url=service.base_url, timeout=20) as client:
            library = client.get(f"/v1/libraries/{library_id}").json()
            created = upload(client, library["id"], "after.md", b"x")
            assert created.status_code == 201, created.text
            assert_read(client, library["id"], created.json(), b"x")
    finally:
        service.stop()


@pytest.mark.parametrize(
    "method,path_template,body",
    [
        ("get", "/wiki", None),
        ("get", "/wiki/01-notes.md", None),
        ("post", "/wiki/generate", None),
        ("get", "/index", None),
        ("post", "/index", None),
        ("post", "/search", {"query": "x"}),
        (
            "post",
            "/sources/resolve",
            {"source_ref": {"source_id": str(uuid4()), "start_line": 1, "end_line": 1}},
        ),
        ("post", "/ask", {"question": "who?"}),
    ],
)
def test_malformed_library_uuid_is_invalid_input_on_every_knowledge_route(
    libraries, method, path_template, body
):
    route = "/v1/libraries/{library_id}" + path_template
    response = libraries.c.request(method.upper(), route.format(library_id="not-a-uuid"), json=body)
    assert_problem(response, 422, KIND + "invalid-input")
    unknown = route.format(library_id=str(uuid4()))
    assert libraries.c.request(method.upper(), unknown, json=body).status_code == 404
