"""Approval of sources that join a knowledge network after its first selection (issue #358).

Real PostgreSQL (a temporary database and least-privilege login per test) and real ``files``
storage in temporary directories, with synthetic text only. No model, LightRAG or production data
is used.
"""

from __future__ import annotations

import hashlib
import secrets
from contextlib import contextmanager
from datetime import date
from urllib.parse import quote
from uuid import UUID, uuid4

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo

from lore_library import files_api, frontmatter, network_migrate
from lore_library.app import create_app
from lore_library.config import FILES
from lore_library.library_git import LibraryError
from lore_library.network.service import NetworkError, NetworkService
from lore_library.sources import count_lines

COLLECTION = "/v1/libraries"
SOURCES = COLLECTION + "/{library_id}/sources"
SOURCE_ITEM = SOURCES + "/{source_id}"
SOURCE_EXPIRE = SOURCE_ITEM + "/expire"
SOURCE_REMOVE = SOURCE_ITEM + "/remove"
OCTET = {"Content-Type": "application/octet-stream"}
SAMPLE_DATE = date(2026, 12, 24)


# -- temporary PostgreSQL ---------------------------------------------------------------


class TemporaryDatabase:
    """A fresh database with its own least-privilege runtime login, removed after the test."""

    def __init__(self, admin, admin_dsn, runtime_dsn, name, role):
        self.admin = admin
        self.admin_dsn = admin_dsn
        self.runtime_dsn = runtime_dsn
        self.name = name
        self.role = role

    def migrate(self):
        return network_migrate.apply(self.admin_dsn)

    def admin_connect(self):
        return psycopg.connect(self.admin_dsn, autocommit=True)


@pytest.fixture
def network_db(admin, admin_url):
    port = int(conninfo_to_dict(admin_url).get("port", 5432))
    name = f"lore_network_{uuid4().hex}"
    role = f"network_{uuid4().hex}"
    password = secrets.token_urlsafe(32)
    created_database = created_role = False
    try:
        admin.execute(
            sql.SQL(
                "CREATE ROLE {} LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS "
                "CONNECTION LIMIT 5 PASSWORD {}"
            ).format(sql.Identifier(role), sql.Literal(password))
        )
        created_role = True
        admin.execute(
            sql.SQL(
                "CREATE DATABASE {} OWNER postgres ENCODING 'UTF8' TEMPLATE template0 "
                "LC_COLLATE 'C.UTF-8' LC_CTYPE 'C.UTF-8'"
            ).format(sql.Identifier(name))
        )
        created_database = True
        admin_dsn = make_conninfo(admin_url, dbname=name)
        with psycopg.connect(admin_dsn, autocommit=True) as conn:
            conn.execute(sql.SQL("REVOKE ALL ON DATABASE {} FROM PUBLIC").format(sql.Identifier(name)))
            conn.execute(
                sql.SQL("GRANT CONNECT ON DATABASE {} TO {}").format(
                    sql.Identifier(name), sql.Identifier(role)
                )
            )
            conn.execute("REVOKE ALL ON SCHEMA public FROM PUBLIC")
            conn.execute(sql.SQL("GRANT USAGE ON SCHEMA public TO {}").format(sql.Identifier(role)))
            conn.execute(
                sql.SQL(
                    "ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT SELECT, INSERT, UPDATE, DELETE "
                    "ON TABLES TO {}"
                ).format(sql.Identifier(role))
            )
            conn.execute(sql.SQL("ALTER ROLE {} SET search_path = public").format(sql.Identifier(role)))
        runtime_dsn = f"postgresql://{role}:{quote(password)}@127.0.0.1:{port}/{name}"
        yield TemporaryDatabase(admin, admin_dsn, runtime_dsn, name, role)
    finally:
        if created_database:
            admin.execute(
                "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                "WHERE datname = %s AND pid <> pg_backend_pid()",
                (name,),
            )
            admin.execute(sql.SQL("DROP DATABASE IF EXISTS {}").format(sql.Identifier(name)))
        if created_role:
            admin.execute(sql.SQL("DROP ROLE IF EXISTS {}").format(sql.Identifier(role)))
        remaining = (
            admin.execute("SELECT 1 FROM pg_database WHERE datname = %s", (name,)).fetchone()
            or admin.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (role,)).fetchone()
        )
        assert remaining is None, "temporary database or role was not removed"


# -- synthetic files-storage world -------------------------------------------------------


