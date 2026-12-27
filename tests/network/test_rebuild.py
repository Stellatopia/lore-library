"""Manual build and rebuild of the knowledge network LightRAG index (issue #150).

Real isolated PostgreSQL (a temporary database and least-privilege login per test, over the test
migration authority) and real ``files`` storage in a temporary directory, with a local HTTP
stand-in for the LightRAG public API (``/documents/text``, ``/documents/track_status/{track_id}``,
``/documents/delete_document``, ``/query/data`` and ``/graphs``). No real LightRAG, model, vector or Docker
service is called; the stand-in mirrors the response shapes read from LightRAG v1.5.8.
"""

from __future__ import annotations

import hashlib
import json
import re
import secrets
import socket
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import date
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, unquote, urlsplit
from uuid import uuid4

import psycopg
import pytest
from fastapi.testclient import TestClient
from network import sample_data
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo

from lore_library import files_api, frontmatter, network_migrate
from lore_library.app import create_app
from lore_library.config import FILES
from lore_library.files_relations import relations_bytes
from lore_library.network.lightrag import LightRAGClient, LightRAGError
from lore_library.network.page_runtime import NetworkRuntime
from lore_library.network.query import NetworkQueryService
from lore_library.network.rebuild import NetworkIndexService, index_header, strip_index_header
from lore_library.network.service import NetworkError, NetworkService

COLLECTION = "/v1/libraries"
OCTET = {"Content-Type": "application/octet-stream"}
SAMPLE_DATE = date(2026, 12, 24)
WIKI_PATH = "wiki/topics/shared-topic.md"
WIKI_TITLE = "同名条目的合成汇编"
PENDING_PATH = "wiki/topics/pending-topic.md"
MIXED_PATH = "wiki/topics/mixed-topic.md"
UNSELECTED_PATH = "wiki/topics/unselected-topic.md"
PENDING_NOTES = "# 待审记录\n\nzephyr42 的合成盘点结果是 5 箱。\n"
UNSELECTED_NOTES = "# 未选记录\n\nunselected77 的合成盘点结果是 3 箱。\n"
TEST_KEY = "test-lightrag-key"
FILE_SOURCE = re.compile(r"^stellatopia-item-[0-9a-f]{24}-g[0-9]+$")


# -- temporary PostgreSQL ---------------------------------------------------------------


class TemporaryDatabase:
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


# -- local LightRAG HTTP stand-in --------------------------------------------------------


class FakeLightRAG:
    """In-memory stand-in for LightRAG v1.5.8's public document and query API."""

    def __init__(self, api_key=TEST_KEY):
        self.api_key = api_key
        self.lock = threading.RLock()
        self.docs = {}
        self.tracks = {}
        self.inserted = []
        self.deleted = []
        self.rejections = []
        self.seen_keys = set()
        self.cross_document_entity = True
        self.rogue_cross_entity = None
        self.fail_insert = set()
        self.fail_insert_if_text_contains = None
        self.fail_processing_if_text_contains = None
        self.fail_delete = False
        self.busy_delete_responses = 0
        self.process_after = 1
        self.delay = 0.0
        self.fail_next_insert = False
        self.block_track = None
        self.track_entered = threading.Event()
        self.release_track = threading.Event()
        self.graph_nodes = []
        self.graph_edges = []
        self.graph_truncated = False
        self.fail_graph = False
        self.graph_requests = []
        self.scripted_queries = []
        self.on_query = None
        self._track_counter = 0
        self._server = None
        self._thread = None

    @property
    def url(self):
        return f"http://127.0.0.1:{self._server.server_address[1]}"

    def start(self):
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                return

            def do_GET(self):
                self._dispatch("GET")

            def do_POST(self):
                self._dispatch("POST")

            def do_DELETE(self):
                self._dispatch("DELETE")

            def _dispatch(self, method):
                try:
                    fake.handle(self, method)
                except (BrokenPipeError, ConnectionResetError):
                    return

        class Server(ThreadingHTTPServer):
            daemon_threads = True
            allow_reuse_address = True

        self._server = Server(("127.0.0.1", 0), Handler)
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()
        return self

    def close(self):
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
            self._server = None
        if self._thread is not None:
            self._thread.join(timeout=5)
            self._thread = None

    def add_rogue(self, file_source, text):
        with self.lock:
            doc_id = "doc-" + hashlib.md5(file_source.encode()).hexdigest()
            self.docs[doc_id] = {
                "id": doc_id,
                "file_source": file_source,
                "text": text,
                "track_id": None,
                "polls": 0,
            }
            return doc_id

    def remove_doc(self, doc_id):
        with self.lock:
            self.docs.pop(doc_id, None)

    def _send(self, request, status, payload):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        request.send_response(status)
        request.send_header("Content-Type", "application/json")
        request.send_header("Content-Length", str(len(body)))
        request.end_headers()
        request.wfile.write(body)

    def _body(self, request):
        length = int(request.headers.get("Content-Length", "0"))
        return json.loads(request.rfile.read(length).decode("utf-8")) if length else {}

    def handle(self, request, method):
        if self.block_track and request.path.startswith("/documents/track_status/"):
            if request.path.endswith("/" + self.block_track):
                self.track_entered.set()
                if not self.release_track.wait(12):
                    self._send(request, 503, {"detail": "test barrier timed out"})
                    return
        if self.delay:
            time.sleep(self.delay)
        with self.lock:
            key = request.headers.get("X-API-Key")
            self.seen_keys.add(key)
            if self.api_key is not None and key != self.api_key:
                self._send(request, 401, {"detail": "invalid API key"})
                return
            path = request.path.split("?", 1)[0]
            if method == "POST" and path == "/documents/text":
                self._insert(request)
            elif method == "POST" and path == "/documents/paginated":
                params = self._body(request)
                page, size = params["page"], params["page_size"]
                docs = list(self.docs.values())
                self._send(
                    request,
                    200,
                    {
                        "documents": [
                            {
                                "id": d["id"],
                                "file_path": d["file_source"],
                                "track_id": d["track_id"],
                                "content_summary": d["text"][:100],
                            }
                            for d in docs[(page - 1) * size : page * size]
                        ],
                        "pagination": {"page": page, "has_next": len(docs) > page * size},
                    },
                )
            elif method == "GET" and path.startswith("/documents/track_status/"):
                self._track(request, unquote(path.rsplit("/", 1)[-1]))
            elif method == "GET" and path == "/graphs":
                self._graph(request)
            elif method == "DELETE" and path == "/documents/delete_document":
                self._delete(request)
            elif method == "POST" and path == "/query/data":
                self._query(request)
            else:
                self._send(request, 404, {"detail": "not found"})

    def _insert(self, request):
        payload = self._body(request)
        text = payload.get("text")
        raw_source = payload.get("file_source")
        if not isinstance(text, str) or not text.strip() or not isinstance(raw_source, str) or not raw_source:
            self._send(request, 400, {"detail": "text and file_source are required"})
            return
        # LightRAG v1.5.8 keeps only the bare basename of file_source.
        file_source = raw_source.rsplit("/", 1)[-1]
        if (
            file_source in self.fail_insert
            or self.fail_next_insert
            or (self.fail_insert_if_text_contains is not None and self.fail_insert_if_text_contains in text)
        ):
            self.fail_next_insert = False
            self._send(request, 500, {"detail": "synthetic insert failure"})
            return
        if any(doc["file_source"] == file_source for doc in self.docs.values()):
            self._send(request, 409, {"detail": "Document storage already contains this file_source"})
            return
        self._track_counter += 1
        track_id = f"insert_{self._track_counter:04d}"
        doc_id = "doc-" + hashlib.md5(file_source.encode()).hexdigest()
        self.docs[doc_id] = {
            "id": doc_id,
            "file_source": file_source,
            "text": text,
            "track_id": track_id,
            "polls": 0,
        }
        self.tracks[track_id] = doc_id
        self.inserted.append(
            {"file_source": file_source, "text": text, "doc_id": doc_id, "track_id": track_id}
        )
        self._send(
            request,
            200,
            {"status": "success", "message": "Text received", "track_id": track_id},
        )

    def _track(self, request, track_id):
        doc_id = self.tracks.get(track_id)
        doc = self.docs.get(doc_id) if doc_id else None
        if doc is None:
            self._send(
                request, 200, {"track_id": track_id, "documents": [], "total_count": 0, "status_summary": {}}
            )
            return
        doc["polls"] += 1
        if not doc.get("duplicate_error") and not doc.get("processed"):
            duplicate = next(
                (
                    other
                    for other in self.docs.values()
                    if other["id"] != doc["id"] and other["text"] == doc["text"] and other.get("processed")
                ),
                None,
            )
            if duplicate is not None:
                doc["duplicate_error"] = (
                    "Identical content already exists under another filename. "
                    f"Original doc_id: {duplicate['id']}, Status: DocStatus.PROCESSED"
                )
                self.rejections.append((doc["file_source"], duplicate["id"]))
        if doc.get("duplicate_error"):
            status = "failed"
            error = doc["duplicate_error"]
        elif self.fail_processing_if_text_contains and self.fail_processing_if_text_contains in doc["text"]:
            status = "failed"
            error = "synthetic processing failure"
        elif doc["polls"] > self.process_after:
            status = "processed"
            doc["processed"] = True
            error = None
        else:
            status = "processing"
            error = None
        document = {
            "id": doc["id"],
            "content_summary": doc["text"][:100],
            "content_length": len(doc["text"]),
            "status": status,
            "track_id": track_id,
            "chunks_count": 1 if status == "processed" else None,
            "error_msg": error,
            "file_path": doc["file_source"],
        }
        self._send(
            request,
            200,
            {
                "track_id": track_id,
                "documents": [document],
                "total_count": 1,
                "status_summary": {status: 1},
            },
        )

    def _graph(self, request):
        parts = urlsplit(request.path)
        self.graph_requests.append({key: values[0] for key, values in parse_qs(parts.query).items()})
        if self.fail_graph:
            self._send(request, 500, {"detail": "synthetic graph failure"})
            return
        self._send(
            request,
            200,
            {
                "nodes": self.graph_nodes,
                "edges": self.graph_edges,
                "is_truncated": self.graph_truncated,
            },
        )

    def _delete(self, request):
        payload = self._body(request)
        doc_ids = payload.get("doc_ids")
        if not isinstance(doc_ids, list) or not doc_ids:
            self._send(request, 422, {"detail": "doc_ids is required"})
            return
        if self.busy_delete_responses > 0:
            self.busy_delete_responses -= 1
            self._send(request, 200, {"status": "busy", "message": "busy", "doc_id": doc_ids[0]})
            return
        if self.fail_delete:
            self._send(request, 500, {"detail": "synthetic delete failure"})
            return
        for doc_id in doc_ids:
            if self.docs.pop(doc_id, None) is not None:
                self.deleted.append(doc_id)
        self._send(
            request,
            200,
            {"status": "deletion_started", "message": "deletion started", "doc_id": doc_ids[0]},
        )

    def script_query(self, data):
        """Answer the next ``POST /query/data`` with ``data`` as the response ``data`` object."""
        self.scripted_queries.append(
            {
                "status": "success",
                "message": "Query processed successfully",
                "data": data,
                "metadata": {"query_mode": "mix"},
            }
        )

    def _query(self, request):
        with self.lock:
            scripted = self.scripted_queries.pop(0) if self.scripted_queries else None
            hook, self.on_query = self.on_query, None
        if hook is not None:
            hook()
        if scripted is not None:
            self._send(request, 200, scripted)
            return
        payload = self._body(request)
        query = payload.get("query", "")
        tokens = re.findall(r"[A-Za-z0-9]{4,}", query)
        matched = [doc for doc in self.docs.values() if any(token in doc["text"] for token in tokens)]
        ordered = sorted(matched, key=lambda one: one["file_source"])
        chunks, references, entities, relationships = [], [], [], []
        for index, doc in enumerate(ordered, 1):
            chunk_id = f"{doc['id']}-chunk-000"
            content = doc["text"][:-1] if doc["text"].endswith("\n") else doc["text"]
            chunks.append(
                {
                    "chunk_id": chunk_id,
                    "content": content,
                    "file_path": doc["file_source"],
                    "reference_id": str(index),
                }
            )
            references.append({"reference_id": str(index), "file_path": doc["file_source"]})
            entities.append(
                {
                    "entity_name": f"entity-{index}",
                    "entity_type": "synthetic",
                    "description": f"entry {doc['file_source']}",
                    "source_id": chunk_id,
                    "file_path": doc["file_source"],
                }
            )
            relationships.append(
                {
                    "src_id": f"entity-{index}",
                    "tgt_id": "synthetic",
                    "description": f"relation {doc['file_source']}",
                    "source_id": chunk_id,
                    "file_path": doc["file_source"],
                }
            )
        if self.cross_document_entity and len(ordered) >= 2:
            sources = [doc["file_source"] for doc in ordered]
            chunk_ids = [f"{doc['id']}-chunk-000" for doc in ordered]
            sep_sources = list(sources)
            if self.rogue_cross_entity:
                sep_sources.append(self.rogue_cross_entity)
            entities.append(
                {
                    "entity_name": "shared-sep",
                    "entity_type": "synthetic",
                    "description": "entity shared through <SEP> paths",
                    "source_id": "<SEP>".join(chunk_ids),
                    "file_path": "<SEP>".join(sep_sources),
                }
            )
            entities.append(
                {
                    "entity_name": "shared-list",
                    "entity_type": "synthetic",
                    "description": "entity shared through a list of paths",
                    "source_id": list(chunk_ids),
                    "file_path": list(sources),
                }
            )
            entities.append(
                {
                    "entity_name": "shared-via-source",
                    "entity_type": "synthetic",
                    "description": "entity mapped through <SEP> source ids",
                    "source_id": "<SEP>".join(chunk_ids),
                }
            )
            relationships.append(
                {
                    "src_id": "shared-sep",
                    "tgt_id": "synthetic",
                    "description": "relation shared through <SEP> paths",
                    "weight": 1.0,
                    "source_id": "<SEP>".join(chunk_ids),
                    "file_path": "<SEP>".join(sep_sources),
                }
            )
        self._send(
            request,
            200,
            {
                "status": "success",
                "message": "Query processed successfully",
                "data": {
                    "chunks": chunks,
                    "references": references,
                    "entities": entities,
                    "relationships": relationships,
                },
                "metadata": {"query_mode": payload.get("mode", "mix")},
            },
        )


@pytest.fixture
def fake_lightrag():
    fake = FakeLightRAG().start()
    try:
        yield fake
    finally:
        fake.close()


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


def article_body(title, text, sources):
    lines = [f"# {title}", "", text, "", "## Sources", ""]
    lines.extend(f"- [记录](../../{source})" for source in sources)
    return "\n".join(lines)


def apply_article(library, path, title, body, sources, citations=(), relations=(), extra_relations=()):
    fields = {
        "title": title,
        "category": "topic",
        "sources": list(sources),
        "summary": "合成样例：知识网索引重建夹具。",
        "tags": ["synthetic-150"],
        "updated": SAMPLE_DATE.isoformat(),
    }
    if relations:
        fields["lore_relations"] = list(relations)
    definitions = "".join(
        f'[^{key}]: "{quote_text}" — [记录](../../{raw_path}#L3)\n' for key, quote_text, raw_path in citations
    )
    text = f"---\n{frontmatter.dump(fields)}\n---\n\n{body}\n{definitions}"
    changes = {path: text.encode("utf-8")}
    rows = relations_bytes(library, changes)
    if rows is not None and extra_relations:
        extra = "\n".join(json.dumps(row, ensure_ascii=False) for row in extra_relations) + "\n"
        rows = rows + extra.encode("utf-8")
    if rows is not None:
        changes["lore/relations.jsonl"] = rows
    library.apply(changes, "compile", f"fixture: {title}")


def add_shared_topic(client, library_id, source, key):
    library = client.app.state.libraries.get(library_id)
    meta = sample_data.LIBRARIES[key]
    first, second = meta["unique_words"]
    raw_path = source["path"]
    quote_line = sample_data.SAMPLE_FILES[key]["shared-notes.md"].splitlines()[2]
    body = article_body(
        WIKI_TITLE,
        f"{first} 与 {second} 只在{meta['title']}的这份汇编里引用。[^k1]",
        [raw_path],
    )
    relation = [
        {
            "subject": first,
            "subject_type": "synthetic-token",
            "verb": "appears-in",
            "object": "shared-notes",
            "object_type": "document",
            "evidence": "k1",
        }
    ]
    apply_article(
        library,
        WIKI_PATH,
        WIKI_TITLE,
        body,
        [raw_path],
        citations=[("k1", quote_line, raw_path)],
        relations=relation,
    )


def unlink_before_479(database, network_id, library_id, source_id):
    """Reproduce the pre-#479 unlink transaction, which removed mappings and membership without a receipt."""
    with psycopg.connect(database.runtime_dsn) as conn:
        assert conn.execute(
            "DELETE FROM network_source WHERE network_id = %s AND library_id = %s RETURNING source_id",
            (network_id, library_id),
        ).fetchall()
        assert conn.execute(
            "DELETE FROM network_library WHERE network_id = %s AND library_id = %s RETURNING library_id",
            (network_id, library_id),
        ).fetchone() == (library_id,)
        assert conn.execute(
            "SELECT snapshot FROM network_source_activation WHERE library_id = %s AND source_id = %s",
            (library_id, source_id),
        ).fetchone() == (None,)


def add_pending_derived_content(client, library_id, shared_source, pending):
    library = client.app.state.libraries.get(library_id)
    shared_quote = sample_data.SAMPLE_FILES["a"]["shared-notes.md"].splitlines()[2]
    pending_quote = PENDING_NOTES.splitlines()[2]
    pending_body = article_body(
        "待审专题",
        "zephyr42 只在这篇待审汇编中引用。[^k1]",
        [pending["path"]],
    )
    apply_article(
        library,
        PENDING_PATH,
        "待审专题",
        pending_body,
        [pending["path"]],
        citations=[("k1", pending_quote, pending["path"])],
        relations=[
            {
                "subject": "zephyr42",
                "subject_type": "synthetic-token",
                "verb": "appears-in",
                "object": "pending-notes",
                "object_type": "document",
                "evidence": "k1",
            }
        ],
    )
    mixed_body = article_body(
        "混合专题",
        "既引用获准记录也引用待审记录。[^k1][^k2]",
        [shared_source["path"], pending["path"]],
    )
    extra = [
        {
            "kind": "concept-relation",
            "article": WIKI_PATH,
            "n": 9,
            "subject": "velunara7",
            "subject_type": "synthetic-token",
            "verb": "appears-in",
            "object": "pending-notes",
            "object_type": "document",
            "evidence": [
                {
                    "key": "k1",
                    "path": pending["path"],
                    "start_line": 3,
                    "end_line": 3,
                    "quote": pending_quote,
                    "source_id": pending["id"],
                    "source_status": "pending",
                }
            ],
        }
    ]
    apply_article(
        library,
        MIXED_PATH,
        "混合专题",
        mixed_body,
        [shared_source["path"], pending["path"]],
        citations=[("k1", shared_quote, shared_source["path"]), ("k2", pending_quote, pending["path"])],
        extra_relations=extra,
    )


def add_unselected_topic(client, library_id, source):
    library = client.app.state.libraries.get(library_id)
    quote_line = UNSELECTED_NOTES.splitlines()[2]
    body = article_body(
        "未选专题",
        "unselected77 只在这篇未选库汇编中引用。[^k1]",
        [source["path"]],
    )
    apply_article(
        library,
        UNSELECTED_PATH,
        "未选专题",
        body,
        [source["path"]],
        citations=[("k1", quote_line, source["path"])],
        relations=[
            {
                "subject": "unselected77",
                "subject_type": "synthetic-token",
                "verb": "appears-in",
                "object": "unselected-notes",
                "object_type": "document",
                "evidence": "k1",
            }
        ],
    )


class World:
    def __init__(self, client, root, runtime):
        self.client = client
        self.root = root
        self.runtime = runtime
        self.libraries = {}
        self.sources = {}
        self.unselected = None


@contextmanager
def prepared_world(tmp_path, monkeypatch):
    monkeypatch.setattr(files_api, "today", lambda: SAMPLE_DATE)
    root = tmp_path / "libraries"
    root.mkdir()
    runtime = tmp_path / "runtime"
    with TestClient(create_app(storage=FILES, library_root=root, runtime_dir=runtime)) as client:
        world = World(client, root, runtime)
        for key in sample_data.LIBRARY_ORDER:
            meta = sample_data.LIBRARIES[key]
            library = created_library(client, meta["name"], meta["title"], meta["description"])
            world.libraries[key] = library
            world.sources[key] = {}
            for filename in sorted(sample_data.SAMPLE_FILES[key]):
                data = sample_data.sample_path(key, filename).read_bytes()
                world.sources[key][filename] = uploaded(client, library["id"], filename, data)
        for key in sample_data.LIBRARY_ORDER:
            add_shared_topic(client, world.libraries[key]["id"], world.sources[key]["shared-notes.md"], key)
        other = created_library(client, "unselected", "未选库", "不进入任何知识网")
        other_source = uploaded(client, other["id"], "shared-notes.md", UNSELECTED_NOTES.encode())
        add_unselected_topic(client, other["id"], other_source)
        world.unselected = {"library": other, "source": other_source}
        yield world


