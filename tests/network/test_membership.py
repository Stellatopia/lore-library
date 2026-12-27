"""Knowledge network membership and PostgreSQL source mapping (issue #149).

Real PostgreSQL (a temporary database and least-privilege login per test, made over the test
migration authority) and real ``files`` storage in temporary directories. Two synthetic libraries
carry same-named files, a byte-identical glossary and a hand-written Wiki article with a relation.
No model, LightRAG or production data is used.
"""

from __future__ import annotations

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
from network import sample_data
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo

from lore_library import files_api, frontmatter, migrate, network_migrate
from lore_library.app import create_app
from lore_library.config import FILES, connect_database
from lore_library.files_relations import relations_bytes
from lore_library.library_disk import raw_file
from lore_library.library_git import LibraryError
from lore_library.network import service as network_service_module
from lore_library.network.rebuild import NetworkIndexService
from lore_library.network.service import NetworkError, NetworkService
from lore_library.problems import Problem
from lore_library.repository import Repository

COLLECTION = "/v1/libraries"
OCTET = {"Content-Type": "application/octet-stream"}
SAMPLE_DATE = date(2026, 12, 24)
WIKI_PATH = "wiki/topics/shared-topic.md"
WIKI_TITLE = "同名条目的合成汇编"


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


def created_library(client, name, title=None, description=None):
    body = {"name": name}
    if title is not None:
        body["title"] = title
    if description is not None:
        body["description"] = description
    response = client.post(COLLECTION, json=body)
    assert response.status_code == 201, response.text
    return response.json()


def uploaded(client, library_id, filename, data, **parameters):
    response = client.post(
        f"{COLLECTION}/{library_id}/sources",
        params={"filename": filename, **parameters},
        content=data,
        headers=OCTET,
    )
    assert response.status_code == 201, response.text
    return response.json()


def add_wiki_and_relation(client, library_id, source, key):
    """A hand-written Wiki article with one concept-relation, as in the #357 offline fixture."""
    library = client.app.state.libraries.get(library_id)
    meta = sample_data.LIBRARIES[key]
    first, second = meta["unique_words"]
    raw_path = source["path"]
    quote_line = sample_data.SAMPLE_FILES[key]["shared-notes.md"].splitlines()[2]
    fields = {
        "title": WIKI_TITLE,
        "category": "topic",
        "sources": [raw_path],
        "summary": "合成样例：同名专题在两座库里各自引用自己的来源。",
        "tags": ["synthetic-149"],
        "updated": SAMPLE_DATE.isoformat(),
        "lore_relations": [
            {
                "subject": first,
                "subject_type": "synthetic-token",
                "verb": "appears-in",
                "object": "shared-notes",
                "object_type": "document",
                "evidence": "k1",
            }
        ],
    }
    body = (
        f"# {WIKI_TITLE}\n\n"
        f"{first} 与 {second} 只在{meta['title']}的这份汇编里引用。[^k1]\n\n"
        "## Sources\n\n"
        f"- [同名记录](../../{raw_path})\n"
    )
    definition = f'[^k1]: "{quote_line}" — [同名记录](../../{raw_path}#L3)'
    text = f"---\n{frontmatter.dump(fields)}\n---\n\n{body}\n{definition}\n"
    changes = {WIKI_PATH: text.encode("utf-8")}
    changes["lore/relations.jsonl"] = relations_bytes(library, changes)
    assert changes["lore/relations.jsonl"] is not None
    library.apply(changes, "compile", "fixture: shared-topic")


@contextmanager
def files_service(root, runtime):
    root.mkdir(exist_ok=True)
    with TestClient(create_app(storage=FILES, library_root=root, runtime_dir=runtime)) as client:
        yield client


class World:
    """Two synthetic libraries (a, b) plus one unselected library, on one files-storage root."""

    def __init__(self, root, runtime):
        self.root = root
        self.runtime = runtime
        self.client = None
        self.libraries = {}
        self.sources = {}
        self.other_library = None
        self.other_source = None

    def open(self):
        self.client = TestClient(create_app(storage=FILES, library_root=self.root, runtime_dir=self.runtime))
        self.client.__enter__()

    def close(self):
        if self.client is not None:
            self.client.__exit__(None, None, None)
            self.client = None

    def restart(self):
        self.close()
        self.open()

    def service(self, database):
        return NetworkService(database.runtime_dsn, self.client.app.state.libraries)


@pytest.fixture
def world(tmp_path, monkeypatch):
    monkeypatch.setattr(files_api, "today", lambda: SAMPLE_DATE)
    root = tmp_path / "libraries"
    root.mkdir()
    made = World(root, tmp_path / "runtime")
    made.open()
    try:
        for key in sample_data.LIBRARY_ORDER:
            meta = sample_data.LIBRARIES[key]
            library = created_library(made.client, meta["name"], meta["title"], meta["description"])
            made.libraries[key] = library
            made.sources[key] = {}
            for filename in sorted(sample_data.SAMPLE_FILES[key]):
                data = sample_data.sample_path(key, filename).read_bytes()
                made.sources[key][filename] = uploaded(made.client, library["id"], filename, data)
        for key in sample_data.LIBRARY_ORDER:
            add_wiki_and_relation(
                made.client, made.libraries[key]["id"], made.sources[key]["shared-notes.md"], key
            )
        other = created_library(made.client, "unselected", "未选库", "不进入任何知识网")
        made.other_library = other
        made.other_source = uploaded(
            made.client,
            other["id"],
            "shared-notes.md",
            sample_data.sample_path("a", "shared-notes.md").read_bytes(),
        )
        yield made
    finally:
        made.close()


def revision_of(client, library_id):
    response = client.get(f"{COLLECTION}/{library_id}")
    assert response.status_code == 200, response.text
    return response.json()["revision"]


def libraries_by_id(client):
    response = client.get(COLLECTION, params={"limit": 100})
    assert response.status_code == 200, response.text
    return {item["id"]: item for item in response.json()["items"]}


def archive_library(client, library_id):
    response = client.post(
        f"{COLLECTION}/{library_id}/archive", headers={"If-Match": f'"{revision_of(client, library_id)}"'}
    )
    assert response.status_code == 200, response.text
    return response.json()


def restore_library(client, library_id):
    archived = client.get(COLLECTION, params={"status": "archived"}).json()["items"]
    found = next(item for item in archived if item["id"] == library_id)
    response = client.post(
        f"{COLLECTION}/{library_id}/restore", headers={"If-Match": f'"{found["revision"]}"'}
    )
    assert response.status_code == 200, response.text
    return response.json()


# -- acceptance: select two libraries and map existing sources once ----------------------


def test_selecting_two_libraries_maps_existing_sources_once_and_scopes_same_names(world, network_db):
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
        "0013_network_delete_cleanup",
        "0014_network_index_naming_version",
    ]
    service = world.service(network_db)
    network = service.create_network("synthetic-net")
    assert service.create_network("  synthetic-net  ") == network
    revisions = {
        key: revision_of(world.client, world.libraries[key]["id"]) for key in sample_data.LIBRARY_ORDER
    }

    first_a = service.select_library(network["id"], world.libraries["a"]["id"])
    assert first_a["first"] is True
    assert {mapping["status"] for mapping in first_a["added"]} == {"approved"}
    assert len(first_a["added"]) == 2
    again_a = service.select_library(network["id"], world.libraries["a"]["id"])
    assert again_a["first"] is False and again_a["added"] == []
    assert again_a["selected_at"] == first_a["selected_at"]

    first_b = service.select_library(network["id"], world.libraries["b"]["id"])
    assert first_b["first"] is True
    assert len(first_b["added"]) == 2
    assert {mapping["status"] for mapping in first_b["added"]} == {"approved"}
    assert service.select_library(network["id"], world.libraries["b"]["id"])["added"] == []

    selected = service.list_libraries(network["id"])
    assert [row["library_id"] for row in selected] == [
        world.libraries["a"]["id"],
        world.libraries["b"]["id"],
    ]
    mappings = service.list_mappings(network["id"])
    assert len(mappings) == 4
    assert len({(m["network_id"], m["library_id"], m["source_id"]) for m in mappings}) == 4
    assert {m["status"] for m in mappings} == {"approved"}

    for key in sample_data.LIBRARY_ORDER:
        library = world.libraries[key]
        notes = world.sources[key]["shared-notes.md"]
        record = next(
            one
            for one in world.client.app.state.libraries.get(library["id"]).sources()
            if one["path"] == notes["path"]
        )
        by_path = service.locate(network["id"], library["id"], path=notes["path"])
        by_source = service.locate(network["id"], library["id"], source_id=notes["id"])
        assert by_path == by_source
        assert by_path["library_id"] == library["id"]
        assert by_path["source_id"] == notes["id"]
        assert by_path["path"] == notes["path"]
        assert by_path["version"] == notes["version"]
        assert by_path["version"] != revisions[key]  # the Wiki commit moved the library, not the source
        assert by_path["content_sha256"] == notes["sha256"]
        assert by_path["title"] == record["title"] == "shared-notes"
        assert by_path["filename"] == "shared-notes.md"
        assert by_path["line_count"] == record["line_count"]
        assert by_path["line_offset"] == record["line_offset"]
        assert by_path["summary"] == sample_data.SAMPLE_FILES[key]["shared-notes.md"].splitlines()[2]
        assert by_path["status"] == "approved"

    notes_a = world.sources["a"]["shared-notes.md"]
    notes_b = world.sources["b"]["shared-notes.md"]
    assert notes_a["path"] == notes_b["path"] and notes_a["id"] != notes_b["id"]
    assert (
        service.locate(network["id"], world.libraries["a"]["id"], path=notes_a["path"])["source_id"]
        == (notes_a["id"])
    )
    assert (
        service.locate(network["id"], world.libraries["b"]["id"], path=notes_b["path"])["source_id"]
        == (notes_b["id"])
    )
    assert service.locate(network["id"], world.libraries["a"]["id"], source_id=notes_b["id"]) is None
    assert (
        service.locate(
            network["id"],
            world.libraries["a"]["id"],
            path=notes_a["path"],
            source_id=notes_b["id"],
        )
        is None
    )

    glossary_a = world.sources["a"]["common-glossary.md"]
    glossary_b = world.sources["b"]["common-glossary.md"]
    assert glossary_a["path"] == glossary_b["path"]
    assert glossary_a["id"] == glossary_b["id"]
    mapping_a = service.locate(network["id"], world.libraries["a"]["id"], path=glossary_a["path"])
    mapping_b = service.locate(network["id"], world.libraries["b"]["id"], path=glossary_b["path"])
    assert mapping_a["library_id"] == world.libraries["a"]["id"]
    assert mapping_b["library_id"] == world.libraries["b"]["id"]
    assert mapping_a["source_id"] == mapping_b["source_id"] == glossary_a["id"]
    assert mapping_a["path"] == mapping_b["path"]
    assert mapping_a["summary"] == mapping_b["summary"] == sample_data.GLOSSARY.splitlines()[2]

    # The unselected library, holding the very same bytes and path, is not visible in the network.
    other_id = world.other_library["id"]
    assert other_id not in {row["library_id"] for row in selected}
    assert all(mapping["library_id"] != other_id for mapping in mappings)
    assert service.list_mappings(network["id"], library_id=other_id) == []
    assert service.locate(network["id"], other_id, path=world.other_source["path"]) is None
    assert service.locate(network["id"], other_id, source_id=world.other_source["id"]) is None
    with pytest.raises(NetworkError) as refused:
        service.refresh(network["id"], other_id)
    assert refused.value.reason == "library-not-selected"

    # Selecting and mapping only read the libraries: their commits, Wiki and relations are unchanged.
    for key in sample_data.LIBRARY_ORDER:
        library = world.libraries[key]
        assert revision_of(world.client, library["id"]) == revisions[key]
        relations = world.client.get(f"{COLLECTION}/{library['id']}/relations").json()["relations"]
        assert relations
        article = world.client.get(f"{COLLECTION}/{library['id']}/wiki/shared-topic.md")
        assert article.status_code == 200, article.text


# -- acceptance: restart and pending sources ---------------------------------------------