def created_library(client, name, title=None):
    body = {"name": name}
    if title is not None:
        body["title"] = title
    response = client.post(COLLECTION, json=body)
    assert response.status_code == 201, response.text
    return response.json()


def uploaded(client, library_id, filename, data):
    response = client.post(
        SOURCES.format(library_id=library_id),
        params={"filename": filename},
        content=data,
        headers=OCTET,
    )
    assert response.status_code == 201, response.text
    return response.json()


def revision_of(client, library_id):
    response = client.get(f"{COLLECTION}/{library_id}")
    assert response.status_code == 200, response.text
    return response.json()["revision"]


def rewritten_source(library, path, body):
    """The raw file at ``path`` with another body, keeping its source identity (``lore_sha256``)."""
    original = library.read_bytes(path).decode("utf-8")
    head, _ = frontmatter.split(original)
    fields = frontmatter.load(head)
    assert "lore_sha256" in fields
    data = body.encode("utf-8")
    fields["lore_body_sha256"] = hashlib.sha256(data).hexdigest()
    fields["lore_line_count"] = count_lines(data)
    summary = next(
        (line.strip() for line in body.split("\n") if line.strip() and not line.strip().startswith("#")),
        "untitled",
    )
    fields["summary"] = summary[:200]
    return ("---\n" + frontmatter.dump(fields) + "\n---\n\n" + body).encode("utf-8")


@contextmanager
def files_service(root, runtime):
    root.mkdir(exist_ok=True)
    with TestClient(create_app(storage=FILES, library_root=root, runtime_dir=runtime)) as client:
        yield client


@pytest.fixture
def files(tmp_path, monkeypatch):
    monkeypatch.setattr(files_api, "today", lambda: SAMPLE_DATE)
    with files_service(tmp_path / "libraries", tmp_path / "runtime") as client:
        yield client


def service_for(client, database):
    return NetworkService(database.runtime_dsn, client.app.state.libraries)


# -- acceptance: upload after selection stays out until consented ------------------------


def test_later_upload_stays_pending_until_consented_and_is_approved_once(files, network_db):
    assert network_db.migrate() == ["0001_network", "0002_network_index", "0010_network_wiki_file_sha256"]
    service = service_for(files, network_db)
    network = service.create_network("admission-net")
    library = created_library(files, "personal", "个人库")
    first_source = uploaded(files, library["id"], "first.md", b"# First\n\nalpha1 appears here.\n")

    selected = service.select_library(network["id"], library["id"])
    assert selected["first"] is True
    assert [mapping["source_id"] for mapping in selected["added"]] == [first_source["id"]]
    assert selected["added"][0]["status"] == "approved"  # first entry needs no per-item approval
    assert service.list_pending(network["id"]) == []

    later = uploaded(files, library["id"], "later.md", b"# Later\n\nzephyr42 appears later.\n")
    after_upload_revision = revision_of(files, library["id"])
    listed = files.get(SOURCES.format(library_id=library["id"])).json()["items"]
    assert later["id"] in {item["id"] for item in listed}  # the personal library sees it at once
    assert files.get(SOURCE_ITEM.format(library_id=library["id"], source_id=later["id"])).status_code == 200

    # Before the library is read again the network has no mapping, and nothing is approved.
    assert service.locate(network["id"], library["id"], source_id=later["id"]) is None
    assert service.list_pending(network["id"]) == []
    assert [m["source_id"] for m in service.list_mappings(network["id"], status="approved")] == [
        first_source["id"]
    ]

    added = service.refresh(network["id"])
    assert [mapping["source_id"] for mapping in added] == [later["id"]]
    assert added[0]["status"] == "pending"
    assert [m["source_id"] for m in service.list_mappings(network["id"], status="approved")] == [
        first_source["id"]
    ]
    pending = service.list_pending(network["id"])
    assert pending == added
    target = pending[0]
    assert target["library_id"] == library["id"]
    assert target["version"] == later["version"]
    assert target["content_sha256"] == later["sha256"]
    assert target["summary"] == "zephyr42 appears later."

    with pytest.raises(NetworkError) as wrong_version:
        service.approve(network["id"], library["id"], target["source_id"], target["version"] + 1)
    assert wrong_version.value.reason == "version-changed"
    assert service.list_pending(network["id"]) == pending

    approved = service.approve(network["id"], library["id"], target["source_id"], target["version"])
    assert approved["status"] == "approved"
    assert approved["recorded_at"] == target["recorded_at"]
    for field in (
        "network_id",
        "library_id",
        "source_id",
        "path",
        "version",
        "content_sha256",
        "title",
        "filename",
        "line_count",
        "line_offset",
        "summary",
    ):
        assert approved[field] == target[field]
    assert service.list_pending(network["id"]) == []
    approved_rows = service.list_mappings(network["id"], status="approved")
    assert {mapping["source_id"] for mapping in approved_rows} == {
        first_source["id"],
        later["id"],
    }
    assert service.locate(network["id"], library["id"], source_id=later["id"]) == approved

    # Consenting again or reading the library again neither duplicates nor changes the mapping,
    # and approval itself never wrote to the library.
    repeated = service.approve(network["id"], library["id"], target["source_id"], target["version"])
    assert repeated == approved
    assert service.refresh(network["id"]) == []
    assert service.select_library(network["id"], library["id"])["added"] == []
    assert [mapping["source_id"] for mapping in service.list_mappings(network["id"])] == [
        first_source["id"],
        later["id"],
    ]
    assert service.locate(network["id"], library["id"], source_id=later["id"]) == approved
    assert revision_of(files, library["id"]) == after_upload_revision

    # A network that selects the library for the first time admits every current source at once.
    fresh = service.create_network("first-join-net")
    joined = service.select_library(fresh["id"], library["id"])
    assert joined["first"] is True
    assert {mapping["source_id"] for mapping in joined["added"]} == {
        first_source["id"],
        later["id"],
    }
    assert {mapping["status"] for mapping in joined["added"]} == {"approved"}
    assert service.list_pending(fresh["id"]) == []


