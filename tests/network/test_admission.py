"""Approval of sources that join a knowledge network after its first selection (issue #358).

Real PostgreSQL (a temporary database and least-privilege login per test) and real ``files``
storage in temporary directories, with synthetic text only. No model, LightRAG or production data
is used.
"""

from __future__ import annotations

import hashlib
import json
import os
import secrets
import shutil
import threading
from concurrent.futures import ThreadPoolExecutor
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
from lore_library.network.page_runtime import NetworkRuntime
from lore_library.network.service import NetworkError, NetworkService
from lore_library.problems import Problem
from lore_library.sources import count_lines
from lore_library.wiki_candidates import WikiCandidates

COLLECTION = "/v1/libraries"
SOURCES = COLLECTION + "/{library_id}/sources"
SOURCE_ITEM = SOURCES + "/{source_id}"
SOURCE_EXPIRE = SOURCE_ITEM + "/expire"
SOURCE_REMOVE = SOURCE_ITEM + "/remove"
OCTET = {"Content-Type": "application/octet-stream"}
SAME = {"Sec-Fetch-Site": "same-origin"}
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


def upload_attempt(client, library_id, filename, data):
    return client.post(
        SOURCES.format(library_id=library_id),
        params={"filename": filename},
        content=data,
        headers=OCTET,
    )


def uploaded(client, library_id, filename, data):
    response = upload_attempt(client, library_id, filename, data)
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
    data = body.encode()
    fields["lore_body_sha256"] = hashlib.sha256(data).hexdigest()
    fields["lore_line_count"] = count_lines(data)
    summary = next(
        (line.strip() for line in body.split("\n") if line.strip() and not line.strip().startswith("#")),
        "untitled",
    )
    fields["summary"] = summary[:200]
    return ("---\n" + frontmatter.dump(fields) + "\n---\n\n" + body).encode()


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


def attach_network(client, database):
    service = service_for(client, database)
    client.app.state.network = NetworkRuntime(service, None)
    return service


def original_files(client, library):
    raw = client.app.state.hub.path / library["path"] / "raw"
    return [path for path in raw.rglob("*") if path.is_file() and path.name != "_index.md"]


# -- acceptance: upload after selection stays out until consented ------------------------


def test_later_upload_stays_pending_until_consented_and_is_approved_once(files, network_db):
    assert network_db.migrate() == [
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
    ]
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
    assert network_db.migrate() == [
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
    ]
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
    assert admitted["content_sha256"] == hashlib.sha256(new_body.encode()).hexdigest()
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
    assert network_db.migrate() == [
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
    ]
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
    assert network_db.migrate() == [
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
    ]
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
    assert network_db.migrate() == [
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
    ]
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
    assert network_db.migrate() == [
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
    ]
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


# -- acceptance: uploads register pending in every associated network -------------------


def test_upload_registers_pending_once_for_zero_one_and_two_networks(files, network_db):
    assert network_db.migrate() == [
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
    ]
    service = attach_network(files, network_db)
    network_a = service.create_network("upload-net-a")
    network_b = service.create_network("upload-net-b")

    # With no associated network a personal-library upload keeps its ordinary behaviour.
    plain = created_library(files, "plain", "未关联库")
    plain_source = uploaded(files, plain["id"], "plain.md", b"# Plain\n\nplain-token zero.\n")
    assert service.list_mappings(network_a["id"]) == []
    assert service.list_mappings(network_b["id"]) == []
    assert [item["id"] for item in files.get(SOURCES.format(library_id=plain["id"])).json()["items"]] == [
        plain_source["id"]
    ]

    # One associated network: the existing source follows first-selection approval, a later
    # upload becomes pending at once and still needs that network's approval.
    single = created_library(files, "single", "单网库")
    first = uploaded(files, single["id"], "first.md", b"# First\n\nfirst-token alpha.\n")
    service.select_library(network_a["id"], single["id"])
    later = uploaded(files, single["id"], "later.md", b"# Later\n\nlater-token beta.\n")
    pending_a = service.list_pending(network_a["id"], library_id=single["id"])
    assert [mapping["source_id"] for mapping in pending_a] == [later["id"]]
    assert pending_a[0]["status"] == "pending"
    assert service.locate(network_a["id"], single["id"], source_id=later["id"]) == pending_a[0]
    assert {m["source_id"] for m in service.list_mappings(network_a["id"], status="approved")} == {
        first["id"]
    }

    # Two associated networks: one upload creates one pending row per network and one original.
    shared = created_library(files, "shared", "双网库")
    service.select_library(network_a["id"], shared["id"])
    service.select_library(network_b["id"], shared["id"])
    source = uploaded(files, shared["id"], "shared.md", b"# Shared\n\nshared-token gamma.\n")
    assert len(original_files(files, shared)) == 1
    assert len(files.app.state.libraries.get(shared["id"]).sources()) == 1
    pending_a = service.list_pending(network_a["id"], library_id=shared["id"])
    pending_b = service.list_pending(network_b["id"], library_id=shared["id"])
    assert [mapping["source_id"] for mapping in pending_a] == [source["id"]]
    assert [mapping["source_id"] for mapping in pending_b] == [source["id"]]
    assert pending_a[0]["library_id"] == pending_b[0]["library_id"] == shared["id"]
    assert pending_a[0]["status"] == pending_b[0]["status"] == "pending"
    assert pending_a[0]["content_sha256"] == pending_b[0]["content_sha256"] == source["sha256"]

    revision = revision_of(files, shared["id"])
    repeated = upload_attempt(files, shared["id"], "shared.md", b"# Shared\n\nshared-token gamma.\n")
    assert repeated.status_code == 200, repeated.text
    assert revision_of(files, shared["id"]) == revision
    assert len(original_files(files, shared)) == 1
    assert service.list_pending(network_a["id"], library_id=shared["id"]) == pending_a
    assert service.list_pending(network_b["id"], library_id=shared["id"]) == pending_b
    assert service.refresh(network_a["id"]) == []
    assert service.refresh(network_b["id"]) == []
    assert service.list_pending(network_a["id"], library_id=shared["id"]) == pending_a
    assert service.list_pending(network_b["id"], library_id=shared["id"]) == pending_b

    # Approving one network is preserved by later duplicate uploads and refreshes.
    approved_a = service.approve(
        network_a["id"], shared["id"], pending_a[0]["source_id"], pending_a[0]["version"]
    )
    assert approved_a["status"] == "approved"
    assert (
        upload_attempt(files, shared["id"], "shared.md", b"# Shared\n\nshared-token gamma.\n").status_code
        == 200
    )
    assert service.refresh(network_a["id"]) == []
    assert (
        service.approve(network_a["id"], shared["id"], pending_a[0]["source_id"], pending_a[0]["version"])
        == approved_a
    )
    assert service.locate(network_a["id"], shared["id"], source_id=source["id"]) == approved_a
    assert service.list_pending(network_b["id"], library_id=shared["id"]) == pending_b

    approved_b = service.approve(
        network_b["id"], shared["id"], pending_b[0]["source_id"], pending_b[0]["version"]
    )
    assert approved_b["status"] == "approved"
    assert service.list_pending(network_a["id"], library_id=shared["id"]) == []
    assert service.list_pending(network_b["id"]) == []
    assert len(original_files(files, shared)) == 1


def test_missing_network_mapping_is_backfilled_pending_without_reopening_decisions(files, network_db):
    assert network_db.migrate() == [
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
    ]
    service = attach_network(files, network_db)
    network_a = service.create_network("backfill-net-a")
    network_b = service.create_network("backfill-net-b")
    library = created_library(files, "backfill", "补齐库")
    service.select_library(network_a["id"], library["id"])
    service.select_library(network_b["id"], library["id"])
    source = uploaded(files, library["id"], "note.md", b"# Note\n\nbackfill-token delta.\n")
    pending_a = service.list_pending(network_a["id"])[0]
    pending_b = service.list_pending(network_b["id"])[0]
    approved_a = service.approve(network_a["id"], library["id"], pending_a["source_id"], pending_a["version"])

    # Simulate a lost second mapping: it is absent, not inferred approved from the other row.
    with psycopg.connect(network_db.runtime_dsn, autocommit=True) as conn:
        conn.execute(
            "DELETE FROM public.network_source WHERE network_id = %s AND library_id = %s AND source_id = %s",
            (UUID(network_b["id"]), library["id"], source["id"]),
        )
    assert service.locate(network_b["id"], library["id"], source_id=source["id"]) is None
    assert service.list_mappings(network_b["id"]) == []
    assert service.list_mappings(network_b["id"], status="approved") == []
    assert service.locate(network_a["id"], library["id"], source_id=source["id"]) == approved_a

    # Backfilling the missing mapping records it as pending and keeps the other decision.
    repeated = upload_attempt(files, library["id"], "note.md", b"# Note\n\nbackfill-token delta.\n")
    assert repeated.status_code == 200, repeated.text
    assert service.locate(network_a["id"], library["id"], source_id=source["id"]) == approved_a
    restored_b = service.list_pending(network_b["id"])
    assert len(restored_b) == 1
    assert restored_b[0]["source_id"] == source["id"]
    assert restored_b[0]["status"] == "pending"
    assert restored_b[0]["content_sha256"] == pending_b["content_sha256"]

    # The reusable entry is idempotent and backfills direct callers the same way.
    with psycopg.connect(network_db.runtime_dsn, autocommit=True) as conn:
        conn.execute(
            "DELETE FROM public.network_source WHERE network_id = %s AND library_id = %s AND source_id = %s",
            (UUID(network_b["id"]), library["id"], source["id"]),
        )
    added = service.register_source(library["id"], source["id"])
    assert [(mapping["network_id"], mapping["source_id"], mapping["status"]) for mapping in added] == [
        (network_b["id"], source["id"], "pending")
    ]
    assert service.register_source(library["id"], source["id"]) == []
    assert service.locate(network_a["id"], library["id"], source_id=source["id"]) == approved_a
    assert service.list_pending(network_b["id"]) == added


def test_failed_registration_rolls_back_and_retry_fills_all_networks(files, network_db):
    assert network_db.migrate() == [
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
    ]
    service = attach_network(files, network_db)
    network_a = service.create_network("rollback-net-a")
    network_b = service.create_network("rollback-net-b")
    library = created_library(files, "rollback", "回滚库")
    service.select_library(network_a["id"], library["id"])
    service.select_library(network_b["id"], library["id"])

    with network_db.admin_connect() as conn:
        conn.execute(
            """
            CREATE FUNCTION public.fail_network_source() RETURNS trigger
            LANGUAGE plpgsql AS $$
            BEGIN
                IF NEW.network_id = TG_ARGV[0]::uuid THEN
                    RAISE EXCEPTION 'injected registration failure';
                END IF;
                RETURN NEW;
            END
            $$
            """
        )
        conn.execute(
            sql.SQL(
                "CREATE TRIGGER fail_network_source BEFORE INSERT ON public.network_source "
                "FOR EACH ROW EXECUTE FUNCTION public.fail_network_source({})"
            ).format(sql.Literal(network_b["id"]))
        )
    data = b"# Rollback\n\nrollback-token epsilon.\n"
    try:
        failed = upload_attempt(files, library["id"], "rollback.md", data)
        assert failed.status_code == 500, failed.text
        assert failed.json()["type"] == "urn:lorelibrary:problem:internal-error"
        # The one transaction rolled back every network: nothing is exposed as approved.
        assert service.list_mappings(network_a["id"]) == []
        assert service.list_mappings(network_b["id"]) == []
        assert len(original_files(files, library)) == 1
        after_failure = revision_of(files, library["id"])
    finally:
        with network_db.admin_connect() as conn:
            conn.execute(
                "DROP TRIGGER IF EXISTS fail_network_source ON public.network_source; "
                "DROP FUNCTION IF EXISTS public.fail_network_source()"
            )

    # Before the failed registration is completed, a network that first selects the library
    # must not bulk-approve the unregistered original as a pre-existing formal source.
    network_c = service.create_network("rollback-net-c")
    selected_c = service.select_library(network_c["id"], library["id"])
    assert [mapping["status"] for mapping in selected_c["added"]] == ["pending"]
    assert service.list_mappings(network_c["id"], status="approved") == []
    assert [mapping["status"] for mapping in service.list_mappings(network_c["id"])] == ["pending"]

    retried = upload_attempt(files, library["id"], "rollback.md", data)
    assert retried.status_code == 200, retried.text
    assert revision_of(files, library["id"]) == after_failure
    assert len(original_files(files, library)) == 1
    for network in (network_a, network_b, network_c):
        pending = service.list_pending(network["id"])
        assert len(pending) == 1
        assert pending[0]["source_id"] == retried.json()["id"]
        assert pending[0]["status"] == "pending"
    for network in (network_a, network_b, network_c):
        assert service.list_mappings(network["id"], status="approved") == []