def test_mapping_survives_restart_and_new_sources_stay_pending(world, network_db):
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
        "0013_network_delete_cleanup",
        "0014_network_index_naming_version",
    ]
    service = world.service(network_db)
    network = service.create_network("restart-net")
    for key in sample_data.LIBRARY_ORDER:
        assert service.select_library(network["id"], world.libraries[key]["id"])["first"] is True
    before = service.list_mappings(network["id"])
    assert len(before) == 4
    assert {mapping["status"] for mapping in before} == {"approved"}

    library_a_id = world.libraries["a"]["id"]
    new_source = uploaded(
        world.client,
        library_a_id,
        "new-notes.md",
        "# 新资料\n\n新上传的词 zephyr42 出现。\n".encode(),
    )
    library_a = world.client.app.state.libraries.get(library_a_id)
    hand_path, hand_content = raw_file(
        "hand-added.md",
        "# 手写新增\n\n直接放进目录的词 quartz77。\n".encode(),
        ingested=SAMPLE_DATE,
        taken=library_a.raw_names("articles"),
    )
    library_a.sync()
    library_a.apply({hand_path: hand_content}, "ingest", "hand-added.md")
    hand_source_id = next(one["source_id"] for one in library_a.sources() if one["path"] == hand_path)

    added = service.refresh(network["id"])
    assert len(added) == 2
    assert {mapping["status"] for mapping in added} == {"pending"}
    new_mapping = next(mapping for mapping in added if mapping["source_id"] == new_source["id"])
    hand_mapping = next(mapping for mapping in added if mapping["source_id"] == hand_source_id)
    assert new_mapping["summary"] == "新上传的词 zephyr42 出现。"
    assert hand_mapping["summary"] == "直接放进目录的词 quartz77。"
    assert hand_mapping["path"] == hand_path
    assert new_mapping["library_id"] == hand_mapping["library_id"] == library_a_id

    assert service.refresh(network["id"]) == []
    selected_again = service.select_library(network["id"], library_a_id)
    assert selected_again["first"] is False and selected_again["added"] == []
    mappings = service.list_mappings(network["id"])
    assert len(mappings) == 6
    pending = service.list_mappings(network["id"], status="pending")
    pending_ids = {mapping["source_id"] for mapping in pending}
    assert pending_ids == {new_source["id"], hand_source_id}
    assert all(mapping["status"] == "pending" for mapping in pending)

    # Reopen the files service on the same root and a new network connection: mapping and statuses
    # are read from PostgreSQL, pending stays pending, and every mapping traces back to its source.
    world.restart()
    restarted = world.service(network_db)
    assert restarted.list_mappings(network["id"]) == mappings
    assert restarted.refresh(network["id"]) == []
    after = restarted.list_mappings(network["id"])
    assert after == mappings
    assert {m["source_id"]: m["status"] for m in after if m["source_id"] in pending_ids} == {
        new_source["id"]: "pending",
        hand_source_id: "pending",
    }

    for mapping in after:
        target = world.client.app.state.libraries.get(mapping["library_id"])
        record = target.record(mapping["source_id"])
        assert record["path"] == mapping["path"]
        assert record["content_sha256"] == mapping["content_sha256"]
        assert record["line_count"] == mapping["line_count"]
        assert record["line_offset"] == mapping["line_offset"]
        assert record["frontmatter"]["summary"] == mapping["summary"]
        assert target.source_versions().get(mapping["path"], target.revision()) == mapping["version"]
        assert target.source(mapping["source_id"])

    notes = world.sources["a"]["shared-notes.md"]
    notes_mapping = restarted.locate(network["id"], library_a_id, source_id=notes["id"])
    assert notes_mapping == next(mapping for mapping in before if mapping["source_id"] == notes["id"])
    reopened = world.client.app.state.libraries.get(library_a_id)
    assert reopened.lines(notes_mapping["source_id"], 3, 3) == ["velunara7 的合成盘点结果是 12 箱。"]
    assert restarted.locate(network["id"], library_a_id, path=notes["path"])["source_id"] == notes["id"]
    other_notes = world.sources["b"]["shared-notes.md"]
    assert (
        restarted.locate(network["id"], world.libraries["b"]["id"], path=notes["path"])["source_id"]
        == other_notes["id"]
    )


# -- boundary and refusal cases ----------------------------------------------------------


def test_invalid_and_archived_libraries_are_refused_and_expired_sources_are_excluded(world, network_db):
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
        "0013_network_delete_cleanup",
        "0014_network_index_naming_version",
    ]
    service = world.service(network_db)
    network = service.create_network("boundary-net")

    mixed = created_library(world.client, "mixed", "混合库", "现行与过期来源")
    current = uploaded(world.client, mixed["id"], "current.md", "# 现行\n\n现行内容 alpha1。\n".encode())
    expired = uploaded(
        world.client,
        mixed["id"],
        "old.md",
        "# 过期\n\n过期内容 beta2。\n".encode(),
        status="expired",
    )
    added = service.select_library(network["id"], mixed["id"])["added"]
    assert [mapping["source_id"] for mapping in added] == [current["id"]]
    assert service.locate(network["id"], mixed["id"], source_id=expired["id"]) is None
    assert service.list_mappings(network["id"], status="approved")[0]["source_id"] == current["id"]

    expired_later = uploaded(
        world.client,
        mixed["id"],
        "old-later.md",
        "# 后来又过期\n\n过期内容 gamma3。\n".encode(),
        status="expired",
    )
    assert service.refresh(network["id"]) == []
    assert service.locate(network["id"], mixed["id"], source_id=expired_later["id"]) is None

    archived = created_library(world.client, "to-archive", "将归档", "不进入网络")
    uploaded(world.client, archived["id"], "arch.md", b"# Archive\n\nnever selected.\n")
    revision = revision_of(world.client, archived["id"])
    response = world.client.post(
        f"{COLLECTION}/{archived['id']}/archive", headers={"If-Match": f'"{revision}"'}
    )
    assert response.status_code == 200, response.text
    with pytest.raises(LibraryError) as refused:
        service.select_library(network["id"], archived["id"])
    assert refused.value.reason == "library-archived"
    with pytest.raises(LibraryError) as missing:
        service.select_library(network["id"], str(uuid4()))
    assert missing.value.reason == "library-not-found"
    with pytest.raises(NetworkError) as unknown:
        service.select_library(str(uuid4()), mixed["id"])
    assert unknown.value.reason == "network-not-found"
    assert [row["library_id"] for row in service.list_libraries(network["id"])] == [mixed["id"]]

    for bad in ("", "   ", "a" * 121, 123, "bad\0name"):
        with pytest.raises(NetworkError) as invalid:
            service.create_network(bad)
        assert invalid.value.reason == "invalid-input"
    with pytest.raises(NetworkError) as bad_status:
        service.list_mappings(network["id"], status="unknown")
    assert bad_status.value.reason == "invalid-input"
    with pytest.raises(NetworkError) as no_key:
        service.locate(network["id"], mixed["id"])
    assert no_key.value.reason == "invalid-input"
    with pytest.raises(NetworkError) as bad_network:
        service.locate(str(uuid4()), mixed["id"], source_id=current["id"])
    assert bad_network.value.reason == "network-not-found"


# -- isolated migration ------------------------------------------------------------------