# -- acceptance: stale or changed versions cannot be released by an old action ----------


def test_approval_refuses_stale_version_and_admits_only_confirmed_version(files, network_db):
    assert network_db.migrate() == ["0001_network", "0002_network_index", "0010_network_wiki_file_sha256"]
    service = service_for(files, network_db)
    network = service.create_network("stale-net")
    library = created_library(files, "stale", "版本变更库")
    existing = uploaded(files, library["id"], "existing.md", b"# Existing\n\nexisting omega1.\n")
    assert service.select_library(network["id"], library["id"])["added"][0]["source_id"] == (existing["id"])
    draft = uploaded(files, library["id"], "draft.md", b"# Draft v1\n\nfirst version token amber11.\n")
    added = service.refresh(network["id"])
    assert [mapping["source_id"] for mapping in added] == [draft["id"]]
    pending = service.list_pending(network["id"])
    assert len(pending) == 1
    old = pending[0]
    assert old["version"] == draft["version"]
    assert old["summary"] == "first version token amber11."

    library_obj = files.app.state.libraries.get(library["id"])
    new_body = "# Draft v2\n\nsecond version token cobalt22.\n"
    new_content = rewritten_source(library_obj, old["path"], new_body)
    library_obj.apply({old["path"]: new_content}, "ingest", "version fixture: edit")
    live_version = draft["version"]
    assert library_obj.source_versions().get(old["path"], library_obj.revision()) == live_version
    # The pending mapping was recorded at an earlier source version, before the library moved on
    # to the body it holds now. (The version of a raw file is the commit that added it, so seed
    # the earlier recorded version and advance the content at the live version.)
    recorded_version = live_version - 1
    assert recorded_version >= 1
    with psycopg.connect(network_db.runtime_dsn, autocommit=True) as conn:
        conn.execute(
            "UPDATE public.network_source SET version = %s "
            "WHERE network_id = %s AND library_id = %s AND source_id = %s",
            (recorded_version, UUID(old["network_id"]), old["library_id"], old["source_id"]),
        )
    stale = service.list_pending(network["id"])
    assert len(stale) == 1
    assert stale[0]["version"] == recorded_version
    assert stale[0]["content_sha256"] == old["content_sha256"]
    assert stale[0]["summary"] == "first version token amber11."

    # Reading the selected library again neither refreshes the pending snapshot nor approves it.
    assert service.refresh(network["id"]) == []
    assert service.list_pending(network["id"]) == stale

    with pytest.raises(NetworkError) as old_action:
        service.approve(network["id"], library["id"], old["source_id"], recorded_version)
    assert old_action.value.reason == "version-changed"
    assert service.list_pending(network["id"]) == stale
    assert old["source_id"] not in {
        mapping["source_id"] for mapping in service.list_mappings(network["id"], status="approved")
    }

    admitted = service.approve(network["id"], library["id"], old["source_id"], live_version)
    assert admitted["status"] == "approved"
    assert admitted["version"] == live_version
    assert admitted["content_sha256"] == hashlib.sha256(new_body.encode("utf-8")).hexdigest()
    assert admitted["summary"] == "second version token cobalt22."
    assert admitted["path"] == old["path"]
    assert service.list_pending(network["id"]) == []
    assert service.locate(network["id"], library["id"], source_id=old["source_id"]) == admitted
    assert service.approve(network["id"], library["id"], old["source_id"], live_version) == admitted

    # The old action still cannot release anything, and the confirmed mapping stays as it is.
    with pytest.raises(NetworkError) as still_old:
        service.approve(network["id"], library["id"], old["source_id"], recorded_version)
    assert still_old.value.reason == "version-changed"
    assert service.locate(network["id"], library["id"], source_id=old["source_id"]) == admitted