def test_identical_content_in_different_libraries_is_approved_separately(files, network_db):
    assert network_db.migrate() == [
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
    ]
    service = attach_network(files, network_db)
    network = service.create_network("separate-net")
    first_library = created_library(files, "first-copy", "第一库")
    second_library = created_library(files, "second-copy", "第二库")
    service.select_library(network["id"], first_library["id"])
    service.select_library(network["id"], second_library["id"])
    data = b"# Same\n\nsame-token zeta.\n"
    first = uploaded(files, first_library["id"], "same.md", data)
    second = uploaded(files, second_library["id"], "same.md", data)
    assert first["id"] == second["id"]
    assert len(original_files(files, first_library)) == 1
    assert len(original_files(files, second_library)) == 1
    pending = service.list_pending(network["id"])
    assert len(pending) == 2
    assert {mapping["library_id"] for mapping in pending} == {
        first_library["id"],
        second_library["id"],
    }

    first_pending = next(m for m in pending if m["library_id"] == first_library["id"])
    second_pending = next(m for m in pending if m["library_id"] == second_library["id"])
    approved = service.approve(
        network["id"],
        first_library["id"],
        first_pending["source_id"],
        first_pending["version"],
    )
    assert approved["status"] == "approved"
    assert service.locate(network["id"], first_library["id"], source_id=first["id"]) == approved
    assert service.locate(network["id"], second_library["id"], source_id=second["id"]) == second_pending
    assert service.list_pending(network["id"]) == [second_pending]
    second_approved = service.approve(
        network["id"],
        second_library["id"],
        second_pending["source_id"],
        second_pending["version"],
    )
    assert second_approved["status"] == "approved"
    assert service.list_pending(network["id"]) == []


def test_first_selection_still_approves_existing_sources_after_successful_upload(files, network_db):
    assert network_db.migrate() == [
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
    ]
    service = attach_network(files, network_db)
    network_a = service.create_network("normal-net-a")
    network_b = service.create_network("normal-net-b")
    library = created_library(files, "normal", "正常库")
    first = uploaded(files, library["id"], "first.md", b"# First\n\nnorm-token one.\n")
    service.select_library(network_a["id"], library["id"])
    later = uploaded(files, library["id"], "later.md", b"# Later\n\nnorm-token two.\n")
    assert [m["source_id"] for m in service.list_pending(network_a["id"])] == [later["id"]]

    # Registration is complete, but no one has voted. A member joining now gets only the
    # ordinary source immediately; it has a real pending task for the new submission.
    during = service.create_network("normal-net-during-review")["id"]
    joined = service.select_library(during, library["id"])
    assert {m["source_id"]: m["status"] for m in joined["added"]} == {
        first["id"]: "approved",
        later["id"]: "pending",
    }
    assert [m["source_id"] for m in service.list_pending(during)] == [later["id"]]
    key = (library["id"], later["id"], later["version"])
    assert not service.approve_with_result(during, *key)["effective"]
    assert service.approve_with_result(network_a["id"], *key)["effective"]

    # Once the pending round has actually completed, first selection admits both sources.
    selected = service.select_library(network_b["id"], library["id"])
    assert selected["first"] is True
    assert {m["source_id"] for m in selected["added"]} == {first["id"], later["id"]}
    assert {m["status"] for m in selected["added"]} == {"approved"}
    assert service.list_pending(network_b["id"]) == []


# -- acceptance: direct upload writes to the network's default library and stays pending ----


def direct_upload(files, service, network_id, filename, data, **lore):
    return files_api.direct_upload(
        service,
        network_id,
        filename,
        None,
        data,
        lore,
        max_upload_bytes=files.app.state.settings.max_upload_bytes,
    )


def test_direct_upload_writes_default_library_and_keeps_first_and_later_pending(files, network_db):
    assert network_db.migrate() == [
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
    ]
    service = attach_network(files, network_db)
    network = service.create_network("direct-net")
    assert service.default_upload_library(network["id"]) is None

    first = direct_upload(files, service, network["id"], "first.md", b"# First\n\ndirect-token one.\n")
    assert first["created"] is True
    assert first["library_created"] is True
    library_id = first["library_id"]
    assert service.default_upload_library(network["id"])["library_id"] == library_id
    listed = files.get(COLLECTION).json()["items"]
    assert library_id in {item["id"] for item in listed}  # an ordinary personal library
    pending = service.list_pending(network["id"])
    assert [mapping["source_id"] for mapping in pending] == [first["source"]["id"]]
    assert pending[0]["status"] == "pending"
    assert pending[0]["joined_via"] == "direct-upload"
    assert pending[0]["library_id"] == library_id
    assert pending[0]["version"] == first["source"]["version"]
    assert first["mapping"] == pending[0]
    assert [m["source_id"] for m in first["added"]] == [first["source"]["id"]]
    assert (
        files.get(SOURCE_ITEM.format(library_id=library_id, source_id=first["source"]["id"])).status_code
        == 200
    )

    second = direct_upload(files, service, network["id"], "second.md", b"# Second\n\ndirect-token two.\n")
    assert second["created"] is True
    assert second["library_created"] is False
    assert second["library_id"] == library_id
    pending = service.list_pending(network["id"])
    assert {mapping["source_id"] for mapping in pending} == {
        first["source"]["id"],
        second["source"]["id"],
    }
    assert {mapping["status"] for mapping in pending} == {"pending"}
    assert {mapping["joined_via"] for mapping in pending} == {"direct-upload"}
    assert service.list_mappings(network["id"], status="approved") == []
    assert len(original_files(files, {"path": files.get(f"{COLLECTION}/{library_id}").json()["path"]})) == 2


def test_direct_upload_same_name_in_existing_library_is_distinct_by_library_and_source(files, network_db):
    assert network_db.migrate() == [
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
    ]
    service = attach_network(files, network_db)
    network = service.create_network("same-name-net")
    existing = created_library(files, "existing", "已有库")
    old = uploaded(files, existing["id"], "note.md", b"# Note\n\nold-token alpha.\n")
    service.select_library(network["id"], existing["id"])
    assert service.list_pending(network["id"]) == []

    direct = direct_upload(files, service, network["id"], "note.md", b"# Note\n\nnew-token beta.\n")
    assert direct["library_id"] != existing["id"]
    assert direct["source"]["id"] != old["id"]
    pending = service.list_pending(network["id"])
    assert len(pending) == 1
    assert pending[0]["source_id"] == direct["source"]["id"]
    assert pending[0]["library_id"] == direct["library_id"]
    old_approved = service.locate(network["id"], existing["id"], source_id=old["id"])
    assert old_approved["status"] == "approved"
    assert service.locate(network["id"], direct["library_id"], source_id=direct["source"]["id"]) == pending[0]
    assert service.locate(network["id"], existing["id"], source_id=direct["source"]["id"]) is None
    assert service.locate(network["id"], direct["library_id"], source_id=old["id"]) is None
    assert len(original_files(files, existing)) == 1
    approved = service.approve(
        network["id"],
        direct["library_id"],
        pending[0]["source_id"],
        pending[0]["version"],
    )
    assert approved["status"] == "approved"
    assert service.locate(network["id"], existing["id"], source_id=old["id"]) == old_approved


def test_direct_upload_duplicate_keeps_pending_and_approved_versions(files, network_db):
    assert network_db.migrate() == [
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
    ]
    service = attach_network(files, network_db)
    network = service.create_network("duplicate-direct-net")
    data = b"# Repeat\n\nduplicate-token gamma.\n"
    first = direct_upload(files, service, network["id"], "repeat.md", data)
    library_id = first["library_id"]
    revision = revision_of(files, library_id)
    pending = service.list_pending(network["id"])

    repeated = direct_upload(files, service, network["id"], "repeat.md", data)
    assert repeated["created"] is False
    assert repeated["library_id"] == library_id
    assert repeated["source"]["id"] == first["source"]["id"]
    assert repeated["source"]["version"] == first["source"]["version"]
    assert repeated["added"] == []
    assert revision_of(files, library_id) == revision
    assert len(original_files(files, {"path": files.get(f"{COLLECTION}/{library_id}").json()["path"]})) == 1
    assert service.list_pending(network["id"]) == pending
    assert service.list_mappings(network["id"], status="approved") == []

    approved = service.approve(network["id"], library_id, pending[0]["source_id"], pending[0]["version"])
    assert approved["status"] == "approved"
    again = direct_upload(files, service, network["id"], "repeat.md", data)
    assert again["created"] is False
    assert revision_of(files, library_id) == revision
    assert service.list_mappings(network["id"], status="approved") == [approved]
    assert service.list_mappings(network["id"], status="pending") == []
    assert service.locate(network["id"], library_id, source_id=first["source"]["id"]) == approved


def test_direct_upload_two_networks_stay_pending_and_approval_is_per_network(files, network_db):
    assert network_db.migrate() == [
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
    ]
    service = attach_network(files, network_db)
    network_a = service.create_network("shared-direct-a")
    network_b = service.create_network("shared-direct-b")
    shared = created_library(files, "shared", "共同库")
    service.select_library(network_a["id"], shared["id"])
    service.select_library(network_b["id"], shared["id"])
    service.register_default_upload_library(network_a["id"], shared["id"])

    result = direct_upload(files, service, network_a["id"], "both.md", b"# Both\n\ntwo-net-token delta.\n")
    assert result["library_id"] == shared["id"]
    assert result["library_created"] is False
    pending_a = service.list_pending(network_a["id"])
    pending_b = service.list_pending(network_b["id"])
    assert len(pending_a) == len(pending_b) == 1
    assert pending_a[0]["source_id"] == pending_b[0]["source_id"] == result["source"]["id"]
    assert pending_a[0]["library_id"] == pending_b[0]["library_id"] == shared["id"]
    assert pending_a[0]["joined_via"] == "direct-upload"
    assert pending_b[0]["joined_via"] == "library"  # B did not upload this source itself
    assert len(original_files(files, shared)) == 1

    approved_a = service.approve(
        network_a["id"], shared["id"], pending_a[0]["source_id"], pending_a[0]["version"]
    )
    assert approved_a["status"] == "approved"
    assert approved_a["joined_via"] == "direct-upload"
    assert service.list_pending(network_b["id"]) == pending_b
    assert service.list_pending(network_a["id"]) == []
    assert (
        service.approve(network_b["id"], shared["id"], pending_b[0]["source_id"], pending_b[0]["version"])[
            "status"
        ]
        == "approved"
    )
    assert len(original_files(files, shared)) == 1


