"""LL-F18 protected source-ingestion integration regressions (SRC-01–08)."""

import json
from hashlib import sha256
from pathlib import Path
from uuid import uuid4

import httpx
import jsonschema
import psycopg
import pytest
from openapi_spec_validator import validate as validate_spec

from conftest import Service, assert_problem
from lore_library.migrate import MIGRATIONS, apply

ROOT = Path(__file__).resolve().parents[1]
SPEC = json.loads((ROOT / "specs/contracts/raw-source-ingestion.openapi.json").read_text())
MEDIA = {"Content-Type": "application/octet-stream"}
PREFIX = "urn:lorelibrary:problem:"
MAX_BYTES = 1048576


def deref(node):
    if isinstance(node, dict):
        if set(node) == {"$ref"}:
            value = SPEC
            for key in node["$ref"][2:].split("/"):
                value = value[key]
            return deref(value)
        return {key: deref(value) for key, value in node.items()}
    if isinstance(node, list):
        return [deref(value) for value in node]
    return node


def test_source_contract_and_examples():
    assert SPEC["openapi"] == "3.1.0"
    validate_spec(SPEC)
    seen = 0
    for item in SPEC["paths"].values():
        for method, operation in item.items():
            if method not in ("get", "post"):
                continue
            for response in operation["responses"].values():
                for content in response.get("content", {}).values():
                    values = [v["value"] for v in content.get("examples", {}).values()]
                    if "example" in content:
                        values.append(content["example"])
                    for value in values:
                        jsonschema.validate(value, deref(content["schema"]))
                        seen += 1
                for header in response.get("headers", {}).values():
                    if "example" in header:
                        jsonschema.validate(header["example"], deref(header["schema"]))
                        seen += 1
    assert seen > 0


@pytest.fixture
def store(disposable):
    d = disposable()
    apply(d.admin_dsn)
    service = Service(d.runtime_dsn)
    service.start()
    try:
        yield d, service
    finally:
        service.stop()


def new_library(client, name="sources"):
    response = client.post("/v1/libraries", json={"name": name})
    assert response.status_code == 201, response.text
    return response.json()


def collection(library):
    return f"/v1/libraries/{library['id']}/sources"


def upload(client, library, name, content, headers=None):
    return client.post(
        collection(library),
        params={"filename": name},
        content=content,
        headers=MEDIA if headers is None else headers,
    )


def check_created(response, library, filename, content):
    assert response.status_code == 201, response.text
    meta = response.json()
    jsonschema.validate(meta, deref(SPEC["components"]["schemas"]["Source"]))
    assert meta["library_id"] == library["id"]
    assert meta["filename"] == filename
    assert meta["format"] == filename.rsplit(".", 1)[1].lower()
    assert meta["version"] == 1
    assert meta["sha256"] == sha256(content).hexdigest()
    assert meta["byte_size"] == len(content)
    assert response.headers["Location"] == f"{collection(library)}/{meta['id']}"
    return meta


def check_read(client, library, meta, content):
    item = f"{collection(library)}/{meta['id']}"
    assert client.get(item).json() == meta
    response = client.get(item + "/content")
    assert response.status_code == 200
    assert response.headers["content-type"].split(";")[0] == "application/octet-stream"
    assert response.content == content


def check_error(response, status, kind):
    assert_problem(response, status, PREFIX + kind)


@pytest.mark.admin
def test_original_bytes_metadata_duplicates_and_restart(store):
    d, service = store
    samples = [
        ("研究.MD", "# 原文\r\n第二行\n".encode()),
        ("rows.csv", b'id,note\r\n1,"two\nlines"\r\n'),
        ("records.jsonl", '{"id":1,"text":"资料"}\r\n{"id":2}\n'.encode()),
    ]
    with httpx.Client(base_url=service.base_url, timeout=20) as client:
        library = new_library(client)
        records = []
        for name, content in samples:
            meta = check_created(upload(client, library, name, content), library, name, content)
            check_read(client, library, meta, content)
            with d.runtime_connect() as conn:
                row = conn.execute(
                    "SELECT library_id::text, content, sha256, byte_size FROM raw_source WHERE id = %s",
                    (meta["id"],),
                ).fetchone()
            assert row == (library["id"], content, sha256(content).hexdigest(), len(content))
            records.append((meta, content))
        name, content = samples[0]
        duplicate = check_created(upload(client, library, name, content), library, name, content)
        assert duplicate["id"] != records[0][0]["id"]
        records.append((duplicate, content))
        page = client.get(collection(library)).json()
        assert set(page) == {"items", "next_offset"}
        assert {item["id"] for item in page["items"]} == {meta["id"] for meta, _ in records}
        assert page["next_offset"] is None
        for item in page["items"]:
            jsonschema.validate(item, deref(SPEC["components"]["schemas"]["Source"]))
        assert client.get(f"/v1/libraries/{library['id']}").json() == library
    service.restart()
    with httpx.Client(base_url=service.base_url, timeout=20) as client:
        for meta, content in records:
            check_read(client, library, meta, content)


