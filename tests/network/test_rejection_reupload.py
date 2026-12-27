"""Cross-flow regression: a rejected source stays isolated and a re-uploaded file restarts
approval from zero (issue #477).

Real isolated PostgreSQL (a temporary database and least-privilege login per test), real ``files``
storage in a temporary directory, a local HTTP stand-in for LightRAG's public API and one for the
model endpoint. Synthetic text only; no real LightRAG, model, Docker service or production data.
"""

from __future__ import annotations

import json
import secrets
import shlex
from datetime import date
from urllib.parse import quote
from uuid import uuid4

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo
from test_admission import SearchQmd, cited_article, qmd_hit, search_for
from test_query import CREDENTIAL_ENV, MODEL_KEY, FakeModelServer
from test_rebuild import (
    COLLECTION,
    OCTET,
    TEST_KEY,
    FakeLightRAG,
    created_library,
    uploaded,
)

from lore_library import network_migrate
from lore_library.app import create_app
from lore_library.config import FILES
from lore_library.knowledge.llm import HttpModel
from lore_library.network.lightrag import LightRAGClient
from lore_library.network.page_runtime import NetworkRuntime
from lore_library.network.query import NetworkQueryService
from lore_library.network.rebuild import NetworkIndexService, file_source
from lore_library.network.service import NetworkError

# -- temporary PostgreSQL (same shape as the sibling network modules) ----------------------


class TemporaryDatabase:
    def __init__(self, admin, admin_dsn, runtime_dsn, name, role):
        self.admin = admin
        self.admin_dsn = admin_dsn
        self.runtime_dsn = runtime_dsn
        self.name = name
        self.role = role

    def migrate(self):
        return network_migrate.apply(self.admin_dsn)


@pytest.fixture
def network_db(admin, admin_url):
    port = int(conninfo_to_dict(admin_url).get("port", 5432))
    name = f"lore_reject_{uuid4().hex}"
    role = f"reject_{uuid4().hex}"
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


@pytest.fixture
def fake_lightrag():
    fake = FakeLightRAG().start()
    try:
        yield fake
    finally:
        fake.close()