def test_personal_page_upload_in_shared_library_does_not_claim_direct_upload(files, network_db):
    assert network_db.migrate() == [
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
    ]
    service = attach_network(files, network_db)
    network_a = service.create_network("personal-page-a")
    network_b = service.create_network("personal-page-b")
    shared = created_library(files, "personal-shared", "共享普通库")
    service.select_library(network_a["id"], shared["id"])
    service.select_library(network_b["id"], shared["id"])
    service.register_default_upload_library(network_a["id"], shared["id"])

    uploaded(files, shared["id"], "page.md", b"# Page\n\npage-token epsilon.\n")
    for network in (network_a, network_b):
        pending = service.list_pending(network["id"])
        assert len(pending) == 1
        assert pending[0]["joined_via"] == "library"
        assert pending[0]["status"] == "pending"

    # A later direct upload of the same bytes keeps the existing mapping and its method.
    repeated = direct_upload(files, service, network_a["id"], "page.md", b"# Page\n\npage-token epsilon.\n")
    assert repeated["created"] is False
    assert repeated["added"] == []
    for network in (network_a, network_b):
        assert [mapping["joined_via"] for mapping in service.list_pending(network["id"])] == ["library"]


def test_direct_upload_registration_failure_reports_state_and_retry_recovers(files, network_db):
    assert network_db.migrate() == [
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
    ]
    service = attach_network(files, network_db)
    network_a = service.create_network("fail-direct-a")
    network_b = service.create_network("fail-direct-b")
    shared = created_library(files, "fail-shared", "失败重试库")
    service.select_library(network_a["id"], shared["id"])
    service.select_library(network_b["id"], shared["id"])
    service.register_default_upload_library(network_a["id"], shared["id"])

    with network_db.admin_connect() as conn:
        conn.execute(
            """
            CREATE FUNCTION public.fail_direct_registration() RETURNS trigger
            LANGUAGE plpgsql AS $$
            BEGIN
                IF NEW.network_id = TG_ARGV[0]::uuid THEN
                    RAISE EXCEPTION 'injected direct registration failure';
                END IF;
                RETURN NEW;
            END
            $$
            """
        )
        conn.execute(
            sql.SQL(
                "CREATE TRIGGER fail_direct_registration BEFORE INSERT ON public.network_source "
                "FOR EACH ROW EXECUTE FUNCTION public.fail_direct_registration({})"
            ).format(sql.Literal(network_b["id"]))
        )
    data = b"# Retry\n\nretry-token zeta.\n"
    try:
        with pytest.raises(NetworkError) as failed:
            direct_upload(files, service, network_a["id"], "retry.md", data)
    finally:
        with network_db.admin_connect() as conn:
            conn.execute(
                "DROP TRIGGER IF EXISTS fail_direct_registration ON public.network_source; "
                "DROP FUNCTION IF EXISTS public.fail_direct_registration()"
            )
    assert failed.value.reason == "source-registration-failed"
    digest = hashlib.sha256(data).hexdigest()
    assert shared["id"] in failed.value.detail
    assert digest in failed.value.detail
    saved = files.get(SOURCE_ITEM.format(library_id=shared["id"], source_id=digest)).json()
    assert f"版本 {saved['version']}" in failed.value.detail
    # The original was written once, no pending mapping or approved mapping exists, and the
    # unfinished registration marker remains.
    assert len(original_files(files, shared)) == 1
    assert len(files.app.state.libraries.get(shared["id"]).sources()) == 1
    revision = revision_of(files, shared["id"])
    assert service.list_mappings(network_a["id"]) == []
    assert service.list_mappings(network_b["id"]) == []
    with network_db.admin_connect() as conn:
        assert conn.execute("SELECT library_id, source_id FROM public.network_source_pending").fetchall() == [
            (shared["id"], digest)
        ]

    retried = direct_upload(files, service, network_a["id"], "retry.md", data)
    assert retried["created"] is False
    assert retried["library_id"] == shared["id"]
    assert retried["source"]["id"] == digest
    assert retried["source"]["version"] == saved["version"]
    assert revision_of(files, shared["id"]) == revision
    assert len(original_files(files, shared)) == 1
    pending_a = service.list_pending(network_a["id"])
    pending_b = service.list_pending(network_b["id"])
    assert [m["source_id"] for m in pending_a] == [digest]
    assert [m["source_id"] for m in pending_b] == [digest]
    assert pending_a[0]["joined_via"] == "direct-upload"
    assert pending_b[0]["joined_via"] == "library"
    assert service.list_mappings(network_a["id"], status="approved") == []
    assert service.list_mappings(network_b["id"], status="approved") == []
    with network_db.admin_connect() as conn:
        assert conn.execute("SELECT count(*) FROM public.network_source_pending").fetchone() == (0,)


def test_direct_upload_bad_html_or_pdf_content_creates_no_library(files, network_db):
    assert network_db.migrate() == [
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
    ]
    service = attach_network(files, network_db)
    network = service.create_network("bad-content-direct-net")
    before = files.get(COLLECTION).json()["items"]
    root_before = sorted(str(path) for path in files.app.state.hub.path.iterdir())

    for filename, data in (
        ("bad.html", b"this is not HTML\n"),
        ("bad.pdf", b"%PDF-1.4\n"),
    ):
        with pytest.raises(Problem) as refused:
            direct_upload(files, service, network["id"], filename, data)
        assert (refused.value.status, refused.value.kind) == (415, "unsupported-media-type")
        assert files.get(COLLECTION).json()["items"] == before
        assert service.default_upload_library(network["id"]) is None
        assert service.list_mappings(network["id"]) == []
        assert sorted(str(path) for path in files.app.state.hub.path.iterdir()) == root_before

    with pytest.raises(Problem) as oversized:
        files_api.direct_upload(
            service,
            network["id"],
            "big.pdf",
            None,
            b"%PDF-1.4\n",
            {},
            max_upload_bytes=8,
        )
    assert (oversized.value.status, oversized.value.kind) == (413, "source-too-large")
    assert files.get(COLLECTION).json()["items"] == before
    assert service.default_upload_library(network["id"]) is None
    assert sorted(str(path) for path in files.app.state.hub.path.iterdir()) == root_before

    # The same network still creates its one ordinary library on its first valid upload.
    valid = direct_upload(files, service, network["id"], "good.html", b"<p>good content</p>\n")
    assert valid["created"] is True
    assert valid["library_created"] is True
    assert len(files.get(COLLECTION).json()["items"]) == len(before) + 1
    assert [mapping["source_id"] for mapping in service.list_pending(network["id"])] == [
        valid["source"]["id"]
    ]


def test_direct_upload_precheck_refuses_invalid_or_unknown_before_creating_library(files, network_db):
    assert network_db.migrate() == [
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
    ]
    service = attach_network(files, network_db)
    network = service.create_network("precheck-direct-net")
    before = files.get(COLLECTION).json()["items"]
    with pytest.raises(Exception) as unsupported:
        direct_upload(files, service, network["id"], "notes.txt", b"plain text\n")
    assert getattr(unsupported.value, "kind", None) == "unsupported-media-type"
    with pytest.raises(Exception) as invalid:
        direct_upload(
            files,
            service,
            network["id"],
            "bad.md",
            b"# Bad\n\ninvalid-token eta.\n",
            valid_until="2026-12-23",
        )
    assert getattr(invalid.value, "kind", None) == "invalid-input"
    with pytest.raises(NetworkError) as unknown:
        direct_upload(files, service, str(uuid4()), "ok.md", b"# Ok\n\nunknown-token theta.\n")
    assert unknown.value.reason == "network-not-found"
    assert files.get(COLLECTION).json()["items"] == before
    assert service.default_upload_library(network["id"]) is None
    assert service.list_mappings(network["id"]) == []


def shared_submission(files, network_db, count=2):
    network_db.migrate()
    service = attach_network(files, network_db)
    library = created_library(files, "approval-lab")["id"]
    networks = [service.create_network(f"approval-{n}")["id"] for n in range(count)]
    for network in networks:
        service.select_library(network, library)
    original = uploaded(files, library, "sample.md", b"# Sample\n\nA synthetic observation.\n")
    return service, networks, (library, original["id"], original["version"])


@pytest.mark.parametrize("first", [0, 1])
def test_only_last_explicit_vote_activates_the_same_snapshot(files, network_db, first):
    service, networks, source = shared_submission(files, network_db)
    a, b = networks[first], networks[1 - first]
    waiting = {"effective": False, "network_ids": []}
    assert service.source_approval(*source) == waiting
    vote = service.approve_with_result(a, *source)
    assert vote["mapping"]["status"] == "approved"
    assert vote["effective"] is False
    assert vote["activated_network_ids"] == []
    assert service.source_approval(*source) == waiting
    assert service.list_pending(b)[0]["source_id"] == source[1]
    assert service.approve_with_result(a, *source) == vote
    final = service.approve_with_result(b, *source)
    assert final["effective"] is True
    assert final["activated_network_ids"] == sorted(networks)
    restarted = service_for(files, network_db)
    assert restarted.source_approval(*source) == {"effective": True, "network_ids": sorted(networks)}
    assert restarted.approve_with_result(b, *source)["activated_network_ids"] == []


@pytest.mark.parametrize("same_last", [False, True])
def test_competing_transactions_report_exactly_one_activation(files, network_db, same_last):
    service, (a, b), source = shared_submission(files, network_db)
    if same_last:
        assert service.approve_with_result(a, *source)["effective"] is False
    barrier = threading.Barrier(2, timeout=10)

    def vote(network):
        # Independent open-library objects and PG connections; the process-local lock
        # of a single DiskLibrary must not be what serializes the two transactions.
        libraries = files_api.OpenLibraries(service.hub)
        try:
            worker = NetworkService(network_db.runtime_dsn, libraries)
            libraries.get(source[0])
            barrier.wait()
            return worker.approve_with_result(network, *source)
        finally:
            libraries.close()

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(vote, network) for network in ((b, b) if same_last else (a, b))]
        results = [future.result(timeout=15) for future in futures]
    assert sorted(result["activated_network_ids"] for result in results) == [[], sorted([a, b])]
    assert service.source_approval(*source) == {"effective": True, "network_ids": sorted([a, b])}
    with network_db.admin_connect() as conn:
        assert conn.execute(
            "SELECT count(*) FROM public.network_source_activation WHERE snapshot IS NOT NULL"
        ).fetchone() == (1,)


def test_vote_uses_current_members_even_when_a_mapping_is_absent(files, network_db):
    service, (a, b), source = shared_submission(files, network_db)
    assert not service.approve_with_result(a, *source)["effective"]
    c = service.create_network("later-member")["id"]
    service.select_library(c, source[0])
    with network_db.admin_connect() as conn:
        conn.execute(
            "DELETE FROM public.network_source WHERE network_id = %s AND library_id = %s AND source_id = %s",
            (c, *source[:2]),
        )
    assert service.remove_library(b, source[0])["removed"]
    assert service.locate(c, source[0], source_id=source[1]) is None
    assert service.source_approval(*source) == {"effective": False, "network_ids": []}
    assert service.approve_with_result(a, *source)["activated_network_ids"] == []
    with pytest.raises(NetworkError, match="library-not-selected"):
        service.approve_with_result(b, *source)
    service.register_source(*source[:2])
    assert service.approve_with_result(c, *source)["activated_network_ids"] == sorted([a, c])


def test_first_selection_grant_is_not_a_vote_on_a_pending_shared_source(files, network_db):
    service, (a, b), source = shared_submission(files, network_db)
    c = service.create_network("additional-member")["id"]
    service.select_library(c, source[0])
    assert not service.approve_with_result(a, *source)["effective"]
    assert not service.approve_with_result(b, *source)["effective"]
    assert service.source_approval(*source)["network_ids"] == []
    assert service.approve_with_result(c, *source)["activated_network_ids"] == sorted([a, b, c])