def prepare_network(world, database, fake):
    """Select libraries a and b, then add pending content to a and refresh the mapping."""
    service = NetworkService(database.runtime_dsn, world.client.app.state.libraries)
    network = service.create_network("index-net")
    for key in sample_data.LIBRARY_ORDER:
        selected = service.select_library(network["id"], world.libraries[key]["id"])
        assert selected["first"] is True
    pending = uploaded(world.client, world.libraries["a"]["id"], "pending-notes.md", PENDING_NOTES.encode())
    add_pending_derived_content(
        world.client,
        world.libraries["a"]["id"],
        world.sources["a"]["shared-notes.md"],
        pending,
    )
    added = service.refresh(network["id"])
    assert [entry["source_id"] for entry in added] == [pending["id"]]
    assert all(entry["status"] == "pending" for entry in added)
    marker = world.root.parent / "lightrag-key-marker"
    client = LightRAGClient(
        fake.url,
        key_command=("sh", "-c", f"echo {TEST_KEY}; touch {marker}"),
        timeout=5,
        poll_timeout=10,
        poll_interval=0.01,
    )
    assert marker.exists()
    index = NetworkIndexService(database.runtime_dsn, world.client.app.state.libraries, client)
    return service, network, index, pending, marker


# -- a rejected source never re-enters selection, reselection or the index (issue #475) ----

REFUSED_NOTES = b"# Refused\n\nrefused-token omega9 appears here.\n"


@pytest.mark.parametrize("last_unlink", [False, True], ids=["remaining-member", "last-member"])
def test_rejection_keeps_a_source_out_of_reselection_and_later_networks(
    tmp_path, monkeypatch, network_db, fake_lightrag, last_unlink
):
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
    with prepared_world(tmp_path, monkeypatch) as world:
        service, network, index, pending, _marker = prepare_network(world, network_db, fake_lightrag)
        first = index.rebuild(network["id"])
        assert first["status"] == "succeeded", first
        healthy = len(fake_lightrag.inserted)

        refused = uploaded(world.client, world.libraries["a"]["id"], "refused.md", REFUSED_NOTES)
        added = service.refresh(network["id"])
        assert [entry["source_id"] for entry in added] == [refused["id"]]
        saved = service.reject(
            network["id"], world.libraries["a"]["id"], refused["id"], refused["version"], "重建前拒绝"
        )
        assert saved["network_id"] == network["id"]

        # Rebuilding again neither feeds the refused body nor grows the documents.
        report = index.rebuild(network["id"])
        assert report["status"] == "succeeded", report
        fed = "\n".join(entry["text"] for entry in fake_lightrag.inserted)
        assert "refused-token omega9" not in fed and "velunara7" in fed

        if not last_unlink:
            remaining = service.create_network("remaining-admission-net")["id"]
            service.select_library(remaining, world.libraries["a"]["id"])
            assert [row["source_id"] for row in service.list_pending(remaining)] == [pending["id"]]

        # Removing and re-selecting the library cannot reopen the rejection.
        assert service.remove_library(network["id"], world.libraries["a"]["id"])["removed"]
        assert service.select_library(network["id"], world.libraries["a"]["id"])["first"] is True
        mapping = service.locate(network["id"], world.libraries["a"]["id"], source_id=refused["id"])
        assert mapping["status"] == "rejected"
        assert refused["id"] not in {
            entry["source_id"] for entry in service.list_mappings(network["id"], status="approved")
        }

        # A future network selecting the same library records the source as rejected, too.
        later = service.create_network("later-admission-net")["id"]
        assert service.select_library(later, world.libraries["a"]["id"])["first"] is True
        late = service.locate(later, world.libraries["a"]["id"], source_id=refused["id"])
        assert late["status"] == "rejected"
        assert refused["id"] not in {
            entry["source_id"] for entry in service.list_mappings(later, status="approved")
        }
        if last_unlink:
            assert service.list_pending(later) == []
            assert service.source_approval(world.libraries["a"]["id"], pending["id"], pending["version"]) == {
                "effective": True,
                "network_ids": sorted([later, network["id"]]),
            }
        else:
            # The separate, still-open source joins this network's queue. The rejected one never does.
            assert [item["source_id"] for item in service.list_pending(later)] == [pending["id"]]
            assert not service.approve_with_result(
                later, world.libraries["a"]["id"], pending["id"], pending["version"]
            )["effective"]
        assert service.list_pending(later) == []
        assert service.source_approval(world.libraries["a"]["id"], refused["id"], refused["version"]) == {
            "effective": False,
            "network_ids": [],
        }
        with pytest.raises(NetworkError, match="source-rejected"):
            service.approve_with_result(later, world.libraries["a"]["id"], refused["id"], refused["version"])

        report = index.rebuild(network["id"])
        assert report["status"] == "succeeded", report
        assert report["documents_total"] >= first["documents_total"]
        assert all("refused-token omega9" not in entry["text"] for entry in fake_lightrag.inserted)
        assert len(fake_lightrag.inserted) > healthy  # the effective sources still feed the index


# -- acceptance: build, rebuild, scoping and mapping back ---------------------------------


def test_rebuild_indexes_approved_content_skips_unapproved_and_does_not_duplicate(
    tmp_path, monkeypatch, network_db, fake_lightrag
):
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
    with prepared_world(tmp_path, monkeypatch) as world:
        service, network, index, pending, _marker = prepare_network(world, network_db, fake_lightrag)
        report = index.rebuild(network["id"])
        assert report["status"] == "succeeded", report
        assert report["generation"] == 1
        assert report["documents_total"] == 8
        assert report["documents_succeeded"] == 8
        assert report["documents_failed"] == 0
        assert report["error"] is None

        skipped = report["skipped"]
        skipped_wiki = {entry["path"] for entry in skipped if entry["kind"] == "wiki"}
        assert skipped_wiki == {PENDING_PATH, MIXED_PATH}
        assert all(entry["reason"] == "unapproved_source" for entry in skipped if entry["kind"] == "wiki")
        relation_skips = [entry for entry in skipped if entry["kind"] == "relations"]
        assert any(
            entry["reason"] == "unapproved_source" and entry["dropped_rows"] == 1 for entry in relation_skips
        )
        assert any(entry["reason"] == "article_excluded" for entry in relation_skips)

        assert len(fake_lightrag.inserted) == 8
        assert all(FILE_SOURCE.fullmatch(entry["file_source"]) for entry in fake_lightrag.inserted)
        assert all(entry["file_source"].endswith("-g1") for entry in fake_lightrag.inserted)
        assert len({entry["file_source"] for entry in fake_lightrag.inserted}) == 8
        assert all(
            entry["text"].startswith(index_header(entry["file_source"])) for entry in fake_lightrag.inserted
        )
        assert fake_lightrag.rejections == []
        fed = "\n".join(entry["text"] for entry in fake_lightrag.inserted)
        assert "zephyr42" not in fed and "unselected77" not in fed
        assert pending["path"] not in fed
        assert "velunara7" in fed and "brimselk4" in fed
        assert fake_lightrag.seen_keys == {TEST_KEY}

        status = index.status(network["id"])
        assert status["state"] == "ready"
        assert status["generation"] == 1
        assert len(status["documents"]) == 8
        assert all(document["status"] == "processed" for document in status["documents"])
        assert all(document["deleted_at"] is None for document in status["documents"])
        assert TEST_KEY not in json.dumps(status)

        # The byte-identical glossary of both libraries is accepted because its header differs.
        glossary_docs = [
            document
            for document in status["documents"]
            if document["kind"] == "raw" and document["path"].endswith("common-glossary.md")
        ]
        assert len(glossary_docs) == 2
        assert len({document["content_sha256"] for document in glossary_docs}) == 1
        glossary_fed = {
            document["file_source"]: next(
                entry["text"]
                for entry in fake_lightrag.inserted
                if entry["file_source"] == document["file_source"]
            )
            for document in glossary_docs
        }
        assert len(set(glossary_fed.values())) == 2
        assert {strip_index_header(text, name) for name, text in glossary_fed.items()} == {
            sample_data.GLOSSARY
        }

        # Query returns only this network's approved content, mapped back to its source.
        result = index.query(network["id"], "velunara7 的合成盘点结果是什么？")
        assert result["status"] == "mapped"
        assert result["generation"] == 1
        chunks = [item for item in result["items"] if item["section"] == "chunks"]
        assert len(chunks) == 3
        assert all(len(chunk["file_paths"]) == 1 for chunk in chunks)
        assert len({chunk["file_paths"][0] for chunk in chunks}) == 3
        assert all(chunk["file_paths"][0].endswith("-g1") for chunk in chunks)
        assert {item["documents"][0]["kind"] for item in chunks} == {"raw", "wiki", "relations"}
        assert all(
            document["library_id"] == world.libraries["a"]["id"]
            for item in result["items"]
            for document in item["documents"]
        )
        returned = "\n".join(item["text"] for item in result["items"])
        assert "brimselk4" not in returned and "orvath9" not in returned
        assert "zephyr42" not in returned and "unselected77" not in returned

        # A cross-document entity or relationship maps to every named source in this build.
        chunk_sources = {chunk["file_paths"][0] for chunk in chunks}
        multi = [item for item in result["items"] if len(item["file_paths"]) >= 2]
        assert len(multi) >= 4
        for item in multi:
            assert set(item["file_paths"]) == chunk_sources
            assert {document["file_source"] for document in item["documents"]} == chunk_sources
        descriptions = {item["text"] for item in multi}
        assert "entity shared through <SEP> paths" in descriptions
        assert "entity shared through a list of paths" in descriptions
        assert "entity mapped through <SEP> source ids" in descriptions
        assert "relation shared through <SEP> paths" in descriptions

        notes_a = world.sources["a"]["shared-notes.md"]
        raw_chunk = next(chunk for chunk in chunks if chunk["documents"][0]["kind"] == "raw")
        raw_source_name = raw_chunk["file_paths"][0]
        assert raw_chunk["documents"][0]["source_id"] == notes_a["id"]
        assert raw_chunk["documents"][0]["path"] == notes_a["path"]
        original = world.client.get(
            f"{COLLECTION}/{world.libraries['a']['id']}/sources/{notes_a['id']}/content"
        )
        assert original.status_code == 200
        source_text = original.content.decode("utf-8")
        # Readback drops the synthetic header and allows LightRAG dropping the final newline.
        assert raw_chunk["text"].startswith(index_header(raw_source_name))
        stripped = strip_index_header(raw_chunk["text"], raw_source_name)
        assert stripped != raw_chunk["text"]
        assert stripped.rstrip("\n") == source_text.rstrip("\n")
        wiki_chunk = next(chunk for chunk in chunks if chunk["documents"][0]["kind"] == "wiki")
        wiki_source_name = wiki_chunk["file_paths"][0]
        assert wiki_chunk["documents"][0]["path"] == WIKI_PATH
        article = world.client.get(f"{COLLECTION}/{world.libraries['a']['id']}/wiki/shared-topic.md").json()
        stripped_wiki = strip_index_header(wiki_chunk["text"], wiki_source_name)
        assert stripped_wiki != wiki_chunk["text"]
        assert stripped_wiki.rstrip("\n") in article["text"].rstrip("\n")

        relations_doc = next(
            document
            for document in status["documents"]
            if document["kind"] == "relations" and document["library_id"] == world.libraries["a"]["id"]
        )
        relations_fed = strip_index_header(
            next(
                entry["text"]
                for entry in fake_lightrag.inserted
                if entry["file_source"] == relations_doc["file_source"]
            ),
            relations_doc["file_source"],
        )
        approved_mapping = service.locate(network["id"], world.libraries["a"]["id"], source_id=notes_a["id"])
        assert approved_mapping["status"] == "approved"
        assert notes_a["path"] in relations_fed and notes_a["id"] in relations_fed
        assert pending["path"] not in relations_fed and pending["id"] not in relations_fed

        # Queries for pending or unselected words return nothing.
        assert index.query(network["id"], "zephyr42")["status"] == "empty"
        assert index.query(network["id"], "unselected77")["status"] == "empty"

        # A second rebuild replaces the first generation: every old document is deleted and no
        # duplicate remains in LightRAG or in query results. Generation-bound headers keep the
        # unchanged content distinct for LightRAG's by-content deduplication.
        first_docs = {entry["doc_id"] for entry in fake_lightrag.inserted}
        first_sources = {entry["file_source"] for entry in fake_lightrag.inserted}
        second = index.rebuild(network["id"])
        assert second["status"] == "succeeded", second
        assert second["generation"] == 2
        assert second["documents_total"] == 8 and second["documents_succeeded"] == 8
        assert len(fake_lightrag.inserted) == 16
        assert fake_lightrag.rejections == []
        new_inserted = fake_lightrag.inserted[8:]
        assert all(entry["file_source"].endswith("-g2") for entry in new_inserted)
        for first, again in zip(fake_lightrag.inserted[:8], new_inserted, strict=True):
            assert first["file_source"] != again["file_source"]
            assert strip_index_header(first["text"], first["file_source"]) == strip_index_header(
                again["text"], again["file_source"]
            )
        assert set(fake_lightrag.deleted) == first_docs
        assert len(fake_lightrag.docs) == 8
        assert set(fake_lightrag.docs) == {entry["doc_id"] for entry in new_inserted}
        assert not (first_sources & {entry["file_source"] for entry in new_inserted})

        result2 = index.query(network["id"], "velunara7 的合成盘点结果是什么？")
        assert result2["status"] == "mapped"
        assert result2["generation"] == 2
        chunks2 = [item for item in result2["items"] if item["section"] == "chunks"]
        assert len(chunks2) == 3
        assert len({chunk["file_paths"][0] for chunk in chunks2}) == 3
        assert all(chunk["file_paths"][0].endswith("-g2") for chunk in chunks2)
        assert all(document["generation"] == 2 for item in result2["items"] for document in item["documents"])
        assert len([item for item in result2["items"] if len(item["file_paths"]) >= 2]) >= 4

        # A document outside the current build is never exposed, whether it appears as a chunk or
        # inside a cross-document entity's <SEP> path list.
        rogue = fake_lightrag.add_rogue("rogue-document.md", "velunara7 rogue")
        with pytest.raises(NetworkError) as untrusted:
            index.query(network["id"], "velunara7")
        assert untrusted.value.reason == "index-untrusted"
        fake_lightrag.remove_doc(rogue)
        assert index.query(network["id"], "velunara7")["status"] == "mapped"
        fake_lightrag.rogue_cross_entity = "stellatopia-item-unknown-g2"
        with pytest.raises(NetworkError) as crossed_unknown:
            index.query(network["id"], "velunara7")
        assert crossed_unknown.value.reason == "index-untrusted"
        fake_lightrag.rogue_cross_entity = None
        assert index.query(network["id"], "velunara7")["status"] == "mapped"


@pytest.mark.parametrize("approved_here", [True, False], ids=["locally-approved", "awaiting-local-vote"])
def test_locally_approved_source_stays_out_until_every_network_approves(
    tmp_path, monkeypatch, network_db, fake_lightrag, approved_here
):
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
    with prepared_world(tmp_path, monkeypatch) as world:
        service = NetworkService(network_db.runtime_dsn, world.client.app.state.libraries)
        library_a = world.libraries["a"]["id"]
        first = service.create_network("approval-net-a")
        second = service.create_network("approval-net-b")
        for network in (first, second):
            assert service.select_library(network["id"], library_a)["first"] is True
        pending = uploaded(world.client, library_a, "pending-notes.md", PENDING_NOTES.encode())
        add_pending_derived_content(world.client, library_a, world.sources["a"]["shared-notes.md"], pending)
        for network in (first, second):
            added = service.refresh(network["id"])
            assert [entry["source_id"] for entry in added] == [pending["id"]]
            assert all(entry["status"] == "pending" for entry in added)

        mapping = service.locate(first["id"], library_a, source_id=pending["id"])
        assert service.approve(first["id"], library_a, pending["id"], mapping["version"])["status"] == (
            "approved"
        )
        assert service.source_approval(library_a, pending["id"], mapping["version"]) == {
            "effective": False,
            "network_ids": [],
        }
        client = LightRAGClient(
            fake_lightrag.url,
            key_command=("sh", "-c", f"echo {TEST_KEY}"),
            timeout=5,
            poll_timeout=10,
            poll_interval=0.01,
        )
        index = NetworkIndexService(network_db.runtime_dsn, world.client.app.state.libraries, client)
        # The fake searches every document it holds. Give each target its own two-network scenario.
        network = first if approved_here else second
        report = index.rebuild(network["id"])
        assert report["status"] == "succeeded", report
        assert report["generation"] == 1
        assert report["documents_total"] == 4 and report["documents_succeeded"] == 4
        assert {entry["path"] for entry in report["skipped"] if entry["kind"] == "wiki"} == {
            PENDING_PATH,
            MIXED_PATH,
        }
        if approved_here:
            assert any(
                entry["kind"] == "raw"
                and entry["source_id"] == pending["id"]
                and entry["reason"] == "source-not-effective"
                for entry in report["skipped"]
            )
        status = index.status(network["id"])
        assert all(document["path"] != pending["path"] for document in status["documents"])
        assert index.query(network["id"], "velunara7 的合成盘点结果是什么？")["status"] == "mapped"
        assert index.query(network["id"], "zephyr42")["status"] == "empty"
        fed = "\n".join(entry["text"] for entry in fake_lightrag.inserted)
        assert "zephyr42" not in fed and pending["path"] not in fed and pending["id"] not in fed
        assert "velunara7" in fed

        # Once every network approves the same version, the ordinary rebuild takes it in and
        # derived articles and relations follow.
        assert service.approve(second["id"], library_a, pending["id"], mapping["version"])["status"] == (
            "approved"
        )
        assert service.source_approval(library_a, pending["id"], mapping["version"])["effective"] is True
        report = index.rebuild(network["id"])
        assert report["status"] == "succeeded", report
        assert report["generation"] == 2
        assert report["documents_total"] == 7 and report["documents_succeeded"] == 7
        status = index.status(network["id"])
        assert {document["path"] for document in status["documents"] if document["kind"] == "wiki"} == {
            WIKI_PATH,
            PENDING_PATH,
            MIXED_PATH,
        }
        assert any(
            document["kind"] == "raw" and document["path"] == pending["path"]
            for document in status["documents"]
        )
        latest = "\n".join(entry["text"] for entry in fake_lightrag.inserted[-7:])
        assert "zephyr42" in latest and pending["path"] in latest


def test_identical_content_across_libraries_and_generations_is_marked_unique(
    tmp_path, monkeypatch, network_db, fake_lightrag
):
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
    with prepared_world(tmp_path, monkeypatch) as world:
        _service, network, index, _pending, _marker = prepare_network(world, network_db, fake_lightrag)
        first = index.rebuild(network["id"])
        assert first["status"] == "succeeded", first
        assert first["documents_succeeded"] == 8
        assert fake_lightrag.rejections == []

        status = index.status(network["id"])
        glossary = [
            document
            for document in status["documents"]
            if document["kind"] == "raw" and document["path"].endswith("common-glossary.md")
        ]
        assert len(glossary) == 2
        assert len({document["content_sha256"] for document in glossary}) == 1
        fed = {entry["file_source"]: entry["text"] for entry in fake_lightrag.inserted}
        texts = [fed[document["file_source"]] for document in glossary]
        assert texts[0] != texts[1]
        assert all(
            text.startswith(index_header(document["file_source"]))
            for text, document in zip(texts, glossary, strict=True)
        )
        assert {
            strip_index_header(text, document["file_source"])
            for text, document in zip(texts, glossary, strict=True)
        } == {sample_data.GLOSSARY}

        second = index.rebuild(network["id"])
        assert second["status"] == "succeeded", second
        assert second["generation"] == 2
        assert fake_lightrag.rejections == []
        assert len(fake_lightrag.docs) == 8
        assert all(document["file_source"].endswith("-g2") for document in fake_lightrag.docs.values())
        after = {document["item_key"]: document for document in index.status(network["id"])["documents"]}
        gen2 = {entry["file_source"]: entry["text"] for entry in fake_lightrag.inserted[8:]}
        for document in glossary:
            newer = after[document["item_key"]]
            assert newer["file_source"] != document["file_source"]
            assert fed[document["file_source"]] != gen2[newer["file_source"]]
            assert strip_index_header(fed[document["file_source"]], document["file_source"]) == (
                strip_index_header(gen2[newer["file_source"]], newer["file_source"])
            )


# -- acceptance: mid-build failure, paused queries and personal library independence -----