def test_approval_refuses_content_changed_under_the_same_version(files, network_db):
    assert network_db.migrate() == ["0001_network", "0002_network_index", "0010_network_wiki_file_sha256"]
    service = service_for(files, network_db)
    network = service.create_network("content-net")
    library = created_library(files, "content", "内容变更库")
    uploaded(files, library["id"], "existing.md", b"# Existing\n\nexisting omega1.\n")
    service.select_library(network["id"], library["id"])
    draft = uploaded(files, library["id"], "draft.md", b"# Draft\n\noriginal body token willow3.\n")
    assert [mapping["source_id"] for mapping in service.refresh(network["id"])] == [draft["id"]]
    target = service.list_pending(network["id"])[0]
    assert target["version"] == draft["version"]

    library_obj = files.app.state.libraries.get(library["id"])
    new_body = "# Draft\n\nedited body token cedar4.\n"
    edited = rewritten_source(library_obj, target["path"], new_body)
    library_obj.apply({target["path"]: edited}, "ingest", "content fixture: edit")
    assert library_obj.source_versions().get(target["path"], library_obj.revision()) == target["version"]

    with pytest.raises(NetworkError) as changed:
        service.approve(network["id"], library["id"], target["source_id"], target["version"])
    assert changed.value.reason == "source-changed"
    assert service.list_pending(network["id"]) == [target]
    assert service.locate(network["id"], library["id"], source_id=target["source_id"]) == target


# -- acceptance: removed, expired, moved or unreachable sources are not a valid basis ----


def test_removed_and_expired_sources_are_refused(files, network_db):
    assert network_db.migrate() == ["0001_network", "0002_network_index", "0010_network_wiki_file_sha256"]
    service = service_for(files, network_db)
    network = service.create_network("gone-net")
    library = created_library(files, "gone", "移出库")
    uploaded(files, library["id"], "existing.md", b"# Existing\n\nexisting omega1.\n")
    service.select_library(network["id"], library["id"])
    to_remove = uploaded(files, library["id"], "removed.md", b"# Removed\n\nremoved body token maple5.\n")
    to_expire = uploaded(files, library["id"], "expired.md", b"# Expired\n\nexpired body token birch6.\n")
    added = service.refresh(network["id"])
    assert {mapping["source_id"] for mapping in added} == {to_remove["id"], to_expire["id"]}
    pending = service.list_pending(network["id"])
    assert {mapping["source_id"] for mapping in pending} == {to_remove["id"], to_expire["id"]}

    removed = files.post(SOURCE_REMOVE.format(library_id=library["id"], source_id=to_remove["id"]), json={})
    assert removed.status_code == 200, removed.text
    expired = files.post(SOURCE_EXPIRE.format(library_id=library["id"], source_id=to_expire["id"]), json={})
    assert expired.status_code == 200, expired.text
    assert service.list_pending(network["id"]) == pending

    with pytest.raises(LibraryError) as missing:
        service.approve(network["id"], library["id"], to_remove["id"], to_remove["version"])
    assert missing.value.reason == "source-not-found"
    with pytest.raises(NetworkError) as not_current:
        service.approve(network["id"], library["id"], to_expire["id"], to_expire["version"])
    assert not_current.value.reason == "source-not-current"
    assert service.list_pending(network["id"]) == pending
    assert {to_remove["id"], to_expire["id"]}.isdisjoint(
        {mapping["source_id"] for mapping in service.list_mappings(network["id"], status="approved")}
    )