def test_network_migration_is_isolated_from_phase_one_storage_and_startup(network_db, monkeypatch, tmp_path):
    phase_versions = migrate.apply(network_db.admin_dsn)
    assert phase_versions
    assert network_migrate.applied(network_db.admin_dsn) == []
    assert network_migrate.apply(network_db.admin_dsn) == [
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
    assert migrate.applied(network_db.admin_dsn) == phase_versions
    assert network_migrate.apply(network_db.admin_dsn) == []
    assert migrate.apply(network_db.admin_dsn) == []

    with network_db.admin_connect() as conn:
        phase_rows = [
            row[0] for row in conn.execute("SELECT version FROM public.schema_migration ORDER BY version")
        ]
        network_rows = [
            row[0]
            for row in conn.execute("SELECT version FROM public.network_schema_migration ORDER BY version")
        ]
        tables = {
            row[0] for row in conn.execute("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")
        }
    assert phase_rows == phase_versions
    assert network_rows == [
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
    assert {
        "network",
        "network_library",
        "network_source",
        "network_source_pending",
        "network_source_activation",
        "network_index_build",
        "network_index_document",
    } <= tables
    assert {"library", "raw_source", "wiki_article"} <= tables

    Repository(lambda: connect_database(network_db.runtime_dsn)).check_ready()
    with psycopg.connect(network_db.runtime_dsn, autocommit=True) as runtime:
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            runtime.execute("DELETE FROM public.network_schema_migration")
        assert runtime.execute("SELECT count(*) FROM public.network_source").fetchone() == (0,)

    root = tmp_path / "offline-libraries"
    root.mkdir()
    with monkeypatch.context() as patched:
        patched.setattr(
            psycopg,
            "connect",
            lambda *arguments, **options: pytest.fail("files storage reached the database"),
        )
        with files_service(root, tmp_path / "offline-runtime") as client:
            offline = created_library(client, "offline", "离线库", "不连数据库")
            uploaded(client, offline["id"], "note.md", b"# Note\n\nno database here.\n")
            listed = client.get(f"{COLLECTION}/{offline['id']}/sources")
            assert listed.status_code == 200, listed.text
            assert [item["filename"] for item in listed.json()["items"]] == ["note.md"]


def test_failed_network_migration_leaves_no_partial_network_schema(network_db, tmp_path):
    migrations = tmp_path / "network_migrations"
    migrations.mkdir()
    (migrations / "0001_ok.sql").write_text("CREATE TABLE public.network_probe (id int);\n")
    (migrations / "0002_broken.sql").write_text(
        "CREATE TABLE public.network_partial (id int);\nINSERT INTO public.missing VALUES (1);\n"
    )
    with pytest.raises(psycopg.Error):
        network_migrate.apply(network_db.admin_dsn, migrations_dir=migrations)
    with network_db.admin_connect() as conn:
        tables = {
            row[0] for row in conn.execute("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")
        }
    assert "network_probe" in tables and "network_partial" not in tables
    assert network_migrate.applied(network_db.admin_dsn, migrations_dir=migrations) == ["0001_ok"]
    (migrations / "0002_broken.sql").write_text("CREATE TABLE public.network_partial (id int);\n")
    assert network_migrate.apply(network_db.admin_dsn, migrations_dir=migrations) == ["0002_broken"]
    assert network_migrate.applied(network_db.admin_dsn, migrations_dir=migrations) == [
        "0001_ok",
        "0002_broken",
    ]


# -- default upload library and removing a network's membership (#455) ------------------


def test_upgrade_from_existing_network_schema_keeps_data_and_has_no_default(world, network_db, tmp_path):
    legacy = tmp_path / "legacy_network_migrations"
    legacy.mkdir()
    for name in ("0001_network.sql", "0002_network_index.sql"):
        shutil.copy(network_migrate.MIGRATIONS / name, legacy / name)
    assert network_migrate.apply(network_db.admin_dsn, migrations_dir=legacy) == [
        "0001_network",
        "0002_network_index",
    ]
    network_id = str(uuid4())
    library_id = world.libraries["a"]["id"]
    notes = world.sources["a"]["shared-notes.md"]
    glossary = world.sources["a"]["common-glossary.md"]
    library = world.client.app.state.libraries.get(library_id)
    by_path = {record["path"]: record for record in library.sources()}
    with network_db.admin_connect() as conn:
        conn.execute("INSERT INTO public.network (id, name) VALUES (%s, %s)", (network_id, "legacy-net"))
        conn.execute(
            "INSERT INTO public.network_library (network_id, library_id) VALUES (%s, %s)",
            (network_id, library_id),
        )
        for source, status in ((notes, "approved"), (glossary, "pending")):
            record = by_path[source["path"]]
            conn.execute(
                "INSERT INTO public.network_source (network_id, library_id, source_id, path, "
                "version, content_sha256, title, filename, line_count, line_offset, summary, "
                "status) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                (
                    network_id,
                    library_id,
                    source["id"],
                    source["path"],
                    source["version"],
                    source["sha256"],
                    record["title"],
                    record["filename"],
                    record["line_count"],
                    record["line_offset"],
                    record["frontmatter"].get("summary"),
                    status,
                ),
            )
        snapshot = (
            "SELECT network_id::text, library_id, source_id, path, version, content_sha256, "
            "title, filename, line_count, line_offset, summary, status, recorded_at "
            "FROM public.network_source ORDER BY library_id, source_id"
        )
        before = conn.execute(snapshot).fetchall()

    assert network_migrate.apply(network_db.admin_dsn) == [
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
    assert network_migrate.apply(network_db.admin_dsn) == []
    with network_db.admin_connect() as conn:
        after = conn.execute(snapshot).fetchall()
        memberships = conn.execute(
            "SELECT library_id, is_default FROM public.network_library "
            "WHERE network_id = %s ORDER BY library_id",
            (network_id,),
        ).fetchall()
    assert after == before
    assert memberships == [(library_id, False)]

    service = world.service(network_db)
    assert service.default_upload_library(network_id) is None
    listed = service.list_libraries(network_id)
    assert listed == [
        {
            "network_id": network_id,
            "library_id": library_id,
            "selected_at": listed[0]["selected_at"],
            "is_default": False,
        }
    ]
    by_id = {mapping["source_id"]: mapping for mapping in service.list_mappings(network_id)}
    assert set(by_id) == {notes["id"], glossary["id"]}
    assert by_id[notes["id"]]["status"] == "approved"
    assert by_id[glossary["id"]]["status"] == "pending"
    assert by_id[notes["id"]]["joined_via"] == "library"
    assert by_id[glossary["id"]]["joined_via"] == "library"
    with network_db.admin_connect() as conn:
        with pytest.raises(psycopg.errors.CheckViolation):
            conn.execute(
                "UPDATE public.network_source SET joined_via = 'unknown' "
                "WHERE network_id = %s AND source_id = %s",
                (UUID(network_id), notes["id"]),
            )

    fresh = service.create_network("fresh-after-upgrade")
    assert service.default_upload_library(fresh["id"]) is None
    selected = service.select_library(fresh["id"], world.libraries["b"]["id"])
    assert selected["first"] is True
    assert service.default_upload_library(fresh["id"]) is None
    assert [row["is_default"] for row in service.list_libraries(fresh["id"])] == [False]


def test_source_pending_marker_migration_upgrades_default_upload_schema(world, network_db, tmp_path):
    legacy = tmp_path / "default_network_migrations"
    legacy.mkdir()
    for name in (
        "0001_network.sql",
        "0002_network_index.sql",
        "0003_network_default_upload.sql",
    ):
        shutil.copy(network_migrate.MIGRATIONS / name, legacy / name)
    assert network_migrate.apply(network_db.admin_dsn, migrations_dir=legacy) == [
        "0001_network",
        "0002_network_index",
        "0003_network_default_upload",
    ]
    network_id = str(uuid4())
    library_id = world.libraries["a"]["id"]
    with network_db.admin_connect() as conn:
        conn.execute(
            "INSERT INTO public.network (id, name) VALUES (%s, %s)",
            (network_id, "marker-upgrade-net"),
        )
        conn.execute(
            "INSERT INTO public.network_library (network_id, library_id, is_default) VALUES (%s, %s, true)",
            (network_id, library_id),
        )

    assert network_migrate.apply(network_db.admin_dsn) == [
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
    assert network_migrate.apply(network_db.admin_dsn) == []
    service = world.service(network_db)
    assert service.default_upload_library(network_id)["library_id"] == library_id
    assert service.list_libraries(network_id)[0]["is_default"] is True
    assert service.list_mappings(network_id) == []
    with network_db.admin_connect() as conn:
        assert conn.execute("SELECT count(*) FROM public.network_source_pending").fetchone() == (0,)
        assert conn.execute(
            "SELECT is_default FROM public.network_library WHERE network_id = %s AND library_id = %s",
            (network_id, library_id),
        ).fetchone() == (True,)


def test_default_upload_library_is_one_by_stable_id_across_restarts_renames_and_networks(world, network_db):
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
        "0013_network_delete_cleanup",
        "0014_network_index_naming_version",
    ]
    service = world.service(network_db)
    first_net = service.create_network("default-net-a")
    second_net = service.create_network("default-net-b")
    other_net = service.create_network("default-net-c")
    library_a = world.libraries["a"]["id"]
    library_b = world.libraries["b"]["id"]
    assert service.default_upload_library(first_net["id"]) is None
    assert service.default_upload_library(second_net["id"]) is None

    for network in (first_net, second_net, other_net):
        service.select_library(network["id"], library_a)
    service.select_library(first_net["id"], library_b)
    assert all(not row["is_default"] for row in service.list_libraries(first_net["id"]))
    assert service.default_upload_library(first_net["id"]) is None

    registered = service.register_default_upload_library(first_net["id"], library_a)
    assert registered["network_id"] == first_net["id"]
    assert registered["library_id"] == library_a
    assert service.register_default_upload_library(first_net["id"], library_a) == registered
    assert service.default_upload_library(first_net["id"]) == registered
    assert service.default_upload_library(second_net["id"]) is None
    assert [row["is_default"] for row in service.list_libraries(first_net["id"])] == [True, False]

    with pytest.raises(NetworkError) as conflict:
        service.register_default_upload_library(first_net["id"], library_b)
    assert conflict.value.reason == "default-library-conflict"
    assert service.default_upload_library(first_net["id"]) == registered
    with pytest.raises(NetworkError) as unselected:
        service.register_default_upload_library(first_net["id"], world.other_library["id"])
    assert unselected.value.reason == "library-not-selected"
    with pytest.raises(NetworkError) as missing:
        service.register_default_upload_library(str(uuid4()), library_a)
    assert missing.value.reason == "network-not-found"
    with pytest.raises(NetworkError) as missing_default:
        service.default_upload_library(str(uuid4()))
    assert missing_default.value.reason == "network-not-found"
    for bad in ("", 123, "bad\0id"):
        with pytest.raises(NetworkError) as invalid:
            service.register_default_upload_library(first_net["id"], bad)
        assert invalid.value.reason == "invalid-input"

    other_registered = service.register_default_upload_library(second_net["id"], library_a)
    assert other_registered["library_id"] == library_a
    assert service.default_upload_library(second_net["id"]) == other_registered
    assert service.default_upload_library(first_net["id"]) == registered

    revision = revision_of(world.client, library_a)
    renamed = world.client.patch(
        f"{COLLECTION}/{library_a}",
        json={"title": "改名后的合成库"},
        headers={"If-Match": f'"{revision}"'},
    )
    assert renamed.status_code == 200, renamed.text
    world.restart()
    restarted = world.service(network_db)
    assert restarted.default_upload_library(first_net["id"])["library_id"] == library_a
    assert restarted.default_upload_library(second_net["id"])["library_id"] == library_a
    assert restarted.default_upload_library(other_net["id"]) is None
    assert world.client.get(f"{COLLECTION}/{library_a}").json()["title"] == "改名后的合成库"
    assert restarted.list_libraries(first_net["id"])[0]["is_default"] is True
    with network_db.admin_connect() as conn:
        rows = conn.execute(
            "SELECT network_id::text, library_id FROM public.network_library "
            "WHERE is_default ORDER BY network_id::text"
        ).fetchall()
    assert sorted(rows) == sorted([(first_net["id"], library_a), (second_net["id"], library_a)])


def test_concurrent_default_registration_leaves_exactly_one_library(world, network_db):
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
        "0013_network_delete_cleanup",
        "0014_network_index_naming_version",
    ]
    service = world.service(network_db)
    network = service.create_network("race-net")
    library_a = world.libraries["a"]["id"]
    library_b = world.libraries["b"]["id"]
    service.select_library(network["id"], library_a)
    service.select_library(network["id"], library_b)

    def register_concurrently(network_id, library_id, barrier):
        barrier.wait()
        try:
            return ("ok", service.register_default_upload_library(network_id, library_id))
        except NetworkError as error:
            return ("error", error.reason)

    barrier = threading.Barrier(2, timeout=10)
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [
            pool.submit(register_concurrently, network["id"], library_id, barrier)
            for library_id in (library_a, library_b)
        ]
        results = [future.result() for future in futures]
    accepted = [value for reason, value in results if reason == "ok"]
    refused = [value for reason, value in results if reason == "error"]
    assert len(accepted) == 1 and refused == ["default-library-conflict"]
    default = service.default_upload_library(network["id"])
    assert default["library_id"] == accepted[0]["library_id"]
    with network_db.admin_connect() as conn:
        assert conn.execute(
            "SELECT count(*) FROM public.network_library WHERE network_id = %s AND is_default",
            (network["id"],),
        ).fetchone() == (1,)

    same_network = service.create_network("repeat-race-net")
    service.select_library(same_network["id"], library_a)
    barrier = threading.Barrier(2, timeout=10)
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [
            pool.submit(register_concurrently, same_network["id"], library_a, barrier) for _ in range(2)
        ]
        repeated = [future.result() for future in futures]
    assert [reason for reason, _ in repeated] == ["ok", "ok"]
    assert repeated[0][1] == repeated[1][1]
    assert service.default_upload_library(same_network["id"]) == repeated[0][1]


# -- acceptance: first valid upload creates one ordinary upload library (#457) -----------


def test_first_upload_creates_one_ordinary_library_and_reuses_it(world, network_db):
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
        "0013_network_delete_cleanup",
        "0014_network_index_naming_version",
    ]
    service = world.service(network_db)
    network = service.create_network("upload-net")
    same_named = created_library(world.client, "upload-net", f"{network['name']} 上传库", "同名用户库")
    uploaded(world.client, same_named["id"], "user.md", b"# User\n\nsame-name-token.\n")
    same_named_revision = revision_of(world.client, same_named["id"])
    selected = world.libraries["a"]["id"]
    service.select_library(network["id"], selected)
    assert service.default_upload_library(network["id"]) is None
    before = libraries_by_id(world.client)

    result = service.ensure_default_upload_library(network["id"])
    assert result["network_id"] == network["id"]
    assert result["created"] is True and result["library_id"] not in before
    assert result["library_id"] != same_named["id"]
    assert service.default_upload_library(network["id"]) == {
        key: result[key] for key in ("network_id", "library_id", "selected_at")
    }
    memberships = service.list_libraries(network["id"])
    assert {row["library_id"] for row in memberships} == {selected, result["library_id"]}
    assert [row["is_default"] for row in memberships] == [False, True]
    assert service.list_mappings(network["id"], library_id=result["library_id"]) == []

    created = world.client.get(f"{COLLECTION}/{result['library_id']}")
    assert created.status_code == 200, created.text
    body = created.json()
    assert body["name"] == f"upload-{UUID(network['id']).hex}"
    assert body["title"] == f"{network['name']} 上传库"
    assert body["status"] == "active" and body["revision"] == 1
    assert body["path"] == f"topics/{body['name']}"
    assert world.client.get(f"{COLLECTION}/{result['library_id']}/sources").json()["items"] == []
    after = libraries_by_id(world.client)
    assert set(after) - set(before) == {result["library_id"]}
    assert after[same_named["id"]] == before[same_named["id"]]
    assert revision_of(world.client, same_named["id"]) == same_named_revision

    renamed = world.client.patch(
        f"{COLLECTION}/{result['library_id']}",
        json={"title": "重命名后的上传库"},
        headers={"If-Match": f'"{body["revision"]}"'},
    )
    assert renamed.status_code == 200, renamed.text
    again = service.ensure_default_upload_library(network["id"])
    assert again == {**result, "created": False}
    assert world.client.get(f"{COLLECTION}/{result['library_id']}").json()["title"] == "重命名后的上传库"

    world.restart()
    restarted = world.service(network_db)
    after_restart = restarted.ensure_default_upload_library(network["id"])
    assert after_restart == {**result, "created": False}
    assert restarted.default_upload_library(network["id"])["library_id"] == result["library_id"]
    assert world.client.get(f"{COLLECTION}/{result['library_id']}").json()["title"] == "重命名后的上传库"
    assert set(libraries_by_id(world.client)) == set(after)
    with network_db.admin_connect() as conn:
        rows = conn.execute(
            "SELECT library_id, is_default FROM public.network_library "
            "WHERE network_id = %s ORDER BY is_default, library_id",
            (network["id"],),
        ).fetchall()
    assert sorted(rows) == sorted([(selected, False), (result["library_id"], True)])


def test_browsing_selection_and_invalid_requests_do_not_create_a_library(world, network_db):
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
        "0013_network_delete_cleanup",
        "0014_network_index_naming_version",
    ]
    service = world.service(network_db)
    network = service.create_network("no-create-net")
    other = service.create_network("other-no-create-net")
    before = libraries_by_id(world.client)
    selected = world.libraries["a"]["id"]
    service.select_library(network["id"], selected)

    assert service.list_networks()
    assert service.get_network(network["id"])["name"] == "no-create-net"
    assert [row["library_id"] for row in service.list_libraries(network["id"])] == [selected]
    assert service.list_mappings(network["id"])
    assert service.refresh(network["id"]) == []
    assert service.default_upload_library(network["id"]) is None
    assert service.default_upload_library(other["id"]) is None
    assert set(libraries_by_id(world.client)) == set(before)

    limit = world.client.app.state.settings.max_upload_bytes
    for filename, kind, data, limit_used in (
        ("", None, b"x", limit),
        ("notes.txt", None, b"x", limit),
        ("rules.md", None, b"", limit),
        ("report.pdf", "articles", b"%PDF-1.4\n", limit),
    ):
        with pytest.raises(Problem):
            files_api.check_upload(filename, kind, data, limit_used)
    for values in (
        ("2026-13-01", None, None, None),
        (None, None, "superseded", None),
        (None, None, None, "  "),
    ):
        with pytest.raises(Problem):
            files_api.check_validity(*values)
    with pytest.raises(Problem):
        files_api.check_upload("rules.md", "papers", b"# x\n", limit)
    assert set(libraries_by_id(world.client)) == set(before)
    assert service.default_upload_library(network["id"]) is None

    for bad in ("", 123, "bad\0id", "not-a-uuid"):
        with pytest.raises(NetworkError) as invalid:
            service.ensure_default_upload_library(bad)
        assert invalid.value.reason == "invalid-input"
    with pytest.raises(NetworkError) as missing:
        service.ensure_default_upload_library(str(uuid4()))
    assert missing.value.reason == "network-not-found"
    assert set(libraries_by_id(world.client)) == set(before)
    assert service.default_upload_library(network["id"]) is None
    assert service.list_libraries(other["id"]) == []