def test_mid_build_failure_reports_failed_cleans_partial_and_pauses_queries(
    tmp_path, monkeypatch, network_db, fake_lightrag
):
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
    with prepared_world(tmp_path, monkeypatch) as world:
        _service, network, index, _pending, _marker = prepare_network(world, network_db, fake_lightrag)
        first = index.rebuild(network["id"])
        assert first["status"] == "succeeded"
        first_docs = {entry["doc_id"] for entry in fake_lightrag.inserted}
        assert len(first_docs) == 8

        # The second document fails while processing, after the first one was indexed.
        fake_lightrag.fail_processing_if_text_contains = "velunara7 的合成盘点结果"
        report = index.rebuild(network["id"])
        assert report["status"] == "failed"
        assert report["generation"] == 2
        assert report["documents_total"] == 8
        assert report["documents_succeeded"] == 1
        assert report["documents_failed"] == 7
        assert report["error"] and "processing_failed" in report["error"]

        # The partial generation is removed from LightRAG; the old complete generation remains
        # remote but is not exposed because the index is paused.
        assert set(fake_lightrag.docs) == first_docs
        assert all(not doc["file_source"].endswith("-g2") for doc in fake_lightrag.docs.values())
        status = index.status(network["id"])
        assert status["state"] == "paused"
        assert status["generation"] is None
        assert status["latest_build"]["status"] == "failed"
        assert status["latest_build"]["documents_total"] == 8
        assert status["latest_build"]["documents_succeeded"] == 1
        assert status["latest_build"]["documents_failed"] == 7
        with pytest.raises(NetworkError) as paused:
            index.query(network["id"], "velunara7")
        assert paused.value.reason == "index-paused"

        # The personal library is unaffected: reads, Wiki and uploads still work.
        library_a = world.libraries["a"]["id"]
        notes_a = world.sources["a"]["shared-notes.md"]
        content = world.client.get(f"{COLLECTION}/{library_a}/sources/{notes_a['id']}/content")
        assert content.status_code == 200
        assert content.content == sample_data.SAMPLE_FILES["a"]["shared-notes.md"].encode()
        assert world.client.get(f"{COLLECTION}/{library_a}/wiki/shared-topic.md").status_code == 200
        uploaded(world.client, library_a, "after-failure.md", b"# still usable\n\nlibrary works.\n")

        # A later successful rebuild clears the pause and removes the older generation.
        fake_lightrag.fail_processing_if_text_contains = None
        recovered = index.rebuild(network["id"])
        assert recovered["status"] == "succeeded", recovered
        assert recovered["generation"] == 3
        assert len(fake_lightrag.docs) == 8
        assert all(doc["file_source"].endswith("-g3") for doc in fake_lightrag.docs.values())
        assert index.status(network["id"])["state"] == "ready"
        assert index.query(network["id"], "velunara7")["status"] == "mapped"


def test_failed_cleanup_keeps_index_paused_and_next_rebuild_removes_leftovers(
    tmp_path, monkeypatch, network_db, fake_lightrag
):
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
    with prepared_world(tmp_path, monkeypatch) as world:
        _service, network, index, _pending, _marker = prepare_network(world, network_db, fake_lightrag)
        assert index.rebuild(network["id"])["status"] == "succeeded"
        fake_lightrag.fail_processing_if_text_contains = "velunara7 的合成盘点结果"
        fake_lightrag.fail_delete = True
        report = index.rebuild(network["id"])
        assert report["status"] == "failed"
        assert "cleanup failed" in report["error"]
        status = index.status(network["id"])
        assert status["state"] == "paused"
        assert any(doc["file_source"].endswith("-g2") for doc in fake_lightrag.docs.values())
        with pytest.raises(NetworkError) as paused:
            index.query(network["id"], "velunara7")
        assert paused.value.reason == "index-paused"
        library_a = world.libraries["a"]["id"]
        assert world.client.get(f"{COLLECTION}/{library_a}/wiki/shared-topic.md").status_code == 200

        fake_lightrag.fail_processing_if_text_contains = None
        fake_lightrag.fail_delete = False
        recovered = index.rebuild(network["id"])
        assert recovered["status"] == "succeeded", recovered
        assert recovered["generation"] == 3
        assert len(fake_lightrag.docs) == 8
        assert all(doc["file_source"].endswith("-g3") for doc in fake_lightrag.docs.values())
        assert index.query(network["id"], "velunara7")["status"] == "mapped"


def test_source_supersedes_lists_and_see_also_are_filtered(tmp_path, monkeypatch, network_db, fake_lightrag):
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
    with prepared_world(tmp_path, monkeypatch) as world:
        _service, network, index, pending, _marker = prepare_network(world, network_db, fake_lightrag)
        library_a = world.client.app.state.libraries.get(world.libraries["a"]["id"])
        shared = world.sources["a"]["shared-notes.md"]
        glossary = world.sources["a"]["common-glossary.md"]
        quote_line = sample_data.SAMPLE_FILES["a"]["shared-notes.md"].splitlines()[2]
        related_path = "wiki/topics/related-topic.md"
        apply_article(
            library_a,
            related_path,
            "相关专题",
            article_body(
                "相关专题",
                "velunara7 与 quenlow3 在这篇相关汇编中再次出现。[^k1]",
                [shared["path"]],
            ),
            [shared["path"]],
            citations=[("k1", quote_line, shared["path"])],
        )
        shared_body = article_body(
            WIKI_TITLE,
            "velunara7 与 quenlow3 只在合成库甲的这份汇编里引用。[^k1]\n\n"
            "## See Also\n\n- [[related-topic]]\n- [[pending-topic]]",
            [shared["path"]],
        )
        extra_rows = [
            {
                "kind": "source-supersedes",
                "path": shared["path"],
                "supersedes": [glossary["id"]],
                "source_status": "current",
            },
            {
                "kind": "source-supersedes",
                "path": shared["path"],
                "supersedes": glossary["id"],
                "source_status": "current",
            },
            {
                "kind": "source-supersedes",
                "path": shared["path"],
                "supersedes": [glossary["id"], pending["id"]],
                "source_status": "current",
            },
            {
                "kind": "source-supersedes",
                "path": shared["path"],
                "supersedes": [pending["id"]],
                "source_status": "current",
            },
            {
                "kind": "source-supersedes",
                "path": shared["path"],
                "supersedes": "not-an-approved-source",
                "source_status": "current",
            },
        ]
        relation = [
            {
                "subject": "velunara7",
                "subject_type": "synthetic-token",
                "verb": "appears-in",
                "object": "shared-notes",
                "object_type": "document",
                "evidence": "k1",
            }
        ]
        apply_article(
            library_a,
            WIKI_PATH,
            WIKI_TITLE,
            shared_body,
            [shared["path"]],
            citations=[("k1", quote_line, shared["path"])],
            relations=relation,
            extra_relations=extra_rows,
        )

        report = index.rebuild(network["id"])
        assert report["status"] == "succeeded", report
        # 4 raw, 3 wiki (both shared topics and the related article), 2 relation documents.
        assert report["documents_total"] == 9
        assert report["documents_succeeded"] == 9
        assert report["documents_failed"] == 0
        skipped_wiki = {
            entry["path"]
            for entry in report["skipped"]
            if entry["kind"] == "wiki" and entry["library_id"] == world.libraries["a"]["id"]
        }
        assert skipped_wiki == {PENDING_PATH, MIXED_PATH}
        dropped = [
            entry
            for entry in report["skipped"]
            if entry["kind"] == "relations" and entry["library_id"] == world.libraries["a"]["id"]
        ]
        assert sum(entry["dropped_rows"] for entry in dropped if entry["reason"] == "unapproved_source") == 3
        assert any(entry["reason"] == "article_excluded" for entry in dropped)

        status = index.status(network["id"])
        relations_doc = next(
            document
            for document in status["documents"]
            if document["kind"] == "relations" and document["library_id"] == world.libraries["a"]["id"]
        )
        relations_fed = next(
            entry["text"]
            for entry in fake_lightrag.inserted
            if entry["file_source"] == relations_doc["file_source"]
        )
        assert relations_fed.count("source-supersedes:") == 2
        assert f"source-supersedes: {shared['path']} supersedes {glossary['id']}" in relations_fed
        assert pending["id"] not in relations_fed and pending["path"] not in relations_fed
        assert "not-an-approved-source" not in relations_fed
        assert relations_fed.count("article-see-also:") == 1
        assert f"article-see-also: article {WIKI_PATH} sees also {related_path}" in relations_fed
        assert "pending-topic" not in relations_fed


def test_unverified_approved_sources_are_skipped_with_derived_content(
    tmp_path, monkeypatch, network_db, fake_lightrag
):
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
    with prepared_world(tmp_path, monkeypatch) as world:
        _service, network, index, pending, _marker = prepare_network(world, network_db, fake_lightrag)
        library_a = world.client.app.state.libraries.get(world.libraries["a"]["id"])
        shared_a = world.sources["a"]["shared-notes.md"]
        original = library_a.read_bytes(shared_a["path"]).decode("utf-8")
        changed = original.replace("12 箱", "13 箱")
        assert changed != original
        library_a.apply({shared_a["path"]: changed.encode("utf-8")}, "ingest", "fixture: changed source body")

        library_b = world.client.app.state.libraries.get(world.libraries["b"]["id"])
        glossary_b = world.sources["b"]["common-glossary.md"]
        head, body = frontmatter.split(library_b.read_bytes(glossary_b["path"]).decode("utf-8"))
        fields = frontmatter.load(head)
        fields["lore_status"] = "expired"
        expired = f"---\n{frontmatter.dump(fields)}\n---\n\n{body}"
        library_b.apply({glossary_b["path"]: expired.encode("utf-8")}, "ingest", "fixture: expired source")

        report = index.rebuild(network["id"])
        assert report["status"] == "succeeded", report
        # Raw: a common-glossary and b shared-notes. Wiki: b shared-topic. Relations: b only.
        assert report["documents_total"] == 4
        assert report["documents_succeeded"] == 4
        unverified = [entry for entry in report["skipped"] if entry["reason"] == "source-unverified"]
        assert {(entry["source_id"], entry["path"]) for entry in unverified} == {
            (shared_a["id"], shared_a["path"]),
            (glossary_b["id"], glossary_b["path"]),
        }
        details = {entry["source_id"]: entry["detail"] for entry in unverified}
        assert "digest" in details[shared_a["id"]]
        assert "expired" in details[glossary_b["id"]]
        skipped_wiki = {
            (entry["library_id"], entry["path"]) for entry in report["skipped"] if entry["kind"] == "wiki"
        }
        assert skipped_wiki == {
            (world.libraries["a"]["id"], WIKI_PATH),
            (world.libraries["a"]["id"], PENDING_PATH),
            (world.libraries["a"]["id"], MIXED_PATH),
        }
        dropped = [
            entry
            for entry in report["skipped"]
            if entry["kind"] == "relations" and entry["library_id"] == world.libraries["a"]["id"]
        ]
        assert any(entry["reason"] == "article_excluded" and entry["dropped_rows"] >= 2 for entry in dropped)

        status = index.status(network["id"])
        assert status["state"] == "ready"
        fed = "\n".join(entry["text"] for entry in fake_lightrag.inserted)
        assert "velunara7" not in fed and "quenlow3" not in fed
        assert "brimselk4" in fed and "orvath9" in fed
        assert pending["id"] not in fed
        assert index.query(network["id"], "velunara7")["status"] == "empty"
        result = index.query(network["id"], "brimselk4")
        assert result["status"] == "mapped"
        assert all(
            document["library_id"] == world.libraries["b"]["id"]
            for item in result["items"]
            for document in item["documents"]
        )


def test_query_without_build_and_insert_failure_are_reported_and_paused(
    tmp_path, monkeypatch, network_db, fake_lightrag
):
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
    with prepared_world(tmp_path, monkeypatch) as world:
        _service, network, index, _pending, _marker = prepare_network(world, network_db, fake_lightrag)
        status = index.status(network["id"])
        assert status["state"] == "paused"
        assert status["generation"] is None
        assert status["latest_build"] is None
        assert status["documents"] == []
        with pytest.raises(NetworkError) as paused:
            index.query(network["id"], "velunara7")
        assert paused.value.reason == "index-paused"

        fake_lightrag.fail_insert_if_text_contains = "velunara7 的合成盘点结果"
        report = index.rebuild(network["id"])
        assert report["status"] == "failed"
        assert "insert_failed" in report["error"]
        assert report["generation"] == 1
        assert report["documents_total"] == 8
        assert report["documents_succeeded"] == 1
        assert report["documents_failed"] == 7
        assert fake_lightrag.docs == {}
        assert len(fake_lightrag.deleted) == 1
        status = index.status(network["id"])
        assert status["state"] == "paused"
        assert status["latest_build"]["status"] == "failed"
        with pytest.raises(NetworkError) as paused:
            index.query(network["id"], "velunara7")
        assert paused.value.reason == "index-paused"
        library_a = world.libraries["a"]["id"]
        assert world.client.get(f"{COLLECTION}/{library_a}/wiki/shared-topic.md").status_code == 200

        fake_lightrag.fail_insert_if_text_contains = None
        recovered = index.rebuild(network["id"])
        assert recovered["status"] == "succeeded", recovered
        assert recovered["generation"] == 2
        assert len(fake_lightrag.docs) == 8
        assert index.query(network["id"], "velunara7")["status"] == "mapped"


def test_removing_library_excludes_its_documents_and_keeps_cleanup_identity(
    tmp_path, monkeypatch, network_db, fake_lightrag
):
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
    with prepared_world(tmp_path, monkeypatch) as world:
        service, network, index, _pending, _marker = prepare_network(world, network_db, fake_lightrag)
        library_a = world.libraries["a"]["id"]
        library_b = world.libraries["b"]["id"]
        first = index.rebuild(network["id"])
        assert first["status"] == "succeeded", first
        assert first["generation"] == 1 and first["documents_succeeded"] == 8
        assert service.default_upload_library(network["id"]) is None
        status_before = index.status(network["id"])
        build_id = status_before["latest_build"]["build_id"]
        b_documents = [
            document for document in status_before["documents"] if document["library_id"] == library_b
        ]
        assert {document["kind"] for document in b_documents} == {"raw", "wiki", "relations"}
        assert all(
            document["track_id"] and document["document_id"] and document["deleted_at"] is None
            for document in b_documents
        )

        removed = service.remove_library(network["id"], library_b)
        assert removed == {
            "network_id": network["id"],
            "library_id": library_b,
            "removed": True,
            "mappings_removed": 2,
            "was_default": False,
        }
        assert service.default_upload_library(network["id"]) is None
        status = index.status(network["id"])
        assert status["state"] == "ready"
        assert status["generation"] == 1
        assert status["latest_build"]["build_id"] == build_id
        assert status["documents"]
        assert all(document["library_id"] == library_a for document in status["documents"])
        assert {document["kind"] for document in status["documents"]} == {"raw", "wiki", "relations"}
        assert len(fake_lightrag.inserted) == 8
        assert fake_lightrag.deleted == []
        assert len(fake_lightrag.docs) == 8
        with network_db.admin_connect() as conn:
            assert (
                conn.execute(
                    "SELECT count(*) FROM public.network_index_build WHERE network_id = %s",
                    (network["id"],),
                ).fetchone()[0]
                == 1
            )
            rows = conn.execute(
                "SELECT kind, track_id, document_id, deleted_at FROM public.network_index_document "
                "WHERE network_id = %s AND library_id = %s ORDER BY item_key",
                (network["id"], library_b),
            ).fetchall()
        assert len(rows) == len(b_documents) == 4
        assert {row[0] for row in rows} == {"raw", "wiki", "relations"}
        assert all(row[1] and row[2] and row[3] is None for row in rows)

        result = index.query(network["id"], "velunara7 的合成盘点结果是什么？")
        assert result["status"] == "mapped"
        assert result["generation"] == 1
        assert all(
            document["library_id"] == library_a for item in result["items"] for document in item["documents"]
        )

        last = service.remove_library(network["id"], library_a)
        assert last["removed"] is True and last["mappings_removed"] == 3 and last["was_default"] is False
        assert service.list_libraries(network["id"]) == []
        assert service.list_mappings(network["id"]) == []
        assert index.status(network["id"]) == {
            "network_id": network["id"],
            "state": "paused",
            "generation": None,
            "latest_build": None,
            "documents": [],
        }
        assert index.query(network["id"], "velunara7") == {
            "status": "empty",
            "build_id": build_id,
            "generation": 1,
            "items": [],
            "documents": [],
            "rejected": [],
        }
        assert len(fake_lightrag.inserted) == 8 and fake_lightrag.deleted == []
        with network_db.admin_connect() as conn:
            remaining = conn.execute(
                "SELECT count(*), count(deleted_at) FROM public.network_index_document WHERE network_id = %s",
                (network["id"],),
            ).fetchone()
        assert remaining == (8, 0)


def test_query_during_cleanup_keeps_kept_items_and_rejects_removed_and_mixed_ones(
    tmp_path, monkeypatch, network_db, fake_lightrag
):
    """While the removed library's documents wait for remote cleanup, the index query still
    answers from the kept library and rejects removed and mixed items instead of refusing
    everything (issue #463); a source the build never recorded is still untrusted."""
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
    with prepared_world(tmp_path, monkeypatch) as world:
        service, network, index, _pending, _marker = prepare_network(world, network_db, fake_lightrag)
        library_a = world.libraries["a"]["id"]
        library_b = world.libraries["b"]["id"]
        report = index.rebuild(network["id"])
        assert report["status"] == "succeeded", report
        raw = {
            document["library_id"]: document["file_source"]
            for document in index.status(network["id"])["documents"]
            if document["kind"] == "raw"
        }
        kept_source, removed_source = raw[library_a], raw[library_b]
        kept_doc = next(doc for doc in fake_lightrag.docs.values() if doc["file_source"] == kept_source)
        removed_doc = next(doc for doc in fake_lightrag.docs.values() if doc["file_source"] == removed_source)
        assert service.remove_library(network["id"], library_b)["removed"] is True

        def chunk(doc, reference_id):
            content = doc["text"][:-1] if doc["text"].endswith("\n") else doc["text"]
            return {
                "chunk_id": f"{doc['id']}-chunk-000",
                "content": content,
                "file_path": doc["file_source"],
                "reference_id": reference_id,
            }

        kept_chunk = chunk(kept_doc, "1")
        removed_chunk = chunk(removed_doc, "2")
        both = f"{kept_source}<SEP>{removed_source}"
        both_chunks = f"{kept_chunk['chunk_id']}<SEP>{removed_chunk['chunk_id']}"
        fake_lightrag.script_query(
            {
                "chunks": [kept_chunk, removed_chunk],
                "references": [
                    {"reference_id": "1", "file_path": kept_source},
                    {"reference_id": "2", "file_path": removed_source},
                ],
                "entities": [
                    {
                        "entity_name": "mixed-entity",
                        "description": "mixed across removal",
                        "source_id": both_chunks,
                        "file_path": both,
                    },
                    {
                        "entity_name": "kept-entity",
                        "description": "kept only",
                        "source_id": kept_chunk["chunk_id"],
                        "file_path": kept_source,
                    },
                ],
                "relationships": [
                    {
                        "src_id": "mixed-entity",
                        "tgt_id": "synthetic",
                        "description": "mixed relationship",
                        "source_id": both_chunks,
                        "file_path": both,
                    }
                ],
            }
        )
        result = index.query(network["id"], "velunara7 的合成盘点结果是什么？")
        assert result["status"] == "mapped"
        assert [item["file_paths"] for item in result["items"]] == [[kept_source] for _ in result["items"]]
        assert all(
            document["library_id"] == library_a for item in result["items"] for document in item["documents"]
        )
        assert all(entry["reason"] == "library-not-selected" for entry in result["rejected"])
        assert {tuple(entry["file_paths"]) for entry in result["rejected"]} == {
            (removed_source,),
            (kept_source, removed_source),
        }
        rogue = "stellatopia-item-333333333333333333333333-g1"
        fake_lightrag.script_query(
            {
                "chunks": [kept_chunk],
                "references": [{"reference_id": "1", "file_path": rogue}],
                "entities": [],
                "relationships": [],
            }
        )
        with pytest.raises(NetworkError) as refused:
            index.query(network["id"], "velunara7")
        assert refused.value.reason == "index-untrusted"


def test_query_discards_material_removed_while_the_remote_call_was_in_flight(
    tmp_path, monkeypatch, network_db, fake_lightrag
):
    """A removal that lands while the remote query call runs still takes effect for this
    response: returned removed and mixed items are rejected, kept items survive (issue #463)."""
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
    with prepared_world(tmp_path, monkeypatch) as world:
        service, network, index, _pending, _marker = prepare_network(world, network_db, fake_lightrag)
        library_a = world.libraries["a"]["id"]
        library_b = world.libraries["b"]["id"]
        report = index.rebuild(network["id"])
        assert report["status"] == "succeeded", report
        raw = {
            document["library_id"]: document["file_source"]
            for document in index.status(network["id"])["documents"]
            if document["kind"] == "raw"
        }
        kept_source, removed_source = raw[library_a], raw[library_b]
        kept_doc = next(doc for doc in fake_lightrag.docs.values() if doc["file_source"] == kept_source)
        removed_doc = next(doc for doc in fake_lightrag.docs.values() if doc["file_source"] == removed_source)

        def chunk(doc, reference_id):
            content = doc["text"][:-1] if doc["text"].endswith("\n") else doc["text"]
            return {
                "chunk_id": f"{doc['id']}-chunk-000",
                "content": content,
                "file_path": doc["file_source"],
                "reference_id": reference_id,
            }

        kept_chunk = chunk(kept_doc, "1")
        removed_chunk = chunk(removed_doc, "2")
        both = f"{kept_source}<SEP>{removed_source}"
        both_chunks = f"{kept_chunk['chunk_id']}<SEP>{removed_chunk['chunk_id']}"
        fake_lightrag.on_query = lambda: service.remove_library(network["id"], library_b)["removed"] is True
        fake_lightrag.script_query(
            {
                "chunks": [kept_chunk, removed_chunk],
                "references": [
                    {"reference_id": "1", "file_path": kept_source},
                    {"reference_id": "2", "file_path": removed_source},
                ],
                "entities": [
                    {
                        "entity_name": "mixed-entity",
                        "description": "mixed across removal",
                        "source_id": both_chunks,
                        "file_path": both,
                    },
                    {
                        "entity_name": "kept-entity",
                        "description": "kept only",
                        "source_id": kept_chunk["chunk_id"],
                        "file_path": kept_source,
                    },
                ],
                "relationships": [
                    {
                        "src_id": "mixed-entity",
                        "tgt_id": "synthetic",
                        "description": "mixed relationship",
                        "source_id": both_chunks,
                        "file_path": both,
                    }
                ],
            }
        )
        result = index.query(network["id"], "velunara7 的合成盘点结果是什么？")
        assert result["status"] == "mapped"
        assert [item["file_paths"] for item in result["items"]] == [[kept_source] for _ in result["items"]]
        assert all(
            document["library_id"] == library_a for item in result["items"] for document in item["documents"]
        )
        assert all(entry["reason"] == "library-not-selected" for entry in result["rejected"])
        assert {tuple(entry["file_paths"]) for entry in result["rejected"]} == {
            (removed_source,),
            (kept_source, removed_source),
        }