@pytest.mark.admin
def test_input_validation_and_size(store):
    d, service = store
    invalid = [
        ("", b"x", MEDIA, 422, "invalid-input"),
        ("../x.md", b"x", MEDIA, 422, "invalid-input"),
        ("a\\b.md", b"x", MEDIA, 422, "invalid-input"),
        (".md", b"x", MEDIA, 422, "invalid-input"),
        ("x.pdf", b"x", MEDIA, 422, "invalid-input"),
        ("x.md", b"x", {"Content-Type": "text/plain"}, 415, "unsupported-media-type"),
        ("x.md", b"x", {**MEDIA, "Content-Encoding": "gzip"}, 415, "unsupported-media-type"),
        ("x.md", b"", MEDIA, 422, "invalid-input"),
        ("x.md", b"  \n", MEDIA, 422, "invalid-input"),
        ("x.md", b"\xff", MEDIA, 422, "invalid-input"),
        ("x.md", b"\xef\xbb\xbfx", MEDIA, 422, "invalid-input"),
        ("x.md", b"a\x00b", MEDIA, 422, "invalid-input"),
        ("x.csv", b"a,b\n1\n", MEDIA, 422, "invalid-input"),
        ("x.csv", b'a,b\n1,"unterminated\n', MEDIA, 422, "invalid-input"),
        ("x.csv", b"a,a\n1,2\n", MEDIA, 422, "invalid-input"),
        ("x.csv", b"a,b\n", MEDIA, 422, "invalid-input"),
        ("x.jsonl", b'{"id":1}\n{', MEDIA, 422, "invalid-input"),
        ("x.jsonl", b"[]\n", MEDIA, 422, "invalid-input"),
        ("x.jsonl", b'{"a":NaN}\n', MEDIA, 422, "invalid-input"),
        ("x.jsonl", b'{"a":1}\n\n{"a":2}', MEDIA, 422, "invalid-input"),
        ("x.md", b"x" * (MAX_BYTES + 1), MEDIA, 413, "source-too-large"),
    ]
    with httpx.Client(base_url=service.base_url, timeout=20) as client:
        library = new_library(client)
        for name, content, headers, status, kind in invalid:
            check_error(upload(client, library, name, content, headers), status, kind)
        for params in ({}, {"filename": "x.md", "owner": "forged"}, [("filename", "x.md")] * 2):
            response = client.post(collection(library), params=params, content=b"x", headers=MEDIA)
            check_error(response, 422, "invalid-input")
        response = upload(client, library, "stream.md", iter([b"x" * MAX_BYTES, b"x"]))
        check_error(response, 413, "source-too-large")
        with d.runtime_connect() as conn:
            assert conn.execute("SELECT count(*) FROM raw_source").fetchone()[0] == 0
        content = b"x" * MAX_BYTES
        meta = check_created(upload(client, library, "max.md", content), library, "max.md", content)
        check_read(client, library, meta, content)


@pytest.mark.admin
def test_library_scope_and_lifecycle(store):
    _, service = store
    with httpx.Client(base_url=service.base_url, timeout=20) as client:
        first = new_library(client, "first")
        second = new_library(client, "second")
        meta = check_created(upload(client, first, "a.md", b"x"), first, "a.md", b"x")
        wrong_item = f"{collection(second)}/{meta['id']}"
        check_error(client.get(wrong_item), 404, "source-not-found")
        check_error(client.get(wrong_item + "/content"), 404, "source-not-found")
        assert client.get(collection(second)).json() == {"items": [], "next_offset": None}
        check_error(client.get(f"{collection(first)}/{uuid4()}"), 404, "source-not-found")
        check_error(client.get(f"{collection(first)}/invalid"), 422, "invalid-input")
        unknown = {"id": str(uuid4())}
        check_error(upload(client, unknown, "a.md", b"x"), 404, "library-not-found")
        check_error(client.get(collection(unknown)), 404, "library-not-found")
        library_url = f"/v1/libraries/{first['id']}"
        archived = client.post(library_url + "/archive", headers={"If-Match": '"1"'})
        assert archived.status_code == 200
        check_error(upload(client, first, "a.md", b"x"), 409, "library-archived")
        check_read(client, first, meta, b"x")
        assert client.get(collection(first)).json()["items"] == [meta]
        restored = client.post(library_url + "/restore", headers={"If-Match": '"2"'})
        assert restored.status_code == 200
        check_created(upload(client, first, "a.md", b"x"), first, "a.md", b"x")
        assert client.get(library_url).json() == restored.json()