def test_concurrent_first_uploads_create_and_reuse_one_library(world, network_db):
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
        "0013_network_delete_cleanup",
        "0014_network_index_naming_version",
    ]
    service = world.service(network_db)
    network = service.create_network("concurrent-upload-net")
    before = set(libraries_by_id(world.client))

    def first_upload(network_id, barrier):
        barrier.wait(timeout=10)
        try:
            return ("ok", service.ensure_default_upload_library(network_id))
        except (NetworkError, LibraryError) as error:
            return ("error", error.reason)

    barrier = threading.Barrier(2, timeout=10)
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(first_upload, network["id"], barrier) for _ in range(2)]
        results = [future.result(timeout=30) for future in futures]
    assert [status for status, _ in results] == ["ok", "ok"]
    values = [value for _, value in results]
    assert values[0]["library_id"] == values[1]["library_id"]
    assert sorted(value["created"] for value in values) == [False, True]
    created_id = values[0]["library_id"]
    after = set(libraries_by_id(world.client))
    assert after - before == {created_id}
    assert service.default_upload_library(network["id"])["library_id"] == created_id
    with network_db.admin_connect() as conn:
        rows = conn.execute(
            "SELECT library_id, is_default FROM public.network_library WHERE network_id = %s",
            (network["id"],),
        ).fetchall()
    assert rows == [(created_id, True)]
    assert world.client.get(f"{COLLECTION}/{created_id}/sources").json()["items"] == []


def test_archived_default_upload_library_is_refused_and_restored_by_same_id(world, network_db):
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
        "0013_network_delete_cleanup",
        "0014_network_index_naming_version",
    ]
    service = world.service(network_db)
    network = service.create_network("archive-upload-net")
    result = service.ensure_default_upload_library(network["id"])
    library_id = result["library_id"]
    active_before = set(libraries_by_id(world.client))
    archive_library(world.client, library_id)
    before = set(libraries_by_id(world.client))
    assert before == active_before - {library_id}
    with pytest.raises(LibraryError) as refused:
        service.ensure_default_upload_library(network["id"])
    assert refused.value.reason == "library-archived"
    assert service.default_upload_library(network["id"])["library_id"] == library_id
    assert set(libraries_by_id(world.client)) == before
    assert world.client.get(f"{COLLECTION}/{library_id}").status_code == 409
    memberships = service.list_libraries(network["id"])
    assert [row["library_id"] for row in memberships] == [library_id]
    assert [row["is_default"] for row in memberships] == [True]

    restore_library(world.client, library_id)
    after = service.ensure_default_upload_library(network["id"])
    assert after["library_id"] == library_id and after["created"] is False
    assert world.client.get(f"{COLLECTION}/{library_id}").status_code == 200
    assert set(libraries_by_id(world.client)) == active_before


def test_a_stale_default_binding_is_refused_without_creating_or_redirecting(world, network_db):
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
        "0013_network_delete_cleanup",
        "0014_network_index_naming_version",
    ]
    service = world.service(network_db)
    network = service.create_network("stale-upload-net")
    missing_id = str(uuid4())
    with network_db.admin_connect() as conn:
        conn.execute(
            "INSERT INTO public.network_library (network_id, library_id, is_default) VALUES (%s, %s, true)",
            (network["id"], missing_id),
        )
    before = set(libraries_by_id(world.client))
    with pytest.raises(LibraryError) as missing:
        service.ensure_default_upload_library(network["id"])
    assert missing.value.reason == "library-not-found"
    assert missing_id in str(missing.value)
    assert service.default_upload_library(network["id"])["library_id"] == missing_id
    assert set(libraries_by_id(world.client)) == before


def test_failed_registration_names_the_created_library_and_records_no_default(world, network_db):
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
        "0013_network_delete_cleanup",
        "0014_network_index_naming_version",
    ]
    service = world.service(network_db)
    network = service.create_network("failed-registration-net")
    before = set(libraries_by_id(world.client))
    with network_db.admin_connect() as conn:
        conn.execute(
            "CREATE FUNCTION public.fail_upload_library() RETURNS trigger LANGUAGE plpgsql AS $$ "
            "BEGIN RAISE EXCEPTION 'injected upload library failure'; END $$"
        )
        conn.execute(
            "CREATE TRIGGER fail_upload_library BEFORE INSERT ON public.network_library "
            "FOR EACH ROW EXECUTE FUNCTION public.fail_upload_library()"
        )
    try:
        with pytest.raises(NetworkError) as failed:
            service.ensure_default_upload_library(network["id"])
    finally:
        with network_db.admin_connect() as conn:
            conn.execute("DROP TRIGGER IF EXISTS fail_upload_library ON public.network_library")
            conn.execute("DROP FUNCTION IF EXISTS public.fail_upload_library()")
    assert failed.value.reason == "upload-library-unregistered"
    assert service.default_upload_library(network["id"]) is None
    assert service.list_libraries(network["id"]) == []
    created = set(libraries_by_id(world.client)) - before
    assert len(created) == 1
    created_id = next(iter(created))
    created_library_body = world.client.get(f"{COLLECTION}/{created_id}").json()
    assert created_library_body["status"] == "active"
    assert created_id in failed.value.detail
    assert created_library_body["name"] in failed.value.detail
    assert world.client.get(f"{COLLECTION}/{created_id}/sources").json()["items"] == []

    with pytest.raises(LibraryError) as exists:
        service.ensure_default_upload_library(network["id"])
    assert exists.value.reason == "library-exists"
    assert set(libraries_by_id(world.client)) - before == {created_id}


def test_removing_own_default_upload_library_is_refused_with_zero_changes(world, network_db):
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
        "0013_network_delete_cleanup",
        "0014_network_index_naming_version",
    ]
    service = world.service(network_db)
    network_a = service.create_network("default-refuse-a")
    network_b = service.create_network("ordinary-unlink-b")
    first = service.ensure_default_upload_library(network_a["id"])
    assert first["created"] is True
    default_id = first["library_id"]
    assert world.client.get(f"{COLLECTION}/{default_id}").json()["name"] == (
        f"upload-{UUID(network_a['id']).hex}"
    )

    kept = uploaded(world.client, default_id, "kept.md", b"# Kept\n\nkept-token.\n")
    added = service.refresh(network_a["id"])
    assert [(m["library_id"], m["source_id"], m["status"]) for m in added] == [
        (default_id, kept["id"], "pending")
    ]
    approved = service.approve(network_a["id"], default_id, kept["id"], added[0]["version"])
    assert approved["status"] == "approved"
    later = uploaded(world.client, default_id, "later.md", b"# Later\n\nlater-token.\n")
    assert [(m["source_id"], m["status"]) for m in service.refresh(network_a["id"])] == [
        (later["id"], "pending")
    ]
    service.select_library(network_a["id"], world.libraries["b"]["id"])

    # B is only an ordinary association of the same library, without a default of its own.
    service.select_library(network_b["id"], default_id)
    assert service.default_upload_library(network_b["id"]) is None
    b_mappings = service.list_mappings(network_b["id"], library_id=default_id)
    assert len(b_mappings) == 2

    a_libraries_before = service.list_libraries(network_a["id"])
    a_mappings_before = service.list_mappings(network_a["id"])
    a_pending_before = service.list_pending(network_a["id"])
    a_default_before = service.default_upload_library(network_a["id"])
    library_record = world.client.get(f"{COLLECTION}/{default_id}").json()
    library_revision = revision_of(world.client, default_id)
    library_sources = world.client.get(f"{COLLECTION}/{default_id}/sources").json()["items"]
    kept_raw = world.client.get(f"{COLLECTION}/{default_id}/sources/{kept['id']}/content")
    assert kept_raw.status_code == 200
    with network_db.admin_connect() as conn:
        rows_before = {
            table: conn.execute(
                f"SELECT * FROM public.{table} WHERE network_id = %s ORDER BY 1, 2",
                (network_a["id"],),
            ).fetchall()
            for table in (
                "network_library",
                "network_source",
                "network_index_build",
                "network_index_document",
            )
        }

    with pytest.raises(NetworkError) as refused:
        service.remove_library(network_a["id"], default_id)
    assert refused.value.reason == "default-upload-library"
    assert refused.value.detail == default_id

    # Association, mappings, votes, originals, index and cleanup rows are unchanged.
    assert service.list_libraries(network_a["id"]) == a_libraries_before
    assert service.list_mappings(network_a["id"]) == a_mappings_before
    assert service.list_pending(network_a["id"]) == a_pending_before
    assert service.default_upload_library(network_a["id"]) == a_default_before
    assert service.locate(network_a["id"], default_id, source_id=kept["id"]) == approved
    assert {m["source_id"]: m["status"] for m in a_pending_before} == {later["id"]: "pending"}
    assert world.client.get(f"{COLLECTION}/{default_id}").json() == library_record
    assert revision_of(world.client, default_id) == library_revision
    assert world.client.get(f"{COLLECTION}/{default_id}/sources").json()["items"] == library_sources
    assert world.client.get(f"{COLLECTION}/{default_id}/sources/{kept['id']}/content").content == (
        b"# Kept\n\nkept-token.\n"
    )
    with network_db.admin_connect() as conn:
        rows_after = {
            table: conn.execute(
                f"SELECT * FROM public.{table} WHERE network_id = %s ORDER BY 1, 2",
                (network_a["id"],),
            ).fetchall()
            for table in (
                "network_library",
                "network_source",
                "network_index_build",
                "network_index_document",
            )
        }
    assert rows_after == rows_before

    # The same default library stays in use for later uploads; no replacement is created.
    libraries_before = libraries_by_id(world.client)
    again = service.ensure_default_upload_library(network_a["id"])
    assert again == {**first, "created": False}
    assert libraries_by_id(world.client) == libraries_before
    next_source = uploaded(world.client, default_id, "next.md", b"# Next\n\nnext-token.\n")
    assert (
        world.client.get(f"{COLLECTION}/{default_id}/sources/{next_source['id']}/content").status_code == 200
    )
    assert service.ensure_default_upload_library(network_a["id"])["library_id"] == default_id

    # Archiving the default library does not bypass the refusal (#541).
    archive_library(world.client, default_id)
    with pytest.raises(NetworkError) as archived:
        service.remove_library(network_a["id"], default_id)
    assert archived.value.reason == "default-upload-library"
    assert service.default_upload_library(network_a["id"])["library_id"] == default_id
    restore_library(world.client, default_id)

    # Another network with only an ordinary association may remove its membership.
    unlinked = service.remove_library(network_b["id"], default_id)
    assert unlinked == {
        "network_id": network_b["id"],
        "library_id": default_id,
        "removed": True,
        "mappings_removed": len(b_mappings),
        "was_default": False,
    }
    assert service.list_libraries(network_b["id"]) == []
    assert service.list_mappings(network_b["id"]) == []
    assert service.default_upload_library(network_a["id"])["library_id"] == default_id
    assert service.list_libraries(network_a["id"]) == a_libraries_before
    assert service.locate(network_a["id"], default_id, source_id=kept["id"]) == approved


def test_removing_one_library_membership_clears_only_its_mapping(world, network_db):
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
        "0013_network_delete_cleanup",
        "0014_network_index_naming_version",
    ]
    service = world.service(network_db)
    network_a = service.create_network("unlink-net-a")
    network_b = service.create_network("keep-net-b")
    library_a = world.libraries["a"]["id"]
    library_b = world.libraries["b"]["id"]
    service.select_library(network_a["id"], library_a)
    service.select_library(network_a["id"], library_b)
    service.select_library(network_b["id"], library_a)
    service.register_default_upload_library(network_a["id"], library_a)
    service.register_default_upload_library(network_b["id"], library_a)

    later = uploaded(
        world.client,
        library_a,
        "later-note.md",
        b"# Later\n\nzephyr42 appears after selection.\n",
    )
    assert len(service.refresh(network_a["id"])) == 1
    assert len(service.refresh(network_b["id"])) == 1
    assert service.list_pending(network_a["id"])[0]["source_id"] == later["id"]
    pending_b = service.list_pending(network_b["id"])
    assert pending_b[0]["source_id"] == later["id"]
    approved_b = service.approve(network_b["id"], library_a, later["id"], pending_b[0]["version"])
    assert approved_b["status"] == "approved"

    mappings_a_b = service.list_mappings(network_a["id"], library_id=library_b)
    mappings_b = service.list_mappings(network_b["id"])
    library_record = world.client.get(f"{COLLECTION}/{library_a}").json()
    library_revision = revision_of(world.client, library_a)
    sources_before = world.client.get(f"{COLLECTION}/{library_a}/sources").json()["items"]
    raw_later = world.client.get(f"{COLLECTION}/{library_a}/sources/{later['id']}")
    assert raw_later.status_code == 200
    notes = world.sources["a"]["shared-notes.md"]
    raw_notes = world.client.get(f"{COLLECTION}/{library_a}/sources/{notes['id']}")
    assert raw_notes.status_code == 200
    relations_before = world.client.get(f"{COLLECTION}/{library_a}/relations").json()

    with network_db.admin_connect() as conn:
        conn.execute(
            "DELETE FROM public.network_library WHERE network_id = %s AND library_id = %s",
            (network_a["id"], library_a),
        )
        remaining_sources = conn.execute(
            "SELECT count(*) FROM public.network_source WHERE network_id = %s AND library_id = %s",
            (network_a["id"], library_a),
        ).fetchone()[0]
        remaining_member = conn.execute(
            "SELECT count(*) FROM public.network_library WHERE network_id = %s AND library_id = %s",
            (network_a["id"], library_a),
        ).fetchone()[0]

    assert remaining_sources == 0 and remaining_member == 0
    assert service.get_network(network_a["id"]) == network_a
    assert service.list_mappings(network_a["id"], library_id=library_a) == []
    assert service.default_upload_library(network_a["id"]) is None
    remaining = service.list_libraries(network_a["id"])
    assert [row["library_id"] for row in remaining] == [library_b]
    assert [row["is_default"] for row in remaining] == [False]
    assert service.list_mappings(network_a["id"], library_id=library_b) == mappings_a_b
    assert service.default_upload_library(network_b["id"])["library_id"] == library_a
    assert service.list_mappings(network_b["id"]) == mappings_b
    assert {m["source_id"]: m["status"] for m in mappings_b}[later["id"]] == "approved"

    assert world.client.get(f"{COLLECTION}/{library_a}").json() == library_record
    assert revision_of(world.client, library_a) == library_revision
    assert world.client.get(f"{COLLECTION}/{library_a}/sources").json()["items"] == sources_before
    assert world.client.get(f"{COLLECTION}/{library_a}/sources/{later['id']}").status_code == 200
    assert world.client.get(f"{COLLECTION}/{library_a}/sources/{notes['id']}").status_code == 200
    assert world.client.get(f"{COLLECTION}/{library_a}/relations").json() == relations_before
    wiki = world.client.get(f"{COLLECTION}/{library_a}/wiki/shared-topic.md")
    assert wiki.status_code == 200