def test_removing_own_default_upload_library_is_refused_with_index_unchanged(
    tmp_path, monkeypatch, network_db, fake_lightrag
):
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
    with prepared_world(tmp_path, monkeypatch) as world:
        service, network, index, _pending, _marker = prepare_network(world, network_db, fake_lightrag)
        library_a = world.libraries["a"]["id"]
        library_b = world.libraries["b"]["id"]
        service.register_default_upload_library(network["id"], library_b)
        first = index.rebuild(network["id"])
        assert first["status"] == "succeeded", first
        status_before = index.status(network["id"])
        libraries_before = service.list_libraries(network["id"])
        mappings_before = service.list_mappings(network["id"])
        default_before = service.default_upload_library(network["id"])
        docs_before = sorted(fake_lightrag.docs)
        inserted_before = len(fake_lightrag.inserted)
        with network_db.admin_connect() as conn:
            rows_before = {
                table: conn.execute(
                    f"SELECT * FROM public.{table} WHERE network_id = %s ORDER BY 1, 2",
                    (network["id"],),
                ).fetchall()
                for table in (
                    "network_library",
                    "network_source",
                    "network_index_build",
                    "network_index_document",
                )
            }

        with pytest.raises(NetworkError) as refused:
            service.remove_library(network["id"], library_b)
        assert refused.value.reason == "default-upload-library"
        assert refused.value.detail == library_b

        assert index.status(network["id"]) == status_before
        assert service.list_libraries(network["id"]) == libraries_before
        assert service.list_mappings(network["id"]) == mappings_before
        assert service.default_upload_library(network["id"]) == default_before
        assert len(fake_lightrag.inserted) == inserted_before == 8
        assert fake_lightrag.deleted == []
        assert sorted(fake_lightrag.docs) == docs_before
        with network_db.admin_connect() as conn:
            rows_after = {
                table: conn.execute(
                    f"SELECT * FROM public.{table} WHERE network_id = %s ORDER BY 1, 2",
                    (network["id"],),
                ).fetchall()
                for table in (
                    "network_library",
                    "network_source",
                    "network_index_build",
                    "network_index_document",
                )
            }
        assert rows_after == rows_before

        removed = service.remove_library(network["id"], library_a)
        assert removed["removed"] is True and removed["was_default"] is False
        assert removed["mappings_removed"] == 3
        assert service.default_upload_library(network["id"])["library_id"] == library_b
        remaining = service.list_libraries(network["id"])
        assert [(row["library_id"], row["is_default"]) for row in remaining] == [(library_b, True)]
        status = index.status(network["id"])
        assert all(document["library_id"] == library_b for document in status["documents"])


def test_removing_library_is_refused_while_rebuild_is_running(
    tmp_path, monkeypatch, network_db, fake_lightrag
):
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
    with prepared_world(tmp_path, monkeypatch) as world:
        service, network, index, _pending, _marker = prepare_network(world, network_db, fake_lightrag)
        library_a = world.libraries["a"]["id"]
        library_b = world.libraries["b"]["id"]
        fake_lightrag.delay = 0.05

        def rebuild_with_signal(network_id, started):
            started.set()
            return index.rebuild(network_id)

        started = threading.Event()
        try:
            with ThreadPoolExecutor(max_workers=1) as pool:
                future = pool.submit(rebuild_with_signal, network["id"], started)
                assert started.wait(timeout=10)
                deadline = time.monotonic() + 10
                while True:
                    status = index.status(network["id"])
                    if status["latest_build"] and status["latest_build"]["status"] == "running":
                        break
                    assert time.monotonic() < deadline, "rebuild did not start"
                    time.sleep(0.005)
                with pytest.raises(NetworkError) as conflict:
                    service.remove_library(network["id"], library_b)
                assert conflict.value.reason == "build-in-progress"
                assert [
                    (row["library_id"], row["is_default"]) for row in service.list_libraries(network["id"])
                ] == [(library_a, False), (library_b, False)]
                assert len(service.list_mappings(network["id"])) == 5
                fake_lightrag.delay = 0.0
                report = future.result(timeout=15)
        finally:
            fake_lightrag.delay = 0.0
        assert report["status"] == "succeeded", report
        assert report["documents_total"] == 8 and report["documents_succeeded"] == 8
        assert len(fake_lightrag.docs) == 8

        removed = service.remove_library(network["id"], library_b)
        assert removed["removed"] is True and removed["mappings_removed"] == 2
        assert [row["library_id"] for row in service.list_libraries(network["id"])] == [library_a]


def test_rebuild_collected_before_removal_drops_removed_library(
    tmp_path, monkeypatch, network_db, fake_lightrag
):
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
    with prepared_world(tmp_path, monkeypatch) as world:
        service, network, index, _pending, _marker = prepare_network(world, network_db, fake_lightrag)
        library_a = world.libraries["a"]["id"]
        library_b = world.libraries["b"]["id"]
        collected = threading.Event()
        release = threading.Event()
        original_collect = index._collect

        def paused_collect(network_id):
            result = original_collect(network_id)
            collected.set()
            assert release.wait(timeout=10)
            return result

        monkeypatch.setattr(index, "_collect", paused_collect)
        try:
            with ThreadPoolExecutor(max_workers=1) as pool:
                future = pool.submit(index.rebuild, network["id"])
                assert collected.wait(timeout=10)
                removed = service.remove_library(network["id"], library_b)
                assert removed["removed"] is True and removed["mappings_removed"] == 2
                release.set()
                report = future.result(timeout=15)
        finally:
            release.set()

        assert report["status"] == "succeeded", report
        assert report["generation"] == 1
        assert report["documents_total"] == report["documents_succeeded"] == 4
        assert report["documents_failed"] == 0
        dropped = [entry for entry in report["skipped"] if entry["reason"] == "library-not-selected"]
        assert len(dropped) == 4
        assert {entry["library_id"] for entry in dropped} == {library_b}
        assert len(fake_lightrag.inserted) == 4
        assert all(entry["file_source"].endswith("-g1") for entry in fake_lightrag.inserted)
        fed = "\n".join(entry["text"] for entry in fake_lightrag.inserted)
        assert "velunara7" in fed
        assert "brimselk4" not in fed and "orvath9" not in fed and "zephyr42" not in fed
        status = index.status(network["id"])
        assert status["state"] == "ready" and status["generation"] == 1
        assert len(status["documents"]) == 4
        assert all(document["library_id"] == library_a for document in status["documents"])
        with network_db.admin_connect() as conn:
            assert (
                conn.execute(
                    "SELECT count(*) FROM public.network_index_document "
                    "WHERE network_id = %s AND library_id = %s",
                    (network["id"], library_b),
                ).fetchone()[0]
                == 0
            )
        assert index.query(network["id"], "velunara7 的合成盘点结果是什么？")["status"] == "mapped"


def test_archived_selected_library_refuses_rebuild(tmp_path, monkeypatch, network_db, fake_lightrag):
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
    with prepared_world(tmp_path, monkeypatch) as world:
        _service, network, index, _pending, _marker = prepare_network(world, network_db, fake_lightrag)
        library_b = world.libraries["b"]["id"]
        revision = world.client.get(f"{COLLECTION}/{library_b}").json()["revision"]
        response = world.client.post(
            f"{COLLECTION}/{library_b}/archive", headers={"If-Match": f'"{revision}"'}
        )
        assert response.status_code == 200, response.text
        with pytest.raises(NetworkError) as refused:
            index.rebuild(network["id"])
        assert refused.value.reason == "library-unavailable"
        assert "library-archived" in refused.value.detail
        status = index.status(network["id"])
        assert status["state"] == "paused" and status["latest_build"] is None
        with pytest.raises(NetworkError) as paused:
            index.query(network["id"], "velunara7")
        assert paused.value.reason == "index-paused"
        library_a = world.libraries["a"]["id"]
        assert world.client.get(f"{COLLECTION}/{library_a}/wiki/shared-topic.md").status_code == 200


# -- acceptance: targeted cleanup after removing a library (issue #464) -------------------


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


def _library_documents(index, network_id, library_id):
    return [
        document for document in index.status(network_id)["documents"] if document["library_id"] == library_id
    ]


def _document_rows(database, network_id, library_id):
    with database.admin_connect() as conn:
        return conn.execute(
            "SELECT item_key, kind, deleted_at, cleanup_error, cleanup_ms "
            "FROM public.network_index_document "
            "WHERE network_id = %s AND library_id = %s ORDER BY item_key",
            (network_id, library_id),
        ).fetchall()


def test_remove_library_deletes_only_this_networks_copies(tmp_path, monkeypatch, network_db, fake_lightrag):
    """Removing a library from one network deletes exactly that network's recorded copies of it
    from LightRAG and leaves another network sharing the same source library untouched, with no
    document re-ingested (issue #464)."""
    assert network_db.migrate() == MIGRATIONS
    with prepared_world(tmp_path, monkeypatch) as world:
        service, network, index, _pending, _marker = prepare_network(world, network_db, fake_lightrag)
        library_b = world.libraries["b"]["id"]
        assert index.rebuild(network["id"])["status"] == "succeeded"
        other = service.create_network("other-net")
        assert service.select_library(other["id"], library_b)["first"] is True
        assert index.rebuild(other["id"])["status"] == "succeeded"
        target_docs = _library_documents(index, network["id"], library_b)
        other_docs = _library_documents(index, other["id"], library_b)
        assert {document["kind"] for document in target_docs} == {"raw", "wiki", "relations"}
        inserted_before = len(fake_lightrag.inserted)
        other_ids = {document["document_id"] for document in other_docs}

        removed = index.remove_library(network["id"], library_b)
        assert removed["removed"] is True and removed["mappings_removed"] == 2
        entries = removed["cleanup"]
        assert len(entries) == 4
        assert {entry["kind"] for entry in entries} == {"raw", "wiki", "relations"}
        assert all(
            entry["status"] == "deleted" and entry["error"] is None and entry["elapsed_ms"] >= 0
            for entry in entries
        )
        assert {entry["file_source"] for entry in entries} == {
            document["file_source"] for document in target_docs
        }
        deleted_sources = {
            record["file_source"]
            for record in fake_lightrag.inserted
            if record["doc_id"] in fake_lightrag.deleted
        }
        assert deleted_sources == {document["file_source"] for document in target_docs}
        # The other network's copies keep their identities and nothing was fed again.
        assert len(fake_lightrag.inserted) == inserted_before
        assert other_ids == {
            document["document_id"] for document in _library_documents(index, other["id"], library_b)
        }
        assert all(document["document_id"] in fake_lightrag.docs for document in other_docs)
        rows = _document_rows(network_db, network["id"], library_b)
        assert len(rows) == 4
        assert all(row[2] is not None and row[3] is None and row[4] is not None for row in rows)
        other_rows = _document_rows(network_db, other["id"], library_b)
        assert all(row[2] is None for row in other_rows)
        # A finished item is never deleted twice.
        assert index.remove_library(network["id"], library_b)["cleanup"] == []


def test_cleanup_failure_is_recorded_and_retry_deletes_only_remaining(
    tmp_path, monkeypatch, network_db, fake_lightrag
):
    """A failed deletion stays recorded with its error and duration, the document stays in
    LightRAG but is no longer queryable, and the retry deletes only the remaining items
    (issue #464)."""
    assert network_db.migrate() == MIGRATIONS
    with prepared_world(tmp_path, monkeypatch) as world:
        service, network, index, _pending, _marker = prepare_network(world, network_db, fake_lightrag)
        library_b = world.libraries["b"]["id"]
        assert index.rebuild(network["id"])["status"] == "succeeded"
        fake_lightrag.fail_delete = True
        removed = index.remove_library(network["id"], library_b)
        assert removed["removed"] is True
        assert len(removed["cleanup"]) == 4
        assert all(
            entry["status"] == "failed" and "HTTP 500" in entry["error"] for entry in removed["cleanup"]
        )
        assert fake_lightrag.deleted == []
        rows = _document_rows(network_db, network["id"], library_b)
        assert all(row[2] is None and row[3] and row[4] is not None for row in rows)
        # The failed documents are still in LightRAG but the index no longer answers with them.
        assert len(fake_lightrag.docs) == 8
        result = index.query(network["id"], "velunara7 的合成盘点结果是什么？")
        assert result["status"] == "mapped"
        assert all(
            document["library_id"] != library_b for item in result["items"] for document in item["documents"]
        )
        assert result["rejected"] == []

        fake_lightrag.fail_delete = False
        retried = index.cleanup_removed_library(network["id"], library_b)
        assert len(retried) == 4
        assert all(entry["status"] == "deleted" for entry in retried)
        assert sorted(fake_lightrag.deleted) == sorted(set(fake_lightrag.deleted))
        assert len(fake_lightrag.deleted) == 4
        rows = _document_rows(network_db, network["id"], library_b)
        assert all(row[2] is not None and row[3] is None for row in rows)


def test_cleanup_skips_document_it_cannot_prove_and_records_the_error(
    tmp_path, monkeypatch, network_db, fake_lightrag
):
    """A remote document whose file_path no longer matches the recorded file_source is not
    proven to be this build's copy: the item is stopped with its error recorded and the other
    items are still cleaned (issue #464)."""
    assert network_db.migrate() == MIGRATIONS
    with prepared_world(tmp_path, monkeypatch) as world:
        _service, network, index, _pending, _marker = prepare_network(world, network_db, fake_lightrag)
        library_b = world.libraries["b"]["id"]
        assert index.rebuild(network["id"])["status"] == "succeeded"
        target_docs = _library_documents(index, network["id"], library_b)
        raw_source = next(document["file_source"] for document in target_docs if document["kind"] == "raw")
        tampered = next(doc for doc in fake_lightrag.docs.values() if doc["file_source"] == raw_source)
        tampered["file_source"] = "another-networks-copy"
        removed = index.remove_library(network["id"], library_b)
        entries = removed["cleanup"]
        assert len(entries) == 4
        failed = [entry for entry in entries if entry["status"] == "failed"]
        assert len(failed) == 1 and failed[0]["kind"] == "raw"
        assert "file_path does not match" in failed[0]["error"]
        assert failed[0]["elapsed_ms"] >= 0
        assert failed[0]["file_source"] == raw_source
        assert all(entry["status"] == "deleted" for entry in entries if entry["status"] != "failed")
        assert tampered["id"] in fake_lightrag.docs
        assert len(fake_lightrag.deleted) == 3
        rows = {row[0]: row for row in _document_rows(network_db, network["id"], library_b)}
        raws = [row for row in rows.values() if row[1] == "raw"]
        assert len(raws) == 2
        failed_raws = [row for row in raws if row[2] is None]
        assert len(failed_raws) == 1 and failed_raws[0][3]
        assert all(row[2] is not None for row in rows.values() if row[1] != "raw")


def test_cleanup_after_reassociation_spares_the_new_documents(
    tmp_path, monkeypatch, network_db, fake_lightrag
):
    """A failed cleanup that is retried after the library was associated and built again skips
    whole instead of deleting the newly built documents (issue #464)."""
    assert network_db.migrate() == MIGRATIONS
    with prepared_world(tmp_path, monkeypatch) as world:
        service, network, index, _pending, _marker = prepare_network(world, network_db, fake_lightrag)
        library_b = world.libraries["b"]["id"]
        assert index.rebuild(network["id"])["status"] == "succeeded"
        fake_lightrag.fail_delete = True
        assert index.remove_library(network["id"], library_b)["removed"] is True
        fake_lightrag.fail_delete = False

        # Associate the library again: the re-selection approves its sources in one step,
        # then build a new generation from it.
        assert service.select_library(network["id"], library_b)["first"] is True
        second = index.rebuild(network["id"])
        assert second["status"] == "succeeded", second
        assert second["generation"] == 2
        new_docs = _library_documents(index, network["id"], library_b)
        new_sources = {document["file_source"] for document in new_docs}
        assert len(new_docs) == 4
        deleted_before = list(fake_lightrag.deleted)

        retried = index.cleanup_removed_library(network["id"], library_b)
        assert retried == [
            {
                "library_id": library_b,
                "status": "skipped",
                "error": "library is selected again; its documents are kept",
            }
        ]
        assert fake_lightrag.deleted == deleted_before
        assert new_sources == {
            document["file_source"] for document in _library_documents(index, network["id"], library_b)
        }


def test_cleanup_records_busy_failures_and_recovers_with_retry_only_remaining(
    tmp_path, monkeypatch, network_db, fake_lightrag
):
    """A remote that stays busy is recorded per item with its error and duration, nothing is
    deleted, and the retry after the remote recovers deletes only the remaining items, each
    exactly once (issue #464)."""
    assert network_db.migrate() == MIGRATIONS
    with prepared_world(tmp_path, monkeypatch) as world:
        _service, network, index, _pending, _marker = prepare_network(world, network_db, fake_lightrag)
        library_b = world.libraries["b"]["id"]
        assert index.rebuild(network["id"])["status"] == "succeeded"
        index.lightrag.poll_timeout = 0.5  # keep the busy loop short

        fake_lightrag.busy_delete_responses = 10**6
        removed = index.remove_library(network["id"], library_b)
        assert removed["removed"] is True
        assert len(removed["cleanup"]) == 4
        assert all(
            entry["status"] == "failed" and "busy" in entry["error"] and entry["elapsed_ms"] >= 0
            for entry in removed["cleanup"]
        )
        assert fake_lightrag.deleted == []
        rows = _document_rows(network_db, network["id"], library_b)
        assert all(row[2] is None and row[3] and "busy" in row[3] and row[4] is not None for row in rows)

        fake_lightrag.busy_delete_responses = 0
        retried = index.cleanup_removed_library(network["id"], library_b)
        assert len(retried) == 4
        assert all(entry["status"] == "deleted" for entry in retried)
        assert sorted(fake_lightrag.deleted) == sorted(set(fake_lightrag.deleted))
        assert len(fake_lightrag.deleted) == 4
        rows = _document_rows(network_db, network["id"], library_b)
        assert all(row[2] is not None and row[3] is None for row in rows)


def test_cleanup_deletion_started_but_confirmation_timeout_is_retryable(
    tmp_path, monkeypatch, network_db, fake_lightrag
):
    """A delete that started but whose confirmation times out is recorded as failed with the
    document still listed; once the remote no longer lists it, the retry marks the item
    deleted without repeating any delete call (issue #464)."""
    assert network_db.migrate() == MIGRATIONS
    with prepared_world(tmp_path, monkeypatch) as world:
        _service, network, index, _pending, _marker = prepare_network(world, network_db, fake_lightrag)
        library_b = world.libraries["b"]["id"]
        assert index.rebuild(network["id"])["status"] == "succeeded"
        index.lightrag.poll_timeout = 0.5
        target_sources = {
            document["file_source"] for document in _library_documents(index, network["id"], library_b)
        }

        original_delete = fake_lightrag._delete

        def delete_stuck(request):
            # The delete starts, but LightRAG keeps listing the document under its track.
            payload = fake_lightrag._body(request)
            doc_ids = payload.get("doc_ids")
            if not isinstance(doc_ids, list) or not doc_ids:
                fake_lightrag._send(request, 422, {"detail": "doc_ids is required"})
                return
            snapshot = {doc_id: fake_lightrag.docs.get(doc_id) for doc_id in doc_ids}
            for doc_id in doc_ids:
                if fake_lightrag.docs.pop(doc_id, None) is not None:
                    fake_lightrag.deleted.append(doc_id)
            fake_lightrag._send(
                request,
                200,
                {"status": "deletion_started", "message": "deletion started", "doc_id": doc_ids[0]},
            )
            for doc_id, doc in snapshot.items():
                if doc is not None:
                    fake_lightrag.docs[doc_id] = doc

        fake_lightrag._delete = delete_stuck
        removed = index.remove_library(network["id"], library_b)
        assert removed["removed"] is True
        assert len(removed["cleanup"]) == 4
        assert all(
            entry["status"] == "failed" and "timed out" in entry["error"] for entry in removed["cleanup"]
        )
        assert len(fake_lightrag.deleted) == 4
        assert all(doc_id in fake_lightrag.docs for doc_id in fake_lightrag.deleted)
        rows = _document_rows(network_db, network["id"], library_b)
        assert all(row[2] is None and row[3] and "timed out" in row[3] and row[4] is not None for row in rows)

        # The deletion actually completed on the remote side; the retry must not delete again.
        fake_lightrag._delete = original_delete
        for doc_id in [
            doc_id for doc_id, doc in fake_lightrag.docs.items() if doc["file_source"] in target_sources
        ]:
            fake_lightrag.remove_doc(doc_id)
        deleted_before = list(fake_lightrag.deleted)
        retried = index.cleanup_removed_library(network["id"], library_b)
        assert len(retried) == 4
        assert all(entry["status"] == "deleted" for entry in retried)
        assert fake_lightrag.deleted == deleted_before
        rows = _document_rows(network_db, network["id"], library_b)
        assert all(row[2] is not None and row[3] is None for row in rows)