@pytest.mark.admin
def test_stable_source_pages(store):
    d, service = store
    with httpx.Client(base_url=service.base_url, timeout=20) as client:
        library = new_library(client)
        other = new_library(client, "other")
        check_created(upload(client, library, "seed.md", b"x"), library, "seed.md", b"x")
        check_created(upload(client, other, "other.md", b"x"), other, "other.md", b"x")
        with d.admin_connect() as conn:
            for _ in range(52):
                conn.execute(
                    "INSERT INTO raw_source (id, library_id, filename, format, version, "
                    "byte_size, sha256, content, created_at) "
                    "VALUES (%s,%s,'tie.md','md',1,1,%s,%s,'2025-01-01T00:00:00Z')",
                    (uuid4(), library["id"], sha256(b"x").hexdigest(), b"x"),
                )
            expected = [
                row[0]
                for row in conn.execute(
                    "SELECT id::text FROM raw_source WHERE library_id = %s ORDER BY created_at, id",
                    (library["id"],),
                )
            ]
        first = client.get(collection(library)).json()
        assert len(first["items"]) == 50 and first["next_offset"] == 50
        assert [row["id"] for row in first["items"]] == expected[:50]
        assert client.get(collection(library), params={"limit": 50}).json() == first
        last = client.get(collection(library), params={"offset": 50}).json()
        assert [row["id"] for row in last["items"]] == expected[50:]
        assert last["next_offset"] is None
        for params in ({"limit": 0}, {"limit": 101}, {"offset": -1}):
            check_error(client.get(collection(library), params=params), 422, "invalid-input")


@pytest.mark.admin
def test_failed_insert_and_integrity_read(store):
    d, service = store
    with httpx.Client(base_url=service.base_url, timeout=20) as client:
        library = new_library(client)
        meta = check_created(upload(client, library, "keep.md", b"x"), library, "keep.md", b"x")
        with d.admin_connect() as conn:
            conn.execute("ALTER TABLE raw_source ADD CHECK (filename <> 'reject.md')")
        check_error(upload(client, library, "reject.md", b"y"), 500, "internal-error")
        with d.admin_connect() as conn:
            assert conn.execute("SELECT count(*) FROM raw_source").fetchone()[0] == 1
            conn.execute("UPDATE raw_source SET content = %s WHERE id = %s", (b"z", meta["id"]))
        item = f"{collection(library)}/{meta['id']}"
        check_error(client.get(item + "/content"), 500, "source-integrity-failure")
        assert client.get(item).json() == meta
        check_created(upload(client, library, "recovery.md", b"y"), library, "recovery.md", b"y")


@pytest.mark.admin
def test_upgrade_from_f17_preserves_library_and_history(disposable, tmp_path):
    d = disposable()
    initial = MIGRATIONS / "0001_library.sql"
    (tmp_path / initial.name).write_bytes(initial.read_bytes())
    assert apply(d.admin_dsn, migrations_dir=tmp_path) == ["0001_library"]
    library_id = uuid4()
    with d.admin_connect() as conn:
        conn.execute("INSERT INTO library (id, name) VALUES (%s,'existing')", (library_id,))
        before = conn.execute("SELECT * FROM library WHERE id = %s", (library_id,)).fetchone()
        ledger = conn.execute("SELECT * FROM schema_migration WHERE version='0001_library'").fetchone()
    upgraded = apply(d.admin_dsn)
    assert len(upgraded) == 1 and upgraded[0].startswith("0002")
    assert apply(d.admin_dsn) == []
    with d.admin_connect() as conn:
        assert conn.execute("SELECT * FROM library WHERE id = %s", (library_id,)).fetchone() == before
        after_ledger = conn.execute(
            "SELECT * FROM schema_migration WHERE version='0001_library'"
        ).fetchone()
        assert after_ledger == ledger
    service = Service(d.runtime_dsn)
    service.start()
    try:
        with httpx.Client(base_url=service.base_url, timeout=20) as client:
            library = client.get(f"/v1/libraries/{library_id}").json()
            check_created(upload(client, library, "after.md", b"x"), library, "after.md", b"x")
    finally:
        service.stop()
    with d.runtime_connect() as conn:
        assert conn.execute("SELECT count(*) FROM raw_source").fetchone()[0] == 1
        for statement in (
            "UPDATE raw_source SET filename='changed.md'",
            "DELETE FROM raw_source",
            "TRUNCATE raw_source",
            "ALTER TABLE raw_source ADD COLUMN forbidden int",
        ):
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                conn.execute(statement)
    with d.admin_connect() as conn:
        conn.execute("ALTER TABLE raw_source DROP COLUMN sha256")
    rejected = Service(d.runtime_dsn)
    status, output = rejected.start_expecting_failure()
    assert status > 0 and "startup refused" in output.lower() and "traceback" not in output.lower()