def test_activation_and_final_vote_roll_back_on_commit_failure(files, network_db):
    service, (a, b), source = shared_submission(files, network_db)
    assert not service.approve_with_result(a, *source)["effective"]
    with network_db.admin_connect() as conn:
        conn.execute("""CREATE FUNCTION refuse_release() RETURNS trigger LANGUAGE plpgsql AS $$
            BEGIN RAISE EXCEPTION 'rollback fixture'; END $$""")
        conn.execute("""CREATE CONSTRAINT TRIGGER refuse_release AFTER UPDATE
            ON public.network_source_activation
            DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION refuse_release()""")
    with pytest.raises(psycopg.errors.RaiseException, match="rollback fixture"):
        service.approve_with_result(b, *source)
    assert service.source_approval(*source)["effective"] is False
    assert service.list_pending(b)[0]["source_id"] == source[1]
    with network_db.admin_connect() as conn:
        assert conn.execute(
            "SELECT count(*) FROM public.network_source_activation WHERE snapshot IS NOT NULL"
        ).fetchone() == (0,)
        conn.execute("DROP TRIGGER refuse_release ON public.network_source_activation")
    assert service.approve_with_result(b, *source)["activated_network_ids"] == sorted([a, b])


def test_ordinary_source_and_historical_first_selection_do_not_announce_activation(files, network_db):
    service, networks, source = shared_submission(files, network_db, count=0)
    assert networks == []
    assert service.source_approval(*source) == {"effective": True, "network_ids": []}
    a = service.create_network("first")["id"]
    service.select_library(a, source[0])
    assert service.source_approval(*source) == {"effective": True, "network_ids": [a]}
    result = service.approve_with_result(a, *source)
    assert result["effective"] is True and result["activated_network_ids"] == []


def test_same_version_changed_body_cannot_reuse_activation_receipt(files, network_db):
    service, (a,), source = shared_submission(files, network_db, count=1)
    assert service.approve_with_result(a, *source)["activated_network_ids"] == [a]
    library = files.app.state.libraries.get(source[0])
    path = service.locate(a, source[0], source_id=source[1])["path"]
    edited = rewritten_source(library, path, "# Sample\n\nDifferent synthetic body.\n")
    library.apply({path: edited}, "ingest", "fixture: changed content")
    assert service.source_approval(*source) == {"effective": False, "network_ids": []}
    with pytest.raises(NetworkError, match="source-changed"):
        service.approve_with_result(a, *source)
    assert service.source_approval(source[0], source[1], source[2] + 1)["effective"] is False


def test_expiry_after_the_first_vote_refuses_the_last_vote(files, network_db):
    service, (a, b), source = shared_submission(files, network_db)
    assert not service.approve_with_result(a, *source)["effective"]
    response = files.post(SOURCE_EXPIRE.format(library_id=source[0], source_id=source[1]), json={})
    assert response.status_code == 200
    assert service.source_approval(*source)["effective"] is False
    with pytest.raises(NetworkError, match="source-not-current"):
        service.approve_with_result(b, *source)
    assert service.list_pending(b)[0]["source_id"] == source[1]


def test_old_vote_does_not_count_toward_a_different_live_version(files, network_db):
    service, (a, b), source = shared_submission(files, network_db)
    assert not service.approve_with_result(a, *source)["effective"]
    # The files backend versions a source by its original adding commit. As in
    # the single-network stale-version regression, seed a stored earlier vote
    # while keeping the exact same bytes, path and source identity.
    stale_version = source[2] - 1
    assert stale_version >= 1
    with network_db.admin_connect() as conn:
        conn.execute(
            "UPDATE public.network_source SET version = %s WHERE library_id = %s AND source_id = %s",
            (stale_version, *source[:2]),
        )
    assert not service.source_approval(*source[:2], stale_version)["effective"]
    assert not service.approve_with_result(b, *source)["effective"]
    assert not service.source_approval(*source)["effective"]
    with pytest.raises(NetworkError, match="version-changed"):
        service.approve_with_result(a, *source[:2], stale_version)
    assert service.approve_with_result(a, *source)["activated_network_ids"] == sorted([a, b])


@pytest.mark.parametrize("approve_before_join", [False, True], ids=["join-then-vote", "vote-then-join"])
def test_migration_preserves_historical_sources_and_a_prior_manual_vote(
    files, network_db, tmp_path, monkeypatch, approve_before_join
):
    legacy = tmp_path / "through-0005"
    legacy.mkdir()
    for sql_file in network_migrate.MIGRATIONS.glob("000[1-5]_*.sql"):
        shutil.copyfile(sql_file, legacy / sql_file.name)
    assert len(network_migrate.apply(network_db.admin_dsn, migrations_dir=legacy)) == 5
    service = attach_network(files, network_db)
    library = created_library(files, "legacy-shared")["id"]
    historical = uploaded(files, library, "old.md", b"ordinary historical text")
    a, b = [service.create_network(name)["id"] for name in ("old-a", "old-b")]
    service.select_library(a, library)
    service.register_default_upload_library(a, library)
    # The pre-0006 registrar wrote per-network snapshots, without an approval-round table.
    with monkeypatch.context() as legacy_registration:
        legacy_registration.setattr(NetworkService, "_track_approval", staticmethod(lambda *args: None))
        mixed = direct_upload(files, service, a, "mixed.md", b"one manual and one initial grant")["source"]
        if not approve_before_join:
            service.select_library(b, library)
        # A 0005 confirmation of the same snapshot changed only its status, not recorded_at.
        with network_db.admin_connect() as conn:
            conn.execute(
                "UPDATE public.network_source SET status = 'approved' "
                "WHERE network_id = %s AND source_id = %s",
                (a, mixed["id"]),
            )
        if approve_before_join:
            service.select_library(b, library)
        later = uploaded(files, library, "later.md", b"pending at upgrade")
        complete = direct_upload(files, service, a, "shared.md", b"approved before upgrade")["source"]
    with network_db.admin_connect() as conn:
        conn.execute(
            "UPDATE public.network_source SET status = 'approved' "
            "WHERE network_id = %s AND library_id = %s AND source_id = %s",
            (a, library, later["id"]),
        )
        conn.execute(
            "UPDATE public.network_source SET status = 'approved' WHERE source_id = %s", (complete["id"],)
        )
        assert dict(
            conn.execute(
                "SELECT network_id::text, joined_via FROM public.network_source WHERE source_id = %s",
                (complete["id"],),
            ).fetchall()
        ) == {
            a: "direct-upload",
            b: "library",
        }
    initial_a = service.locate(a, library, source_id=mixed["id"])
    initial_b = service.locate(b, library, source_id=mixed["id"])
    assert (initial_a["status"], initial_a["joined_via"]) == ("approved", "direct-upload")
    assert (initial_b["status"], initial_b["joined_via"]) == ("approved", "library")
    assert network_db.migrate() == [
        "0006_network_source_approval",
        "0007_network_index_cleanup",
        "0008_network_source_rejection",
        "0009_incremental_submission",
        "0011_reinstated_admission",
    ]
    ambiguous = (library, mixed["id"], mixed["version"])
    assert service.source_approval(*ambiguous) == {"effective": False, "network_ids": []}
    assert service.locate(a, library, source_id=mixed["id"]) == initial_a
    assert service.list_pending(a) == []
    assert {row["source_id"] for row in service.list_pending(b)} == {mixed["id"], later["id"]}
    assert service.locate(b, library, source_id=mixed["id"]) == dict(initial_b, status="pending")
    assert service.approve_with_result(a, *ambiguous)["activated_network_ids"] == []
    assert service.approve_with_result(b, *ambiguous)["activated_network_ids"] == sorted([a, b])
    assert service.source_approval(*ambiguous) == {"effective": True, "network_ids": sorted([a, b])}
    assert service.approve_with_result(b, *ambiguous)["activated_network_ids"] == []
    old = (library, historical["id"], historical["version"])
    pending = (library, later["id"], later["version"])
    assert service.source_approval(*old) == {"effective": True, "network_ids": sorted([a, b])}
    assert service.approve_with_result(a, *old)["activated_network_ids"] == []
    assert not service.source_approval(*pending)["effective"]
    assert service.approve_with_result(b, *pending)["activated_network_ids"] == sorted([a, b])
    previous = (library, complete["id"], complete["version"])
    assert service.source_approval(*previous) == {"effective": True, "network_ids": sorted([a, b])}
    assert service.approve_with_result(b, *previous)["activated_network_ids"] == []
    with network_db.admin_connect() as conn:
        assert conn.execute(
            "SELECT snapshot ? 'joined_via' FROM public.network_source_activation "
            "WHERE library_id = %s AND source_id = %s",
            previous[:2],
        ).fetchone() == (False,)


def test_pending_round_survives_replacement_of_its_electorate(files, network_db):
    service, (a,), source = shared_submission(files, network_db, count=1)
    c = service.create_network("replacement")["id"]
    service.select_library(c, source[0])
    with network_db.admin_connect() as conn:
        conn.execute("DELETE FROM public.network_library WHERE network_id = %s", (a,))
    assert service.source_approval(*source) == {"effective": False, "network_ids": []}
    assert service.approve_with_result(c, *source)["activated_network_ids"] == [c]
    assert service.approve_with_result(c, *source)["activated_network_ids"] == []


def test_unfinished_registration_cannot_consume_the_final_vote(files, network_db):
    service, (a,), source = shared_submission(files, network_db, count=1)
    service.mark_pending_source(*source[:2])
    with pytest.raises(NetworkError, match="source-registration-pending"):
        service.approve_with_result(a, *source)
    assert service.source_approval(*source) == {"effective": False, "network_ids": []}
    assert service.list_pending(a)[0]["source_id"] == source[1]
    service.register_source(*source[:2])
    assert service.approve_with_result(a, *source)["activated_network_ids"] == [a]


def test_direct_upload_activates_both_origins_only_on_final_vote(files, network_db):
    network_db.migrate()
    service = attach_network(files, network_db)
    a, b = [service.create_network(name)["id"] for name in ("direct-origin", "associated-origin")]
    library = service.ensure_default_upload_library(a)["library_id"]
    service.select_library(b, library)
    result = direct_upload(files, service, a, "rain.md", b"# Rain\n\nSynthetic rainfall observation.\n")
    source = (library, result["source"]["id"], result["source"]["version"])
    assert result["library_id"] == library
    first = service.approve_with_result(a, *source)
    assert first["mapping"]["joined_via"] == "direct-upload"
    assert first["activated_network_ids"] == []
    assert service.source_approval(*source) == {"effective": False, "network_ids": []}
    last = service.approve_with_result(b, *source)
    assert last["mapping"]["joined_via"] == "library"
    assert last["activated_network_ids"] == sorted([a, b])
    assert service.source_approval(*source) == {"effective": True, "network_ids": sorted([a, b])}
    assert service.approve_with_result(b, *source)["activated_network_ids"] == []
    assert service.approve_with_result(a, *source)["activated_network_ids"] == []


# -- search excludes originals whose approval round has not released them (#552) ---------------


class SearchQmd:
    """QMD of the test: the collection, update and search calls a search makes, answered from a
    table of results by (collection, query). Same shape as the one in ``tests/files``."""

    def __init__(self):
        self.registered = {}
        self.results = {}

    def __call__(self, *args):
        if args[:2] == ("collection", "show"):
            if args[2] in self.registered:
                return 0, f"collection {args[2]}\n  Path: {self.registered[args[2]]}\n"
            return 1, "no such collection"
        if args[:2] == ("collection", "add"):
            self.registered[args[4]] = args[2]
            return 0, ""
        if args[:2] == ("collection", "remove"):
            self.registered.pop(args[2], None)
            return 0, ""
        if args[0] == "update":
            return 0, ""
        if args[0] == "search":
            value = self.results.get((args[2], args[8]), [])
            return 0, json.dumps(value[: int(args[4])])
        return 0, ""


def qmd_hit(collection, filename, *, line=1, start=1, count=1, body="正文", score=0, title="qmd title"):
    return {
        "file": f"qmd://{collection}/{filename}",
        "line": line,
        "score": score,
        "title": title,
        "snippet": f"@@ -{start},{count} @@ (0 before, 0 after)\n{body}",
    }