def test_combined_removal_entry_keeps_both_refusals_and_cleans_nothing(
    tmp_path, monkeypatch, network_db, fake_lightrag
):
    """The combined entry refuses the network's own default upload library and a removal while
    a build runs exactly like the service, and in both cases inserts and deletes nothing
    (issue #464); a retry entry for a still selected library deletes nothing."""
    assert network_db.migrate() == MIGRATIONS
    with prepared_world(tmp_path, monkeypatch) as world:
        service, network, index, _pending, _marker = prepare_network(world, network_db, fake_lightrag)
        library_a = world.libraries["a"]["id"]
        library_b = world.libraries["b"]["id"]
        assert index.rebuild(network["id"])["status"] == "succeeded"
        docs_before = sorted(fake_lightrag.docs)
        inserted_before = len(fake_lightrag.inserted)

        service.register_default_upload_library(network["id"], library_b)
        with network_db.admin_connect() as conn:
            members_before = conn.execute(
                "SELECT * FROM public.network_library WHERE network_id = %s ORDER BY library_id",
                (network["id"],),
            ).fetchall()
            sources_before = conn.execute(
                "SELECT * FROM public.network_source WHERE network_id = %s ORDER BY library_id, source_id",
                (network["id"],),
            ).fetchall()
        with pytest.raises(NetworkError) as refused:
            index.remove_library(network["id"], library_b)
        assert refused.value.reason == "default-upload-library"
        assert refused.value.detail == library_b
        assert fake_lightrag.deleted == []
        assert len(fake_lightrag.inserted) == inserted_before == 8
        assert sorted(fake_lightrag.docs) == docs_before
        with network_db.admin_connect() as conn:
            assert (
                conn.execute(
                    "SELECT * FROM public.network_library WHERE network_id = %s ORDER BY library_id",
                    (network["id"],),
                ).fetchall()
                == members_before
            )
            assert (
                conn.execute(
                    "SELECT * FROM public.network_source WHERE network_id = %s "
                    "ORDER BY library_id, source_id",
                    (network["id"],),
                ).fetchall()
                == sources_before
            )
        assert index.cleanup_removed_library(network["id"], library_b) == [
            {
                "library_id": library_b,
                "status": "skipped",
                "error": "library is selected again; its documents are kept",
            }
        ]
        assert fake_lightrag.deleted == []

        fake_lightrag.delay = 0.05

        def rebuild_with_signal(network_id, started):
            started.set()
            return index.rebuild(network_id)

        started = threading.Event()
        try:
            with ThreadPoolExecutor(max_workers=1) as pool:
                future = pool.submit(rebuild_with_signal, network["id"], started)
                assert started.wait(timeout=10)
                deadline = time.monotonic() + 10
                while True:
                    status = index.status(network["id"])
                    if status["latest_build"] and status["latest_build"]["status"] == "running":
                        break
                    assert time.monotonic() < deadline, "rebuild did not start"
                    time.sleep(0.005)
                with pytest.raises(NetworkError) as conflict:
                    index.remove_library(network["id"], library_a)
                assert conflict.value.reason == "build-in-progress"
                assert [
                    (row["library_id"], row["is_default"]) for row in service.list_libraries(network["id"])
                ] == [
                    (library_a, False),
                    (library_b, True),
                ]
                assert service.default_upload_library(network["id"])["library_id"] == library_b
                fake_lightrag.delay = 0.0
                report = future.result(timeout=15)
        finally:
            fake_lightrag.delay = 0.0
        assert report["status"] == "succeeded", report


# -- LightRAG client error, timeout and configuration handling ---------------------------


def test_lightrag_client_errors_timeout_and_configuration(fake_lightrag, tmp_path):
    marker = tmp_path / "key-command-ran"
    client = LightRAGClient(
        fake_lightrag.url,
        key_command=("sh", "-c", f"echo {TEST_KEY}; touch {marker}"),
        timeout=2,
        poll_timeout=5,
        poll_interval=0.01,
    )
    assert marker.exists()
    track_id = client.insert_text("first text\n", "flat-name-one")
    assert track_id == "insert_0001"
    assert client.wait_processed(track_id)["status"] == "processed"
    assert fake_lightrag.seen_keys == {TEST_KEY}

    with pytest.raises(LightRAGError) as conflict:
        client.insert_text("duplicate", "flat-name-one")
    assert conflict.value.status == 409

    # LightRAG v1.5.8 rejects identical bytes under another filename while it still holds them.
    same_track = client.insert_text("same content\n", "flat-name-same-a")
    assert client.wait_processed(same_track)["status"] == "processed"
    other_track = client.insert_text("same content\n", "flat-name-same-b")
    rejected = client.wait_processed(other_track)
    assert rejected["status"] == "failed"
    assert "Identical content already exists under another filename" in rejected["error"]
    assert len(fake_lightrag.rejections) == 1

    fake_lightrag.fail_insert.add("flat-name-two")
    with pytest.raises(LightRAGError) as failed:
        client.insert_text("second text", "flat-name-two")
    assert failed.value.status == 500

    fake_lightrag.busy_delete_responses = 1
    doc_id = fake_lightrag.inserted[0]["doc_id"]
    client.delete_document(doc_id, track_id=track_id)
    assert doc_id not in fake_lightrag.docs

    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        unused_port = probe.getsockname()[1]
    with pytest.raises(LightRAGError):
        LightRAGClient(f"http://127.0.0.1:{unused_port}", timeout=0.5).query_data("hello")

    fake_lightrag.delay = 0.4
    with pytest.raises(LightRAGError) as timed_out:
        LightRAGClient(fake_lightrag.url, timeout=0.05).query_data("hello")
    assert "failed" in str(timed_out.value).lower()
    fake_lightrag.delay = 0.0

    for bad in (
        "",
        "ftp://127.0.0.1:1",
        "http://user:secret@127.0.0.1:1",
        "http://127.0.0.1:1/?x=1",
    ):
        with pytest.raises(LightRAGError):
            LightRAGClient(bad)
    with pytest.raises(LightRAGError):
        LightRAGClient(fake_lightrag.url, api_key="bad key")
    with pytest.raises(LightRAGError):
        LightRAGClient.from_env({})
    with pytest.raises(LightRAGError):
        LightRAGClient(fake_lightrag.url, key_command=("sh", "-c", "exit 3"))

    from_env = LightRAGClient.from_env(
        {
            "LORE_LIBRARY_LIGHTRAG_URL": fake_lightrag.url,
            "LORE_LIBRARY_LIGHTRAG_KEY_COMMAND": f"sh -c 'echo {TEST_KEY}'",
            "LORE_LIBRARY_LIGHTRAG_TIMEOUT_S": "2",
            "LORE_LIBRARY_LIGHTRAG_POLL_TIMEOUT_S": "5",
        }
    )
    from_env.insert_text("environment key", "flat-name-env")
    assert fake_lightrag.seen_keys == {TEST_KEY}


@pytest.fixture
def incremental(tmp_path, network_db, fake_lightrag):
    network_db.migrate()
    root = tmp_path / "incremental"
    root.mkdir()
    with TestClient(
        create_app(storage=FILES, library_root=root, runtime_dir=tmp_path / "runtime"),
        base_url="http://127.0.0.1",
    ) as files:
        remote = LightRAGClient(fake_lightrag.url, api_key=TEST_KEY, poll_interval=0.01, timeout=10)
        index = NetworkIndexService(network_db.runtime_dsn, files.app.state.libraries, remote)
        service = index.network
        files.app.state.network = NetworkRuntime(service, index)
        a, b = (service.create_network(name)["id"] for name in ("first", "second"))
        lib = created_library(files, "observations")["id"]
        for member in (a, b):
            service.select_library(member, lib)
        yield files, index, a, b, lib


def submit_source(files, index, a, b, lib, title):
    source = uploaded(files, lib, title + ".md", f"# Rain\n\nMeasure {title} rainwater.\n".encode())
    key = (lib, source["id"], source["version"])
    snapshot = index.network.approve(a, *key)
    index.network.approve(b, *key)
    return a, lib, source["id"], snapshot


@pytest.mark.parametrize("seed_with_rebuild", [False, True], ids=["bootstrap", "existing-build"])
def test_incremental_keeps_old_evidence_and_graph_during_processing(
    incremental, fake_lightrag, seed_with_rebuild
):
    files, index, a, b, lib = incremental
    old = submit_source(files, index, a, b, lib, "older")
    if seed_with_rebuild:
        assert index.rebuild(a)["status"] == "succeeded"
    old_doc = index.index_source(*old)
    new = submit_source(files, index, a, b, lib, "newer")
    query = NetworkQueryService(index.conninfo, index.libraries, index.lightrag)
    fake_lightrag.block_track = "insert_0002"
    with ThreadPoolExecutor(2) as workers:
        writing = workers.submit(index.index_source, *new)
        try:
            assert fake_lightrag.track_entered.wait(5)
            duplicate = workers.submit(index.index_source, *new)
            assert index.status(a)["state"] == "ready"
            assert index.query(a, "rainwater")["documents"] == [
                {
                    k: old_doc[k]
                    for k in (
                        "generation",
                        "item_key",
                        "kind",
                        "library_id",
                        "source_id",
                        "path",
                        "content_sha256",
                        "file_source",
                    )
                }
            ]
            materials = query.materials(a, "rainwater")
            assert [d.excerpt["source_id"] for _, d in materials["evidence"]] == [old[2]]
            assert materials["rejected"]
            fake_lightrag.graph_nodes = [
                {
                    "id": title,
                    "labels": [],
                    "properties": {"entity_name": title, "file_path": doc["file_source"]},
                }
                for title, doc in zip(("older-visible", "newer-hidden"), fake_lightrag.inserted, strict=True)
            ]
            page = files.get(f"/page/networks/{a}/graph")
            assert page.status_code == 200
            assert "older-visible" in page.text
            assert "newer-hidden" not in page.text
        finally:
            fake_lightrag.release_track.set()
        new_doc = writing.result(timeout=5)
        assert duplicate.result(timeout=5) == new_doc
    assert index.index_source(*old) == old_doc
    assert index.index_source(*new) == new_doc
    assert len(fake_lightrag.inserted) == 2 and fake_lightrag.deleted == []
    report = index.status(a)["latest_build"]
    assert report["build_id"] == old_doc["build_id"] == new_doc["build_id"]
    assert report["documents_total"] == report["documents_succeeded"] == 2
    reference = query.materials(a, "newer")["evidence"][0][1].excerpt
    assert (reference["library_id"], reference["source_id"], reference["version"]) == (
        lib,
        new[2],
        new[3]["version"],
    )
    lines = index.libraries.get(lib).source(new[2]).decode().splitlines()
    assert reference["text"] == "\n".join(lines[reference["start_line"] - 1 : reference["end_line"]])


def test_incremental_refuses_partial_wrong_snapshot_and_paused_build(incremental, fake_lightrag):
    files, index, a, b, lib = incremental
    source = uploaded(files, lib, "note.md", b"Index approval example.")
    key = lib, source["id"], source["version"]
    snapshot = index.network.approve(a, *key)
    with pytest.raises(NetworkError, match="source-not-approved"):
        index.index_source(a, *key[:2], snapshot)
    index.network.approve(b, *key)
    with pytest.raises(NetworkError, match="invalid-approval-snapshot"):
        index.index_source(b, *key[:2], snapshot)
    for changed in (dict(version=100), dict(content_sha256="0" * 64), dict(path="raw/elsewhere.md")):
        with pytest.raises(NetworkError, match="source-changed"):
            index.index_source(a, *key[:2], dict(snapshot, **changed))
    incomplete = snapshot.copy()
    del incomplete["summary"]
    with pytest.raises(NetworkError, match="source-changed"):
        index.index_source(a, *key[:2], incomplete)
    assert index.status(a)["latest_build"] is None
    fake_lightrag.fail_next_insert = True
    assert index.rebuild(a)["status"] == "failed"
    with pytest.raises(NetworkError, match="index-paused"):
        index.index_source(a, *key[:2], snapshot)
    assert not fake_lightrag.inserted
    assert index.status(a)["state"] == "paused"


@pytest.mark.parametrize("interruption", ["lost-response", "poll", "publish", "failed-document"])
def test_incremental_recovers_interrupted_document(
    incremental, fake_lightrag, monkeypatch, network_db, interruption
):
    files, index, a, b, lib = incremental
    args = submit_source(files, index, a, b, lib, "recover")
    with monkeypatch.context() as faults:
        if interruption == "publish":
            with network_db.admin_connect() as conn:
                conn.execute("""CREATE FUNCTION fail_publish() RETURNS trigger LANGUAGE plpgsql AS
                    $$ BEGIN IF NEW.status = 'processed' THEN RAISE EXCEPTION 'publish failed'; END IF;
                    RETURN NEW; END $$""")
                conn.execute(
                    "CREATE CONSTRAINT TRIGGER fail_publish AFTER UPDATE ON network_index_document "
                    "DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION fail_publish()"
                )
        elif interruption == "failed-document":
            faults.setattr(fake_lightrag, "fail_processing_if_text_contains", "rainwater")
        elif interruption == "lost-response":
            original = index.lightrag.insert_text

            def lost(*params):
                original(*params)
                raise LightRAGError("lost insert response")

            faults.setattr(index.lightrag, "insert_text", lost)
        else:

            def timeout(*params, **kwargs):
                raise LightRAGError("poll timeout")

            faults.setattr(index.lightrag, "wait_processed", timeout)
        with pytest.raises(psycopg.Error if interruption == "publish" else LightRAGError):
            index.index_source(*args)
    assert index.status(a)["documents"][0]["status"] == "pending"
    if interruption == "publish":
        with network_db.admin_connect() as conn:
            conn.execute("DROP TRIGGER fail_publish ON network_index_document")
    restarted = NetworkIndexService(index.conninfo, index.libraries, index.lightrag)
    document = restarted.index_source(*args)
    assert restarted.index_source(*args) == document
    assert document["status"] == "processed"
    assert len(fake_lightrag.inserted) == (2 if interruption == "failed-document" else 1)
    assert len(fake_lightrag.docs) == 1
    assert restarted.status(a)["latest_build"]["documents_succeeded"] == 1


@pytest.mark.parametrize("change", ["unlink", "reselect", "expire", "generation"])
def test_incremental_rechecks_before_publication(incremental, fake_lightrag, monkeypatch, change):
    files, index, a, b, lib = incremental
    args = submit_source(files, index, a, b, lib, "interrupted")
    wait = index.lightrag.wait_processed

    def change_after_processing(*params, **kwargs):
        result = wait(*params, **kwargs)
        monkeypatch.setattr(index.lightrag, "wait_processed", wait)
        if change in ("unlink", "reselect"):
            assert index.remove_library(a, lib)["removed"]
            if change == "reselect":
                assert index.network.select_library(a, lib)["first"]
        elif change == "expire":
            assert files.post(f"{COLLECTION}/{lib}/sources/{args[2]}/expire", json={}).status_code == 200
        else:
            assert index.rebuild(a)["status"] == "succeeded"
        return result

    monkeypatch.setattr(index.lightrag, "wait_processed", change_after_processing)
    with pytest.raises(NetworkError):
        index.index_source(*args)
    with psycopg.connect(index.conninfo) as conn:
        assert conn.execute(
            "SELECT status FROM network_index_document WHERE network_id = %s AND generation = 1", (a,)
        ).fetchall() == [("pending",)]


def test_incremental_lost_response_cleanup_checks_remote_identity(incremental, fake_lightrag, monkeypatch):
    files, index, a, b, lib = incremental
    args = submit_source(files, index, a, b, lib, "lost")
    original = index.lightrag.insert_text

    def lost(text, name):
        original(text, name)
        raise LightRAGError("lost insert response")

    monkeypatch.setattr(index.lightrag, "insert_text", lost)
    with pytest.raises(LightRAGError, match="lost insert"):
        index.index_source(*args)
    doc = next(iter(fake_lightrag.docs.values()))
    original_text = doc["text"]
    doc["text"] = "Other document using the same filename"
    with pytest.raises(LightRAGError, match="header"):
        index.index_source(*args)
    assert index.remove_library(a, lib)["cleanup"][0]["status"] == "failed"
    assert not fake_lightrag.deleted
    doc["text"] = original_text
    assert index.cleanup_removed_library(a, lib)[0]["status"] == "deleted"
    assert not fake_lightrag.docs


@pytest.mark.parametrize(
    "conflict",
    ["response-track", "row-track", "header", "processed-id", "failed-id", "list-id", "local-owner"],
)
def test_incremental_conflicting_identity_keeps_existing_evidence(
    incremental, fake_lightrag, monkeypatch, network_db, conflict
):
    files, index, a, b, lib = incremental
    old = index.index_source(*submit_source(files, index, a, b, lib, "kept"))
    args = submit_source(files, index, a, b, lib, "next")
    # Retain the durable pending row and force recovery through the real pagination endpoint.
    insert = index.lightrag.insert_text
    with monkeypatch.context() as fault:

        def lose_response(text, name):
            insert(text, name)
            raise LightRAGError("response lost")

        fault.setattr(index.lightrag, "insert_text", lose_response)
        with pytest.raises(LightRAGError, match="response lost"):
            index.index_source(*args)
    target = fake_lightrag.inserted[-1]
    send = fake_lightrag._send
    if conflict == "local-owner":
        # A conflicting live claim may come from an earlier version of the integration.
        with network_db.admin_connect() as conn:
            conn.execute(
                "UPDATE network_index_document SET track_id = %s WHERE file_source = %s",
                (target["track_id"], old["file_source"]),
            )

    def contradict(request, status, payload):
        if conflict == "list-id" and request.path == "/documents/paginated":
            next(row for row in payload["documents"] if row["file_path"] == target["file_source"])["id"] = (
                old["document_id"]
            )
        if request.path.endswith("/track_status/" + target["track_id"]):
            row = payload["documents"][0]
            if conflict == "response-track":
                payload["track_id"] = old["track_id"]
            elif conflict == "row-track":
                row["track_id"] = old["track_id"]
            elif conflict == "header":
                row["content_summary"] = "different original"
            elif conflict in ("processed-id", "failed-id"):
                row["id"] = old["document_id"]
                row["status"] = "failed" if conflict == "failed-id" else "processed"
        return send(request, status, payload)

    monkeypatch.setattr(fake_lightrag, "_send", contradict)
    with pytest.raises(LightRAGError):
        index.index_source(*args)
    assert not fake_lightrag.deleted and old["document_id"] in fake_lightrag.docs
    assert index.status(a)["latest_build"]["documents_succeeded"] == 1
    assert [d["source_id"] for d in index.query(a, "kept")["documents"]] == [old["source_id"]]


def test_incremental_unlink_cannot_delete_another_networks_document(incremental, fake_lightrag, monkeypatch):
    files, index, a, b, lib = incremental
    args = submit_source(files, index, a, b, lib, "shared")
    other = index.network.locate(b, lib, source_id=args[2])
    keep = index.index_source(b, lib, args[2], other)
    with monkeypatch.context() as faults:

        def interrupted(*args, **kwargs):
            raise LightRAGError("stopped polling")

        faults.setattr(index.lightrag, "wait_processed", interrupted)
        with pytest.raises(LightRAGError, match="stopped polling"):
            index.index_source(*args)
    send = fake_lightrag._send

    def conflicting_id(request, status, payload):
        if request.path.endswith("/track_status/insert_0002"):
            payload["documents"][0]["id"] = keep["document_id"]
        return send(request, status, payload)

    monkeypatch.setattr(fake_lightrag, "_send", conflicting_id)
    assert index.remove_library(a, lib)["cleanup"][0]["status"] == "failed"
    assert keep["document_id"] in fake_lightrag.docs and not fake_lightrag.deleted
    assert index.status(b)["documents"] == [keep]
    query = NetworkQueryService(index.conninfo, index.libraries, index.lightrag)
    assert [d.excerpt["source_id"] for _, d in query.materials(b, "shared")["evidence"]] == [args[2]]