def test_moved_and_unreachable_sources_are_refused(files, network_db):
    assert network_db.migrate() == ["0001_network", "0002_network_index", "0010_network_wiki_file_sha256"]
    service = service_for(files, network_db)
    network = service.create_network("moved-net")
    library = created_library(files, "moved", "移库")
    uploaded(files, library["id"], "existing.md", b"# Existing\n\nexisting omega1.\n")
    service.select_library(network["id"], library["id"])
    draft = uploaded(files, library["id"], "draft.md", b"# Draft\n\nmoving body token spruce7.\n")
    service.refresh(network["id"])
    target = service.list_pending(network["id"])[0]
    assert target["source_id"] == draft["id"]

    library_obj = files.app.state.libraries.get(library["id"])
    content = library_obj.read_bytes(target["path"])
    moved_path = "raw/articles/2026-12-24-moved-draft.md"
    library_obj.apply({target["path"]: None, moved_path: content}, "ingest", "move fixture")
    assert library_obj.record(target["source_id"])["path"] == moved_path

    with pytest.raises(NetworkError) as moved:
        service.approve(network["id"], library["id"], target["source_id"], target["version"])
    assert moved.value.reason == "source-moved"
    assert service.list_pending(network["id"]) == [target]

    # A library that is no longer reachable cannot give a valid basis for consent.
    other_library = created_library(files, "archived", "归档库")
    uploaded(files, other_library["id"], "existing.md", b"# Existing\n\nexisting omega1.\n")
    other_network = service.create_network("archived-net")
    service.select_library(other_network["id"], other_library["id"])
    pending_source = uploaded(
        files, other_library["id"], "later.md", b"# Later\n\nlater body token larch8.\n"
    )
    service.refresh(other_network["id"])
    pending_target = service.list_pending(other_network["id"])[0]
    assert pending_target["source_id"] == pending_source["id"]
    revision = revision_of(files, other_library["id"])
    archived = files.post(
        f"{COLLECTION}/{other_library['id']}/archive", headers={"If-Match": f'"{revision}"'}
    )
    assert archived.status_code == 200, archived.text
    with pytest.raises(LibraryError) as gone:
        service.approve(
            other_network["id"],
            other_library["id"],
            pending_target["source_id"],
            pending_target["version"],
        )
    assert gone.value.reason == "library-archived"
    assert service.list_pending(other_network["id"]) == [pending_target]


# -- boundary: inputs and mappings -------------------------------------------------------


def test_approval_validates_inputs_and_unknown_mappings(files, network_db):
    assert network_db.migrate() == ["0001_network", "0002_network_index", "0010_network_wiki_file_sha256"]
    service = service_for(files, network_db)
    network = service.create_network("input-net")
    library = created_library(files, "input", "输入检查库")
    source = uploaded(files, library["id"], "first.md", b"# First\n\nalpha1 appears here.\n")
    service.select_library(network["id"], library["id"])
    other = created_library(files, "outside", "未选库")

    with pytest.raises(NetworkError) as missing_network:
        service.approve(str(uuid4()), library["id"], source["id"], source["version"])
    assert missing_network.value.reason == "network-not-found"
    with pytest.raises(NetworkError) as not_selected:
        service.approve(network["id"], other["id"], source["id"], source["version"])
    assert not_selected.value.reason == "library-not-selected"
    with pytest.raises(NetworkError) as absent:
        service.approve(network["id"], library["id"], "0" * 64, 1)
    assert absent.value.reason == "mapping-not-found"
    with pytest.raises(NetworkError) as bad_network:
        service.approve("not-a-uuid", library["id"], source["id"], source["version"])
    assert bad_network.value.reason == "invalid-input"
    for bad in (None, True, 0, -1, "1", 1.5):
        with pytest.raises(NetworkError) as invalid_version:
            service.approve(network["id"], library["id"], source["id"], bad)
        assert invalid_version.value.reason == "invalid-input"
    for bad in ("", None, 5):
        with pytest.raises(NetworkError) as invalid_source:
            service.approve(network["id"], library["id"], bad, source["version"])
        assert invalid_source.value.reason == "invalid-input"
    with pytest.raises(NetworkError) as bad_library:
        service.approve(network["id"], "", source["id"], source["version"])
    assert bad_library.value.reason == "invalid-input"
    with pytest.raises(NetworkError) as unknown_network:
        service.list_pending(str(uuid4()))
    assert unknown_network.value.reason == "network-not-found"

    # The source admitted by the first selection is already approved and stays unchanged.
    approved = service.approve(network["id"], library["id"], source["id"], source["version"])
    assert approved["status"] == "approved"
    assert service.list_pending(network["id"]) == []
    assert len(service.list_mappings(network["id"])) == 1