def cited_article(paths, quoted, *, title="混编"):
    """One wiki article citing every path of ``paths`` once, in the shape of the compile output."""
    keys = [f"k{index}" for index in range(1, len(paths) + 1)]
    body_lines = [f"引用{key}。[^{key}]" for key in keys]
    footnotes = [
        f'[^{key}]: "{line}" — [源](<{path}#L1>)' for key, path, line in zip(keys, paths, quoted, strict=True)
    ]
    return (
        "---\n"
        f'title: "{title}"\n'
        'category: "reference"\n'
        f"sources: [{', '.join(f'"{path}"' for path in paths)}]\n"
        'updated: "2026-12-26"\n'
        "---\n"
        "\n"
        f"# {title}\n"
        "\n" + "\n\n".join(body_lines) + "\n\n" + "\n".join(footnotes) + "\n"
    )


def search_for(client, library_id, query="标记", **extra):
    response = client.post(f"/v1/libraries/{library_id}/search", json={"query": query, **extra})
    assert response.status_code == 200, response.text
    return response.json()


@pytest.fixture
def network_search(tmp_path, monkeypatch, network_db):
    """A started files service with a fake QMD and the knowledge network of the test attached."""
    monkeypatch.setattr(files_api, "today", lambda: SAMPLE_DATE)
    fake = SearchQmd()
    network_db.migrate()
    root, runtime = tmp_path / "libraries", tmp_path / "runtime"
    root.mkdir(exist_ok=True)
    opened = []

    def open_service():
        """One started service over the root: a restart takes a new one and closes the last."""
        client = TestClient(create_app(storage=FILES, library_root=root, runtime_dir=runtime, qmd=fake))
        client.__enter__()
        opened.append(client)
        return client

    try:
        client = open_service()
        yield client, attach_network(client, network_db), fake, open_service
    finally:
        for holder in opened:
            holder.close()


def test_search_excludes_pending_original_and_releases_it_on_the_last_vote(network_search, network_db):
    client, service, fake, open_service = network_search
    network, second = [service.create_network(name)["id"] for name in ("first", "later-voter")]
    library = created_library(client, "personal", "个人库")
    kept = uploaded(client, library["id"], "kept.md", b"alpha1 appears here.\n")
    # The first selection admits what the library holds now; the later upload stays pending.
    assert service.select_library(network, library["id"])["first"] is True
    assert service.select_library(second, library["id"])["first"] is True
    later = uploaded(client, library["id"], "later.md", b"zephyr42 appears later.\n")
    assert {mapping["source_id"] for mapping in service.list_pending(network)} == {later["id"]}

    article = cited_article([kept["path"], later["path"]], ["alpha1", "zephyr42"])
    library_object = client.app.state.libraries.get(library["id"])
    library_object.apply({"wiki/references/mixed.md": article.encode()}, "compile", "write mixed")
    wiki_id = str(library_object.config().get("wiki_id"))
    wiki_name, raw_name = f"lib-{wiki_id}", f"raw-{wiki_id}"
    fake.results[(wiki_name, "混编")] = [
        qmd_hit(wiki_name, "references/mixed.md", line=8, start=8, count=2, body="引用k1。zephyr42 摘录。")
    ]
    fake.results[(raw_name, "标记")] = [
        qmd_hit(raw_name, later["path"].removeprefix("raw/"), body="zephyr42 appears later."),
        qmd_hit(raw_name, kept["path"].removeprefix("raw/"), body="alpha1 appears here.", score=1),
    ]

    # The stale wiki index still returns the article, but one citation names a pending original:
    # the whole hit stays out, its snippet with the pending marker included.
    wiki = search_for(client, library["id"], "混编")
    assert wiki["fallback"] is True and wiki["hits"] == []
    assert "zephyr42" not in json.dumps(wiki)
    record = json.loads(
        (client.app.state.settings.runtime_dir / "runs" / f"search-{wiki['run_id']}.json").read_text(
            encoding="utf-8"
        )
    )
    assert record["retrieval"]["libraries"][0]["wiki"]["hits"] == 0

    # The raw fallback: the pending original is not served, the approved one is.
    raw = search_for(client, library["id"])
    assert [hit["document"]["filename"] for hit in raw["hits"]] == [kept["path"]]

    # The personal library still lists the pending source: management preview is unchanged.
    listed = client.get(SOURCES.format(library_id=library["id"])).json()["items"]
    assert {item["id"] for item in listed} >= {kept["id"], later["id"]}
    client.__exit__(None, None, None)  # the restarted services need the library root

    # A restart holds no memory of an old pass: the pending source stays out.
    fresh = open_service()
    attach_network(fresh, network_db)
    assert [hit["document"]["filename"] for hit in search_for(fresh, library["id"])["hits"]] == [kept["path"]]

    fresh.__exit__(None, None, None)

    # One vote is not enough while the second network has not consented. The vote goes through
    # the restarted service: nothing of the first one is used any more.
    fresh = open_service()
    live_service = attach_network(fresh, network_db)
    live_service.approve(network, library["id"], later["id"], later["version"])
    assert [hit["document"]["filename"] for hit in search_for(fresh, library["id"])["hits"]] == [kept["path"]]
    assert service_for(fresh, network_db).source_approval(library["id"], later["id"], later["version"]) == {
        "effective": False,
        "network_ids": [],
    }

    fresh.__exit__(None, None, None)

    # The last vote releases the original; a search finds it, marker and all.
    fresh = open_service()
    attach_network(fresh, network_db).approve(second, library["id"], later["id"], later["version"])
    released = search_for(fresh, library["id"])
    assert [hit["document"]["filename"] for hit in released["hits"]] == [later["path"], kept["path"]]
    assert "zephyr42 appears later." in released["hits"][0]["source_refs"][0]["text"]
    wiki = search_for(fresh, library["id"], "混编")
    assert [ref["path"] for ref in wiki["hits"][0]["source_refs"]] == [kept["path"], later["path"]]


def test_same_named_pending_source_in_another_library_stays_out_of_merged_hits(network_search):
    client, service, fake, _open_service = network_search
    network = service.create_network("shared")["id"]
    first = created_library(client, "one", "一库")
    other = created_library(client, "two", "二库")
    same = b"gamma7 appears once.\n"
    approved = uploaded(client, first["id"], "same.md", same)
    assert service.select_library(network, first["id"])["first"] is True
    assert service.select_library(network, other["id"])["first"] is True
    uploaded(client, other["id"], "same.md", same)
    assert service.approve(network, first["id"], approved["id"], approved["version"])

    collections = {}
    for library in (first, other):
        library_object = client.app.state.libraries.get(library["id"])
        wiki_id = str(library_object.config().get("wiki_id"))
        collections[library["id"]] = f"raw-{wiki_id}"
        fake.results[(f"raw-{wiki_id}", "标记")] = [
            qmd_hit(
                f"raw-{wiki_id}",
                client.app.state.libraries.get(library["id"]).sources()[0]["path"].removeprefix("raw/"),
                body="gamma7 appears once.",
            )
        ]

    alone = search_for(client, other["id"])
    assert alone["hits"] == []  # the same name in the other library does not release this one
    fine = search_for(client, first["id"])
    assert len(fine["hits"]) == 1 and fine["hits"][0]["library_id"] == first["id"]

    merged = client.post("/v1/search", json={"query": "标记", "library_ids": [first["id"], other["id"]]})
    assert merged.status_code == 200, merged.text
    hits = merged.json()["hits"]
    assert [hit["library_id"] for hit in hits] == [first["id"]]
    assert hits[0]["source_refs"][0]["source_id"] == approved["id"]


def test_wiki_hit_citing_only_a_pending_original_is_dropped_without_failing(network_search, network_db):
    """A wiki page whose only citation names a pending original: the request still answers 200,
    serves no wiki hit, leaks none of the pending marker, and the raw fallback keeps only the
    approved original — also in the merged search with another library."""
    client, service, fake, _open_service = network_search
    network = service.create_network("only-pending")["id"]
    library = created_library(client, "personal", "个人库")
    kept = uploaded(client, library["id"], "kept.md", b"alpha1 appears here.\n")
    assert service.select_library(network, library["id"])["first"] is True
    later = uploaded(client, library["id"], "later.md", b"zephyr42 appears later.\n")
    article = cited_article([later["path"]], ["zephyr42"], title="只引待审")
    library_object = client.app.state.libraries.get(library["id"])
    library_object.apply(
        {"wiki/references/only-pending.md": article.encode()}, "compile", "write only-pending"
    )
    wiki_id = str(library_object.config().get("wiki_id"))
    wiki_name, raw_name = f"lib-{wiki_id}", f"raw-{wiki_id}"
    fake.results[(wiki_name, "只引待审")] = [
        qmd_hit(
            wiki_name, "references/only-pending.md", line=7, start=7, count=2, body="引用k1。zephyr42 摘录。"
        )
    ]
    # A page whose citation cannot verify serves nothing either: with the check, a hit without a
    # verified reference stays out whole.
    unverifiable = cited_article([later["path"]], ["这句话不在原文里"], title="引而不验")
    library_object.apply(
        {"wiki/references/unverified.md": unverifiable.encode()}, "compile", "write unverified"
    )
    fake.results[(wiki_name, "引而不验")] = [
        qmd_hit(wiki_name, "references/unverified.md", line=7, start=7, count=2, body="引用k1。")
    ]
    fake.results[(raw_name, "只引待审")] = [
        qmd_hit(raw_name, later["path"].removeprefix("raw/"), body="zephyr42 appears later."),
        qmd_hit(raw_name, kept["path"].removeprefix("raw/"), body="alpha1 appears here.", score=1),
    ]

    body = search_for(client, library["id"], "只引待审")
    assert body["fallback"] is True and body["hits"] != []
    assert [hit["document"]["filename"] for hit in body["hits"]] == [kept["path"]]
    assert all(hit["layer"] == "raw" for hit in body["hits"])
    assert "zephyr42" not in json.dumps(body)
    record = json.loads(
        (client.app.state.settings.runtime_dir / "runs" / f"search-{body['run_id']}.json").read_text(
            encoding="utf-8"
        )
    )
    assert record["retrieval"]["libraries"][0]["wiki"]["hits"] == 0

    unverifiable_body = search_for(client, library["id"], "引而不验")
    assert unverifiable_body["hits"] == []
    assert "zephyr42" not in json.dumps(unverifiable_body)

    # The merged search keeps another library's normal hits while this one contributes only
    # what the check releases.
    other = created_library(client, "clean", "净库")
    clean = uploaded(client, other["id"], "clean.md", b"omega8 appears here.\n")
    other_library = client.app.state.libraries.get(other["id"])
    fake.results[(f"raw-{other_library.config().get('wiki_id')}", "只引待审")] = [
        qmd_hit(
            f"raw-{other_library.config().get('wiki_id')}",
            clean["path"].removeprefix("raw/"),
            body="omega8 appears here.",
        )
    ]
    merged = client.post(
        "/v1/search", json={"query": "只引待审", "library_ids": [library["id"], other["id"]]}
    )
    assert merged.status_code == 200, merged.text
    hits = merged.json()["hits"]
    assert {hit["library_id"] for hit in hits} == {library["id"], other["id"]}
    assert [hit["document"]["filename"] for hit in hits if hit["library_id"] == library["id"]] == [
        kept["path"]
    ]
    assert all("zephyr42" not in json.dumps(hit) for hit in hits)