@pytest.mark.parametrize("bad_response", ["submit", "list"])
@pytest.mark.parametrize("recover", ["retry", "rebuild"])
def test_incremental_bad_track_is_recoverable(
    incremental, fake_lightrag, monkeypatch, network_db, bad_response, recover
):
    files, index, a, b, lib = incremental
    old = index.index_source(*submit_source(files, index, a, b, lib, "stable"))
    args = submit_source(files, index, a, b, lib, "latest")
    index.lightrag.poll_timeout = 0.15
    send = fake_lightrag._send
    if bad_response == "list":
        insert = index.lightrag.insert_text
        with monkeypatch.context() as mp:

            def lost(text, name):
                insert(text, name)
                raise LightRAGError("lost")

            mp.setattr(index.lightrag, "insert_text", lost)
            with pytest.raises(LightRAGError, match="lost"):
                index.index_source(*args)

    def wrong_track(request, status, payload):
        if request.path == "/documents/text" and bad_response == "submit":
            payload["track_id"] = "insert_wrong"
        if request.path == "/documents/paginated" and bad_response == "list":
            payload["documents"][-1]["track_id"] = "insert_wrong"
        return send(request, status, payload)

    with monkeypatch.context() as mp:
        mp.setattr(fake_lightrag, "_send", wrong_track)
        for _ in range(2 if bad_response == "list" else 1):
            with pytest.raises(LightRAGError):
                index.index_source(*args)
    assert len(fake_lightrag.inserted) == 2 and fake_lightrag.deleted == []
    latest = fake_lightrag.inserted[-1]
    with network_db.admin_connect() as conn:
        assert conn.execute(
            "SELECT track_id, status FROM network_index_document WHERE file_source = %s",
            (latest["file_source"],),
        ).fetchone() == (None, "pending")
        # Reopen a pending row created by the older implementation which saved the wrong track.
        conn.execute(
            "UPDATE network_index_document SET track_id = 'insert_wrong' WHERE file_source = %s",
            (latest["file_source"],),
        )
    restart = NetworkIndexService(index.conninfo, index.libraries, index.lightrag)
    assert [d["source_id"] for d in restart.query(a, "stable")["documents"]] == [old["source_id"]]
    if recover == "retry":
        doc = restart.index_source(*args)
        assert restart.index_source(*args) == doc
        assert (doc["track_id"], doc["document_id"]) == (latest["track_id"], latest["doc_id"])
        assert len(fake_lightrag.inserted) == 2 and fake_lightrag.deleted == []
    else:
        assert restart.rebuild(a)["status"] == "succeeded"
        assert sorted(fake_lightrag.deleted) == sorted([old["document_id"], latest["doc_id"]])
        assert len(fake_lightrag.inserted) == 4
    assert restart.status(a)["state"] == "ready"


@pytest.mark.parametrize("recovery", ["retry", "unlink", "lost-receipt"])
def test_delayed_incremental_submission_survives_restart(
    incremental, fake_lightrag, monkeypatch, network_db, recovery
):
    files, service, a, b, lib = incremental
    args = submit_source(files, service, a, b, lib, "delayed")
    requests = []
    send = fake_lightrag._send
    hidden = {}

    def delayed(request, status, payload):
        if request.path == "/documents/text":
            requests.append(status)
            doc_id = fake_lightrag.inserted[-1]["doc_id"]
            hidden[doc_id] = fake_lightrag.docs.pop(doc_id)
            if recovery == "lost-receipt":
                return send(request, 503, {"detail": "response lost after submission"})
        if "/track_status/" in request.path and hidden and not getattr(delayed, "interrupted", False):
            delayed.interrupted = True
            return send(request, 503, {"detail": "not yet visible"})
        return send(request, status, payload)

    monkeypatch.setattr(fake_lightrag, "_send", delayed)
    with pytest.raises(LightRAGError, match="503"):
        service.index_source(*args)
    restarted = NetworkIndexService(service.conninfo, service.libraries, service.lightrag)
    restarted.lightrag.poll_timeout = 0.1
    supplied = fake_lightrag.inserted[0]
    with network_db.admin_connect() as conn:
        receipt, track = conn.execute(
            "SELECT incremental_attempt, track_id FROM network_index_document WHERE file_source = %s",
            (supplied["file_source"],),
        ).fetchone()
    assert receipt == ({} if recovery == "lost-receipt" else {"receipt": supplied["track_id"]})
    assert track is None
    if recovery == "unlink":
        assert restarted.remove_library(a, lib)["cleanup"][0]["status"] == "failed"
        assert restarted.cleanup_removed_library(a, lib)[0]["status"] == "failed"
        assert not fake_lightrag.deleted
    else:
        with pytest.raises(LightRAGError):
            restarted.index_source(*args)
        assert restarted.status(a)["latest_build"]["documents_succeeded"] == 0
    fake_lightrag.docs.update(hidden)
    hidden.clear()
    if recovery == "unlink":
        assert restarted.cleanup_removed_library(a, lib)[0]["status"] == "deleted"
        assert restarted.cleanup_removed_library(a, lib) == []
        assert fake_lightrag.deleted == [supplied["doc_id"]] and not fake_lightrag.docs
    else:
        result = restarted.index_source(*args)
        assert result["status"] == "processed" and result["track_id"] == supplied["track_id"]
        assert restarted.index_source(*args) == result
        assert not fake_lightrag.deleted
    assert requests == [200]


def test_confirmed_incremental_delete_survives_lost_verification(incremental, fake_lightrag, monkeypatch):
    files, service, a, b, lib = incremental
    args = submit_source(files, service, a, b, lib, "dispose")
    published = service.index_source(*args)
    send = fake_lightrag._send

    def disconnect(request, status, payload):
        if "/track_status/" in request.path and fake_lightrag.deleted:
            return send(request, 503, {"detail": "lost confirmation"})
        return send(request, status, payload)

    with monkeypatch.context() as mp:
        mp.setattr(fake_lightrag, "_send", disconnect)
        assert service.remove_library(a, lib)["cleanup"][0]["status"] == "failed"
    restarted = NetworkIndexService(service.conninfo, service.libraries, service.lightrag)
    assert restarted.cleanup_removed_library(a, lib)[0]["status"] == "deleted"
    assert restarted.cleanup_removed_library(a, lib) == []
    assert fake_lightrag.deleted == [published["document_id"]]


@pytest.mark.parametrize("status", [401, 422])
@pytest.mark.parametrize("recovery", ["retry", "rebuild", "unlink"])
def test_incremental_pre_enqueue_refusal(incremental, fake_lightrag, monkeypatch, status, recovery):
    files, service, a, b, lib = incremental
    args = submit_source(files, service, a, b, lib, "refused")

    def refuse(request):
        fake_lightrag._body(request)
        fake_lightrag._send(request, status, {"detail": "pre-enqueue refusal"})

    with monkeypatch.context() as faults:
        faults.setattr(fake_lightrag, "_insert", refuse)
        with pytest.raises(LightRAGError, match=str(status)):
            service.index_source(*args)
    assert not fake_lightrag.inserted
    restarted = NetworkIndexService(service.conninfo, service.libraries, service.lightrag)
    if recovery == "retry":
        doc = restarted.index_source(*args)
        assert doc["status"] == "processed" and restarted.index_source(*args) == doc
    elif recovery == "rebuild":
        assert restarted.rebuild(a)["status"] == "succeeded"
    else:
        assert restarted.remove_library(a, lib)["cleanup"][0]["status"] == "deleted"
        assert restarted.cleanup_removed_library(a, lib) == []
    assert len(fake_lightrag.inserted) == len(fake_lightrag.docs) == (0 if recovery == "unlink" else 1)
    assert not fake_lightrag.deleted


def test_incremental_listed_document_remains_retryable_after_delete_ack(
    incremental, fake_lightrag, monkeypatch
):
    files, service, a, b, lib = incremental
    doc = service.index_source(*submit_source(files, service, a, b, lib, "still-listed"))
    service.lightrag.poll_timeout = 0.1
    send = fake_lightrag._send

    def defer(request):
        ids = fake_lightrag._body(request)["doc_ids"]
        send(request, 200, {"status": "deletion_started", "doc_id": ids[0]})

    with monkeypatch.context() as fault:
        fault.setattr(fake_lightrag, "_delete", defer)
        assert service.remove_library(a, lib)["cleanup"][0]["status"] == "failed"

        def empty_poll(request, status, payload):
            if "/track_status/" in request.path:
                payload["documents"] = []
            return send(request, status, payload)

        fault.setattr(fake_lightrag, "_send", empty_poll)
        assert service.cleanup_removed_library(a, lib)[0]["status"] == "failed"
        assert doc["document_id"] in fake_lightrag.docs and not fake_lightrag.deleted
    assert service.cleanup_removed_library(a, lib)[0]["status"] == "deleted"
    assert service.cleanup_removed_library(a, lib) == []
    assert not fake_lightrag.docs and fake_lightrag.deleted == [doc["document_id"]]


def test_401_while_recovering_cannot_clear_an_earlier_unknown_post(incremental, fake_lightrag, monkeypatch):
    files, service, a, b, lib = incremental
    args = submit_source(files, service, a, b, lib, "unknown")
    send = fake_lightrag._send
    attempts = []

    def lost(request, status, payload):
        if request.path == "/documents/text":
            attempts.append(status)
            return send(request, 409, {"detail": "conflict"})
        return send(request, status, payload)

    monkeypatch.setattr(fake_lightrag, "_send", lost)
    with pytest.raises(LightRAGError, match="409"):
        service.index_source(*args)
    doc_id = fake_lightrag.inserted[0]["doc_id"]
    hidden = fake_lightrag.docs.pop(doc_id)
    restarted = NetworkIndexService(service.conninfo, service.libraries, service.lightrag)
    with monkeypatch.context() as fault:
        fault.setattr(fake_lightrag, "api_key", "different-synthetic-key")
        with pytest.raises(LightRAGError, match="401"):
            restarted.index_source(*args)
    with pytest.raises(LightRAGError, match="not yet visible"):
        restarted.index_source(*args)
    fake_lightrag.docs[doc_id] = hidden
    assert restarted.index_source(*args)["document_id"] == doc_id
    assert attempts == [200] and not fake_lightrag.deleted


def test_failed_incremental_retry_finishes_a_stalled_delete_before_resubmission(
    incremental, fake_lightrag, monkeypatch
):
    files, service, a, b, lib = incremental
    args = submit_source(files, service, a, b, lib, "stalled-delete")
    service.lightrag.poll_timeout = 0.15

    def defer(request):
        ids = fake_lightrag._body(request)["doc_ids"]
        fake_lightrag._send(request, 200, {"status": "deletion_started", "doc_id": ids[0]})

    with monkeypatch.context() as fault:
        fault.setattr(fake_lightrag, "fail_processing_if_text_contains", "rainwater")
        fault.setattr(fake_lightrag, "_delete", defer)
        with pytest.raises(LightRAGError, match="deletion timed out"):
            service.index_source(*args)
    assert len(fake_lightrag.inserted) == 1 and not fake_lightrag.deleted
    restarted = NetworkIndexService(service.conninfo, service.libraries, service.lightrag)
    doc = restarted.index_source(*args)
    assert doc["status"] == "processed" and restarted.index_source(*args) == doc
    assert len(fake_lightrag.inserted) == 2
    assert fake_lightrag.deleted == [doc["document_id"]]
    assert fake_lightrag.docs[doc["document_id"]]["track_id"] == doc["track_id"]


@pytest.mark.parametrize(
    "code, detail, retryable",
    [
        (400, "A valid file_source is required for text insertion", True),
        (403, "Invalid API Key", True),
        (
            409,
            "A retry of failed documents is draining the pipeline. Wait for it to finish "
            "before submitting new work.",
            True,
        ),
        (413, "Request body too large. This endpoint accepts at most 1024 bytes.", True),
        (
            429,
            "Pipeline is at capacity: 3 document(s) already active or reserved, 1 requested, "
            "capacity 3. Retry once documents finish processing.",
            True,
        ),
        (
            503,
            "Cannot determine how many documents are in flight, so new work cannot be admitted. "
            "Retry once document storage is healthy.",
            True,
        ),
        (
            503,
            "Pipeline is fenced pending recovery: administrative recovery. All mutations are "
            "refused until the workspace is recovered or force-reset.",
            True,
        ),
        (409, "Document storage already contains this file_source", False),
        (409, "Pipeline is clearing or deleting documents.", False),
        (429, "Too many requests", False),
        (
            429,
            "Pipeline is at capacity: 1 document(s) already active or reserved, 1 requested, "
            "capacity 9. Retry once documents finish processing.",
            False,
        ),
        (503, "Service unavailable", False),
    ],
)
def test_named_text_insert_distinguishes_native_refusals(fake_lightrag, monkeypatch, code, detail, retryable):
    from lore_library.network.lightrag import TextInsertRejected

    def reject(request):
        fake_lightrag._body(request)
        fake_lightrag._send(request, code, {"detail": detail})

    monkeypatch.setattr(fake_lightrag, "_insert", reject)
    client = LightRAGClient(fake_lightrag.url, api_key=TEST_KEY)
    with pytest.raises(LightRAGError) as failure:
        client.insert_text("synthetic text", "named-source")
    assert failure.value.status == code and isinstance(failure.value, TextInsertRejected) is retryable
    assert not fake_lightrag.inserted


def approval_post(files, network, source, action="approve", **fields):
    return files.post(
        f"/page/networks/{network}/{action}",
        data={**source, **fields},
        headers={"Sec-Fetch-Site": "same-origin"},
        follow_redirects=False,
    )


@pytest.mark.parametrize("direct", [False, True], ids=["library-A-first", "upload-B-first"])
def test_page_final_vote_dispatches_once_per_network(incremental, fake_lightrag, direct, monkeypatch):
    files, index, a, b, lib = incremental
    if direct:
        index.network.register_default_upload_library(a, lib)
        response = files.post(
            f"/page/networks/{a}/upload",
            files={"file": ("rain.md", b"Direct rain observations.", "text/markdown")},
            headers={"Sec-Fetch-Site": "same-origin"},
            follow_redirects=False,
        )
        assert response.status_code == 303, response.text
    else:
        uploaded(files, lib, "rain.md", b"Shared rain observations.")
        assert approval_post(files, a, {}, "refresh").status_code == 303
    first, last = (b, a) if direct else (a, b)
    pending = index.network.list_pending(a)[0]
    source = {k: pending[k] for k in ("library_id", "source_id", "version")}
    calls = []
    index_source = index.index_source

    def counted(network_id, *args):
        calls.append(network_id)
        return index_source(network_id, *args)

    monkeypatch.setattr(index, "index_source", counted)
    assert approval_post(files, first, source).status_code == 303
    partial = files.get(f"/page/networks/{first}").text
    assert "本网已批准，等待其他知识网批准" in partial and "/retry-source" not in partial
    assert calls == [] and not fake_lightrag.inserted
    barrier = threading.Barrier(2)

    def final_vote():
        barrier.wait(5)
        return approval_post(files, last, source).status_code

    with ThreadPoolExecutor(2) as workers:
        votes = [workers.submit(final_vote) for _ in range(2)]
        assert [vote.result(15) for vote in votes] == [303, 303]
    assert approval_post(files, first, source).status_code == 303
    assert sorted(calls) == sorted([a, b])
    for net in (a, b):
        assert index.status(net)["latest_build"]["documents_succeeded"] == 1
        assert "已入索引" in files.get(f"/page/networks/{net}").text
        assert approval_post(files, net, source, "retry-source").status_code == 303
    assert sorted(calls) == sorted([a, b])
    assert len(fake_lightrag.inserted) == 2 and not fake_lightrag.deleted


def test_page_retry_one_network_after_restart(incremental, fake_lightrag, monkeypatch):
    files, index, a, b, lib = incremental
    old = submit_source(files, index, a, b, lib, "old")
    index.index_source(*old)
    item = uploaded(files, lib, "new.md", b"New rainwater report.")
    source = {"library_id": lib, "source_id": item["id"], "version": item["version"]}
    assert approval_post(files, a, source).status_code == 303
    first, second = sorted([a, b])
    # The first new submission is accepted. The next poll times out once; the other target succeeds.
    fake_lightrag.block_track = "insert_0002"
    track = fake_lightrag._track

    def unavailable_once(request, track_id):
        if track_id == "insert_0002":
            monkeypatch.setattr(fake_lightrag, "_track", track)
            fake_lightrag._send(request, 503, {"detail": "poll interruption"})
        else:
            track(request, track_id)

    monkeypatch.setattr(fake_lightrag, "_track", unavailable_once)
    with ThreadPoolExecutor(1) as worker:
        vote = worker.submit(approval_post, files, b, source)
        try:
            assert fake_lightrag.track_entered.wait(5)
            assert index.network.source_approval(lib, item["id"], item["version"])["effective"]
            assert "索引处理中" in files.get(f"/page/networks/{first}").text
            assert "已批准，待入索引" in files.get(f"/page/networks/{second}").text
            query = NetworkQueryService(index.conninfo, index.libraries, index.lightrag)
            materials = query.materials(a, "rainwater")
            assert [d.excerpt["source_id"] for _, d in materials["evidence"]] == [old[2]]
        finally:
            fake_lightrag.release_track.set()
        assert vote.result(10).status_code == 303
    restarted = NetworkIndexService(index.conninfo, index.libraries, index.lightrag)
    files.app.state.network = NetworkRuntime(restarted.network, restarted)
    assert "索引更新失败" in files.get(f"/page/networks/{first}").text
    assert "已入索引" in files.get(f"/page/networks/{second}").text
    votes = [restarted.network.locate(n, lib, source_id=item["id"]) for n in (a, b)]
    assert all(v["status"] == "approved" for v in votes)
    attempts = list(fake_lightrag.inserted)
    assert len(attempts) == 3
    assert approval_post(files, first, source, "retry-source").status_code == 303
    assert "已入索引" in files.get(f"/page/networks/{first}").text
    assert [restarted.network.locate(n, lib, source_id=item["id"]) for n in (a, b)] == votes
    assert fake_lightrag.inserted == attempts and fake_lightrag.deleted == []


@pytest.mark.parametrize("refusal", ["rejected", "rollback"])
def test_page_failed_final_vote_never_dispatches(incremental, network_db, fake_lightrag, refusal):
    files, index, a, b, lib = incremental
    item = uploaded(files, lib, "no.md", b"Unreleased observations.")
    source = {"library_id": lib, "source_id": item["id"], "version": item["version"]}
    assert approval_post(files, a, source).status_code == 303
    if refusal == "rollback":
        with network_db.admin_connect() as conn:
            conn.execute("""CREATE FUNCTION deny_release() RETURNS trigger LANGUAGE plpgsql AS $$
                BEGIN RAISE EXCEPTION 'commit refused'; END $$""")
            conn.execute("""CREATE CONSTRAINT TRIGGER deny_release AFTER UPDATE ON network_source_activation
                DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION deny_release()""")
        assert approval_post(files, b, source).status_code >= 500
    else:
        assert approval_post(files, b, source, "reject", reason="wrong version").status_code == 303
        assert approval_post(files, b, source).status_code >= 400
    assert not index.network.source_approval(lib, item["id"], item["version"])["effective"]
    assert not fake_lightrag.inserted
    for net in (a, b):
        assert index.status(net)["latest_build"] is None
        assert approval_post(files, net, source, "retry-source").status_code >= 400


def test_page_reopens_unstarted_updates_after_release(incremental, fake_lightrag):
    files, index, a, b, lib = incremental
    item = uploaded(files, lib, "waiting.md", b"Unstarted release.")
    source = {"library_id": lib, "source_id": item["id"], "version": item["version"]}
    # No remote client at dispatch time. The committed votes still identify the exact work after restart.
    files.app.state.network = NetworkRuntime(index.network, None, "LightRAG 未配置")
    for network in (a, b):
        assert approval_post(files, network, source).status_code == 303
    assert not fake_lightrag.inserted
    restarted = NetworkIndexService(index.conninfo, index.libraries, index.lightrag)
    files.app.state.network = NetworkRuntime(restarted.network, restarted)
    assert "已批准，待入索引" in files.get(f"/page/networks/{a}").text
    assert approval_post(files, a, source, "retry-source").status_code == 303
    assert len(fake_lightrag.inserted) == 1
    assert "已入索引" in files.get(f"/page/networks/{a}").text
    assert "已批准，待入索引" in files.get(f"/page/networks/{b}").text


def test_unlink_releases_only_remaining_voter_after_commit(incremental, fake_lightrag, monkeypatch):
    files, index, a, b, lib = incremental
    old = submit_source(files, index, a, b, lib, "visible")
    index.index_source(*old)
    new = uploaded(files, lib, "eligible.md", b"New rainwater observations.")
    denied = uploaded(files, lib, "refused.md", b"Refused rainwater observations.")
    key = (lib, new["id"], new["version"])
    first_vote = index.network.approve(a, *key)
    rejection = index.network.reject(b, lib, denied["id"], denied["version"], "unreliable")
    calls = []
    original = index.index_source

    def update(network, library, source, snapshot):
        calls.append((network, source))
        return original(network, library, source, snapshot)

    monkeypatch.setattr(index, "index_source", update)
    fake_lightrag.block_track = "insert_0002"
    route = f"libraries/{lib}/remove"
    with ThreadPoolExecutor(1) as worker:
        leaving = worker.submit(approval_post, files, b, {}, route)
        try:
            assert fake_lightrag.track_entered.wait(5)
            assert index.network.list_libraries(b) == []
            assert index.network.source_approval(*key) == {"effective": True, "network_ids": [a]}
            query = NetworkQueryService(index.conninfo, index.libraries, index.lightrag)
            assert [d.excerpt["source_id"] for _, d in query.materials(a, "rainwater")["evidence"]] == [
                old[2]
            ]
        finally:
            fake_lightrag.release_track.set()
        assert leaving.result(10).status_code == 303
    assert index.network.locate(a, lib, source_id=new["id"]) == first_vote
    assert index.network.source_rejection(lib, denied["id"]) == rejection
    assert files.app.state.libraries.get(lib).source(denied["id"]) == b"Refused rainwater observations."
    assert calls == [(a, new["id"])]
    assert approval_post(files, b, {}, route).status_code == 303
    assert approval_post(files, a, {}, "refresh").status_code == 303
    assert index.network.approve_with_result(a, *key)["activated_network_ids"] == []
    assert calls == [(a, new["id"])] and len(fake_lightrag.inserted) == 2
    assert [d["source_id"] for d in index.status(a)["documents"] if d["status"] == "processed"] == sorted(
        [old[2], new["id"]]
    )