def test_remove_library_clears_only_this_network_mappings_and_keeps_default(world, network_db):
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
        "0013_network_delete_cleanup",
        "0014_network_index_naming_version",
    ]
    service = world.service(network_db)
    network_a = service.create_network("remove-net-a")
    network_b = service.create_network("keep-net-b")
    library_a = world.libraries["a"]["id"]
    library_b = world.libraries["b"]["id"]
    service.select_library(network_a["id"], library_a)
    service.select_library(network_a["id"], library_b)
    service.select_library(network_b["id"], library_a)
    service.register_default_upload_library(network_a["id"], library_b)
    service.register_default_upload_library(network_b["id"], library_a)

    later = uploaded(
        world.client,
        library_a,
        "later-note.md",
        b"# Later\n\nzephyr42 appears after selection.\n",
    )
    assert len(service.refresh(network_a["id"])) == 1
    assert len(service.refresh(network_b["id"])) == 1
    pending_b = service.list_pending(network_b["id"])
    assert (
        service.approve(network_b["id"], library_a, later["id"], pending_b[0]["version"])["status"]
        == "approved"
    )
    assert [m["source_id"] for m in service.list_pending(network_a["id"])] == [later["id"]]

    b_libraries_before = service.list_libraries(network_b["id"])
    b_default_before = service.default_upload_library(network_b["id"])
    a_default_before = service.default_upload_library(network_a["id"])
    b_mappings_before = service.list_mappings(network_b["id"])
    a_b_mappings_before = service.list_mappings(network_a["id"], library_id=library_b)
    assert a_default_before["library_id"] == library_b
    assert len(b_mappings_before) == 3
    assert {m["source_id"]: m["status"] for m in b_mappings_before}[later["id"]] == "approved"
    assert len(a_b_mappings_before) == 2

    notes_a = world.sources["a"]["shared-notes.md"]
    notes_b = world.sources["b"]["shared-notes.md"]
    registry_before = world.client.get(COLLECTION).json()

    def library_snapshot(library_id, source_id):
        raw = world.client.get(f"{COLLECTION}/{library_id}/sources/{source_id}")
        wiki = world.client.get(f"{COLLECTION}/{library_id}/wiki/shared-topic.md")
        assert raw.status_code == 200 and wiki.status_code == 200
        return {
            "record": world.client.get(f"{COLLECTION}/{library_id}").json(),
            "revision": revision_of(world.client, library_id),
            "sources": world.client.get(f"{COLLECTION}/{library_id}/sources").json()["items"],
            "raw": raw.content,
            "wiki": wiki.content,
            "relations": world.client.get(f"{COLLECTION}/{library_id}/relations").json(),
        }

    snapshots_before = {
        library_a: library_snapshot(library_a, notes_a["id"]),
        library_b: library_snapshot(library_b, notes_b["id"]),
    }

    removed = service.remove_library(network_a["id"], library_a)
    assert removed == {
        "network_id": network_a["id"],
        "library_id": library_a,
        "removed": True,
        "mappings_removed": 3,
        "was_default": False,
    }
    remaining_a = service.list_libraries(network_a["id"])
    assert [(row["library_id"], row["is_default"]) for row in remaining_a] == [(library_b, True)]
    assert service.default_upload_library(network_a["id"]) == a_default_before
    assert service.list_mappings(network_a["id"], library_id=library_a) == []
    assert service.list_mappings(network_a["id"]) == a_b_mappings_before
    assert service.locate(network_a["id"], library_a, source_id=notes_a["id"]) is None
    assert service.locate(network_a["id"], library_a, path=notes_a["path"]) is None
    assert service.locate(network_a["id"], library_b, source_id=notes_b["id"]) is not None
    assert service.refresh(network_a["id"]) == []
    with pytest.raises(NetworkError) as unselected:
        service.refresh(network_a["id"], library_a)
    assert unselected.value.reason == "library-not-selected"
    with pytest.raises(NetworkError) as unselected_approve:
        service.approve(network_a["id"], library_a, later["id"], pending_b[0]["version"])
    assert unselected_approve.value.reason == "library-not-selected"
    with pytest.raises(NetworkError) as unselected_default:
        service.register_default_upload_library(network_a["id"], library_a)
    assert unselected_default.value.reason == "library-not-selected"

    # Network B keeps every membership, decision and default upload binding.
    assert service.list_libraries(network_b["id"]) == b_libraries_before
    assert service.default_upload_library(network_b["id"]) == b_default_before
    assert service.list_mappings(network_b["id"]) == b_mappings_before
    assert service.list_pending(network_b["id"]) == []

    # Personal libraries, their files, relations and versions are unchanged.
    assert world.client.get(COLLECTION).json() == registry_before
    assert library_snapshot(library_a, notes_a["id"]) == snapshots_before[library_a]
    assert library_snapshot(library_b, notes_b["id"]) == snapshots_before[library_b]

    # Repeating the call, naming an unselected library or another network changes nothing.
    assert service.remove_library(network_a["id"], library_a) == {
        "network_id": network_a["id"],
        "library_id": library_a,
        "removed": False,
        "mappings_removed": 0,
        "was_default": False,
    }
    assert service.remove_library(network_a["id"], world.other_library["id"])["removed"] is False
    before_repeat = (
        service.list_libraries(network_a["id"]),
        service.list_mappings(network_a["id"]),
        service.list_libraries(network_b["id"]),
        service.list_mappings(network_b["id"]),
    )
    with pytest.raises(NetworkError) as missing_network:
        service.remove_library(str(uuid4()), library_a)
    assert missing_network.value.reason == "network-not-found"
    for bad in ("", "bad\0id", 123, None):
        with pytest.raises(NetworkError) as invalid:
            service.remove_library(network_a["id"], bad)
        assert invalid.value.reason == "invalid-input"
    assert (
        service.list_libraries(network_a["id"]),
        service.list_mappings(network_a["id"]),
        service.list_libraries(network_b["id"]),
        service.list_mappings(network_b["id"]),
    ) == before_repeat

    with network_db.admin_connect() as conn:
        for network_id, library_id, expected in (
            (network_a["id"], library_a, 0),
            (network_b["id"], library_a, 3),
        ):
            counts = (
                conn.execute(
                    "SELECT count(*) FROM public.network_library WHERE network_id = %s AND library_id = %s",
                    (network_id, library_id),
                ).fetchone()[0],
                conn.execute(
                    "SELECT count(*) FROM public.network_source WHERE network_id = %s AND library_id = %s",
                    (network_id, library_id),
                ).fetchone()[0],
            )
            assert counts == ((1 if expected else 0), expected)
        assert conn.execute("SELECT count(*) FROM public.network_index_build").fetchone()[0] == 0

    # A later upload in the removed library is registered only for the networks still selecting it.
    after_removal = uploaded(
        world.client, library_a, "after-removal.md", b"# After removal\n\nafterremoval9.\n"
    )
    assert service.list_mappings(network_a["id"], library_id=library_a) == []
    assert service.refresh(network_a["id"]) == []
    added_b = service.refresh(network_b["id"])
    assert [m["source_id"] for m in added_b] == [after_removal["id"]]
    assert added_b[0]["status"] == "pending"
    assert service.locate(network_a["id"], library_b, source_id=notes_b["id"]) is not None


def test_removing_last_non_default_library_leaves_empty_network(world, network_db):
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
        "0013_network_delete_cleanup",
        "0014_network_index_naming_version",
    ]
    service = world.service(network_db)
    network = service.create_network("last-library-net")
    library_a = world.libraries["a"]["id"]
    library_b = world.libraries["b"]["id"]
    service.select_library(network["id"], library_a)
    service.select_library(network["id"], library_b)
    notes_a = world.sources["a"]["shared-notes.md"]
    notes_b = world.sources["b"]["shared-notes.md"]

    first = service.remove_library(network["id"], library_a)
    assert first["removed"] is True and first["was_default"] is False and first["mappings_removed"] == 2
    assert service.default_upload_library(network["id"]) is None
    remaining = service.list_libraries(network["id"])
    assert [(row["library_id"], row["is_default"]) for row in remaining] == [(library_b, False)]

    last = service.remove_library(network["id"], library_b)
    assert last["removed"] is True and last["was_default"] is False and last["mappings_removed"] == 2
    assert service.get_network(network["id"]) == network
    assert service.list_libraries(network["id"]) == []
    assert service.list_mappings(network["id"]) == []
    assert service.list_pending(network["id"]) == []
    assert service.default_upload_library(network["id"]) is None
    assert service.locate(network["id"], library_a, source_id=notes_a["id"]) is None
    assert service.locate(network["id"], library_b, source_id=notes_b["id"]) is None
    assert service.refresh(network["id"]) == []
    assert service.remove_library(network["id"], library_b)["removed"] is False
    with network_db.admin_connect() as conn:
        assert (
            conn.execute(
                "SELECT count(*) FROM public.network_library WHERE network_id = %s", (network["id"],)
            ).fetchone()[0]
            == 0
        )
        assert (
            conn.execute(
                "SELECT count(*) FROM public.network_source WHERE network_id = %s", (network["id"],)
            ).fetchone()[0]
            == 0
        )
    assert world.client.get(f"{COLLECTION}/{library_a}").status_code == 200
    assert world.client.get(f"{COLLECTION}/{library_b}").status_code == 200