def test_wiki_hit_whose_reference_loses_its_record_keeps_the_library_behaviour(
    network_search, tmp_path, monkeypatch
):
    """A verified citation whose record is missing must not break the search and must not be
    released: without any network the hit stays as it always did; where a network answers, it
    cannot confirm the original and the hit it alone supports is not served."""
    from lore_library import files_search

    client, service, fake, _open_service = network_search

    def prepare(target, fake_results):
        made_library = created_library(target, "plain", "普通库")
        kept = uploaded(target, made_library["id"], "kept.md", b"alpha1 appears here.\n")
        article = cited_article([kept["path"]], ["alpha1"], title="失引")
        library_object = target.app.state.libraries.get(made_library["id"])
        library_object.apply({"wiki/references/lost.md": article.encode()}, "compile", "write lost")
        name = f"lib-{library_object.config().get('wiki_id')}"
        fake_results[(name, "失引")] = [
            qmd_hit(name, "references/lost.md", line=7, start=7, count=2, body="引用k1。")
        ]
        return made_library, library_object

    # Without a network configured at all the admission gate is None: the record-less reference
    # keeps the behaviour it had before the check, and the request does not fail.
    plain_root, plain_runtime = tmp_path / "plain-libraries", tmp_path / "plain-runtime"
    plain_root.mkdir(exist_ok=True)
    with TestClient(
        create_app(storage=FILES, library_root=plain_root, runtime_dir=plain_runtime, qmd=fake)
    ) as plain_client:
        library, _object = prepare(plain_client, fake.results)
        monkeypatch.setattr(files_search, "_records_of", lambda own: {})
        plain = search_for(plain_client, library["id"], "失引")
        assert plain["fallback"] is True
        assert len(plain["hits"]) == 1 and plain["hits"][0]["layer"] == "wiki"
        assert plain["hits"][0]["source_refs"] == []

    # Where a network answers, it cannot confirm the original, so the hit is not served.
    monkeypatch.undo()
    library, _object = prepare(client, fake.results)
    network = service.create_network("with-net")["id"]
    service.select_library(network, library["id"])
    monkeypatch.setattr(files_search, "_records_of", lambda own: {})
    guarded = search_for(client, library["id"], "失引")
    assert guarded["hits"] == []


# -- the compile of the Wiki takes only effective sources (issue #557) ------------------------


class CompileScript:
    """A model of the compile test: one written answer per ``label``, every prompt kept."""

    def __init__(self, replies):
        from lore_library.knowledge.llm import ModelResponse

        self._response = ModelResponse
        self.replies = dict(replies)
        self.prompts = {}

    def complete(self, request):
        self.prompts[request.label] = request.prompt
        return self._response(
            text=self.replies[request.label],
            usage={"input_tokens": 1, "output_tokens": 1, "reasoning_tokens": 0, "cached_tokens": None},
            record={"label": request.label, "outcome": "ok"},
        )


def compile_plan(paths):
    return json.dumps(
        {
            "articles": [
                {
                    "slug": "first-note",
                    "action": "create",
                    "title": "第一条",
                    "category": "reference",
                    "sources": list(paths),
                    "reason": "新来源没有文章覆盖",
                }
            ],
            "drop": [],
            "not_covered": [],
        },
        ensure_ascii=False,
    )


def compile_write(paths):
    quotes = {
        "first.md": (3, "alpha1 appears here."),
        "later.md": (3, "zephyr42 appears later."),
    }
    sentences = {"first.md": "alpha1 是生效的依据。", "later.md": "zephyr42 是新的依据。"}
    citations, body = [], ""
    for n, path in enumerate(paths, start=1):
        name = "later.md" if path.endswith("later.md") else "first.md"
        start, quote = quotes[name]
        citations.append(
            {"key": f"k{n}", "path": path, "start_line": start, "end_line": start, "quote": quote}
        )
        body += f"{sentences[name]}[^k{n}]\n\n"
    return json.dumps(
        {
            "title": "第一条",
            "summary": "生效来源的摘要。",
            "body": body.rstrip("\n"),
            "citations": citations,
            "tags": [],
            "aliases": [],
            "confidence": "high",
            "volatility": "cold",
            "see_also": [],
            "source_notes": [],
            "relations": [],
        },
        ensure_ascii=False,
    )


@pytest.mark.parametrize("release", ["vote", "final-unlink"])
def test_wiki_compile_excludes_pending_sources_until_approved(network_db, tmp_path, monkeypatch, release):
    assert network_db.migrate() == [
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
    ]
    monkeypatch.setattr(files_api, "today", lambda: SAMPLE_DATE)
    (tmp_path / "libraries").mkdir(exist_ok=True)
    model = CompileScript({})
    with TestClient(
        create_app(
            storage=FILES, library_root=tmp_path / "libraries", runtime_dir=tmp_path / "runtime", model=model
        ),
        base_url="http://127.0.0.1",
    ) as client:
        service = NetworkService(network_db.runtime_dsn, client.app.state.libraries)
        network = service.create_network("compile-net")
        library = created_library(client, "compile", "编译库")
        first = uploaded(client, library["id"], "first.md", b"# First\n\nalpha1 appears here.\n")
        # Publish the ordinary library's valid old version before either selection.
        model.replies = {
            "plan": compile_plan([first["path"]]),
            "write:first-note": compile_write([first["path"]]),
        }
        url = f"/v1/libraries/{library['id']}/wiki/generate"
        report = client.post(url, json={}).json()
        assert report["published"] is True
        assert "change_id" not in report and "wiki_changes" not in report
        assert service.select_library(network["id"], library["id"])["first"] is True
        other = service.create_network("second-net")["id"]
        assert service.select_library(other, library["id"])["first"] is True
        later = uploaded(client, library["id"], "later.md", b"# Later\n\nzephyr42 appears later.\n")
        # B supersedes the effective A — a row the relations rebuild would say of it. The edit
        # happens before the pending mapping is recorded, so the vote can name the live version.
        holding = client.app.state.libraries.get(library["id"])
        head, body = frontmatter.split(holding.read_bytes(later["path"]).decode("utf-8"))
        fields = frontmatter.load(head)
        fields["lore_supersedes"] = first["path"]
        holding.apply(
            {later["path"]: ("---\n" + frontmatter.dump(fields) + "\n---\n\n" + body).encode()},
            "ingest",
            "fixture: the pending source supersedes the effective one",
        )
        later_version = holding.source_versions().get(later["path"], holding.revision())
        assert [m["source_id"] for m in service.refresh(network["id"])] == [later["id"]]
        assert [m["source_id"] for m in service.refresh(other)] == [later["id"]]
        client.app.state.network = NetworkRuntime(service, None)
        service.approve(other, library["id"], later["id"], later_version)
        # A second vote is missing. The rewrite sees only the first source.
        plan = json.loads(compile_plan([first["path"]]))
        plan["articles"][0]["action"] = "update"
        model.replies = {
            "plan": json.dumps(plan),
            "write:first-note": compile_write([first["path"]]).replace("第一条", "待审修改"),
        }
        store = WikiCandidates(tmp_path / "runtime", holding)
        before = holding.git.head()
        page = client.post(f"/page/libraries/{library['id']}/compile", data={"scope": "all"}, headers=SAME)
        batch = store.pending()
        assert page.status_code == 200 and batch and batch["change_id"] in page.text
        assert "待审修改" in batch["items"][0]["text"] and list(batch["sources"]) == [first["path"]]
        report = client.post(url, json={"scope": "all"}).json()
        assert report["published"] is False and report["change_id"] == batch["change_id"]
        assert holding.git.head() == before and "待审修改" not in str(model.prompts)
        for prompt in model.prompts.values():
            assert "zephyr42" not in prompt
        backlog = client.get(f"/v1/libraries/{library['id']}/wiki/backlog").json()
        assert later["path"] in [item["path"] for item in backlog["uncovered"]]  # preview still says B
        article = client.get(f"/v1/libraries/{library['id']}/wiki/first-note.md")
        assert article.status_code == 200
        said = article.json()
        assert [check["path"] for check in said["checks"]] == [first["path"]]
        rows = client.get(f"/v1/libraries/{library['id']}/relations").json()["relations"]
        assert rows and all(row.get("path") != later["path"] for row in rows)  # no supersede row of B

        if release == "vote":
            service.approve(network["id"], library["id"], later["id"], later_version)
        else:
            assert service.remove_library(other, library["id"])["removed"]
            assert service.remove_library(network["id"], library["id"])["removed"]
        plan = json.loads(compile_plan(list((first["path"], later["path"]))))
        plan["articles"][0]["action"] = "update"
        written = json.loads(compile_write([first["path"], later["path"]]))
        written["relations"] = [
            {
                "subject": "第一条",
                "subject_type": "policy",
                "verb": "applies-to",
                "object": "全体员工",
                "object_type": "employee",
                "value": None,
                "unit": None,
                "qualifiers": {},
                "note": None,
                "evidence": ["k1", "k2"],
            }
        ]
        model.replies = {
            "plan": json.dumps(plan, ensure_ascii=False),
            "write:first-note": json.dumps(written, ensure_ascii=False),
        }
        report = client.post(url, json={}).json()
        if release == "vote":
            assert not report["published"] and report["change_id"] != batch["change_id"]
            updated = store.pending(report["change_id"])
            assert set(updated["sources"]) == {first["path"], later["path"]}
            assert "lore_relations" in updated["items"][0]["text"]
            assert holding.git.head() == before and store.pending(batch["change_id"]) is None
            assert service.remove_library(other, library["id"])["removed"]
            assert service.remove_library(network["id"], library["id"])["removed"]
            report = client.post(url, json={}).json()
        # The original publication assertions apply only after the final association is gone.
        assert report["published"] is True
        article = client.get(f"/v1/libraries/{library['id']}/wiki/first-note.md").json()
        assert [check["path"] for check in article["checks"]] == [first["path"], later["path"]]
        rows = client.get(f"/v1/libraries/{library['id']}/relations").json()["relations"]
        assert {row["path"] for row in rows if row["kind"] == "article-cites-source"} == {
            first["path"],
            later["path"],
        }
        relation = next(row for row in rows if row["kind"] == "concept-relation")
        assert {entry["path"] for entry in relation["evidence"]} == {first["path"], later["path"]}


def test_unparsable_wiki_pages_stay_out_where_the_check_answers(network_search, tmp_path):
    """A wiki hit whose page cannot be read, parsed or cited names no verifiable reference; where
    the knowledge network answers, the whole hit stays out — title and snippet included — even
    when a stale index replays it. Without a network these hits keep the behaviour they had."""
    client, service, fake, _open_service = network_search
    network = service.create_network("broken-pages")["id"]
    library = created_library(client, "personal", "个人库")
    uploaded(client, library["id"], "kept.md", b"alpha1 appears here.\n")
    assert service.select_library(network, library["id"])["first"] is True
    uploaded(client, library["id"], "later.md", b"zephyr42 appears later.\n")
    library_object = client.app.state.libraries.get(library["id"])
    wiki_id = str(library_object.config().get("wiki_id"))
    wiki_name, _raw_name = f"lib-{wiki_id}", f"raw-{wiki_id}"
    library_object.apply(
        {
            "wiki/references/bad-head.md": (
                "---\ntitle: 坏头\nsources: [未闭合\n---\n\n正文。[^k1]\n\n"
                '[^k1]: "x" — [源](<raw/articles/kept.md#L1>)\n'.encode()
            ),
            "wiki/references/bad-cite.md": (
                '---\ntitle: "坏引"\ncategory: "reference"\nsources: ["raw/articles/kept.md"]\n---\n\n'
                "正文。[^k1]\n\n[^k1]: 这条脚注不是可核验的引文\n"
            ).encode(),
        },
        "compile",
        "write broken pages",
    )
    # references/deleted.md is never written: only the stale index still names it.
    for _index, (query, filename) in enumerate(
        [
            ("坏头", "references/bad-head.md"),
            ("坏引", "references/bad-cite.md"),
            ("已删页", "references/deleted.md"),
        ]
    ):
        fake.results[(wiki_name, query)] = [
            qmd_hit(wiki_name, filename, line=1, start=1, count=1, body="zephyr42 摘录。")
        ]
        body = search_for(client, library["id"], query)
        assert body["hits"] == []
        assert "zephyr42" not in json.dumps(body)

    # Without a network configured the same pages keep the behaviour they had: the hit is
    # answered (mapped as missing), the request does not fail.
    plain_root, plain_runtime = tmp_path / "plain-libraries", tmp_path / "plain-runtime"
    plain_root.mkdir(exist_ok=True)
    with TestClient(
        create_app(storage=FILES, library_root=plain_root, runtime_dir=plain_runtime, qmd=fake)
    ) as plain:
        plain_library = created_library(plain, "plain", "普通库")
        plain_object = plain.app.state.libraries.get(plain_library["id"])
        plain_object.apply(
            {
                "wiki/references/bad-head.md": (
                    "---\ntitle: 坏头\nsources: [未闭合\n---\n\n正文。[^k1]\n\n"
                    '[^k1]: "x" — [源](<raw/articles/kept.md#L1>)\n'.encode()
                ),
                "wiki/references/bad-cite.md": (
                    '---\ntitle: "坏引"\ncategory: "reference"\nsources: ["raw/articles/kept.md"]\n---\n\n'
                    "正文。[^k1]\n\n[^k1]: 这条脚注不是可核验的引文\n"
                ).encode(),
            },
            "compile",
            "write broken pages",
        )
        plain_name = f"lib-{plain_object.config().get('wiki_id')}"
        for query, filename in [
            ("坏头", "references/bad-head.md"),
            ("坏引", "references/bad-cite.md"),
            ("已删页", "references/deleted.md"),
        ]:
            fake.results[(plain_name, query)] = [
                qmd_hit(plain_name, filename, line=1, start=1, count=1, body="正文。")
            ]
            baseline = search_for(plain, plain_library["id"], query)
            assert len(baseline["hits"]) == 1 and baseline["hits"][0]["layer"] == "wiki"
            assert baseline["hits"][0]["mapping_status"] == "missing"
            assert baseline["hits"][0]["source_refs"] == []