@pytest.mark.parametrize("leave_approved", [False, True])
def test_unlink_waits_for_remaining_pending_voters(incremental, fake_lightrag, leave_approved):
    files, index, a, b, lib = incremental
    c = index.network.create_network("third-voter")["id"]
    index.network.select_library(c, lib)
    item = uploaded(files, lib, "later.md", b"Three-network observation.")
    form = {"library_id": lib, "source_id": item["id"], "version": item["version"]}
    assert approval_post(files, a, form).status_code == 303
    departing, other = (a, b) if leave_approved else (b, a)
    assert approval_post(files, departing, {}, f"libraries/{lib}/remove").status_code == 303
    assert approval_post(files, departing, form).status_code == 409
    assert approval_post(files, departing, form, "reject", reason="stale page").status_code == 409
    assert approval_post(files, other, form).status_code == 303
    assert not fake_lightrag.inserted
    assert [row["source_id"] for row in index.network.list_pending(c)] == [item["id"]]
    assert approval_post(files, c, form).status_code == 303
    assert len(fake_lightrag.inserted) == 2
    for target in (other, c):
        assert index.status(target)["documents"][0]["source_id"] == item["id"]
    assert not index.status(departing)["documents"]


def test_failed_unlink_release_rolls_back_votes_and_membership(incremental, network_db, fake_lightrag):
    files, index, a, b, lib = incremental
    item = uploaded(files, lib, "rollback.md", b"Rollback specimen.")
    vote = index.network.approve(a, lib, item["id"], item["version"])
    with network_db.admin_connect() as conn:
        conn.execute("""CREATE FUNCTION deny_unlink_release() RETURNS trigger LANGUAGE plpgsql AS $$
            BEGIN RAISE EXCEPTION 'release refused'; END $$""")
        conn.execute("""CREATE CONSTRAINT TRIGGER deny_release AFTER UPDATE ON network_source_activation
            DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION deny_unlink_release()""")
    assert approval_post(files, b, {}, f"libraries/{lib}/remove").status_code >= 500
    assert [m["library_id"] for m in index.network.list_libraries(b)] == [lib]
    assert [m["source_id"] for m in index.network.list_pending(b)] == [item["id"]]
    assert index.network.locate(a, lib, source_id=item["id"]) == vote
    assert not index.network.source_approval(lib, item["id"], item["version"])["effective"]
    assert not fake_lightrag.inserted


def test_concurrent_unlinks_do_not_release_an_expired_source(incremental, fake_lightrag, network_db):
    files, index, a, b, lib = incremental
    valid = uploaded(files, lib, "usable.md", b"Current surviving observation.")
    expired = uploaded(files, lib, "expired.md", b"Obsolete observation.")
    for item in (valid, expired):
        index.network.approve(a, lib, item["id"], item["version"])
    assert files.post(f"{COLLECTION}/{lib}/sources/{expired['id']}/expire", json={}).status_code == 200
    barrier = threading.Barrier(2)

    def unlink():
        barrier.wait(5)
        return index.remove_library(b, lib)["removed"]

    with ThreadPoolExecutor(2) as workers:
        results = [workers.submit(unlink) for _ in range(2)]
        assert sorted(task.result(15) for task in results) == [False, True]
    assert len(fake_lightrag.inserted) == 1
    assert "Current surviving observation." in fake_lightrag.inserted[0]["text"]
    with network_db.admin_connect() as conn:
        receipts = dict(
            conn.execute(
                "SELECT source_id, snapshot IS NOT NULL FROM network_source_activation WHERE library_id=%s",
                (lib,),
            )
        )
    assert receipts == {valid["id"]: True, expired["id"]: False}


@pytest.mark.parametrize("scenario", ["final-vote", "processing-failure", "cleanup-failure", "unlink"])
def test_final_source_updates_published_437_wiki_and_relations(
    incremental, fake_lightrag, monkeypatch, scenario
):
    files, index, a, b, lib = incremental
    samples = Path(__file__).parent / "samples" / "437"
    monkeypatch.setattr(files_api, "today", lambda: date(2026, 12, 25))
    old = uploaded(files, lib, "heating-notes.md", (samples / "heating-notes.md").read_bytes())
    for member in (a, b):
        index.network.approve(member, lib, old["id"], old["version"])
    pending = uploaded(
        files, lib, "heating-maintenance.md", (samples / "heating-maintenance.md").read_bytes()
    )
    path = "wiki/concepts/chengchuan-night-heating-maintenance.md"
    library = index.libraries.get(lib)
    garden = created_library(files, "garden")["id"]
    other_source = uploaded(files, garden, "heating-maintenance.md", b"# Garden\n\ngardenappr437c.\n")
    for member in (a, b):
        index.network.select_library(member, garden)
    other_wiki = "wiki/topics/power.md"
    quote = (samples / "heating-notes.md").read_text().splitlines()[2]
    apply_article(
        library,
        other_wiki,
        "Power",
        article_body("Power", "Existing observation.[^k1]", [old["path"]]),
        [old["path"]],
        citations=[("k1", quote, old["path"])],
        relations=[
            {
                "subject": "other-station",
                "subject_type": "place",
                "verb": "located-in",
                "object": "other-region",
                "object_type": "place",
                "evidence": "k1",
            }
        ],
    )
    # A locally approved third source cannot release another article in the same personal library.
    third = uploaded(files, lib, "third.md", b"# Third\n\nAnother pending source.\n")
    published = (samples / Path(path).name).read_bytes()
    third_wiki = "wiki/concepts/still-waiting.md"
    invalid_wiki = "wiki/concepts/invalid-quotation.md"
    changes = {
        path: published,
        third_wiki: published.replace(b"sources: [", ('sources: ["' + third["path"] + '", ').encode(), 1),
        invalid_wiki: published.replace(b'[^k3]: "', b'[^k3]: "absent-quote ', 1),
    }
    changes["lore/relations.jsonl"] = relations_bytes(library, changes)
    library.apply(changes, "compile", "fixture: published two-source article from #437")
    for member in (a, b):
        initial = index.rebuild(member)
        assert initial["documents_total"] == 4, initial
    if scenario != "unlink":
        index.network.approve(a, lib, third["id"], third["version"])
    before = list(fake_lightrag.inserted)
    original_ids = {
        member: {
            d["file_source"]: d["document_id"]
            for d in index.status(member)["documents"]
            if d["kind"] != "relations"
        }
        for member in (a, b)
    }
    if scenario == "cleanup-failure":
        fake_lightrag.fail_delete = True
    if scenario == "processing-failure":
        fake_lightrag.fail_processing_if_text_contains = "concept-relation: 聚热阵列 part-of"

    vote = {"library_id": lib, "source_id": pending["id"], "version": pending["version"]}
    assert approval_post(files, a, vote).status_code == 303
    assert fake_lightrag.inserted == before
    if scenario == "unlink":
        assert index.remove_library(b, lib)["removed"]
        targets = [a]
    else:
        assert approval_post(files, b, vote).status_code == 303
        targets = [a, b]
    if scenario in ("processing-failure", "cleanup-failure"):
        fake_lightrag.fail_delete = False
        fake_lightrag.fail_processing_if_text_contains = None
        for member in targets:
            docs = index.status(member)["documents"]
            errors = [d for d in docs if d["error"] or d["cleanup_error"]]
            assert len(errors) == 1 and errors[0]["kind"] == "relations"
            assert errors[0]["error" if scenario == "processing-failure" else "cleanup_error"]
            assert any(
                d["kind"] == "relations" and d["status"] == "processed" and not d["deleted_at"] for d in docs
            )
            raw = next(d for d in docs if d["source_id"] == other_source["id"])
            script_one = {
                "file_path": raw["file_source"],
                "content": "gardenappr437c.",
                "chunk_id": "garden-chunk",
            }
            fake_lightrag.script_query({"chunks": [script_one]})
            materials = NetworkQueryService(index.conninfo, index.libraries, index.lightrag).materials(
                member, "gardenappr437c"
            )
            assert [draft.excerpt["source_id"] for _, draft in materials["evidence"]] == [other_source["id"]]
            attempts = len(fake_lightrag.inserted)
            assert approval_post(files, member, vote, "retry-source").status_code == 303
            if scenario == "processing-failure":
                assert len(fake_lightrag.inserted) == attempts + 1
                assert "concept-relation:" in fake_lightrag.inserted[-1]["text"]
            else:
                assert len(fake_lightrag.inserted) == attempts
    for member in targets:
        documents = [d for d in index.status(member)["documents"] if not d["deleted_at"]]
        assert {(d["kind"], d["path"]) for d in documents} == {
            ("raw", old["path"]),
            ("raw", pending["path"]),
            ("wiki", path),
            ("wiki", other_wiki),
            ("raw", other_source["path"]),
            ("relations", "lore/relations.jsonl"),
        }
        assert all(d["status"] == "processed" for d in documents)
        assert {
            d["file_source"]: d["document_id"] for d in documents if d["file_source"] in original_ids[member]
        } == original_ids[member]
        assert len(documents) == 6
        relation = next(d["file_source"] for d in documents if d["kind"] == "relations")
        text = next(entry["text"] for entry in fake_lightrag.inserted if entry["file_source"] == relation)
        assert text.count("concept-relation:") == 4 and "other-station located-in other-region" in text
        article = next(d for d in documents if d["path"] == path)
        wiki_chunk = {
            "file_path": article["file_source"],
            "content": index.libraries.get(lib).article(path),
            "chunk_id": "wiki-chunk",
        }
        fake_lightrag.script_query(
            {"chunks": [wiki_chunk, {"file_path": relation, "content": text, "chunk_id": "relations-chunk"}]}
        )
        traced = NetworkQueryService(index.conninfo, index.libraries, index.lightrag).materials(
            member, "mainpending437b"
        )
        assert {draft.excerpt["source_id"] for kind, draft in traced["evidence"] if kind == "E"} == {
            old["id"],
            pending["id"],
        }
        assert any(kind == "A" for kind, _ in traced["evidence"])
        assert any(item["reason"] == "unverifiable-document" for item in traced["rejected"])
        assert "part-of" in text and pending["path"] in text
    after = list(fake_lightrag.inserted)
    assert len(after) == len(before) + len(targets) * 3 + (2 if scenario == "processing-failure" else 0)
    for member in targets:
        assert approval_post(files, member, vote, "retry-source").status_code == 303
    assert fake_lightrag.inserted == after


def test_final_unlink_from_the_page_never_dispatches_to_the_departed_network(incremental, fake_lightrag):
    files, index, a, b, lib = incremental
    old = submit_source(files, index, a, b, lib, "earlier")
    index.index_source(*old)
    assert index.remove_library(b, lib)["removed"]
    valid = uploaded(files, lib, "later.md", b"Later rainwater sample.")
    denied = uploaded(files, lib, "denied.md", b"Rejected rainwater sample.")
    rejection = index.network.reject(a, lib, denied["id"], denied["version"], "invalid sample")
    form = {"library_id": lib, "source_id": valid["id"], "version": valid["version"]}
    assert [d["source_id"] for d in index.query(a, "rainwater")["documents"]] == [old[2]]
    count = len(fake_lightrag.inserted)
    route = f"libraries/{lib}/remove"
    for _ in range(2):
        assert approval_post(files, a, {}, route).status_code == 303
        assert index.network.source_approval(lib, valid["id"], valid["version"]) == {
            "effective": True,
            "network_ids": [],
        }
        assert index.query(a, "rainwater")["documents"] == []
    assert approval_post(files, a, form).status_code == 409
    assert approval_post(files, a, form, "reject", reason="late refusal").status_code == 409
    assert index.network.source_rejection(lib, denied["id"]) == rejection
    assert len(fake_lightrag.inserted) == count


def test_selecting_libraries_updates_only_new_effective_items(incremental, fake_lightrag, monkeypatch):
    files, index, a, b, shared = incremental
    target = index.network.create_network("first selection")["id"]
    samples = Path(__file__).parent / "samples" / "437"
    monkeypatch.setattr(files_api, "today", lambda: date(2026, 12, 25))
    first = created_library(files, "heating")["id"]
    raws = [
        uploaded(files, first, name, (samples / name).read_bytes())
        for name in ("heating-maintenance.md", "heating-notes.md")
    ]
    article = "wiki/concepts/chengchuan-night-heating-maintenance.md"
    changes = {article: (samples / Path(article).name).read_bytes()}
    library = index.libraries.get(first)
    changes["lore/relations.jsonl"] = relations_bytes(library, changes)
    library.apply(changes, "compile", "published synthetic heating article")

    def select(lib):
        return approval_post(files, target, {"library_id": lib}, "libraries")

    rebuilds = []
    rebuild = index.rebuild

    def counted(network_id):
        rebuilds.append(network_id)
        return rebuild(network_id)

    monkeypatch.setattr(index, "rebuild", counted)
    empty = created_library(files, "empty")["id"]
    assert select(empty).status_code == 303
    assert index.status(target)["latest_build"] is None
    assert select(first).status_code == 303
    original = index.status(target)["documents"]
    assert {(d["kind"], d["path"]) for d in original} == {
        *(("raw", raw["path"]) for raw in raws),
        ("wiki", article),
        ("relations", "lore/relations.jsonl"),
    }
    ids = {d["document_id"] for d in original}
    assert len(ids) == len(fake_lightrag.inserted) == 4
    valid = submit_source(files, index, a, b, shared, "newlibrary")
    pending = uploaded(files, shared, "waiting.md", b"Pending source private text.")
    refused = uploaded(files, shared, "refused.md", b"Refused source private text.")
    index.network.reject(a, shared, refused["id"], refused["version"], "Test refusal")
    expired = uploaded(files, shared, "expired.md", b"Expired private text.")
    assert files.post(f"{COLLECTION}/{shared}/sources/{expired['id']}/expire", json={}).status_code == 200
    blocked_path = "wiki/topics/waiting.md"
    apply_article(
        index.libraries.get(shared),
        blocked_path,
        "Pending",
        article_body("Pending", "Blocked observation.[^k1]", [pending["path"]]),
        [pending["path"]],
        citations=[("k1", "Pending source private text.", pending["path"])],
        relations=[
            {
                "subject": "awaiting",
                "subject_type": "place",
                "verb": "located-in",
                "object": "testing",
                "object_type": "place",
                "evidence": "k1",
            }
        ],
    )
    fake_lightrag.block_track = "insert_0005"
    with ThreadPoolExecutor(1) as worker:
        append = worker.submit(select, shared)
        try:
            assert fake_lightrag.track_entered.wait(10)
            assert {
                d["item_key"]
                for d in index.query(target, "heating arrayappr437a mainpending437b")["documents"]
            } == {d["item_key"] for d in original}
        finally:
            fake_lightrag.release_track.set()
        assert append.result(15).status_code == 303
    assert select(shared).status_code == approval_post(files, target, {}, "refresh").status_code == 303
    docs = index.status(target)["documents"]
    assert ids == {d["document_id"] for d in docs if d["library_id"] == first}
    assert [d["source_id"] for d in docs if d["library_id"] == shared] == [valid[2]]
    assert pending["id"] in {m["source_id"] for m in index.network.list_pending(target)}
    assert len(fake_lightrag.inserted) == 5 and not fake_lightrag.deleted and not rebuilds
    assert approval_post(files, target, {}, "rebuild").status_code == 303
    assert rebuilds == [target] and index.status(target)["latest_build"]["generation"] == 2


@pytest.mark.parametrize("interruption", ["retry", "unlink", "rollback"])
def test_first_selection_is_committed_and_retries_individual_items(
    incremental, fake_lightrag, network_db, monkeypatch, interruption
):
    files, index, target, _other, _lib = incremental
    lib = created_library(files, "measurements")["id"]
    good = uploaded(files, lib, "kept.md", b"Gauge certified measurement.")
    other = uploaded(files, lib, "trial.md", b"Calibration trial measurement.")
    if interruption == "rollback":
        with network_db.admin_connect() as conn:
            conn.execute("""CREATE FUNCTION refuse_selection() RETURNS trigger LANGUAGE plpgsql AS
                $$ BEGIN RAISE EXCEPTION 'selection failed'; END $$""")
            conn.execute("""CREATE CONSTRAINT TRIGGER refuse_selection AFTER INSERT ON network_library
                DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION refuse_selection()""")
        response = approval_post(files, target, {"library_id": lib}, "libraries")
        assert response.status_code >= 500
        assert lib not in {row["library_id"] for row in index.network.list_libraries(target)}
        assert index.status(target)["latest_build"] is None and not fake_lightrag.inserted
        return
    if interruption == "unlink":
        submitted, resume = threading.Event(), threading.Event()
        wait = index.lightrag.wait_processed

        def delayed_wait(*args, **kwargs):
            result = wait(*args, **kwargs)
            submitted.set()
            assert resume.wait(10)
            return result

        monkeypatch.setattr(index.lightrag, "wait_processed", delayed_wait)
        with ThreadPoolExecutor(1) as worker:
            selecting = worker.submit(approval_post, files, target, {"library_id": lib}, "libraries")
            try:
                assert submitted.wait(10)
                removal = index.remove_library(target, lib)
                assert removal["removed"] and [d["status"] for d in removal["cleanup"]] == ["deleted"]
            finally:
                resume.set()
            assert selecting.result(15).status_code == 303
        assert index.status(target)["documents"] == []
        assert len(fake_lightrag.inserted) == 1 and not fake_lightrag.docs
        return
    fake_lightrag.fail_processing_if_text_contains = "Calibration trial"
    assert approval_post(files, target, {"library_id": lib}, "libraries").status_code == 303
    docs = {d["source_id"]: d for d in index.status(target)["documents"]}
    assert docs[other["id"]]["error"] and docs[good["id"]]["status"] == "processed"
    page = files.get(f"/page/networks/{target}")
    assert page.text.count(f"/networks/{target}/retry-source") == 1
    assert "失败原因" in page.text
    attempts = len(fake_lightrag.inserted)
    fake_lightrag.fail_processing_if_text_contains = None
    retry = {"library_id": lib, "source_id": other["id"], "version": other["version"]}
    assert approval_post(files, target, retry, "retry-source").status_code == 303
    assert len(fake_lightrag.inserted) == attempts + 1
    final = {d["source_id"]: d for d in index.status(target)["documents"]}
    assert final[good["id"]]["document_id"] == docs[good["id"]]["document_id"]
    assert all(d["status"] == "processed" for d in final.values())


@pytest.mark.parametrize("cleanup_confirmed", [True, False])
def test_reselect_uses_a_new_receipt_only_after_confirmed_cleanup(
    incremental, fake_lightrag, cleanup_confirmed
):
    files, index, net, second, existing = incremental
    keep = submit_source(files, index, net, second, existing, "preserved")
    kept_doc = index.index_source(*keep)
    lib = created_library(files, "returning")["id"]
    raw = uploaded(files, lib, "return.md", b"Synthetic returning gauge.")
    select = {"library_id": lib}
    assert approval_post(files, net, select, "libraries").status_code == 303
    first = next(d for d in index.status(net)["documents"] if d["library_id"] == lib)
    retry = {**select, "source_id": raw["id"], "version": raw["version"]}
    for _ in range(2):
        fake_lightrag.fail_delete = not cleanup_confirmed
        removal = index.remove_library(net, lib)
        assert [d["status"] for d in removal["cleanup"]] == ["deleted" if cleanup_confirmed else "failed"]
        attempts = len(fake_lightrag.inserted)
        assert approval_post(files, net, select, "libraries").status_code == 303
        assert approval_post(files, net, select, "libraries").status_code == 303
        all_docs = index.status(net)["documents"]
        assert [d["document_id"] for d in all_docs if d["library_id"] == existing] == [
            kept_doc["document_id"]
        ]
        assert sum(d["file_source"] == kept_doc["file_source"] for d in fake_lightrag.inserted) == 1
        docs = [d for d in all_docs if d["library_id"] == lib]
        if not cleanup_confirmed:
            assert len(fake_lightrag.inserted) == attempts
            assert len(docs) == 1 and docs[0]["cleanup_error"] and not docs[0]["deleted_at"]
            assert docs[0]["document_id"] == first["document_id"]
            assert approval_post(files, net, retry, "retry-source").status_code >= 400
            assert len(fake_lightrag.inserted) == attempts
            return
        assert approval_post(files, net, retry, "retry-source").status_code == 303
        assert len(fake_lightrag.inserted) == attempts + 1
        active = [d for d in docs if not d["deleted_at"]]
        assert len(active) == 1 and active[0]["document_id"] != first["document_id"]
        assert len({d["document_id"] for d in docs}) == len(docs) == attempts
        assert {d["document_id"] for d in docs if d["deleted_at"]} == set(fake_lightrag.deleted)
        assert [d["file_source"] for d in index.query(net, "returning")["documents"]] == [
            active[0]["file_source"]
        ]