def test_removing_network_a_record_at_database_layer_clears_only_its_rows(world, network_db):
    """Database-level check only: no delete-network HTTP route or #482 page feature exists."""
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
        "0013_network_delete_cleanup",
        "0014_network_index_naming_version",
    ]
    service = world.service(network_db)
    network_a = service.create_network("delete-record-net-a")
    network_b = service.create_network("keep-record-net-b")
    library_a = world.libraries["a"]["id"]
    library_b = world.libraries["b"]["id"]
    for network in (network_a, network_b):
        service.select_library(network["id"], library_a)
        service.select_library(network["id"], library_b)
    service.register_default_upload_library(network_a["id"], library_b)
    service.register_default_upload_library(network_b["id"], library_a)

    later = uploaded(
        world.client,
        library_a,
        "later-note.md",
        b"# Later\n\nzephyr42 appears after selection.\n",
    )
    assert len(service.refresh(network_a["id"])) == 1
    assert len(service.refresh(network_b["id"])) == 1
    pending_a = service.list_pending(network_a["id"])
    assert [(m["library_id"], m["source_id"]) for m in pending_a] == [(library_a, later["id"])]
    pending_b = service.list_pending(network_b["id"])
    assert [(m["library_id"], m["source_id"]) for m in pending_b] == [(library_a, later["id"])]
    assert pending_a[0]["status"] == "pending"
    approved_b = service.approve(network_b["id"], library_a, later["id"], pending_b[0]["version"])
    assert approved_b["status"] == "approved"

    notes_a = world.sources["a"]["shared-notes.md"]
    notes_b = world.sources["b"]["shared-notes.md"]

    def library_snapshot(library_id, raw_ids):
        wikis = world.client.get(f"{COLLECTION}/{library_id}/wiki/shared-topic.md")
        raws = []
        for source_id in raw_ids:
            response = world.client.get(f"{COLLECTION}/{library_id}/sources/{source_id}")
            raws.append((source_id, response.status_code, response.content))
        return {
            "record": world.client.get(f"{COLLECTION}/{library_id}").json(),
            "revision": revision_of(world.client, library_id),
            "sources": world.client.get(f"{COLLECTION}/{library_id}/sources").json()["items"],
            "raws": raws,
            "wiki": (wikis.status_code, wikis.content),
            "relations": world.client.get(f"{COLLECTION}/{library_id}/relations").json(),
        }

    registry_before = world.client.get(COLLECTION).json()
    library_a_before = library_snapshot(library_a, [notes_a["id"], later["id"]])
    library_b_before = library_snapshot(library_b, [notes_b["id"]])
    b_libraries_before = service.list_libraries(network_b["id"])
    b_default_before = service.default_upload_library(network_b["id"])
    b_mappings_before = service.list_mappings(network_b["id"])
    assert b_default_before["library_id"] == library_a
    assert {m["source_id"]: m["status"] for m in b_mappings_before}[later["id"]] == "approved"
    assert {m["source_id"]: m["status"] for m in b_mappings_before}[notes_a["id"]] == "approved"

    with network_db.admin_connect() as conn:
        a_members_before = conn.execute(
            "SELECT library_id FROM public.network_library WHERE network_id = %s ORDER BY library_id",
            (network_a["id"],),
        ).fetchall()
        a_sources_before = conn.execute(
            "SELECT library_id, source_id, status FROM public.network_source "
            "WHERE network_id = %s ORDER BY library_id, source_id",
            (network_a["id"],),
        ).fetchall()
        conn.execute("DELETE FROM public.network WHERE id = %s", (network_a["id"],))
        a_network_left = conn.execute(
            "SELECT count(*) FROM public.network WHERE id = %s", (network_a["id"],)
        ).fetchone()[0]
        a_members_left = conn.execute(
            "SELECT count(*) FROM public.network_library WHERE network_id = %s",
            (network_a["id"],),
        ).fetchone()[0]
        a_sources_left = conn.execute(
            "SELECT count(*) FROM public.network_source WHERE network_id = %s",
            (network_a["id"],),
        ).fetchone()[0]

    assert len(a_members_before) == 2
    assert len(a_sources_before) == 5
    assert a_network_left == 0 and a_members_left == 0 and a_sources_left == 0

    for call in (
        lambda: service.get_network(network_a["id"]),
        lambda: service.list_libraries(network_a["id"]),
        lambda: service.list_mappings(network_a["id"]),
        lambda: service.list_pending(network_a["id"]),
        lambda: service.default_upload_library(network_a["id"]),
        lambda: service.locate(network_a["id"], library_a, source_id=notes_a["id"]),
        lambda: service.locate(network_a["id"], library_b, path=notes_b["path"]),
        lambda: service.refresh(network_a["id"]),
        lambda: service.select_library(network_a["id"], library_a),
        lambda: service.register_default_upload_library(network_a["id"], library_a),
    ):
        with pytest.raises(NetworkError) as missing:
            call()
        assert missing.value.reason == "network-not-found"

    assert service.list_libraries(network_b["id"]) == b_libraries_before
    assert service.default_upload_library(network_b["id"]) == b_default_before
    assert service.list_mappings(network_b["id"]) == b_mappings_before
    assert world.client.get(COLLECTION).json() == registry_before
    after = {
        "a": library_snapshot(library_a, [notes_a["id"], later["id"]]),
        "b": library_snapshot(library_b, [notes_b["id"]]),
    }
    assert after["a"] == library_a_before
    assert after["b"] == library_b_before
    with network_db.admin_connect() as conn:
        b_counts = (
            conn.execute(
                "SELECT count(*) FROM public.network_source WHERE network_id = %s",
                (network_b["id"],),
            ).fetchone()[0],
            conn.execute(
                "SELECT count(*) FROM public.network_library WHERE network_id = %s AND is_default",
                (network_b["id"],),
            ).fetchone()[0],
        )
    assert b_counts == (5, 1)


# -- archiving a library the knowledge networks still reference (issue #541) ------------------


def attach_network(world, database):
    """The network service the archive guard of the shared entrance reads, as the pages have it."""
    from lore_library.network.page_runtime import NetworkRuntime  # noqa: PLC0415 - test-only import

    service = world.service(database)
    world.client.app.state.network = NetworkRuntime(service, None)
    return service


def archive_attempt(client, library_id, revision):
    return client.post(f"{COLLECTION}/{library_id}/archive", headers={"If-Match": f'"{revision}"'})


def test_archiving_a_still_referenced_library_is_refused_with_the_networks(world, network_db):
    """A library selected by two networks is refused with both names; removing it from one is
    not enough, and the refused attempts change no network row and no revision of the library."""
    network_db.migrate()
    service = attach_network(world, network_db)
    network_a = service.create_network("archive-ref-a")
    network_b = service.create_network("archive-ref-b")
    library_id = world.libraries["a"]["id"]
    service.select_library(network_a["id"], library_id)
    service.select_library(network_b["id"], library_id)
    revision = revision_of(world.client, library_id)

    refused = archive_attempt(world.client, library_id, revision)
    assert refused.status_code == 409, refused.text
    body = refused.json()
    assert body["type"] == "urn:lorelibrary:problem:library-referenced"
    assert network_a["name"] in body["detail"] and network_b["name"] in body["detail"]

    assert service.remove_library(network_a["id"], library_id)["removed"] is True
    still = archive_attempt(world.client, library_id, revision)
    assert still.status_code == 409, still.text
    assert network_b["name"] in still.json()["detail"]
    assert network_a["name"] not in still.json()["detail"]

    # nothing was dropped in passing: the remaining network holds its rows and the library its revision
    members = service.list_libraries(network_b["id"])
    assert [(row["library_id"], row["is_default"]) for row in members] == [(library_id, False)]
    assert len(service.list_mappings(network_b["id"])) == 2
    assert revision_of(world.client, library_id) == revision


def test_archiving_after_the_last_removal_then_restoring_keeps_no_membership(world, network_db):
    """Without a reference the ordinary archive and restore run unchanged; restoring does not
    re-associate the library, and a later selection is a whole-library first join again."""
    network_db.migrate()
    service = attach_network(world, network_db)
    network = service.create_network("archive-then-restore")
    library_id = world.libraries["a"]["id"]
    service.select_library(network["id"], library_id)
    service.remove_library(network["id"], library_id)
    revision = revision_of(world.client, library_id)

    archived = archive_attempt(world.client, library_id, revision)
    assert archived.status_code == 200, archived.text
    listed = world.client.get(COLLECTION, params={"status": "archived"}).json()["items"]
    assert [item["id"] for item in listed] == [library_id]
    with pytest.raises(LibraryError):  # an archived library takes no first association
        service.select_library(network["id"], library_id)

    entry = next(item for item in listed if item["id"] == library_id)
    restored = world.client.post(
        f"{COLLECTION}/{library_id}/restore", headers={"If-Match": f'"{entry["revision"]}"'}
    )
    assert restored.status_code == 200, restored.text
    assert service.list_libraries(network["id"]) == []
    rejoined = service.select_library(network["id"], library_id)
    assert rejoined["first"] is True
    assert {mapping["status"] for mapping in rejoined["added"]} == {"approved"}


def test_archiving_the_default_upload_library_is_refused_until_its_network_is_gone(world, network_db):
    """The default upload library of a living network is refused with ``default-upload-library``
    and keeps its ordinary association; once the network row is gone the ordinary rules apply."""
    network_db.migrate()
    service = attach_network(world, network_db)
    network = service.create_network("archive-default-net")
    library_id = world.libraries["a"]["id"]
    service.select_library(network["id"], library_id)
    service.register_default_upload_library(network["id"], library_id)
    revision = revision_of(world.client, library_id)

    refused = archive_attempt(world.client, library_id, revision)
    assert refused.status_code == 409, refused.text
    body = refused.json()
    assert body["type"] == "urn:lorelibrary:problem:default-upload-library"
    assert network["name"] in body["detail"]
    assert service.list_libraries(network["id"])[0]["is_default"] is True

    with network_db.admin_connect() as conn:  # no delete-network route exists (see #482)
        conn.execute("DELETE FROM public.network WHERE id = %s", (network["id"],))
    archived = archive_attempt(world.client, library_id, revision)
    assert archived.status_code == 200, archived.text
    entry = next(
        item
        for item in world.client.get(COLLECTION, params={"status": "archived"}).json()["items"]
        if item["id"] == library_id
    )
    restored = world.client.post(
        f"{COLLECTION}/{library_id}/restore", headers={"If-Match": f'"{entry["revision"]}"'}
    )
    assert restored.status_code == 200, restored.text


def test_archiving_contends_with_the_membership_lock_and_reports_the_failure(world, network_db):
    """While a first association holds the membership lock the archive is refused as busy, and
    nothing is archived; once the lock is free the archive succeeds."""
    network_db.migrate()
    service = attach_network(world, network_db)
    service.create_network("archive-contend-net")
    library_id = world.libraries["b"]["id"]
    revision = revision_of(world.client, library_id)
    with psycopg.connect(network_db.runtime_dsn) as conn:
        conn.execute("SELECT pg_advisory_lock(hashtextextended(%s, 472))", (library_id,))
        busy = archive_attempt(world.client, library_id, revision)
        assert busy.status_code == 503, busy.text
        conn.execute("SELECT pg_advisory_unlock(hashtextextended(%s, 472))", (library_id,))
    assert world.client.get(f"{COLLECTION}/{library_id}").status_code == 200
    assert archive_attempt(world.client, library_id, revision).status_code == 200


def test_a_failing_network_check_is_never_read_as_no_references(world, network_db, monkeypatch):
    """A network query that fails stops the archive instead of passing it: the library stays
    active, and the same archive succeeds once the check works again."""
    network_db.migrate()
    service = attach_network(world, network_db)
    service.create_network("archive-fail-net")
    library_id = world.libraries["a"]["id"]  # selected by no network: the passing check would archive
    revision = revision_of(world.client, library_id)

    def failing(self, library_id):
        raise psycopg.OperationalError("the network schema cannot be read")

    monkeypatch.setattr(NetworkService, "archive_reference_guard", failing)
    failed = archive_attempt(world.client, library_id, revision)
    assert failed.status_code == 500, failed.text
    assert failed.json()["type"] == "urn:lorelibrary:problem:internal-error"
    assert world.client.get(f"{COLLECTION}/{library_id}").status_code == 200

    monkeypatch.undo()
    assert archive_attempt(world.client, library_id, revision).status_code == 200


def test_selecting_while_an_archive_slips_in_writes_no_relation(world, network_db, monkeypatch):
    """An archive that reads zero references and completes while a first association waits for
    the membership lock leaves no relation: the lock taken, the library is opened again and an
    archived one refuses the selection (issue #541). The archive is injected between the source
    read and the lock, the same window a real contender uses."""
    network_db.migrate()
    service = attach_network(world, network_db)
    network = service.create_network("select-archive-race")
    library_id = world.libraries["a"]["id"]
    revision = revision_of(world.client, library_id)
    original_lock = network_service_module._lock_library_membership

    def archive_then_lock(conn, locked_library_id):
        archived = archive_attempt(world.client, library_id, revision)
        assert archived.status_code == 200, archived.text
        original_lock(conn, locked_library_id)

    monkeypatch.setattr(network_service_module, "_lock_library_membership", archive_then_lock)
    with pytest.raises(LibraryError):
        service.select_library(network["id"], library_id)
    monkeypatch.undo()

    assert service.list_libraries(network["id"]) == []
    assert service.list_mappings(network["id"]) == []
    listed = world.client.get(COLLECTION, params={"status": "archived"}).json()["items"]
    assert [item["id"] for item in listed] == [library_id]


# -- acceptance: deleting an empty network by stable id (issue #483) ----------------------


def seed_index_rows(admin_dsn, network_id, *, running=False, cleaned=False, cleanup_error=None, generation=1):
    """Synthetic index rows for one network: one build and one document."""
    build_status = "running" if running else "succeeded"
    with psycopg.connect(admin_dsn, autocommit=True) as conn:
        build_id = conn.execute(
            "INSERT INTO public.network_index_build (id, network_id, generation, status) "
            "VALUES (%s, %s, %s, %s) RETURNING id",
            (uuid4(), network_id, generation, build_status),
        ).fetchone()[0]
        conn.execute(
            "INSERT INTO public.network_index_document "
            "(build_id, network_id, generation, item_key, kind, library_id, path, "
            "content_sha256, file_source, status, deleted_at, cleanup_error) "
            "VALUES (%s, %s, %s, %s, 'raw', %s, 'notes/shared-notes.md', %s, %s, 'processed', "
            "%s, %s)",
            (
                build_id,
                network_id,
                generation,
                f"raw:seed:{network_id}:g{generation}",
                f"seed-library-{network_id}",
                "0" * 64,
                f"seed-{network_id}-g{generation}/notes/shared-notes.md",
                (conn.execute("SELECT now()").fetchone()[0] if cleaned else None),
                cleanup_error,
            ),
        )