@pytest.mark.parametrize("release", ["vote", "final-unlink"])
def test_personal_ask_and_citation_wait_for_the_final_vote(network_search, release):
    client, network, qmd, _ = network_search
    library = created_library(client, "observations")["id"]
    base = f"/v1/libraries/{library}"
    kept = uploaded(client, library, "first.md", b"Amber observation.\n")
    a, b = [network.create_network(name)["id"] for name in ("east", "west")]
    for member in (a, b):
        network.select_library(member, library)
    pending = uploaded(client, library, "later.md", b"Violet observation.\n")
    identity = (library, pending["id"], pending["version"])
    collection = f"raw-{library}"
    qmd.results[collection, "observation"] = [
        qmd_hit(collection, item["path"].removeprefix("raw/")) for item in (pending, kept)
    ]
    model = CompileScript(
        {"ask": json.dumps({"status": "answered", "answer": "Observation [E1].", "missing": None})}
    )
    client.app.state.model = model

    for voter, effective in ((a, False), (b, True)):
        if release == "vote":
            assert network.approve_with_result(voter, *identity)["effective"] is effective
        else:
            assert network.remove_library(voter, library)["removed"]
            assert network.source_approval(*identity)["effective"] is effective
        assert client.get(f"{base}/sources/{pending['id']}/content").content == b"Violet observation.\n"
        model.prompts.clear()
        answer = client.post(f"{base}/ask", json={"question": "observation"}).json()
        assert answer["grounding_status"] == "grounded"
        assert "Amber observation." in model.prompts["ask"]
        assert ("Violet observation." in model.prompts["ask"]) is effective
        expected = pending if effective else kept
        assert [ref["source_id"] for ref in answer["references"]] == [expected["id"]]

        lines = {"start_line": 1, "end_line": 1}
        resolved = client.post(
            f"{base}/sources/resolve", json={"source_ref": {"source_id": pending["id"], **lines}}
        ).json()
        verified = client.post(
            f"{base}/citations/verify",
            json={"path": pending["path"], "quote": "Violet observation.", **lines},
        ).json()
        if effective:
            assert resolved["status"] == "resolved" and resolved["text"] == "Violet observation."
            assert verified["ok"] is True
        else:
            assert resolved["status"] == "failed" and resolved["error"] == "source_not_found"
            assert "text" not in resolved and "lines" not in resolved
            assert verified["ok"] is False and verified["code"] == "source_not_found"
            assert verified["title"] is None and verified["file_line_start"] is None


# -- the rejection of one network ends the approval of the whole source (issue #475) -------


@pytest.mark.parametrize("first", [0, 1])
def test_one_rejection_ends_the_whole_approval_in_either_order(files, network_db, first):
    service, networks, source = shared_submission(files, network_db)
    a, b = networks[first], networks[1 - first]
    vote = service.approve_with_result(a, *source)
    assert vote["effective"] is False

    rejected = service.reject(b, *source[:2], source[2], "内容与该网无关")
    assert rejected == {
        "library_id": source[0],
        "source_id": source[1],
        "version": source[2],
        "network_id": b,
        "reason": "内容与该网无关",
        "decided_at": rejected["decided_at"],
    }
    # The whole material is refused: no operative todo is left and no incremental update exists.
    assert service.source_approval(*source) == {"effective": False, "network_ids": []}
    assert service.list_pending(a) == []
    assert service.list_pending(b) == []
    assert [mapping["status"] for mapping in service.list_mappings(a)] == ["rejected"]
    assert [mapping["status"] for mapping in service.list_mappings(b)] == ["rejected"]
    with network_db.admin_connect() as conn:
        assert conn.execute(
            "SELECT count(*) FROM public.network_source_activation WHERE snapshot IS NOT NULL"
        ).fetchone() == (0,)
    assert vote["activated_network_ids"] == []

    # A late consent of the other network changes nothing, and a restart reads the same state.
    restarted = service_for(files, network_db)
    with pytest.raises(NetworkError) as late:
        restarted.approve_with_result(a, *source)
    assert late.value.reason == "source-rejected"
    assert restarted.source_rejection(source[0], source[1]) == rejected
    assert restarted.reject(b, *source[:2], source[2], "另写的原因") == rejected


def test_rejection_refuses_the_first_consent_and_starts_from_the_rejection(files, network_db):
    service, (a, b), source = shared_submission(files, network_db)
    rejected = service.reject(a, *source[:2], source[2], "来源不可信")
    assert rejected["network_id"] == a
    with pytest.raises(NetworkError) as late:
        service.approve_with_result(b, *source)
    assert late.value.reason == "source-rejected"
    assert service.source_approval(*source) == {"effective": False, "network_ids": []}
    assert service.list_pending(b) == []
    assert service.source_rejection(source[0], source[1]) == rejected


def test_rejection_requires_a_reason_and_a_valid_identity(files, network_db):
    service, (a, b), source = shared_submission(files, network_db)
    for bad in ("", "   ", None, 5):
        with pytest.raises(NetworkError) as missing:
            service.reject(a, *source[:2], source[2], bad)
        assert missing.value.reason == "invalid-input"
    assert service.source_rejection(source[0], source[1]) is None
    assert service.list_pending(a) and service.list_pending(b)

    with pytest.raises(NetworkError) as unknown_network:
        service.reject(str(uuid4()), *source[:2], source[2], "原因")
    assert unknown_network.value.reason == "network-not-found"
    with pytest.raises(NetworkError) as absent:
        service.reject(a, source[0], "0" * 64, source[2], "原因")
    assert absent.value.reason == "mapping-not-found"
    with pytest.raises(NetworkError) as wrong_version:
        service.reject(a, *source[:2], source[2] + 1, "原因")
    assert wrong_version.value.reason == "version-changed"
    assert service.source_rejection(source[0], source[1]) is None
    # Nothing was refused yet: both networks still hold their pending round untouched.
    assert [mapping["status"] for mapping in service.list_mappings(a)] == ["pending"]


def test_a_completed_approval_refuses_a_late_rejection(files, network_db):
    """A rejection may not overwrite a decision the round has already reached: after the
    snapshot is effective, both networks keep their approval and no rejection is saved."""
    service, (a, b), source = shared_submission(files, network_db)
    assert service.approve_with_result(a, *source)["effective"] is False
    assert service.approve_with_result(b, *source)["effective"] is True

    with pytest.raises(NetworkError) as late:
        service.reject(b, *source[:2], source[2], "迟到的意见")
    assert late.value.reason == "source-approved"
    approval = service.source_approval(*source)
    assert approval["effective"] is True and set(approval["network_ids"]) == {a, b}
    assert service.source_rejection(source[0], source[1]) is None
    assert [mapping["status"] for mapping in service.list_mappings(a)] == ["approved"]
    assert [mapping["status"] for mapping in service.list_mappings(b)] == ["approved"]


def test_a_drifted_body_refuses_rejection_without_a_decision(files, network_db):
    """A body that changed under the same version is no longer a valid todo: pending items
    drop it, and neither network can reject what it can no longer see."""
    service, (a, b), source = shared_submission(files, network_db)
    library = files.app.state.libraries.get(source[0])
    path = service.locate(a, source[0], source_id=source[1])["path"]
    edited = rewritten_source(library, path, "# Sample\n\nA drifted synthetic body.\n")
    library.apply({path: edited}, "ingest", "fixture: drifted content")

    assert service.pending_items(a) == [] and service.pending_items(b) == []
    with pytest.raises(NetworkError) as refused:
        service.reject(a, *source[:2], source[2], "原因")
    assert refused.value.reason == "source-changed"
    assert service.source_rejection(source[0], source[1]) is None
    assert service.pending_items(b) == []


def test_rejected_source_keeps_its_original_and_cannot_be_reset_by_uploads(files, network_db):
    service, (a, b), source = shared_submission(files, network_db)
    rejected = service.reject(a, *source[:2], source[2], "重复内容")
    saved_at = rejected["decided_at"]

    # Repeating the rejection from either network keeps the first reason and decision.
    assert service.reject(b, *source[:2], source[2], "第二条原因") == rejected
    assert service.reject(a, *source[:2], source[2], "第三条原因")["reason"] == "重复内容"

    # Renaming the file and re-uploading the same bytes reuses the source; approval is not reset.
    renamed = upload_attempt(files, source[0], "renamed.md", b"# Sample\n\nA synthetic observation.\n")
    assert renamed.status_code == 200, renamed.text
    assert renamed.json()["id"] == source[1]
    assert len(original_files(files, {"path": files.get(f"{COLLECTION}/{source[0]}").json()["path"]})) == 1
    assert service.refresh(a) == [] and service.refresh(b) == []
    assert service.list_pending(a) == [] and service.list_pending(b) == []
    assert service.source_rejection(source[0], source[1]) == rejected
    assert service.source_rejection(source[0], source[1])["decided_at"] == saved_at
    assert files.get(SOURCE_ITEM.format(library_id=source[0], source_id=source[1])).status_code == 200


def test_rejection_survives_the_removal_of_the_rejecting_network(files, network_db):
    service, (a, b), source = shared_submission(files, network_db)
    rejected = service.reject(a, *source[:2], source[2], "该网不收录此来源")
    assert service.remove_library(a, source[0])["removed"]

    # The record and the reason persist without the rejecting association, across a restart.
    restarted = service_for(files, network_db)
    assert restarted.source_rejection(source[0], source[1]) == rejected
    assert restarted.source_approval(*source) == {"effective": False, "network_ids": []}
    assert restarted.list_pending(b) == []
    assert [mapping["status"] for mapping in restarted.list_mappings(b)] == ["rejected"]
    # A first selection again cannot reopen the approval: the rejection still stands.
    service.select_library(a, source[0])
    assert service.locate(a, source[0], source_id=source[1])["status"] == "rejected"
    assert service.source_approval(*source) == {"effective": False, "network_ids": []}
    with pytest.raises(NetworkError) as late:
        service.approve_with_result(a, *source)
    assert late.value.reason == "source-rejected"