@pytest.mark.parametrize("basis", ["initial-selection", "manual-votes"])
@pytest.mark.parametrize("busy", [False, True])
def test_reinstatement_keeps_only_current_members_admission(
    incremental, fake_lightrag, network_db, basis, busy
):
    files, index, a, b, lib = incremental
    service = index.network
    if basis == "initial-selection":
        lib = created_library(files, "observatory")["id"]
    raw = uploaded(files, lib, "gauge.md", b"Returning synthetic gauge.", reason="initial season")
    key = lib, raw["id"], raw["version"]
    vote = dict(zip(("library_id", "source_id", "version"), key, strict=True))
    for net in (a, b):
        if basis == "initial-selection":
            assert approval_post(files, net, {"library_id": lib}, "libraries").status_code == 303
        else:
            assert approval_post(files, net, vote).status_code == 303
    url = f"{COLLECTION}/{lib}/sources/{raw['id']}"
    assert service.source_approval(*key)["effective"]
    if busy:
        fake_lightrag.busy_delete_responses = 2
    assert files.post(url + "/expire", json={"reason": "season ended"}).status_code == 200
    assert len(fake_lightrag.deleted) == (0 if busy else 2)
    c = service.create_network("joined in winter")["id"]
    assert approval_post(files, c, {"library_id": lib}, "libraries").status_code == 303
    assert service.locate(c, lib, source_id=raw["id"]) is None
    before = list(fake_lightrag.inserted)
    restored = files.post(url + "/reinstate", json={})
    assert restored.status_code == 200 and restored.json()["source"]["status"] == "current"
    assert service.source_approval(*key) == {"effective": False, "network_ids": []}
    assert fake_lightrag.inserted == before
    preview = files.get(f"/page/libraries/{lib}/view", params={"path": raw["path"]})
    assert preview.status_code == 200 and "Returning synthetic gauge." in preview.text
    assert [m["source_id"] for m in service.list_pending(c)] == [raw["id"]]
    for net in (a, b):
        # Re-selecting an existing member during a restored round preserves its verified grant.
        service.select_library(net, lib)
        assert service.locate(net, lib, source_id=raw["id"])["status"] == "approved"
    progress = service.pending_vote_progress(a)[key]
    assert progress == {"total": 3, "waiting": ["joined in winter"]}
    assert approval_post(files, c, vote).status_code == 303
    assert service.source_approval(*key) == {"effective": True, "network_ids": sorted([a, b, c])}
    if busy:
        assert len(fake_lightrag.inserted) == len(before) + 1
    else:
        assert len(fake_lightrag.inserted) == len(before) + 3
    assert files.post(url + "/reinstate", json={}).status_code == 409
    assert approval_post(files, c, vote).status_code == 303
    if busy:
        assert len(fake_lightrag.inserted) == len(before) + 1
    else:
        assert len(fake_lightrag.inserted) == len(before) + 3
    with network_db.admin_connect() as conn:
        manual = dict(
            conn.execute(
                "SELECT network_id::text, explicit_vote FROM network_source WHERE source_id=%s", (raw["id"],)
            )
        )
    assert manual == {a: basis == "manual-votes", b: basis == "manual-votes", c: True}


@pytest.mark.parametrize("state", ["unchanged", "partial", "refused", "unverified-receipt", "edited-body"])
def test_reinstate_validates_the_original_before_reusing_admission(
    incremental, network_db, fake_lightrag, state
):
    files, index, a, b, lib = incremental
    service = index.network
    other = submit_source(files, index, a, b, lib, "other")
    preserved = index.index_source(*other)
    raw = uploaded(files, lib, "return.md", b"Returning station record.")
    key = lib, raw["id"], raw["version"]
    url = f"{COLLECTION}/{lib}/sources/{raw['id']}"
    service.approve(a, *key)
    if state == "refused":
        service.reject(b, *key, "incomplete review")
    elif state != "partial":
        service.approve(b, *key)
    assert files.post(url + "/expire", json={}).status_code == 200
    if state == "unverified-receipt":
        with network_db.admin_connect() as conn:
            conn.execute(
                "UPDATE network_source_activation SET snapshot = '{}' WHERE source_id = %s", (raw["id"],)
            )
    if state == "edited-body":
        library = index.libraries.get(lib)
        changed = library.read_bytes(raw["path"]).replace(
            b"Returning station record.", b"Different station record."
        )
        library.apply({raw["path"]: changed}, "sync", "sample external change")
    before = list(fake_lightrag.inserted)
    result = files.post(url + "/reinstate", json={})
    if state in ("edited-body", "refused"):
        assert result.status_code == 409
        assert index.libraries.get(lib).record(raw["id"])["status"] == "expired"
    else:
        assert result.status_code == 200, result.text
    assert service.source_approval(*key)["effective"] is (state == "unchanged")
    if state == "unchanged":
        assert len(fake_lightrag.inserted) == len(before) + 2
    else:
        assert fake_lightrag.inserted == before
    if state == "partial":
        assert service.locate(a, lib, source_id=raw["id"])["status"] == "approved"
        assert [r["source_id"] for r in service.list_pending(b)] == [raw["id"]]
    if state == "unverified-receipt":
        for net in (a, b):
            assert [r["source_id"] for r in service.list_pending(net)] == [raw["id"]]
    docs = index.status(a)["documents"]
    assert [d["document_id"] for d in docs if d["source_id"] == other[2]] == [preserved["document_id"]]


@pytest.mark.parametrize("change", ["same", "position-map", "original"])
def test_reinstate_checks_extracted_positions_and_the_original(incremental, fake_lightrag, change):
    files, index, a, b, lib = incremental
    first = uploaded(files, lib, "same.html", b"<p>Winter gauge</p>\n<p>Spring gauge</p>\n")
    key = lib, first["id"], first["version"]
    for net in (a, b):
        index.network.approve(net, *key)
    url = f"{COLLECTION}/{lib}/sources/{first['id']}"
    assert files.post(url + "/expire", json={}).status_code == 200
    second = uploaded(files, lib, "same.html", b"<p>New observations</p>\n")
    assert first["id"] != second["id"]
    library = index.libraries.get(lib)
    if change == "position-map":
        path = first["path"].replace("raw/", "lore/sources/").removesuffix(".md") + ".json"
        positions = json.loads(library.read_bytes(path))
        positions["source_lines"] = [
            line + 1 if line is not None else None for line in positions["source_lines"]
        ]
        library.apply({path: json.dumps(positions).encode()}, "sync", "shifted source positions")
    if change == "original":
        path = f"lore/originals/{first['id']}.html"
        library.apply({path: b"<p>Different source.</p>"}, "sync", "changed original bytes")
    response = files.post(url + "/reinstate", json={})
    assert response.status_code == {"same": 200, "position-map": 409, "original": 500}[change]
    assert index.network.source_approval(*key)["effective"] is (change == "same")
    assert len(fake_lightrag.inserted) == (2 if change == "same" else 0)
    for net in (a, b):
        assert [m["source_id"] for m in index.network.list_pending(net)] == [second["id"]]


def indexed_observations(incremental, fake_lightrag):
    files, index, a, b, lib = incremental
    library = index.libraries.get(lib)
    for title in ("north", "south"):
        _, _, sid, snapshot = submit_source(files, index, a, b, lib, title)
        if title == "north":
            removed = sid
        path = snapshot["path"]
        apply_article(
            library,
            f"wiki/topics/{title}.md",
            title,
            article_body(title, f"{title} rainfall.[^k1]", [path]),
            [path],
            citations=[("k1", f"Measure {title} rainwater.", path)],
            relations=[
                dict(
                    subject=title,
                    subject_type="place",
                    verb="has",
                    object="rain",
                    object_type="event",
                    evidence="k1",
                )
            ],
        )
    for network in (a, b):
        index.update_selected(index.network.list_mappings(network))
    assert len(fake_lightrag.docs) == 10
    kept = {key for key, doc in fake_lightrag.docs.items() if "north" not in doc["text"]}
    assert len(kept) == 4
    return removed, kept


@pytest.mark.parametrize("action", ["expire", "remove"])
def test_invalidated_source_cleans_both_networks_and_preserves_other_relations(
    incremental, fake_lightrag, action
):
    files, index, a, b, lib = incremental
    removed, kept = indexed_observations(incremental, fake_lightrag)
    response = files.post(f"{COLLECTION}/{lib}/sources/{removed}/{action}", json={})
    assert response.status_code == 200, response.text
    assert len(fake_lightrag.docs) == 6, response.json()
    assert kept <= fake_lightrag.docs.keys()
    assert len(fake_lightrag.deleted) == 6
    assert all("north" not in d["text"] for d in fake_lightrag.docs.values())
    for network in (a, b):
        result = index.status(network)
        assert result["state"] == "ready" and result["generation"] == 1
        docs = [d for d in result["documents"] if not d["deleted_at"]]
        assert result["latest_build"]["documents_succeeded"] == result["latest_build"]["documents_total"] == 3
        assert sorted(d["kind"] for d in docs) == ["raw", "relations", "wiki"]
        summary = next(d for d in docs if d["kind"] == "relations")
        assert "south has rain" in fake_lightrag.docs[summary["document_id"]]["text"]


@pytest.mark.parametrize("reinstate", [False, True])
def test_invalidated_source_retries_only_unconfirmed_copy_unless_reinstated(
    incremental, fake_lightrag, reinstate
):
    files, index, a, b, lib = incremental
    first = submit_source(files, index, a, b, lib, "first")
    other = submit_source(files, index, a, b, lib, "other")
    for network in (a, b):
        index.update_selected(index.network.list_mappings(network))
    failed = index.index_source(*first)
    remote = fake_lightrag.docs[failed["document_id"]]
    original = remote["text"]
    remote["text"] = "unrelated document with the same filename"
    url = f"{COLLECTION}/{lib}/sources/{first[2]}"
    response = files.post(url + "/expire", json={})
    assert response.status_code == 200
    result = response.json()
    assert len(result["warnings"]) == 1 and a in result["warnings"][0]
    assert len(fake_lightrag.deleted) == 1 and failed["document_id"] in fake_lightrag.docs
    doc = next(d for d in index.status(a)["documents"] if d["source_id"] == first[2])
    assert doc["cleanup_error"] and doc["cleanup_ms"] >= 0 and not doc["deleted_at"]
    remote["text"] = original
    query = NetworkQueryService(index.conninfo, index.libraries, index.lightrag)
    for member in (a, b):
        docs = index.status(member)["documents"]
        fake_lightrag.script_query(
            {
                "chunks": [
                    {
                        "file_path": d["file_source"],
                        "content": library_text["text"],
                        "chunk_id": d["item_key"],
                    }
                    for d in docs
                    if (library_text := fake_lightrag.docs.get(d["document_id"]))
                ]
            }
        )
        assert [e.excerpt["source_id"] for _, e in query.materials(member, "rain")["evidence"]] == [other[2]]
    assert len(fake_lightrag.inserted) == 4
    if reinstate:
        assert files.post(url + "/reinstate", json={}).status_code == 200
        # Only the network whose deletion succeeded needs a replacement.
        (replacement,) = [
            d for d in index.status(b)["documents"] if not d["deleted_at"] and d["source_id"] == first[2]
        ]
        assert fake_lightrag.inserted[-1]["doc_id"] == replacement["document_id"]
    restarted = NetworkIndexService(index.conninfo, index.libraries, index.lightrag)
    assert restarted.cleanup_source(result) == []
    assert restarted.cleanup_source(result) == []
    assert (failed["document_id"] in fake_lightrag.docs) is reinstate
    assert len(fake_lightrag.deleted) == (1 if reinstate else 2)
    assert len(fake_lightrag.inserted) == (5 if reinstate else 4)


def test_invalidated_source_rechecks_reinstatement_after_track_lookup(
    incremental, fake_lightrag, monkeypatch
):
    files, index, a, b, lib = incremental
    args = submit_source(files, index, a, b, lib, "back-again")
    doc = index.index_source(*args)
    url = f"{COLLECTION}/{lib}/sources/{args[2]}"
    lookup = index.lightrag.track_status

    def restore(track_id, **kwargs):
        result = lookup(track_id, **kwargs)
        monkeypatch.setattr(index.lightrag, "track_status", lookup)
        assert files.post(url + "/reinstate", json={}).status_code == 200
        return result

    monkeypatch.setattr(index.lightrag, "track_status", restore)
    expired = files.post(url + "/expire", json={})
    assert expired.status_code == 200 and expired.json()["warnings"]
    assert not fake_lightrag.deleted
    assert doc["document_id"] in fake_lightrag.docs
    verify = NetworkQueryService(index.conninfo, index.libraries, index.lightrag).graph_verifier(a)
    assert verify(doc["file_source"])


@pytest.mark.parametrize("replay", [False, True])
def test_invalidated_source_busy_must_not_delete_reinstated_copy(
    incremental, fake_lightrag, monkeypatch, replay
):
    files, index, a, b, lib = incremental
    x = index.index_source(*submit_source(files, index, a, b, lib, "xret"))
    y = index.index_source(*submit_source(files, index, a, b, lib, "ykept"))
    query = NetworkQueryService(index.conninfo, index.libraries, index.lightrag)
    url = f"{COLLECTION}/{lib}/sources/{x['source_id']}"

    def evidence():
        return {e.excerpt["source_id"] for _, e in query.materials(a, "rainwater")["evidence"]}

    if replay:
        fake_lightrag.fail_delete = True
        result = files.post(url + "/expire", json={}).json()
        assert result["warnings"] and evidence() == {y["source_id"]}
        fake_lightrag.fail_delete = False

    fake_lightrag.busy_delete_responses = 1
    request = index.lightrag._request
    deletes = []

    def reinstate_after_busy(method, path, *args, **kwargs):
        response = request(method, path, *args, **kwargs)
        if method == "DELETE":
            deletes.append(response["status"])
            if response["status"] == "busy":
                assert evidence() == {y["source_id"]}
                assert files.post(url + "/reinstate", json={}).status_code == 200
                assert query.graph_verifier(a)(x["file_source"])
        return response

    # The DELETE holds the track lock. Commit reinstatement during busy, then dispatch
    # its index work once the DELETE has returned and released the lock.
    releases = []
    update = index.update_activated
    monkeypatch.setattr(index, "update_activated", releases.append)
    monkeypatch.setattr(index.lightrag, "_request", reinstate_after_busy)
    if replay:
        warnings = index.cleanup_source(result)
    else:
        result = files.post(url + "/expire", json={}).json()
        warnings = result["warnings"]
    assert deletes == ["busy"]
    assert warnings and index.cleanup_source(result) == []
    assert set(fake_lightrag.docs) == {x["document_id"], y["document_id"]}
    assert evidence() == {x["source_id"], y["source_id"]}
    assert all(d["deleted_at"] is None for d in index.status(a)["documents"])
    (release,) = releases
    update(release)
    (other,) = index.status(b)["documents"]
    assert other["source_id"] == x["source_id"]
    assert index.cleanup_source(result) == [] and deletes == ["busy"]
    assert set(fake_lightrag.docs) == {x["document_id"], y["document_id"], other["document_id"]}


def test_invalidated_source_busy_replay_checks_owner_before_deleting(incremental, fake_lightrag):
    files, index, a, b, lib = incremental
    x = index.index_source(*submit_source(files, index, a, b, lib, "xret"))
    y = index.index_source(*submit_source(files, index, a, b, lib, "ykept"))
    fake_lightrag.busy_delete_responses = 1
    result = files.post(f"{COLLECTION}/{lib}/sources/{x['source_id']}/expire", json={}).json()
    assert result["warnings"] and not fake_lightrag.deleted

    remote = fake_lightrag.docs[x["document_id"]]
    remote["file_source"] = y["file_source"]
    assert index.cleanup_source(result) and not fake_lightrag.deleted
    remote["file_source"] = x["file_source"]
    assert index.cleanup_source(result) == []
    assert fake_lightrag.deleted == [x["document_id"]]
    assert set(fake_lightrag.docs) == {y["document_id"]}


def test_rebuild_publishes_last_votes_during_cleanup_and_catchup(incremental, fake_lightrag, monkeypatch):
    files, index, a, b, lib = incremental
    _, _, anchor, _ = submit_source(files, index, a, b, lib, "anchor")
    for net in (a, b):
        index.update_selected(index.network.list_mappings(net))
    votes = []
    for title in ("late", "latest"):
        src = uploaded(files, lib, title + ".md", f"{title} rainwater.\n".encode())
        vote = {"library_id": lib, "source_id": src["id"], "version": src["version"]}
        assert approval_post(files, a, vote).status_code == 303
        votes.append(vote)

    cleanup = index._delete_older_documents
    wait = index.lightrag.wait_processed

    def after_cleanup(*args):
        result = cleanup(*args)
        assert approval_post(files, b, votes[0]).status_code == 303
        monkeypatch.setattr(index.lightrag, "wait_processed", during_catchup)
        return result

    def during_catchup(*args, **kwargs):
        monkeypatch.setattr(index.lightrag, "wait_processed", wait)
        assert approval_post(files, b, votes[1]).status_code == 303
        return wait(*args, **kwargs)

    monkeypatch.setattr(index, "_delete_older_documents", after_cleanup)
    report = index.rebuild(a)
    assert report["status"] == "succeeded" and report["generation"] == 2
    assert report["documents_total"] == report["documents_succeeded"] == 3
    assert len(fake_lightrag.inserted) == 7 and len(fake_lightrag.docs) == 6
    query = NetworkQueryService(index.conninfo, index.libraries, index.lightrag)
    expected = sorted([anchor, *(v["source_id"] for v in votes)])
    for net in (a, b):
        docs = [d for d in index.status(net)["documents"] if not d["deleted_at"]]
        assert sorted(d["source_id"] for d in docs) == expected
        assert all(fake_lightrag.docs[d["document_id"]]["track_id"] == d["track_id"] for d in docs)
        evidence = query.materials(net, "rainwater")["evidence"]
        assert sorted(e.excerpt["source_id"] for _, e in evidence) == expected


def test_rebuild_discards_expired_source_and_replaces_mixed_relations(
    incremental, fake_lightrag, monkeypatch
):
    files, index, a, b, lib = incremental
    removed, kept = indexed_observations(incremental, fake_lightrag)
    cleanup = index._delete_older_documents

    def expire(*args):
        assert files.post(f"{COLLECTION}/{lib}/sources/{removed}/expire", json={}).status_code == 200
        return cleanup(*args)

    monkeypatch.setattr(index, "_delete_older_documents", expire)
    report = index.rebuild(a)
    assert report["status"] == "succeeded" and report["generation"] == 2
    assert report["documents_total"] == report["documents_succeeded"] == 3
    assert len(kept.intersection(fake_lightrag.docs)) == 2  # B's south raw and Wiki never moved.
    assert len(fake_lightrag.docs) == 6
    assert all("north" not in d["text"] for d in fake_lightrag.docs.values())
    for net in (a, b):
        docs = [d for d in index.status(net)["documents"] if not d["deleted_at"]]
        assert sorted(d["kind"] for d in docs) == ["raw", "relations", "wiki"]
        assert all("south" in fake_lightrag.docs[d["document_id"]]["text"] for d in docs)


@pytest.mark.parametrize("change", ["reinstate", "wrong-owner"])
def test_rebuild_spares_restored_or_unverified_copy(incremental, fake_lightrag, monkeypatch, change):
    files, index, a, b, lib = incremental
    source = submit_source(files, index, a, b, lib, "back")
    for net in (a, b):
        index.update_selected(index.network.list_mappings(net))
    url = f"{COLLECTION}/{lib}/sources/{source[2]}"
    cleanup = index._delete_older_documents
    lookup = index.lightrag.track_status
    staged = {}

    def restore(track_id, **kwargs):
        result = lookup(track_id, **kwargs)
        if track_id == staged["track_id"]:
            monkeypatch.setattr(index.lightrag, "track_status", lookup)
            assert files.post(url + "/reinstate", json={}).status_code == 200
        return result

    def expire(*args):
        monkeypatch.setattr(index, "_delete_older_documents", cleanup)
        result = cleanup(*args)
        staged.update(fake_lightrag.inserted[-1])
        assert files.post(url + "/expire", json={}).status_code == 200
        if change == "reinstate":
            monkeypatch.setattr(index.lightrag, "track_status", restore)
        else:
            fake_lightrag.docs[staged["doc_id"]]["text"] = "another owner's document"
        return result

    monkeypatch.setattr(index, "_delete_older_documents", expire)
    report = index.rebuild(a)
    assert staged["doc_id"] in fake_lightrag.docs
    if change == "reinstate":
        assert report["status"] == "succeeded" and report["documents_succeeded"] == 1
        assert index.status(a)["documents"][0]["document_id"] == staged["doc_id"]
        assert len(fake_lightrag.docs) == 2
    else:
        assert report["status"] == "failed" and index.status(a)["state"] == "paused"
        assert index.rebuild(a)["status"] == "failed"
        assert staged["doc_id"] in fake_lightrag.docs
        fake_lightrag.docs[staged["doc_id"]]["text"] = staged["text"]
        assert index.rebuild(a)["status"] == "succeeded"
        assert not fake_lightrag.docs