def test_deleting_an_empty_network_removes_it_durable_and_recreate_gets_new_id(world, network_db):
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
        "0013_network_delete_cleanup",
        "0014_network_index_naming_version",
    ]
    service = world.service(network_db)
    network = service.create_network("empty-delete-net")
    other = service.create_network("kept-net")
    kept_library = world.libraries["a"]["id"]
    service.select_library(other["id"], kept_library)

    assert service.delete_network(network["id"]) == {"network_id": network["id"], "deleted": True}
    assert [row["id"] for row in service.list_networks()] == [other["id"]]
    with pytest.raises(NetworkError) as missing:
        service.get_network(network["id"])
    assert missing.value.reason == "network-not-found"
    kept = service.get_network(other["id"])
    assert kept["name"] == "kept-net"
    assert [row["library_id"] for row in service.list_libraries(other["id"])] == [kept_library]

    # The deletion is durable across a restart of the service and the files storage.
    world.restart()
    service = world.service(network_db)
    assert [row["id"] for row in service.list_networks()] == [other["id"]]

    # A same-named recreation gets a new stable id; the stale id cannot touch it.
    recreated = service.create_network("empty-delete-net")
    assert recreated["id"] != network["id"]
    assert [row["id"] for row in service.list_networks()] == [other["id"], recreated["id"]]
    with pytest.raises(NetworkError) as stale:
        service.delete_network(network["id"])
    assert stale.value.reason == "network-not-found"
    assert [row["id"] for row in service.list_networks()] == [other["id"], recreated["id"]]
    # Deleting the recreated network and repeating the same id: the repeat reports gone.
    assert service.delete_network(recreated["id"]) == {"network_id": recreated["id"], "deleted": True}
    with pytest.raises(NetworkError) as repeat:
        service.delete_network(recreated["id"])
    assert repeat.value.reason == "network-not-found"
    assert service.get_network(other["id"])["name"] == "kept-net"


def test_deleting_a_building_network_is_refused_before_any_change(world, network_db):
    """A network whose index is still building refuses the delete before any library is
    unlinked; once no build runs, the delete records the pending cleanup and succeeds."""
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
        "0013_network_delete_cleanup",
        "0014_network_index_naming_version",
    ]
    service = world.service(network_db)
    network = service.create_network("guarded-delete-net")
    library_id = world.libraries["a"]["id"]

    service.select_library(network["id"], library_id)
    seed_index_rows(network_db.admin_dsn, network["id"], running=True)
    with pytest.raises(NetworkError) as building:
        service.delete_network(network["id"])
    assert building.value.reason == "build-in-progress"
    assert service.get_network(network["id"])["name"] == "guarded-delete-net"
    assert [row["library_id"] for row in service.list_libraries(network["id"])] == [library_id]
    with network_db.admin_connect() as conn:
        assert conn.execute("SELECT count(*) FROM public.network_index_cleanup").fetchone() == (0,)

    with psycopg.connect(network_db.admin_dsn, autocommit=True) as conn:
        conn.execute(
            "UPDATE public.network_index_build SET status = 'succeeded', finished_at = now() "
            "WHERE network_id = %s",
            (network["id"],),
        )
        conn.execute(
            "UPDATE public.network_index_document SET deleted_at = NULL WHERE network_id = %s",
            (network["id"],),
        )
    assert service.delete_network(network["id"]) == {"network_id": network["id"], "deleted": True}
    with pytest.raises(NetworkError) as missing:
        service.get_network(network["id"])
    assert missing.value.reason == "network-not-found"
    with network_db.admin_connect() as conn:
        assert conn.execute(
            "SELECT count(*) FROM public.network_index_cleanup WHERE network_id = %s::uuid",
            (network["id"],),
        ).fetchone() == (1,)


def test_deleting_a_linked_network_unlinks_libraries_and_releases_once(world, network_db):
    """The acceptance of issue #484: one network over two libraries is deleted in one step.

    The shared library stays in the remaining network: the source that network approved alone
    becomes effective and is announced to it exactly once, the still pending source stays
    pending. The library linked only by the deleted network had no other member, so its
    pending file takes effect in the personal library (#481). The default upload library stays
    an ordinary personal library, the saved rejection survives, the old approval pages refuse,
    and repeating the delete cannot trigger anything again."""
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
        "0013_network_delete_cleanup",
        "0014_network_index_naming_version",
    ]
    service = attach_network(world, network_db)
    shared, solo = world.libraries["a"]["id"], world.libraries["b"]["id"]
    doomed = service.create_network("linked-delete-net")
    kept = service.create_network("remaining-net")
    service.select_library(doomed["id"], shared)
    service.select_library(kept["id"], shared)
    service.select_library(doomed["id"], solo)
    service.register_default_upload_library(doomed["id"], solo)

    release_source = uploaded(world.client, shared, "release-note.md", b"# Release\n\nzephyr88 recorded.\n")
    waiting_source = uploaded(world.client, shared, "wait-note.md", b"# Wait\n\nquixotic73 held.\n")
    rejected_source = uploaded(world.client, shared, "rejected-note.md", b"# Bad\n\nmoldy11 data.\n")
    solo_source = uploaded(world.client, solo, "solo-note.md", b"# Solo\n\nlantern56 alone.\n")
    waiting_version = waiting_source["version"]
    rejection = service.reject(
        doomed["id"], shared, rejected_source["id"], rejected_source["version"], "该网不收录此来源"
    )
    # The remaining network is the only voter of the release source; the waiting source has no vote.
    service.approve(kept["id"], shared, release_source["id"], release_source["version"])
    assert not service.source_approval(shared, release_source["id"], release_source["version"])["effective"]

    releases = []
    assert service.delete_network(doomed["id"], on_activated=releases.append) == {
        "network_id": doomed["id"],
        "deleted": True,
    }

    # The deleted network is gone; a repeat cannot touch or trigger anything again.
    with pytest.raises(NetworkError) as missing:
        service.get_network(doomed["id"])
    assert missing.value.reason == "network-not-found"
    with pytest.raises(NetworkError) as repeat:
        service.delete_network(doomed["id"], on_activated=releases.append)
    assert repeat.value.reason == "network-not-found"
    assert len(releases) == 1
    with pytest.raises(NetworkError) as stale_vote:
        service.approve(doomed["id"], shared, waiting_source["id"], waiting_version)
    assert stale_vote.value.reason == "network-not-found"
    with pytest.raises(NetworkError) as stale_page:
        service.list_pending(doomed["id"])
    assert stale_page.value.reason == "network-not-found"

    # The release source: announced once, to the one remaining network, after the commit.
    announcement = releases[0]
    assert announcement["activated_network_ids"] == [kept["id"]]
    assert announcement["mapping"]["library_id"] == shared
    assert announcement["mapping"]["source_id"] == release_source["id"]
    assert service.source_approval(shared, release_source["id"], release_source["version"]) == {
        "effective": True,
        "network_ids": [kept["id"]],
    }

    # The remaining network keeps its membership and both decisions; nothing new was indexed twice.
    assert [row["library_id"] for row in service.list_libraries(kept["id"])] == [shared]
    kept_status = {mapping["source_id"]: mapping["status"] for mapping in service.list_mappings(kept["id"])}
    assert kept_status[release_source["id"]] == "approved"
    assert kept_status[waiting_source["id"]] == "pending"
    assert kept_status[rejected_source["id"]] == "rejected"
    with network_db.admin_connect() as conn:
        snapshots = conn.execute(
            "SELECT source_id FROM public.network_source_activation "
            "WHERE library_id = %s AND snapshot IS NOT NULL",
            (shared,),
        ).fetchall()
    assert [row[0] for row in snapshots] == [release_source["id"]]

    # The still pending source keeps waiting; the rejected source never recovers.
    assert service.source_approval(shared, waiting_source["id"], waiting_version) == {
        "effective": False,
        "network_ids": [],
    }
    assert service.source_approval(shared, rejected_source["id"], rejected_source["version"]) == {
        "effective": False,
        "network_ids": [],
    }
    assert service.source_rejection(shared, rejected_source["id"]) == rejection

    # The solo library had no remaining member: its pending file took effect in the personal
    # library (#481), and the default upload library survives as an ordinary personal library.
    assert service.source_approval(solo, solo_source["id"], solo_source["version"]) == {
        "effective": True,
        "network_ids": [],
    }
    assert world.client.get(f"{COLLECTION}/{solo}").status_code == 200
    assert world.client.get(f"{COLLECTION}/{shared}").status_code == 200
    listed = {item["id"] for item in world.client.get(COLLECTION, params={"limit": 100}).json()["items"]}
    assert {shared, solo} <= listed


def test_a_failing_library_rolls_the_whole_delete_back(world, network_db):
    """A failure while the second library is being unlinked leaves the network and every
    library associated, publishes nothing and runs no release callback."""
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
        "0013_network_delete_cleanup",
        "0014_network_index_naming_version",
    ]
    service = attach_network(world, network_db)
    doomed = service.create_network("rollback-delete-net")
    kept = service.create_network("bystander-net")
    shared, solo = sorted(world.libraries[key]["id"] for key in sample_data.LIBRARY_ORDER)
    service.select_library(doomed["id"], shared)
    service.select_library(doomed["id"], solo)
    service.select_library(kept["id"], shared)
    source = uploaded(world.client, shared, "held-note.md", b"# Held\n\npolaris29 waits.\n")
    service.approve(kept["id"], shared, source["id"], source["version"])
    assert service.source_approval(shared, source["id"], source["version"]) == {
        "effective": False,
        "network_ids": [],
    }

    second = sorted([shared, solo])[1]  # the library the delete unlinks last
    with network_db.admin_connect() as conn:
        conn.execute("CREATE TABLE refuse_unlink_target (library_id text PRIMARY KEY)")
        conn.execute("INSERT INTO refuse_unlink_target VALUES (%s)", (second,))
        conn.execute(
            """CREATE FUNCTION refuse_second_unlink() RETURNS trigger LANGUAGE plpgsql AS $$
               BEGIN IF EXISTS (SELECT 1 FROM refuse_unlink_target t
                                WHERE t.library_id = OLD.library_id) THEN
                 RAISE EXCEPTION 'cannot unlink the second library'; END IF;
               RETURN OLD; END $$"""
        )
        conn.execute(
            """CREATE CONSTRAINT TRIGGER refuse_second_unlink AFTER DELETE ON public.network_library
               DEFERRABLE INITIALLY DEFERRED FOR EACH ROW
               EXECUTE FUNCTION refuse_second_unlink()"""
        )

    releases = []
    with pytest.raises(psycopg.errors.RaiseException, match="cannot unlink the second library"):
        service.delete_network(doomed["id"], on_activated=releases.append)

    # Nothing moved: the network and both memberships are intact, no vote was released.
    assert releases == []
    assert service.get_network(doomed["id"])["name"] == "rollback-delete-net"
    assert [row["library_id"] for row in service.list_libraries(doomed["id"])] == sorted([shared, solo])
    assert [row["library_id"] for row in service.list_libraries(kept["id"])] == [shared]
    held = service.locate(doomed["id"], shared, source_id=source["id"])
    assert held is not None and held["status"] == "pending"
    assert service.locate(kept["id"], shared, source_id=source["id"])["status"] == "approved"
    assert service.source_approval(shared, source["id"], source["version"]) == {
        "effective": False,
        "network_ids": [],
    }
    with network_db.admin_connect() as conn:
        assert (
            conn.execute(
                "SELECT 1 FROM public.network_source_activation WHERE snapshot IS NOT NULL"
            ).fetchone()
            is None
        )
    assert service.source_rejection(shared, source["id"]) is None


def test_a_membership_added_during_the_delete_refuses_and_the_retry_settles_it(world, network_db):
    """A selection that commits while the delete holds its originals' locks but not the
    network row must not be settled by a stale list: the delete refuses with
    ``network-changed`` and zero side effects, and a retry that sees the whole membership
    settles it — the still pending file takes effect in the personal library (#481) and the
    remaining network that voted receives the release once."""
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
        "0013_network_delete_cleanup",
        "0014_network_index_naming_version",
    ]
    service = attach_network(world, network_db)
    shared, late = world.libraries["a"]["id"], world.libraries["b"]["id"]
    doomed = service.create_network("race-delete-net")
    kept = service.create_network("race-kept-net")
    service.select_library(doomed["id"], shared)
    service.select_library(kept["id"], late)
    late_source = uploaded(world.client, late, "late-note.md", b"# Late\n\nvelvet17 arrives.\n")
    # The late library joins with an outstanding approval task, as a marked upload would.
    service.mark_pending_source(late, late_source["id"])

    # The concurrent selection slips in while the delete acquires the originals' locks,
    # the same window between the membership read and the network row lock.
    real_get = service.libraries.get
    slipped = []

    def get_with_race(library_id):
        if not slipped:
            slipped.append(library_id)
            service.libraries.get = real_get
            service.select_library(doomed["id"], late)
        return real_get(library_id)

    service.libraries.get = get_with_race
    releases = []
    with pytest.raises(NetworkError) as raced:
        service.delete_network(doomed["id"], on_activated=releases.append)
    assert raced.value.reason == "network-changed"
    assert releases == []

    # Nothing moved: both memberships, the pending task and the other network's claim remain.
    assert [row["library_id"] for row in service.list_libraries(doomed["id"])] == [shared, late]
    assert [row["library_id"] for row in service.list_libraries(kept["id"])] == [late]
    with network_db.admin_connect() as conn:
        assert (
            conn.execute(
                "SELECT 1 FROM public.network_source_activation WHERE snapshot IS NOT NULL"
            ).fetchone()
            is None
        )
    assert service.source_approval(late, late_source["id"], late_source["version"]) == {
        "effective": False,
        "network_ids": [],
    }

    # The late registration has concluded by now: the outstanding marker is gone, and the
    # other network claims its vote; the retry sees the whole membership and settles it.
    with network_db.admin_connect() as conn:
        conn.execute(
            "DELETE FROM public.network_source_pending WHERE library_id = %s AND source_id = %s",
            (late, late_source["id"]),
        )
    service.approve(kept["id"], late, late_source["id"], late_source["version"])
    assert service.delete_network(doomed["id"], on_activated=releases.append) == {
        "network_id": doomed["id"],
        "deleted": True,
    }
    assert len(releases) == 1
    assert releases[0]["activated_network_ids"] == [kept["id"]]
    assert releases[0]["mapping"]["source_id"] == late_source["id"]
    with pytest.raises(NetworkError) as missing:
        service.get_network(doomed["id"])
    assert missing.value.reason == "network-not-found"
    assert service.source_approval(late, late_source["id"], late_source["version"]) == {
        "effective": True,
        "network_ids": [kept["id"]],
    }
    with network_db.admin_connect() as conn:
        assert conn.execute(
            "SELECT count(*) FROM public.network_source_activation WHERE snapshot IS NOT NULL"
        ).fetchone() == (1,)