TODAY = date(2026, 12, 25)
MIGRATIONS = [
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
KEEPER_NOTES = "# 保留记录\n\nkeeper9 的合成口径是 3 箱。\n"
OLD_NOTES = "# 旧记录\n\noldtoken5 的合成口径是 7 桶。\n"
RENEWED_NOTES = "# 旧记录\n\nnewtoken8 的合成口径是 8 桶。\n"
REJECTION_REASON = "旧口径已废弃，数字过期"
FILENAME = "notes.md"


@pytest.fixture
def model_server():
    server = FakeModelServer()
    try:
        yield server
    finally:
        server.close()


@pytest.fixture
def model(model_server, tmp_path):
    marker = tmp_path / "credential-command-ran"
    command = f"/bin/sh -c 'printf %s {MODEL_KEY}; touch {shlex.quote(str(marker))}'"
    http_model = HttpModel.from_env(
        {
            "LORE_LIBRARY_MODEL": "test/model-x",
            "LORE_LIBRARY_LLM_BASE_URL": model_server.base_url + "/v1",
            CREDENTIAL_ENV: command,
            "LORE_LIBRARY_MODEL_TIMEOUT_S": "10",
        }
    )
    return http_model, marker


@pytest.fixture
def world(tmp_path, request):
    """One started files service with a fake QMD, two knowledge networks over one shared
    library, and the index and query services over the isolated runtime database."""
    database = request.getfixturevalue("network_db")
    light = request.getfixturevalue("fake_lightrag")
    assert database.migrate() == MIGRATIONS
    root, runtime = tmp_path / "libraries", tmp_path / "runtime"
    root.mkdir()
    fake_qmd = SearchQmd()
    with TestClient(
        create_app(storage=FILES, library_root=root, runtime_dir=runtime, qmd=fake_qmd),
        base_url="http://127.0.0.1",
    ) as files:
        remote = LightRAGClient(light.url, api_key=TEST_KEY, poll_interval=0.01, timeout=10)
        index = NetworkIndexService(database.runtime_dsn, files.app.state.libraries, remote)
        service = index.network
        files.app.state.network = NetworkRuntime(service, index)
        a, b = (service.create_network(name)["id"] for name in ("east", "west"))
        lib = created_library(files, "shared", "共享库")["id"]
        for member in (a, b):
            assert service.select_library(member, lib)["first"] is True
        yield {
            "files": files,
            "service": service,
            "index": index,
            "networks": {"a": a, "b": b},
            "library": lib,
            "qmd": fake_qmd,
            "root": root,
        }


def wiki_id_of(world):
    return str(world["files"].app.state.libraries.get(world["library"]).config().get("wiki_id"))


def reupload(files, library_id, filename, data):
    """The plain upload call without the 201 assertion: a repeat of held bytes answers 200."""
    return files.post(
        f"{COLLECTION}/{library_id}/sources",
        params={"filename": filename},
        content=data,
        headers=OCTET,
    )


def chunk_of(fake, file_source_name, reference_id="1"):
    doc = next(doc for doc in fake.docs.values() if doc["file_source"] == file_source_name)
    content = doc["text"][:-1] if doc["text"].endswith("\n") else doc["text"]
    return {
        "chunk_id": f"{doc['id']}-chunk-000",
        "content": content,
        "file_path": doc["file_source"],
        "reference_id": reference_id,
    }


def test_rejected_old_stays_isolated_and_reupload_restarts_approval_from_zero(
    world, model_server, model, request
):
    database = request.getfixturevalue("network_db")
    fake_lightrag = request.getfixturevalue("fake_lightrag")
    files, service, index = world["files"], world["service"], world["index"]
    a, b = world["networks"]["a"], world["networks"]["b"]
    lib = world["library"]
    http_model, credential_marker = model

    # -- identities: one approved keeper, one candidate that network west will reject ---------
    keeper = uploaded(files, lib, "keeper.md", KEEPER_NOTES.encode())
    key = (lib, keeper["id"], keeper["version"])
    snapshot = service.approve(a, *key)
    assert service.approve_with_result(b, *key)["effective"] is True
    keeper_doc_a = index.index_source(a, *key[:2], snapshot)
    snapshot_b = service.approve(b, *key)
    keeper_doc_b = index.index_source(b, *key[:2], snapshot_b)
    assert keeper_doc_a["status"] == keeper_doc_b["status"] == "processed"
    assert len(fake_lightrag.inserted) == 2 and fake_lightrag.deleted == []
    assert "keeper9" in fake_lightrag.inserted[0]["text"]

    old = uploaded(files, lib, FILENAME, OLD_NOTES.encode())
    old_key = (lib, old["id"], old["version"])
    assert service.approve_with_result(a, *old_key)["effective"] is False
    assert service.locate(a, lib, source_id=old["id"])["status"] == "approved"
    assert service.locate(b, lib, source_id=old["id"])["status"] == "pending"

    saved = service.reject(b, *old_key[:2], old["version"], REJECTION_REASON)
    assert saved["library_id"] == lib and saved["source_id"] == old["id"]
    assert saved["version"] == old["version"] and saved["network_id"] == b
    assert saved["reason"] == REJECTION_REASON
    # One rejection ends the decision of every network, including east's earlier approval.
    assert service.locate(a, lib, source_id=old["id"])["status"] == "rejected"
    assert service.locate(b, lib, source_id=old["id"])["status"] == "rejected"
    assert service.list_pending(a) == [] and service.list_pending(b) == []
    assert service.source_approval(lib, old["id"], old["version"]) == {
        "effective": False,
        "network_ids": [],
    }
    with pytest.raises(NetworkError, match="source-rejected"):
        service.approve(a, *old_key[:2], old["version"])

    # -- the management page still previews the original and shows the saved reason -----------
    listed = files.get(f"/page/libraries/{lib}/sources")
    assert listed.status_code == 200
    assert "已拒绝" in listed.text and REJECTION_REASON in listed.text and "west" in listed.text
    view = files.get(f"/page/libraries/{lib}/view", params={"path": old["path"]})
    assert view.status_code == 200
    assert "oldtoken5 的合成口径是 7 桶。" in view.text

    # -- the personal library search serves neither the rejected original nor a wiki article
    #    that cites it; the approved keeper stays reachable ------------------------------------
    wiki_id = wiki_id_of(world)
    library_object = files.app.state.libraries.get(lib)
    article = cited_article(
        [old["path"], keeper["path"]], ["oldtoken5 的合成口径是 7 桶。", "keeper9 的合成口径是 3 箱。"]
    )
    library_object.apply({"wiki/references/mixed.md": article.encode()}, "compile", "fixture: mixed article")
    wiki_name, raw_name = f"lib-{wiki_id}", f"raw-{wiki_id}"
    world["qmd"].results[(wiki_name, "混编")] = [
        qmd_hit(wiki_name, "references/mixed.md", line=8, start=8, count=2, body="引用k1。oldtoken5 摘录。")
    ]
    world["qmd"].results[(raw_name, "口径")] = [
        qmd_hit(raw_name, old["path"].removeprefix("raw/"), body="oldtoken5 的合成口径是 7 桶。"),
        qmd_hit(raw_name, keeper["path"].removeprefix("raw/"), body="keeper9 的合成口径是 3 箱。", score=1),
    ]
    wiki = search_for(files, lib, "混编")
    assert wiki["fallback"] is True and wiki["hits"] == []
    assert "oldtoken5" not in json.dumps(wiki)
    raw = search_for(files, lib, "口径")
    assert [hit["document"]["filename"] for hit in raw["hits"]] == [keeper["path"]]
    assert "oldtoken5" not in json.dumps(raw)

    # -- refresh and a manual rebuild do not bypass the rejection -----------------------------
    assert service.refresh(a) == [] and service.refresh(b) == []
    report = index.rebuild(a)
    assert report["status"] == "succeeded", report
    fed = "\n".join(entry["text"] for entry in fake_lightrag.inserted)
    assert "oldtoken5" not in fed and "keeper9" in fed
    keeper_file_source = next(
        document["file_source"]
        for document in index.status(a)["documents"]
        if document["kind"] == "raw" and document["source_id"] == keeper["id"]
    )
    assert service.source_approval(lib, old["id"], old["version"])["effective"] is False
    assert service.source_rejection(lib, old["id"])["reason"] == REJECTION_REASON

    # -- the network query and answer layers refuse material of the rejected source -----------
    query = NetworkQueryService(
        database.runtime_dsn, files.app.state.libraries, index.lightrag, model=http_model
    )
    ghost_source = file_source(a, f"raw:{lib}:{old['id']}", 1)
    fake_lightrag.script_query(
        {
            "chunks": [
                {
                    "chunk_id": "ghost-chunk-000",
                    "content": "oldtoken5 的合成口径是 7 桶。",
                    "file_path": ghost_source,
                    "reference_id": "1",
                }
            ],
            "references": [{"reference_id": "1", "file_path": ghost_source}],
            "entities": [],
            "relationships": [],
        }
    )
    materials = query.materials(a, "口径")
    assert materials["evidence"] == [] and materials["rejected"]
    assert all("oldtoken5" not in json.dumps(item, default=str) for item in materials["evidence"])

    # -- the graph page keeps the verified keeper entity and drops the unverifiable ghost -----
    fake_lightrag.graph_nodes = [
        {
            "id": "保留实体",
            "labels": [],
            "properties": {"entity_name": "保留实体", "file_path": keeper_file_source},
        },
        {
            "id": "旧件幽灵",
            "labels": [],
            "properties": {"entity_name": "旧件幽灵", "file_path": ghost_source},
        },
    ]
    graph_page = files.get(f"/page/networks/{a}/graph")
    assert graph_page.status_code == 200
    assert "保留实体" in graph_page.text and "旧件幽灵" not in graph_page.text
    fake_lightrag.graph_nodes = []

    # -- renaming the same bytes is the same identity: the rejection is not reset -------------
    renamed = reupload(files, lib, "renamed-notes.md", OLD_NOTES.encode())
    assert renamed.status_code == 200, renamed.text
    assert renamed.json()["id"] == old["id"] and renamed.json()["version"] == old["version"]
    assert service.source_rejection(lib, old["id"])["reason"] == REJECTION_REASON
    assert service.list_pending(a) == [] and service.list_pending(b) == []
    assert service.locate(a, lib, source_id=old["id"])["status"] == "rejected"
    listed = files.get(f"/page/libraries/{lib}/sources")
    assert "已拒绝" in listed.text
    assert renamed.json()["path"] == old["path"]

    # -- the same name with different bytes is a new identity pending in both networks --------
    renewed = uploaded(files, lib, FILENAME, RENEWED_NOTES.encode())
    renewed_key = (lib, renewed["id"], renewed["version"])
    assert renewed["id"] != old["id"] and renewed["version"] != old["version"]
    assert renewed["path"] != old["path"]
    assert service.source_rejection(lib, renewed["id"]) is None
    assert [entry["source_id"] for entry in service.list_pending(a)] == [renewed["id"]]
    assert [entry["source_id"] for entry in service.list_pending(b)] == [renewed["id"]]
    assert service.locate(a, lib, source_id=renewed["id"])["status"] == "pending"
    assert service.locate(b, lib, source_id=renewed["id"])["status"] == "pending"
    # The new identity inherits neither the old approval nor the old rejection.
    assert service.source_approval(lib, renewed["id"], renewed["version"]) == {
        "effective": False,
        "network_ids": [],
    }
    page = files.get(f"/page/networks/{a}")
    assert page.status_code == 200
    assert renewed["path"] in page.text and "待审 1 篇" in page.text

    # A first vote alone does not release the new file.
    assert service.approve_with_result(a, *renewed_key)["effective"] is False
    assert service.source_approval(lib, renewed["id"], renewed["version"])["effective"] is False
    final = service.approve_with_result(b, *renewed_key)
    assert final["effective"] is True and sorted(final["activated_network_ids"]) == sorted([a, b])
    assert service.source_approval(lib, renewed["id"], renewed["version"]) == {
        "effective": True,
        "network_ids": sorted([a, b]),
    }

    # -- per-network incremental publication of the new file, without a full rebuild ----------
    snapshot_a = service.approve(a, *renewed_key)
    renewed_doc_a = index.index_source(a, *renewed_key[:2], snapshot_a)
    snapshot_b = service.approve(b, *renewed_key)
    renewed_doc_b = index.index_source(b, *renewed_key[:2], snapshot_b)
    assert renewed_doc_a["status"] == renewed_doc_b["status"] == "processed"
    assert renewed_doc_a["file_source"] != renewed_doc_b["file_source"]
    # East was rebuilt once during the rejection stage, so its next generation is 2; west's is 1.
    assert renewed_doc_a["file_source"].endswith("-g2") and renewed_doc_b["file_source"].endswith("-g1")
    assert renewed_doc_a["file_source"] != ghost_source and renewed_doc_a["file_source"] != keeper_file_source
    inserted_texts = "\n".join(entry["text"] for entry in fake_lightrag.inserted)
    assert "newtoken8" in inserted_texts and "oldtoken5" not in inserted_texts
    east_file_source = renewed_doc_a["file_source"]
    fake_lightrag.script_query(
        {
            "chunks": [chunk_of(fake_lightrag, east_file_source)],
            "references": [{"reference_id": "1", "file_path": east_file_source}],
            "entities": [],
            "relationships": [],
        }
    )
    published = index.query(a, "newtoken8")["documents"]
    assert [document["source_id"] for document in published] == [renewed["id"]]

    # -- only the new marker is citable; the old content and reason stay checkable ------------
    west_file_source = renewed_doc_b["file_source"]
    fake_lightrag.script_query(
        {
            "chunks": [chunk_of(fake_lightrag, west_file_source)],
            "references": [{"reference_id": "1", "file_path": west_file_source}],
            "entities": [],
            "relationships": [],
        }
    )
    model_server.say_answer("answered", "新口径是 8 桶。[E1]")
    result = query.ask(b, "newtoken8 的合成口径是多少？", today=TODAY)
    assert result["grounding_status"] == "grounded", result
    assert result["run_ok"] is True and result["model_calls"] == 1
    assert credential_marker.exists()
    assert model_server.received[-1]["headers"]["authorization"] == f"Bearer {MODEL_KEY}"
    assert len(result["references"]) == 1
    reference = result["references"][0]
    assert reference["library_id"] == lib and reference["source_id"] == renewed["id"]
    assert reference["version"] == renewed["version"] and reference["path"] == renewed["path"]
    assert "newtoken8" in reference["text"] and "oldtoken5" not in result["answer"]
    prompt = model_server.received[-1]["body"]["messages"][1]["content"]
    assert "newtoken8 的合成口径是 8 桶。" in prompt and "oldtoken5" not in prompt

    original = files.app.state.libraries.get(lib).source(old["id"])
    assert original == OLD_NOTES.encode()
    rejection = service.source_rejection(lib, old["id"])
    assert rejection["reason"] == REJECTION_REASON and rejection["network_id"] == b
    assert service.locate(a, lib, source_id=old["id"])["status"] == "rejected"
    listed = files.get(f"/page/libraries/{lib}/sources")
    assert "已拒绝" in listed.text and REJECTION_REASON in listed.text

    # The other effective material is still queryable everywhere.
    for network_id, file_source_name in ((a, keeper_file_source), (b, keeper_doc_b["file_source"])):
        fake_lightrag.script_query(
            {
                "chunks": [chunk_of(fake_lightrag, file_source_name)],
                "references": [{"reference_id": "1", "file_path": file_source_name}],
                "entities": [],
                "relationships": [],
            }
        )
        assert [document["source_id"] for document in index.query(network_id, "keeper9")["documents"]] == [
            keeper["id"]
        ]
    fake_lightrag.script_query(
        {
            "chunks": [chunk_of(fake_lightrag, keeper_doc_b["file_source"])],
            "references": [{"reference_id": "1", "file_path": keeper_doc_b["file_source"]}],
            "entities": [],
            "relationships": [],
        }
    )
    keeper_materials = query.materials(b, "keeper9")
    assert [d.excerpt["source_id"] for _, d in keeper_materials["evidence"]] == [keeper["id"]]
    raw = search_for(files, lib, "口径")
    assert [hit["document"]["filename"] for hit in raw["hits"]] == [keeper["path"]]

    # Recorded call counts of this regression run: two networks of the keeper, the manual
    # rebuild of the east network, and one network publication of the renewed file each.
    assert len(fake_lightrag.inserted) == 5 and len(fake_lightrag.deleted) == 1
    assert len(model_server.received) == 1