def test_concurrent_reject_and_consent_end_in_the_rejection(files, network_db):
    service, (a, b), source = shared_submission(files, network_db)
    barrier = threading.Barrier(2, timeout=10)

    def worker(call):
        libraries = files_api.OpenLibraries(service.hub)
        try:
            worker_service = NetworkService(network_db.runtime_dsn, libraries)
            libraries.get(source[0])
            barrier.wait()
            return call(worker_service)
        finally:
            libraries.close()

    def consent(one):
        try:
            one.approve_with_result(b, *source)
            return "voted"
        except NetworkError as refused:
            return refused.reason

    def refuse(one):
        return one.reject(a, *source[:2], source[2], "并发拒绝")

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(worker, call) for call in (consent, refuse)]
        results = [future.result(timeout=15) for future in futures]
    assert results[0] in ("voted", "source-rejected")
    saved = service.source_rejection(source[0], source[1])
    assert saved is not None and saved["reason"] == "并发拒绝" and saved["network_id"] == a
    assert service.source_approval(*source) == {"effective": False, "network_ids": []}
    with network_db.admin_connect() as conn:
        assert conn.execute(
            "SELECT count(*) FROM public.network_source_activation WHERE snapshot IS NOT NULL"
        ).fetchone() == (0,)


def test_reject_page_takes_the_reason_from_the_form(files, network_db):
    network_db.migrate()
    service = attach_network(files, network_db)
    a = service.create_network("page-reject-net")["id"]
    library = created_library(files, "page-reject")["id"]
    service.select_library(a, library)
    original = uploaded(files, library, "sample.md", b"# Sample\n\nA page rejection case.\n")

    missing = files.post(
        f"/page/networks/{a}/reject",
        data={"library_id": library, "source_id": original["id"], "version": str(original["version"])},
        headers={"Host": "127.0.0.1", **SAME},
    )
    assert missing.status_code == 422
    assert service.source_rejection(library, original["id"]) is None

    refused = files.post(
        f"/page/networks/{a}/reject",
        data={
            "library_id": library,
            "source_id": original["id"],
            "version": str(original["version"]),
            "reason": "页面拒绝的原因",
        },
        headers={"Host": "127.0.0.1", **SAME},
        follow_redirects=False,
    )
    assert refused.status_code == 303, refused.text
    saved = service.source_rejection(library, original["id"])
    assert saved["reason"] == "页面拒绝的原因" and saved["network_id"] == a
    assert service.list_pending(a) == []


def test_new_member_joins_only_open_approval_rounds(files, network_db):
    service, (a, b), source = shared_submission(files, network_db)
    library, source_id, version = source
    a_vote = service.approve(a, *source)
    released = uploaded(files, library, "released.md", b"Previously released sample.")
    released_key = (library, released["id"], released["version"])
    service.approve(a, *released_key)
    service.approve(b, *released_key)
    denied = uploaded(files, library, "refused.md", b"Retain the refused original.")
    rejection = service.reject(b, library, denied["id"], denied["version"], "Synthetic rejection")
    c = service.create_network("joining-in-progress")["id"]
    selected = service.select_library(c, library)
    assert {m["source_id"]: m["status"] for m in selected["added"]} == {
        source_id: "pending",
        released["id"]: "approved",
        denied["id"]: "rejected",
    }
    assert service.locate(a, library, source_id=source_id) == a_vote
    assert [m["source_id"] for m in service.list_pending(b)] == [source_id]
    assert [m["source_id"] for m in service.list_pending(c)] == [source_id]
    assert service.source_approval(*released_key) == {"effective": True, "network_ids": sorted([a, b, c])}
    assert service.source_rejection(library, denied["id"]) == rejection
    assert files.app.state.libraries.get(library).source(denied["id"]) == b"Retain the refused original."
    assert service.approve_with_result(b, *source)["activated_network_ids"] == []
    assert not service.source_approval(library, source_id, version)["effective"]
    assert service.select_library(c, library)["added"] == []
    assert service.locate(c, library, source_id=source_id)["status"] == "pending"
    assert service.approve_with_result(c, *source)["activated_network_ids"] == sorted([a, b, c])
    assert service.select_library(c, library)["added"] == []
    assert service.approve_with_result(c, *source)["activated_network_ids"] == []


def test_failed_member_backfill_rolls_back_membership_and_preserves_votes(files, network_db):
    service, (a, b), source = shared_submission(files, network_db)
    first_vote = service.approve(a, *source)
    c = service.create_network("retry-joining")["id"]
    with network_db.admin_connect() as conn:
        conn.execute("""CREATE FUNCTION refuse_backfill() RETURNS trigger LANGUAGE plpgsql AS $$
            BEGIN RAISE EXCEPTION 'refuse backfill'; END $$""")
        conn.execute("""CREATE CONSTRAINT TRIGGER refuse_backfill AFTER INSERT ON network_source
            DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION refuse_backfill()""")
    with pytest.raises(psycopg.errors.RaiseException, match="refuse backfill"):
        service.select_library(c, source[0])
    assert service.list_libraries(c) == []
    assert service.list_mappings(c) == []
    assert service.locate(a, source[0], source_id=source[1]) == first_vote
    assert [m["source_id"] for m in service.list_pending(b)] == [source[1]]
    with network_db.admin_connect() as conn:
        conn.execute("DROP TRIGGER refuse_backfill ON network_source")
    assert [row["status"] for row in service.select_library(c, source[0])["added"]] == ["pending"]
    assert not service.approve_with_result(b, *source)["effective"]
    assert service.approve_with_result(c, *source)["activated_network_ids"] == sorted([a, b, c])


def test_reselect_recovers_preexisting_unvoted_initial_grant(files, network_db):
    service, (a, b), source = shared_submission(files, network_db)
    service.approve(a, *source)
    c = service.create_network("legacy-initial-grant")["id"]
    service.select_library(c, source[0])
    # Prior to #478 first selection inserted status=approved and left explicit_vote false.
    with network_db.admin_connect() as conn:
        assert conn.execute(
            "UPDATE network_source SET status='approved' WHERE network_id=%s "
            "AND library_id=%s AND source_id=%s AND NOT explicit_vote RETURNING version",
            (c, *source[:2]),
        ).fetchone() == (source[2],)
    assert not service.list_pending(c)
    assert not service.source_approval(*source)["effective"]
    assert service.select_library(c, source[0])["added"] == []
    assert [m["source_id"] for m in service.list_pending(c)] == [source[1]]
    explicit = service.approve(c, *source)
    assert not service.source_approval(*source)["effective"]
    assert service.select_library(c, source[0])["added"] == []
    assert service.locate(c, source[0], source_id=source[1]) == explicit
    assert service.approve_with_result(b, *source)["activated_network_ids"] == sorted([a, b, c])


def test_final_unlink_releases_only_current_registered_originals(files, network_db):
    service, (a,), valid = shared_submission(files, network_db, count=1)
    library = valid[0]
    items = {
        name: uploaded(files, library, name + ".md", (name + " specimen.").encode())
        for name in ("rejected", "expired", "removed", "unregistered", "changed", "missing")
    }
    rejection = service.reject(a, library, items["rejected"]["id"], items["rejected"]["version"], "bad data")
    for name, route in (("expired", SOURCE_EXPIRE), ("removed", SOURCE_REMOVE)):
        url = route.format(library_id=library, source_id=items[name]["id"])
        assert files.post(url, json={}).status_code == 200
    service.mark_pending_source(library, items["unregistered"]["id"])
    disk = files.app.state.libraries.get(library)
    path = items["changed"]["path"]
    disk.apply({path: rewritten_source(disk, path, "Changed original.\n")}, "revise", "changed")
    with network_db.admin_connect() as conn:
        conn.execute("DELETE FROM network_source WHERE source_id=%s", (items["missing"]["id"],))
    revision = disk.revision()
    assert not service.source_approval(*valid)["effective"]
    assert service.remove_library(a, library)["removed"]
    assert not service.remove_library(a, library)["removed"]
    restarted = service_for(files, network_db)
    assert restarted.source_approval(*valid) == {"effective": True, "network_ids": []}
    for item in items.values():
        version = disk.source_versions().get(item["path"], item["version"])
        assert not restarted.source_approval(library, item["id"], version)["effective"]
    assert restarted.source_rejection(library, items["rejected"]["id"]) == rejection
    assert disk.source(items["rejected"]["id"]) == b"rejected specimen."
    assert disk.revision() == revision
    with network_db.admin_connect() as conn:
        rows = conn.execute("SELECT source_id, snapshot FROM network_source_activation").fetchall()
    assert [source_id for source_id, receipt in rows if receipt] == [valid[1]]
    assert dict(rows)[valid[1]]["version"] == valid[2]
    c = restarted.create_network("new member")["id"]
    added = {m["source_id"]: m["status"] for m in restarted.select_library(c, library)["added"]}
    assert added[valid[1]] == "approved" and added[items["rejected"]["id"]] == "rejected"
    assert items["removed"]["id"] not in added and items["expired"]["id"] not in added
    assert restarted.source_approval(*valid) == {"effective": True, "network_ids": [c]}


def test_missing_membership_is_not_a_committed_final_unlink(files, network_db):
    service, (a,), source = shared_submission(files, network_db, count=1)
    with network_db.admin_connect() as conn:
        conn.execute("DELETE FROM network_library WHERE network_id=%s", (a,))
    assert not service.remove_library(a, source[0])["removed"]
    assert service.source_approval(*source) == {"effective": False, "network_ids": []}


def test_final_unlink_commit_failure_leaves_the_source_pending(files, network_db):
    service, (a,), source = shared_submission(files, network_db, count=1)
    with network_db.admin_connect() as conn:
        conn.execute("""CREATE FUNCTION refuse_last_removal() RETURNS trigger LANGUAGE plpgsql AS $$
            BEGIN RAISE EXCEPTION 'cannot commit unlink'; END $$""")
        conn.execute("""CREATE CONSTRAINT TRIGGER refuse_removal AFTER DELETE ON network_library
            DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION refuse_last_removal()""")
    with pytest.raises(psycopg.errors.RaiseException, match="cannot commit unlink"):
        service.remove_library(a, source[0])
    assert service.source_approval(*source) == {"effective": False, "network_ids": []}
    assert [m["source_id"] for m in service.list_pending(a)] == [source[1]]
    with network_db.admin_connect() as conn:
        assert conn.execute("SELECT snapshot FROM network_source_activation").fetchone() == (None,)


def test_real_qmd_retrieves_the_original_after_final_unlink(tmp_path, monkeypatch, network_db):
    binary = os.getenv("LORE_LIBRARY_TEST_QMD_BIN") or shutil.which("qmd")
    if not binary:
        pytest.skip("local QMD executable unavailable")
    monkeypatch.setenv("LORE_LIBRARY_QMD_BIN", binary)
    network_db.migrate()
    with files_service(tmp_path / "libraries", tmp_path / "runtime") as client:
        service = attach_network(client, network_db)
        a = service.create_network("spectroscopy")["id"]
        library = created_library(client, "spectroscopy")["id"]
        service.select_library(a, library)
        valid = uploaded(client, library, "current.md", b"Spectrum calibration recorded at noon.\n")
        denied = uploaded(client, library, "untrusted.md", b"Spectrum calibration from a faulty gauge.\n")
        service.reject(a, library, denied["id"], denied["version"], "faulty gauge")
        assert search_for(client, library, "calibration")["hits"] == []
        assert client.get(f"{COLLECTION}/{library}/sources/{valid['id']}/content").content.startswith(
            b"Spectrum calibration"
        )
        assert service.remove_library(a, library)["removed"]
        hits = search_for(client, library, "calibration")["hits"]
        assert [(hit["layer"], hit["document"]["filename"]) for hit in hits] == [("raw", valid["path"])]
        assert hits[0]["source_refs"][0]["text"].strip() == "Spectrum calibration recorded at noon."