def test_deleting_a_network_with_unclean_copies_records_the_pending_cleanup(world, network_db):
    """issue #485: a network whose index copies were never all deleted is deleted anyway,
    and the one transaction records every still undeleted copy — older failed builds and
    detached libraries included, each with attribution and failure basis — where the record
    survives the network row and a restart. Fully cleaned copies are not registered, and the
    deleted network can no longer be queried, approved against or rebuilt."""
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
        "0013_network_delete_cleanup",
        "0014_network_index_naming_version",
    ]
    service = world.service(network_db)
    doomed = service.create_network("cleanup-record-net")
    kept = service.create_network("cleanup-kept-net")
    shared = world.libraries["a"]["id"]
    # Both networks select the library: the selection maps the sample sources already in the
    # library, so the kept network can approve and the post-delete approval below is refused
    # at the network row, not at a missing mapping.
    service.select_library(doomed["id"], shared)
    service.select_library(kept["id"], shared)
    source = world.sources["a"]["shared-notes.md"]
    service.approve(kept["id"], shared, source["id"], source["version"])

    sha = "0" * 64
    old_build, new_build = uuid4(), uuid4()
    with network_db.admin_connect() as conn:
        # Generation 1: a failed build. Its raw copy failed remotely, was never deleted and
        # belongs to a library detached from the network long ago.
        conn.execute(
            "INSERT INTO public.network_index_build (id, network_id, generation, status, error, finished_at) "
            "VALUES (%s, %s, 1, 'failed', 'insert_failed: boom', now())",
            (old_build, doomed["id"]),
        )
        conn.execute(
            "INSERT INTO public.network_index_document (build_id, network_id, generation, item_key, "
            "kind, library_id, path, content_sha256, file_source, status, error, cleanup_error) "
            "VALUES (%s, %s, 1, 'raw:detached:old', 'raw', 'detached-library-9', 'notes/old.md', %s, "
            "'stellatopia-item-old-g1', 'failed', 'insert_failed: boom', 'remote timeout')",
            (old_build, doomed["id"], sha),
        )
        # Generation 2: a succeeded build. One undeleted wiki copy with an empty attempt
        # record (unknown remote identity is kept with its error, never guessed), one raw
        # copy whose saved submission receipt was never verified as a deletion, one relations
        # copy whose verified DELETE was still in flight, and one fully cleaned raw copy.
        conn.execute(
            "INSERT INTO public.network_index_build (id, network_id, generation, status, finished_at) "
            "VALUES (%s, %s, 2, 'succeeded', now())",
            (new_build, doomed["id"]),
        )
        conn.execute(
            "INSERT INTO public.network_index_document (build_id, network_id, generation, item_key, "
            "kind, library_id, source_id, path, content_sha256, file_source, status, error, "
            "incremental_attempt) VALUES (%s, %s, 2, 'wiki:shared-topic', 'wiki', %s, %s, "
            "'wiki/topics/shared-topic.md', %s, 'stellatopia-item-wiki-g2', 'failed', "
            "'deletion cannot yet be confirmed', '{}'::jsonb)",
            (new_build, doomed["id"], shared, source["id"], sha),
        )
        conn.execute(
            "INSERT INTO public.network_index_document (build_id, network_id, generation, item_key, "
            "kind, library_id, source_id, path, content_sha256, file_source, track_id, document_id, "
            "status, incremental_attempt) VALUES (%s, %s, 2, 'raw:receipt', 'raw', %s, %s, "
            "'notes/shared-notes.md', %s, 'stellatopia-item-receipt-g2', 't-receipt', 'd-receipt', "
            "'processed', %s::jsonb)",
            (new_build, doomed["id"], shared, source["id"], sha, '{"receipt": "t-receipt"}'),
        )
        conn.execute(
            "INSERT INTO public.network_index_document (build_id, network_id, generation, item_key, "
            "kind, library_id, source_id, path, content_sha256, file_source, track_id, document_id, "
            "status, incremental_attempt) VALUES (%s, %s, 2, 'relations:receipt', 'relations', %s, %s, "
            "'lore/relations.jsonl', %s, 'stellatopia-item-relations-g2', 't-inflight', 'd-inflight', "
            "'processed', %s::jsonb)",
            (new_build, doomed["id"], shared, source["id"], sha, '{"deleting": "t-inflight"}'),
        )
        conn.execute(
            "INSERT INTO public.network_index_document (build_id, network_id, generation, item_key, "
            "kind, library_id, source_id, path, content_sha256, file_source, track_id, document_id, "
            "status, deleted_at) VALUES (%s, %s, 2, 'raw:kept', 'raw', %s, %s, 'notes/kept-note.md', %s, "
            "'stellatopia-item-raw-g2', 't-clean', 'd-clean', 'processed', now())",
            (new_build, doomed["id"], shared, source["id"], sha),
        )

    assert service.delete_network(doomed["id"]) == {"network_id": doomed["id"], "deleted": True}
    with pytest.raises(NetworkError) as missing:
        service.get_network(doomed["id"])
    assert missing.value.reason == "network-not-found"
    with pytest.raises(NetworkError) as stale_vote:
        service.approve(doomed["id"], shared, source["id"], source["version"])
    assert stale_vote.value.reason == "network-not-found"
    with pytest.raises(NetworkError) as stale_page:
        service.list_pending(doomed["id"])
    assert stale_page.value.reason == "network-not-found"

    def recorded():
        with network_db.admin_connect() as conn:
            return conn.execute(
                "SELECT generation, build_id, item_key, kind, library_id, source_id, path, file_source, "
                "track_id, document_id, status, error, cleanup_error, incremental_attempt "
                "FROM public.network_index_cleanup WHERE network_id = %s::uuid "
                "ORDER BY generation, item_key",
                (doomed["id"],),
            ).fetchall()

    # The four undeleted copies are registered verbatim, each with its originating build and
    # its exact incremental receipt state; the cleaned raw copy is not. A saved or in-flight
    # receipt is provenance only: neither copy is dropped as already deleted.
    assert recorded() == [
        (
            1,
            old_build,
            "raw:detached:old",
            "raw",
            "detached-library-9",
            None,
            "notes/old.md",
            "stellatopia-item-old-g1",
            None,
            None,
            "failed",
            "insert_failed: boom",
            "remote timeout",
            None,
        ),
        (
            2,
            new_build,
            "raw:receipt",
            "raw",
            shared,
            source["id"],
            "notes/shared-notes.md",
            "stellatopia-item-receipt-g2",
            "t-receipt",
            "d-receipt",
            "processed",
            None,
            None,
            {"receipt": "t-receipt"},
        ),
        (
            2,
            new_build,
            "relations:receipt",
            "relations",
            shared,
            source["id"],
            "lore/relations.jsonl",
            "stellatopia-item-relations-g2",
            "t-inflight",
            "d-inflight",
            "processed",
            None,
            None,
            {"deleting": "t-inflight"},
        ),
        (
            2,
            new_build,
            "wiki:shared-topic",
            "wiki",
            shared,
            source["id"],
            "wiki/topics/shared-topic.md",
            "stellatopia-item-wiki-g2",
            None,
            None,
            "failed",
            "deletion cannot yet be confirmed",
            None,
            {},
        ),
    ]

    # The record is durable: a restarted service still reads the cleanup basis, including
    # each copy's build and receipt state, by the deleted network's id alone.
    world.restart()
    restarted = world.service(network_db)
    assert restarted.get_network(kept["id"])["name"] == "cleanup-kept-net"
    index = NetworkIndexService(network_db.runtime_dsn, restarted.libraries, None)
    pending = index.pending_cleanup(doomed["id"])
    assert [(row["item_key"], row["build_id"], row["incremental_attempt"]) for row in pending] == [
        ("raw:detached:old", str(old_build), None),
        ("raw:receipt", str(new_build), {"receipt": "t-receipt"}),
        ("relations:receipt", str(new_build), {"deleting": "t-inflight"}),
        ("wiki:shared-topic", str(new_build), {}),
    ]
    # A receipted copy is still pending: the unverified receipt is not a deletion authorization.
    assert all(row["status"] != "deleted" for row in pending)
    assert [row["id"] for row in restarted.list_networks()] == [kept["id"]]
    assert [row["library_id"] for row in restarted.list_libraries(kept["id"])] == [shared]
    assert restarted.source_approval(shared, source["id"], source["version"]) == {
        "effective": True,
        "network_ids": [kept["id"]],
    }


def test_deleting_is_refused_while_any_generation_is_still_running(world, network_db):
    """An older running build can recover and publish after a newer one succeeded."""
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
        "0013_network_delete_cleanup",
        "0014_network_index_naming_version",
    ]
    service = world.service(network_db)
    network = service.create_network("two-generation-delete-net")
    seed_index_rows(network_db.admin_dsn, network["id"], generation=2, cleaned=True)
    seed_index_rows(network_db.admin_dsn, network["id"], running=True, generation=1, cleaned=True)

    # Only the newest build succeeded: the delete is refused and nothing is removed.
    with pytest.raises(NetworkError) as running:
        service.delete_network(network["id"])
    assert running.value.reason == "build-in-progress"
    assert service.get_network(network["id"])["name"] == "two-generation-delete-net"
    with psycopg.connect(network_db.admin_dsn, autocommit=True) as conn:
        statuses = dict(
            conn.execute(
                "SELECT generation, status FROM public.network_index_build WHERE network_id = %s",
                (network["id"],),
            ).fetchall()
        )
    assert statuses == {1: "running", 2: "succeeded"}

    # When the first generation recovers (ends without error) the delete succeeds and no
    # later publication of that generation can run against a deleted network.
    with psycopg.connect(network_db.admin_dsn, autocommit=True) as conn:
        conn.execute(
            "UPDATE public.network_index_build SET status = 'succeeded', finished_at = now() "
            "WHERE network_id = %s AND generation = 1",
            (network["id"],),
        )
    assert service.delete_network(network["id"]) == {"network_id": network["id"], "deleted": True}
    with pytest.raises(NetworkError) as missing:
        service.get_network(network["id"])
    assert missing.value.reason == "network-not-found"


def test_create_network_after_a_concurrent_delete_returns_a_live_network(world, network_db):
    """The name conflict read a network that a concurrent delete removed before this
    transaction read it back; the insert runs again instead of failing on ``None``."""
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
        "0013_network_delete_cleanup",
        "0014_network_index_naming_version",
    ]
    service = world.service(network_db)
    name = "recreate-after-delete-net"
    created = service.create_network(name)

    real_connect = network_service_module.connect_database

    @contextmanager
    def delete_before_readback(conninfo):
        with real_connect(conninfo) as conn:
            original_execute = conn.execute

            def execute(sql_text, *parameters, **keywords):
                if sql_text.lstrip().startswith(
                    "SELECT id::text, name, created_at FROM public.network WHERE name"
                ):
                    # The concurrent delete commits between the conflict and the read.
                    with psycopg.connect(network_db.admin_dsn, autocommit=True) as admin:
                        admin.execute("DELETE FROM public.network WHERE name = %s", (name,))
                return original_execute(sql_text, *parameters, **keywords)

            conn.execute = execute
            yield conn

    with pytest.MonkeyPatch.context() as patcher:
        patcher.setattr(network_service_module, "connect_database", delete_before_readback)
        recreated = service.create_network(name)
    assert recreated["id"] != created["id"]
    assert service.get_network(recreated["id"])["name"] == name
    assert [row["id"] for row in service.list_networks()] == [recreated["id"]]
