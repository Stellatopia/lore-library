"""Query materials, return to the source and answer with provenance (issue #151).

Real isolated PostgreSQL (a temporary database and least-privilege login per test over the test
migration authority) and real ``files`` storage in temporary directories. LightRAG and the model
endpoint are local HTTP stand-ins; no real LightRAG, Ollama, GLM, Docker or production data is
used. The stand-in mirrors LightRAG v1.5.8 response shapes from docs/technical/lightrag-357-real-run.md:
a flat ``file_source`` per document, chunks whose text drops one final newline, no line numbers,
and ``<SEP>``-joined document paths on cross-document entities and relationships.
"""

from __future__ import annotations

import hashlib
import json
import re
import secrets
import shlex
import threading
from contextlib import contextmanager
from datetime import date
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import quote, unquote
from uuid import UUID, uuid4

import psycopg
import pytest
from fastapi.testclient import TestClient
from network import sample_data
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo

from lore_library import files_api, files_ask, frontmatter, network_migrate
from lore_library.app import create_app
from lore_library.config import FILES
from lore_library.knowledge.llm import HttpModel
from lore_library.network.lightrag import LightRAGClient
from lore_library.network.query import (
    FAILED_ANSWER,
    INSUFFICIENT_ANSWER,
    UNAVAILABLE_ANSWER,
    NetworkQueryService,
)
from lore_library.network.rebuild import NetworkIndexService
from lore_library.network.service import NetworkService

COLLECTION = "/v1/libraries"
OCTET = {"Content-Type": "application/octet-stream"}
SAMPLE_DATE = date(2026, 12, 24)
TODAY = date(2026, 12, 25)
LIGHTRAG_KEY = "test-lightrag-key"
MODEL_KEY = "sk-synthetic-query-key"
CREDENTIAL_ENV = "LORE_LIBRARY_TOKEN_COMMAND"
WIKI_PATH = "wiki/topics/shared-topic.md"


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
    """In-memory stand-in for LightRAG v1.5.8's document and query HTTP API."""

    def __init__(self, api_key=LIGHTRAG_KEY):
        self.api_key = api_key
        self.lock = threading.RLock()
        self.docs = {}
        self.tracks = {}
        self.scripted = []
        self.on_query = None
        self.seen_keys = set()
        self.counter = 0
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

    def script(self, data):
        """Answer the next ``POST /query/data`` with ``data`` as the response ``data`` object."""
        self.scripted.append(
            {
                "status": "success",
                "message": "Query processed successfully",
                "data": data,
                "metadata": {"query_mode": "mix"},
            }
        )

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
        with self.lock:
            key = request.headers.get("X-API-Key")
            self.seen_keys.add(key)
            if self.api_key is not None and key != self.api_key:
                self._send(request, 401, {"detail": "invalid API key"})
                return
            path = request.path.split("?", 1)[0]
            if method == "POST" and path == "/documents/text":
                self._insert(request)
            elif method == "GET" and path.startswith("/documents/track_status/"):
                self._track(request, unquote(path.rsplit("/", 1)[-1]))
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
        file_source = raw_source.rsplit("/", 1)[-1]
        if any(doc["file_source"] == file_source for doc in self.docs.values()):
            self._send(request, 409, {"detail": "Document storage already contains this file_source"})
            return
        self.counter += 1
        track_id = f"insert_{self.counter:04d}"
        doc_id = "doc-" + hashlib.md5(file_source.encode()).hexdigest()
        self.docs[doc_id] = {"doc_id": doc_id, "file_source": file_source, "text": text, "track_id": track_id}
        self.tracks[track_id] = doc_id
        self._send(request, 200, {"status": "success", "message": "Text received", "track_id": track_id})

    def _track(self, request, track_id):
        doc = self.docs.get(self.tracks.get(track_id))
        if doc is None:
            self._send(request, 200, {"track_id": track_id, "documents": [], "total_count": 0})
            return
        self._send(
            request,
            200,
            {
                "track_id": track_id,
                "documents": [
                    {
                        "id": doc["doc_id"],
                        "status": "processed",
                        "error_msg": None,
                        "file_path": doc["file_source"],
                    }
                ],
                "total_count": 1,
            },
        )

    def _delete(self, request):
        payload = self._body(request)
        for doc_id in payload.get("doc_ids") or []:
            self.docs.pop(doc_id, None)
        self._send(request, 200, {"status": "deletion_started", "message": "deletion started"})

    def _query(self, request):
        hook, self.on_query = self.on_query, None
        if hook is not None:
            hook()
        if self.scripted:
            self._send(request, 200, self.scripted.pop(0))
            return
        payload = self._body(request)
        query = payload.get("query", "")
        tokens = re.findall(r"[A-Za-z0-9]{4,}", query)
        matched = [doc for doc in self.docs.values() if any(token in doc["text"] for token in tokens)]
        chunks, references, entities, relationships = [], [], [], []
        for index, doc in enumerate(sorted(matched, key=lambda one: one["file_source"]), 1):
            chunk_id = f"{doc['doc_id']}-chunk-000"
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
                    "description": f"entry {index}",
                    "source_id": chunk_id,
                    "file_path": doc["file_source"],
                }
            )
            relationships.append(
                {
                    "src_id": f"entity-{index}",
                    "tgt_id": "synthetic",
                    "description": f"relation {index}",
                    "source_id": chunk_id,
                    "file_path": doc["file_source"],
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


# -- local model endpoint HTTP stand-in --------------------------------------------------


class FakeModelServer:
    """OpenAI-compatible chat completion endpoint with scripted reply contents."""

    def __init__(self):
        self.script = []
        self.on_request = None
        self.received = []
        server = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                return

            def do_POST(self):
                raw = self.rfile.read(int(self.headers.get("Content-Length", "0")))
                server.received.append(
                    {
                        "path": self.path,
                        "headers": {name.lower(): value for name, value in self.headers.items()},
                        "body": json.loads(raw.decode("utf-8")) if raw else None,
                    }
                )
                hook, server.on_request = server.on_request, None
                if hook is not None:
                    hook()
                if not server.script:
                    payload = {"error": {"message": "no scripted reply"}}
                    status = 500
                else:
                    content = server.script.pop(0)
                    payload = {
                        "choices": [{"message": {"content": content}, "finish_reason": "stop"}],
                        "model": "test-model",
                        "usage": {"prompt_tokens": 11, "completion_tokens": 7, "total_tokens": 18},
                    }
                    status = 200
                body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._server.daemon_threads = True
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()

    @property
    def base_url(self):
        return f"http://127.0.0.1:{self._server.server_address[1]}"

    def say_answer(self, status="answered", answer="", missing=None):
        self.script.append(
            json.dumps({"status": status, "answer": answer, "missing": missing}, ensure_ascii=False)
        )

    def close(self):
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=5)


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


# -- synthetic files-storage world -------------------------------------------------------


class FakeQmd:
    """Minimal QMD command stand-in for personal-library search in the outage test."""

    def __init__(self):
        self.registered = {}
        self.results = {}

    def __call__(self, *args):
        if args[:2] == ("collection", "list"):
            return 0, ""
        if args[:2] == ("collection", "show"):
            name = args[2]
            if name in self.registered:
                return 0, f"collection {name}\n  Path: {self.registered[name]}\n"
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
            assert args[7] == "--"
            return 0, json.dumps(self.results.get((args[2], args[8]), [])[: int(args[4])])
        return 0, ""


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


class World:
    def __init__(self, client, root, runtime):
        self.client = client
        self.root = root
        self.runtime = runtime
        self.libraries = {}
        self.sources = {}


@contextmanager
def prepared_world(tmp_path, monkeypatch, *, qmd=None, model=None):
    monkeypatch.setattr(files_api, "today", lambda: SAMPLE_DATE)
    monkeypatch.setattr(files_ask, "today", lambda: SAMPLE_DATE)
    root = tmp_path / "libraries"
    root.mkdir()
    runtime = tmp_path / "runtime"
    options = {"qmd": qmd, "model": model}
    with TestClient(create_app(storage=FILES, library_root=root, runtime_dir=runtime, **options)) as client:
        world = World(client, root, runtime)
        for key in sample_data.LIBRARY_ORDER:
            meta = sample_data.LIBRARIES[key]
            library = created_library(client, meta["name"], meta["title"], meta["description"])
            world.libraries[key] = library
            world.sources[key] = {}
            for filename in sorted(sample_data.SAMPLE_FILES[key]):
                data = sample_data.sample_path(key, filename).read_bytes()
                parameters = {}
                if filename == "shared-notes.md":
                    if key == "a":
                        parameters = {"valid_from": "2026-12-01", "valid_until": "2026-12-31"}
                    else:
                        parameters = {"valid_until": "2027-01-15"}
                world.sources[key][filename] = uploaded(client, library["id"], filename, data, **parameters)
        yield world


def write_wiki_article(world, key):
    library = world.client.app.state.libraries.get(world.libraries[key]["id"])
    source = world.sources[key]["shared-notes.md"]
    quote = sample_data.SAMPLE_FILES[key]["shared-notes.md"].splitlines()[2]
    title = "同名专题"
    fields = {
        "title": title,
        "category": "topics",
        "sources": [source["path"]],
        "summary": "合成样例：wiki 回源。",
        "tags": ["synthetic-151"],
        "updated": SAMPLE_DATE.isoformat(),
    }
    lines = [f"# {title}", "", f"{quote}[^k1]", "", "## Sources", "", f"- [记录](../../{source['path']})"]
    citations = f'[^k1]: "{quote}" — [记录](../../{source["path"]}#L3)\n'
    text = f"---\n{frontmatter.dump(fields)}\n---\n\n" + "\n".join(lines) + "\n\n" + citations
    library.apply({WIKI_PATH: text.encode("utf-8")}, "compile", "fixture: wiki article")
    return quote


def build_network(world, database, fake, *, name="query-net"):
    service = NetworkService(database.runtime_dsn, world.client.app.state.libraries)
    network = service.create_network(name)
    for key in sample_data.LIBRARY_ORDER:
        selected = service.select_library(network["id"], world.libraries[key]["id"])
        assert selected["first"] is True
    client = LightRAGClient(fake.url, api_key=LIGHTRAG_KEY, timeout=5, poll_timeout=10, poll_interval=0.01)
    index = NetworkIndexService(database.runtime_dsn, world.client.app.state.libraries, client)
    report = index.rebuild(network["id"])
    assert report["status"] == "succeeded", report
    documents = index.status(network["id"])["documents"]
    by_path = {(document["library_id"], document["path"]): document for document in documents}
    return {
        "service": service,
        "index": index,
        "lightrag": client,
        "network": network,
        "documents": documents,
        "by_path": by_path,
    }


def document_of(world, setup, key, filename):
    source = world.sources[key][filename]
    return setup["by_path"][(world.libraries[key]["id"], source["path"])]


def inserted(fake, file_source):
    return next(doc for doc in fake.docs.values() if doc["file_source"] == file_source)


def chunk_entry(doc, *, content=None, chunk_id=None, reference_id="1"):
    text = doc["text"]
    if content is None:
        content = text[:-1] if text.endswith("\n") else text
    return {
        "chunk_id": chunk_id or f"{doc['doc_id']}-chunk-000",
        "content": content,
        "file_path": doc["file_source"],
        "reference_id": reference_id,
    }


def data_for(fake, file_sources, *, chunks=None, references=None, entities=(), relationships=()):
    docs = {doc["file_source"]: doc for doc in fake.docs.values()}
    if chunks is None:
        chunks = []
        references = []
        for index, file_source in enumerate(file_sources, 1):
            doc = docs[file_source]
            chunks.append(chunk_entry(doc, reference_id=str(index)))
            references.append({"reference_id": str(index), "file_path": file_source})
    return {
        "chunks": chunks,
        "references": [] if references is None else references,
        "entities": list(entities),
        "relationships": list(relationships),
    }


def check_reference(world, reference):
    """Read the reference back through the library source boundary and compare every claim."""
    library = world.client.app.state.libraries.get(reference["library_id"])
    body = library.source(reference["source_id"]).decode("utf-8")
    assert hashlib.sha256(body.encode("utf-8")).hexdigest() == reference["content_sha256"]
    lines = body.splitlines()
    excerpt = "\n".join(lines[reference["start_line"] - 1 : reference["end_line"]])
    assert excerpt == reference["text"]


def model_prompt(server):
    return server.received[-1]["body"]["messages"][1]["content"]


# -- acceptance: same-named files, correct material, prompt and references --------------


def test_cross_library_same_named_sources_are_verified_and_answered_with_provenance(
    tmp_path, monkeypatch, network_db, fake_lightrag, model_server, model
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
    http_model, marker = model
    with prepared_world(tmp_path, monkeypatch) as world:
        setup = build_network(world, network_db, fake_lightrag)
        query = NetworkQueryService(
            network_db.runtime_dsn, world.client.app.state.libraries, setup["lightrag"], model=http_model
        )

        model_server.say_answer("answered", "velunara7 的合成盘点结果是 12 箱。[E1]")
        result_a = query.ask(setup["network"]["id"], "velunara7 的合成盘点结果是什么？", today=TODAY)
        assert result_a["grounding_status"] == "grounded", result_a
        assert result_a["answer"] == "velunara7 的合成盘点结果是 12 箱。[E1]"
        assert result_a["run_ok"] is True and result_a["model_calls"] == 1
        assert marker.exists(), "the credential command did not run"
        assert model_server.received[-1]["headers"]["authorization"] == f"Bearer {MODEL_KEY}"
        assert len(result_a["references"]) == 1
        reference_a = result_a["references"][0]
        notes_a = world.sources["a"]["shared-notes.md"]
        assert reference_a["evidence_id"] == "E1"
        assert reference_a["library_id"] == world.libraries["a"]["id"]
        assert reference_a["source_id"] == notes_a["id"]
        assert reference_a["version"] == notes_a["version"]
        assert reference_a["path"] == notes_a["path"]
        assert reference_a["start_line"] == 1 and reference_a["end_line"] == 4
        assert reference_a["valid_from"] == "2026-12-01"
        assert reference_a["valid_until"] == "2026-12-31"
        assert reference_a["text"].startswith("# 同名记录") and "12 箱" in reference_a["text"]
        check_reference(world, reference_a)

        prompt_a = model_prompt(model_server)
        assert prompt_a.startswith("今天是 2026-12-25。")
        assert "[E1] " in prompt_a and "合成库甲" in prompt_a
        assert f"编号：{notes_a['id']}" in prompt_a
        assert f"文件：{notes_a['path']}" in prompt_a
        assert "第 1 到 4 行" in prompt_a
        assert "从 2026-12-01 起" in prompt_a
        assert "有效到 2026-12-31（含当天）" in prompt_a
        assert "velunara7 的合成盘点结果是 12 箱。" in prompt_a
        assert "[lorelibrary-index]" not in prompt_a and "[lorelibrary-index]" not in reference_a["text"]
        assert all(doc["text"].startswith("[lorelibrary-index] ") for doc in fake_lightrag.docs.values())
        assert prompt_a.startswith("今天是 2026-12-25。\n问题：velunara7 的合成盘点结果是什么？\n")
        notes_b = world.sources["b"]["shared-notes.md"]
        assert world.libraries["b"]["id"] not in prompt_a
        # Both libraries store the same library path for their same-named upload; the source id
        # distinguishes them, and only library a's id may be shown.
        assert notes_b["path"] == notes_a["path"] and notes_b["id"] != notes_a["id"]
        assert notes_b["id"] not in prompt_a
        assert "brimselk4" not in prompt_a and "19 桶" not in prompt_a

        model_server.say_answer("answered", "brimselk4 的合成盘点结果是 19 桶。[E1]")
        result_b = query.ask(setup["network"]["id"], "brimselk4 的合成盘点结果是什么？", today=TODAY)
        assert result_b["grounding_status"] == "grounded", result_b
        references_b = result_b["references"]
        assert len(references_b) == 1
        reference_b = references_b[0]
        assert reference_b["library_id"] == world.libraries["b"]["id"]
        assert reference_b["source_id"] == notes_b["id"]
        assert reference_b["path"] == notes_b["path"]
        assert reference_b["valid_until"] == "2027-01-15"
        assert reference_b["text"].startswith("# 同名记录") and "19 桶" in reference_b["text"]
        check_reference(world, reference_b)
        prompt_b = model_prompt(model_server)
        assert f"编号：{notes_b['id']}" in prompt_b
        assert "有效到 2027-01-15（含当天）" in prompt_b
        assert "brimselk4 的合成盘点结果是 19 桶。" in prompt_b
        assert "velunara7" not in prompt_b and notes_a["id"] not in prompt_b
        assert fake_lightrag.seen_keys == {LIGHTRAG_KEY}


# -- acceptance: rejected materials are never evidence --------------------------------


@pytest.mark.parametrize(
    "scenario,expected",
    [
        ("unapproved", "unapproved"),
        ("removed", "removed"),
        ("expired", "source-not-current"),
        ("version-mismatch", "version-mismatch"),
        ("missing-mapping", "mapping-missing"),
        ("unknown-document", "mapping-missing"),
    ],
)
def test_invalid_material_is_rejected_and_no_answer_is_fabricated(
    tmp_path, monkeypatch, network_db, fake_lightrag, model_server, model, scenario, expected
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
    http_model, _marker = model
    with prepared_world(tmp_path, monkeypatch) as world:
        setup = build_network(world, network_db, fake_lightrag)
        network_id = setup["network"]["id"]
        document = document_of(world, setup, "a", "common-glossary.md")
        source = world.sources["a"]["common-glossary.md"]
        if scenario == "unapproved":
            with psycopg.connect(network_db.runtime_dsn, autocommit=True) as conn:
                conn.execute(
                    "UPDATE public.network_source SET status = 'pending' "
                    "WHERE network_id = %s AND library_id = %s AND source_id = %s",
                    (UUID(network_id), world.libraries["a"]["id"], source["id"]),
                )
        elif scenario == "removed":
            response = world.client.post(
                f"{COLLECTION}/{world.libraries['a']['id']}/sources/{source['id']}/remove", json={}
            )
            assert response.status_code == 200, response.text
        elif scenario == "expired":
            response = world.client.post(
                f"{COLLECTION}/{world.libraries['a']['id']}/sources/{source['id']}/expire", json={}
            )
            assert response.status_code == 200, response.text
        elif scenario == "version-mismatch":
            with psycopg.connect(network_db.runtime_dsn, autocommit=True) as conn:
                conn.execute(
                    "UPDATE public.network_source SET version = version - 1 "
                    "WHERE network_id = %s AND library_id = %s AND source_id = %s",
                    (UUID(network_id), world.libraries["a"]["id"], source["id"]),
                )
        elif scenario == "missing-mapping":
            with psycopg.connect(network_db.runtime_dsn, autocommit=True) as conn:
                conn.execute(
                    "DELETE FROM public.network_source "
                    "WHERE network_id = %s AND library_id = %s AND source_id = %s",
                    (UUID(network_id), world.libraries["a"]["id"], source["id"]),
                )
        if scenario == "unknown-document":
            rogue = {
                "chunk_id": "doc-rogue-chunk-000",
                "content": "rogue material saying velunara7 is 99 箱",
                "file_path": "stellatopia-item-000000000000000000000000-g1",
                "reference_id": "1",
            }
            fake_lightrag.script(
                {
                    "chunks": [rogue],
                    "references": [{"reference_id": "1", "file_path": rogue["file_path"]}],
                    "entities": [],
                    "relationships": [],
                }
            )
        else:
            fake_lightrag.script(data_for(fake_lightrag, [document["file_source"]]))
        query = NetworkQueryService(
            network_db.runtime_dsn, world.client.app.state.libraries, setup["lightrag"], model=http_model
        )
        result = query.ask(network_id, "velunara7 的合成盘点结果是什么？", today=TODAY)
        assert result["grounding_status"] == "insufficient_evidence", result
        assert result["model_calls"] == 0
        assert result["references"] == [] and result["evidence"] == []
        assert result["answer"] == INSUFFICIENT_ANSWER and "12 箱" not in result["answer"]
        reasons = [item["reason"] for item in result["rejected"]]
        assert reasons and set(reasons) == {expected}, result["rejected"]
        assert all(item["status"] == "rejected" for item in result["items"])
        assert model_server.received == [], "the model must not be called without valid material"


def test_one_valid_material_survives_while_an_unknown_item_is_rejected(
    tmp_path, monkeypatch, network_db, fake_lightrag, model_server, model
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
    http_model, _marker = model
    with prepared_world(tmp_path, monkeypatch) as world:
        setup = build_network(world, network_db, fake_lightrag)
        valid = inserted(fake_lightrag, document_of(world, setup, "a", "shared-notes.md")["file_source"])
        rogue = {
            "chunk_id": "doc-rogue-chunk-000",
            "content": "伪造的材料 velunara7 结果是 99 箱",
            "file_path": "stellatopia-item-111111111111111111111111-g1",
            "reference_id": "2",
        }
        fake_lightrag.script(
            {
                "chunks": [chunk_entry(valid, reference_id="1"), rogue],
                "references": [
                    {"reference_id": "1", "file_path": valid["file_source"]},
                    {"reference_id": "2", "file_path": rogue["file_path"]},
                ],
                "entities": [],
                "relationships": [],
            }
        )
        model_server.say_answer("answered", "velunara7 的合成盘点结果是 12 箱。[E1]")
        query = NetworkQueryService(
            network_db.runtime_dsn, world.client.app.state.libraries, setup["lightrag"], model=http_model
        )
        result = query.ask(setup["network"]["id"], "velunara7 的合成盘点结果是什么？", today=TODAY)
        assert result["grounding_status"] == "grounded", result
        assert set(item["reason"] for item in result["rejected"]) == {"mapping-missing"}
        assert len(result["references"]) == 1
        assert result["references"][0]["source_id"] == world.sources["a"]["shared-notes.md"]["id"]
        check_reference(world, result["references"][0])
        prompt = model_prompt(model_server)
        assert "12 箱" in prompt and "伪造的材料" not in prompt and "99 箱" not in prompt


# -- acceptance: <SEP>-joined cross-document entities and relationships ----------------


def test_ask_during_cleanup_answers_from_kept_library_only(
    tmp_path, monkeypatch, network_db, fake_lightrag, model_server, model
):
    """While the removed library waits for remote cleanup, the answer and its references come
    from the kept library alone; removed chunks and mixed items are rejected and none of the
    removed text reaches the model (issue #463)."""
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
    http_model, _marker = model
    with prepared_world(tmp_path, monkeypatch) as world:
        setup = build_network(world, network_db, fake_lightrag)
        notes_a = document_of(world, setup, "a", "shared-notes.md")
        notes_b = document_of(world, setup, "b", "shared-notes.md")
        assert (
            setup["service"].remove_library(setup["network"]["id"], world.libraries["b"]["id"])["removed"]
            is True
        )
        chunk_a = chunk_entry(inserted(fake_lightrag, notes_a["file_source"]), reference_id="1")
        chunk_b = chunk_entry(inserted(fake_lightrag, notes_b["file_source"]), reference_id="2")
        both = f"{notes_a['file_source']}<SEP>{notes_b['file_source']}"
        fake_lightrag.script(
            {
                "chunks": [chunk_a, chunk_b],
                "references": [
                    {"reference_id": "1", "file_path": notes_a["file_source"]},
                    {"reference_id": "2", "file_path": notes_b["file_source"]},
                ],
                "entities": [
                    {
                        "entity_name": "mixed-entity",
                        "description": "mixed across removal",
                        "source_id": f"{chunk_a['chunk_id']}<SEP>{chunk_b['chunk_id']}",
                        "file_path": both,
                    }
                ],
                "relationships": [],
            }
        )
        model_server.say_answer("answered", "velunara7 的合成盘点结果是 12 箱。[E1]")
        query = NetworkQueryService(
            network_db.runtime_dsn, world.client.app.state.libraries, setup["lightrag"], model=http_model
        )
        result = query.ask(setup["network"]["id"], "velunara7 的合成盘点结果是什么？", today=TODAY)
        assert result["grounding_status"] == "grounded", result
        assert {entry["library_id"] for entry in result["references"]} == {world.libraries["a"]["id"]}
        check_reference(world, result["references"][0])
        reasons = {(item["section"], item["reason"]) for item in result["rejected"]}
        assert (
            "chunks",
            "library-not-selected",
        ) in reasons and ("entities", "library-not-selected") in reasons
        prompt = model_prompt(model_server)
        assert "12 箱" in prompt
        assert "brimselk4" not in prompt and "19 桶" not in prompt and "mixed across removal" not in prompt


def test_ask_discards_answers_overtaken_by_removal(
    tmp_path, monkeypatch, network_db, fake_lightrag, model_server, model
):
    """A removal that lands while the retrieval or the model call runs still takes effect:
    material removed during retrieval is rejected, and an answer citing material no longer
    selected is discarded instead of being delivered (issue #463)."""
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
    http_model, _marker = model
    with prepared_world(tmp_path, monkeypatch) as world:
        setup = build_network(world, network_db, fake_lightrag)
        network_id = setup["network"]["id"]
        service = setup["service"]
        notes_a = document_of(world, setup, "a", "shared-notes.md")
        notes_b = document_of(world, setup, "b", "shared-notes.md")
        chunk_a = chunk_entry(inserted(fake_lightrag, notes_a["file_source"]), reference_id="1")
        chunk_b = chunk_entry(inserted(fake_lightrag, notes_b["file_source"]), reference_id="2")
        fake_lightrag.on_query = lambda: (
            service.remove_library(network_id, world.libraries["b"]["id"])["removed"] is True
        )
        fake_lightrag.script(
            {
                "chunks": [chunk_a, chunk_b],
                "references": [
                    {"reference_id": "1", "file_path": notes_a["file_source"]},
                    {"reference_id": "2", "file_path": notes_b["file_source"]},
                ],
                "entities": [],
                "relationships": [],
            }
        )
        model_server.on_request = lambda: (
            service.remove_library(network_id, world.libraries["a"]["id"])["removed"] is True
        )
        model_server.say_answer("answered", "velunara7 的合成盘点结果是 12 箱。[E1]")
        query = NetworkQueryService(
            network_db.runtime_dsn, world.client.app.state.libraries, setup["lightrag"], model=http_model
        )
        result = query.ask(network_id, "velunara7 的合成盘点结果是什么？", today=TODAY)
        assert result["grounding_status"] == "insufficient_evidence", result
        assert result["answer"] == INSUFFICIENT_ANSWER
        assert result["references"] == [] and result["evidence"] == []
        assert "library-not-selected" in {item["reason"] for item in result["rejected"]}
        assert service.list_libraries(network_id) == []


def test_sep_joined_documents_need_every_segment_trusted_and_return_all_sources(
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
        setup = build_network(world, network_db, fake_lightrag)
        notes_a = document_of(world, setup, "a", "shared-notes.md")
        notes_b = document_of(world, setup, "b", "shared-notes.md")
        chunk_a = chunk_entry(inserted(fake_lightrag, notes_a["file_source"]), reference_id="1")
        chunk_b = chunk_entry(inserted(fake_lightrag, notes_b["file_source"]), reference_id="2")
        both = f"{notes_a['file_source']}<SEP>{notes_b['file_source']}"
        chunk_ids = f"{chunk_a['chunk_id']}<SEP>{chunk_b['chunk_id']}"
        unknown = "stellatopia-item-222222222222222222222222-g1"
        fake_lightrag.script(
            {
                "chunks": [chunk_a, chunk_b],
                "references": [
                    {"reference_id": "1", "file_path": notes_a["file_source"]},
                    {"reference_id": "2", "file_path": notes_b["file_source"]},
                ],
                "entities": [
                    {
                        "entity_name": "shared-entity",
                        "description": "appears in both libraries",
                        "source_id": chunk_ids,
                        "file_path": both,
                    },
                    {
                        "entity_name": "by-source-id",
                        "description": "joined through chunk ids",
                        "source_id": chunk_ids,
                    },
                    {
                        "entity_name": "partly-unknown",
                        "description": "one unknown segment",
                        "source_id": f"{chunk_a['chunk_id']}<SEP>doc-unknown-chunk-000",
                        "file_path": f"{notes_a['file_source']}<SEP>{unknown}",
                    },
                ],
                "relationships": [
                    {
                        "src_id": "shared-entity",
                        "tgt_id": "synthetic",
                        "description": "cross-library relationship",
                        "source_id": chunk_ids,
                        "file_path": both,
                    },
                    {
                        "src_id": "partly-unknown",
                        "tgt_id": "synthetic",
                        "description": "untrusted relationship",
                        "source_id": f"{chunk_a['chunk_id']}<SEP>doc-unknown-chunk-000",
                        "file_path": f"{notes_a['file_source']}<SEP>{unknown}",
                    },
                ],
            }
        )
        query = NetworkQueryService(
            network_db.runtime_dsn, world.client.app.state.libraries, setup["lightrag"]
        )
        result = query.materials(setup["network"]["id"], "同名记录 shared-notes")
        assert result["status"] == "mapped"
        assert len(result["items"]) == 9  # 2 chunks, 2 references, 3 entities, 2 relationships
        entities = [item for item in result["items"] if item["section"] == "entities"]
        relationships = [item for item in result["items"] if item["section"] == "relationships"]
        assert entities[0]["status"] == "accepted"
        assert {entry["library_id"] for entry in entities[0]["provenance"]} == {
            world.libraries["a"]["id"],
            world.libraries["b"]["id"],
        }
        assert {entry["source_id"] for entry in entities[0]["provenance"]} == {
            world.sources["a"]["shared-notes.md"]["id"],
            world.sources["b"]["shared-notes.md"]["id"],
        }
        assert entities[1]["status"] == "accepted" and len(entities[1]["provenance"]) == 2
        assert entities[2]["status"] == "rejected" and entities[2]["reason"] == "mapping-missing"
        assert relationships[0]["status"] == "accepted" and len(relationships[0]["provenance"]) == 2
        assert relationships[1]["status"] == "rejected" and relationships[1]["reason"] == "mapping-missing"
        assert len(result["rejected"]) == 2
        assert {kind for kind, _material in result["evidence"]} == {"E"}
        assert len(result["evidence"]) == 2


def test_wiki_material_is_traced_to_the_verified_original_and_rejected_when_stale(
    tmp_path, monkeypatch, network_db, fake_lightrag, model_server, model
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
    http_model, _marker = model
    with prepared_world(tmp_path, monkeypatch) as world:
        quote = write_wiki_article(world, "a")
        setup = build_network(world, network_db, fake_lightrag)
        wiki_document = setup["by_path"][(world.libraries["a"]["id"], WIKI_PATH)]
        fake_lightrag.script(data_for(fake_lightrag, [wiki_document["file_source"]]))
        model_server.say_answer("answered", f"原文记载：{quote}。[E1]")
        query = NetworkQueryService(
            network_db.runtime_dsn, world.client.app.state.libraries, setup["lightrag"], model=http_model
        )
        result = query.ask(setup["network"]["id"], "velunara7 的合成盘点结果是什么？", today=TODAY)
        assert result["grounding_status"] == "grounded", result
        assert result["evidence_layer"] == "wiki"
        reference = result["references"][0]
        source = world.sources["a"]["shared-notes.md"]
        assert reference["library_id"] == world.libraries["a"]["id"]
        assert reference["source_id"] == source["id"]
        assert reference["path"] == source["path"]
        assert reference["start_line"] == 3 and reference["end_line"] == 3
        assert reference["cited_by"] == [{"path": WIKI_PATH, "key": "k1"}]
        check_reference(world, reference)
        prompt = model_prompt(model_server)
        assert "[A1] " in prompt and "同名专题" in prompt
        assert f"编号：{source['id']}" in prompt and quote in prompt

        expired = world.client.post(
            f"{COLLECTION}/{world.libraries['a']['id']}/sources/{source['id']}/expire", json={}
        )
        assert expired.status_code == 200, expired.text
        fake_lightrag.script(data_for(fake_lightrag, [wiki_document["file_source"]]))
        calls_before = len(model_server.received)
        stale = query.ask(setup["network"]["id"], "velunara7 的合成盘点结果是什么？", today=TODAY)
        assert stale["grounding_status"] == "insufficient_evidence", stale
        assert stale["references"] == [] and stale["model_calls"] == 0
        assert {item["reason"] for item in stale["rejected"]} == {"source-not-current"}
        assert len(model_server.received) == calls_before


# -- citation markers are checked like files_ask ---------------------------------------


def test_unknown_citation_marker_is_never_shown_as_an_answer(
    tmp_path, monkeypatch, network_db, fake_lightrag, model_server, model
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
    http_model, _marker = model
    with prepared_world(tmp_path, monkeypatch) as world:
        setup = build_network(world, network_db, fake_lightrag)
        valid = document_of(world, setup, "a", "shared-notes.md")
        fake_lightrag.script(data_for(fake_lightrag, [valid["file_source"]]))
        model_server.say_answer("answered", "velunara7 的合成盘点结果是 12 箱。[E9]")
        model_server.say_answer("answered", "velunara7 的合成盘点结果是 12 箱。[E9]")
        query = NetworkQueryService(
            network_db.runtime_dsn, world.client.app.state.libraries, setup["lightrag"], model=http_model
        )
        result = query.ask(setup["network"]["id"], "velunara7 的合成盘点结果是什么？", today=TODAY)
        assert result["grounding_status"] == "failed", result
        assert result["answer"] == FAILED_ANSWER and "12 箱" not in result["answer"]
        assert result["references"] == [] and result["model_calls"] == 2
        assert result["failure_reason"] == "invalid-output"


# -- acceptance: LightRAG outage leaves the personal library usable -------------------


def test_lightrag_outage_leaves_the_personal_library_and_its_ask_usable(
    tmp_path, monkeypatch, network_db, fake_lightrag, model_server, model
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
    http_model, _marker = model
    qmd = FakeQmd()
    with prepared_world(tmp_path, monkeypatch, qmd=qmd, model=http_model) as world:
        setup = build_network(world, network_db, fake_lightrag)
        fake_lightrag.close()
        query = NetworkQueryService(
            network_db.runtime_dsn, world.client.app.state.libraries, setup["lightrag"], model=http_model
        )
        network_result = query.ask(setup["network"]["id"], "velunara7 的合成盘点结果是什么？", today=TODAY)
        assert network_result["grounding_status"] == "failed", network_result
        assert network_result["failure_reason"] == "runtime-unavailable"
        assert network_result["answer"] == UNAVAILABLE_ANSWER
        assert network_result["references"] == [] and network_result["model_calls"] == 0
        assert model_server.received == []

        library_id = world.libraries["a"]["id"]
        source = world.sources["a"]["shared-notes.md"]
        content = world.client.get(f"{COLLECTION}/{library_id}/sources/{source['id']}/content")
        assert content.status_code == 200

        library = world.client.app.state.libraries.get(library_id)
        raw_text = (library.path / source["path"]).read_text(encoding="utf-8")
        body = library.source(source["id"]).decode("utf-8")
        offset = raw_text.count("\n", 0, len(raw_text) - len(body))
        wiki_id = str(library.config().get("wiki_id"))
        raw_collection = f"raw-{wiki_id}"
        relative = source["path"].removeprefix("raw/")
        question = "velunara7 的合成盘点结果是什么？"
        qmd.results[(raw_collection, question)] = [
            {
                "file": f"qmd://{raw_collection}/{relative}",
                "line": 3 + offset,
                "score": 1,
                "title": "共享记录",
                "snippet": "@@ -3,1 @@\nvelunara7 的合成盘点结果是 12 箱。",
            }
        ]
        model_server.say_answer("answered", "velunara7 的合成盘点结果是 12 箱。[E1]")
        answer = world.client.post(f"{COLLECTION}/{library_id}/ask", json={"question": question})
        assert answer.status_code == 200, answer.text
        body_json = answer.json()
        assert body_json["grounding_status"] == "grounded", body_json
        assert body_json["answer"] == "velunara7 的合成盘点结果是 12 箱。[E1]"
        assert body_json["references"][0]["path"] == source["path"]
        assert body_json["references"][0]["source_id"] == source["id"]
        assert body_json["references"][0]["library_id"] == library_id
        check_reference(world, body_json["references"][0])


# -- the graph verifier reuses the query layer's live checks (issue #533) ----------------


def test_graph_verifier_drops_expired_source_with_its_wiki_and_relations(
    tmp_path, monkeypatch, network_db, fake_lightrag
):
    from test_rebuild import add_shared_topic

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
        add_shared_topic(world.client, world.libraries["a"]["id"], world.sources["a"]["shared-notes.md"], "a")
        setup = build_network(world, network_db, fake_lightrag)
        documents = setup["documents"]
        assert {"raw", "wiki", "relations"} <= {document["kind"] for document in documents}
        query = NetworkQueryService(
            network_db.runtime_dsn, world.client.app.state.libraries, setup["lightrag"]
        )
        verify = query.graph_verifier(setup["network"]["id"])
        assert all(verify(document["file_source"]) for document in documents)

        # Expire raw A: its own document, the wiki citing it and the relation rows recomputed
        # from the library all stop verifying, while B's documents stay verifiable.
        source = world.sources["a"]["shared-notes.md"]
        expired = world.client.post(
            f"{COLLECTION}/{world.libraries['a']['id']}/sources/{source['id']}/expire", json={}
        )
        assert expired.status_code == 200, expired.text
        verify = query.graph_verifier(setup["network"]["id"])
        verdicts = {document["file_source"]: verify(document["file_source"]) for document in documents}
        a_id = world.libraries["a"]["id"]
        for document in documents:
            # Only what the expired source proves stops verifying: its own raw document, the
            # wiki citing it and the relation rows recomputed without it. Library A's other
            # raw document and every document of library B still verify.
            stale = document["kind"] in ("wiki", "relations") or document.get("source_id") == source["id"]
            expected = not (document["library_id"] == a_id and stale)
            assert verdicts[document["file_source"]] is expected, (
                document["kind"],
                verdicts[document["file_source"]],
                expected,
            )
        # The verifier reuses its one build read and one cache across calls.
        assert verify(documents[0]["file_source"]) is verdicts[documents[0]["file_source"]]


def test_stale_build_with_locally_approved_source_stays_out_of_query_and_graph(
    tmp_path, monkeypatch, network_db, fake_lightrag, model_server, model
):
    """A pending source that enters a build while one network is away stays out of answers,
    references, model input and the graph once the other network selects the library again.
    Both networks' approval of the same version restores it; a changed body cannot reuse that
    consent (issues #472 and #474)."""
    from test_admission import rewritten_source
    from test_rebuild import (
        MIXED_PATH,
        PENDING_NOTES,
        PENDING_PATH,
        add_pending_derived_content,
        add_shared_topic,
        unlink_before_479,
    )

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
    http_model, _marker = model
    with prepared_world(tmp_path, monkeypatch) as world:
        service = NetworkService(network_db.runtime_dsn, world.client.app.state.libraries)
        library_id = world.libraries["a"]["id"]
        first = service.create_network("stale-query-a")
        second = service.create_network("stale-query-b")
        for network in (first, second):
            assert service.select_library(network["id"], library_id)["first"] is True
        add_shared_topic(world.client, library_id, world.sources["a"]["shared-notes.md"], "a")
        pending = uploaded(world.client, library_id, "pending-notes.md", PENDING_NOTES.encode())
        add_pending_derived_content(world.client, library_id, world.sources["a"]["shared-notes.md"], pending)
        for network in (first, second):
            added = service.refresh(network["id"])
            assert [entry["source_id"] for entry in added] == [pending["id"]]
            assert all(entry["status"] == "pending" for entry in added)

        mapping = service.locate(first["id"], library_id, source_id=pending["id"])
        assert service.approve(first["id"], library_id, pending["id"], mapping["version"])["status"] == (
            "approved"
        )
        assert service.source_approval(library_id, pending["id"], mapping["version"])["effective"] is False

        # B leaves; A is the only selected network, so the next build takes the locally approved
        # source and everything derived from it.
        unlink_before_479(network_db, second["id"], library_id, pending["id"])
        assert service.source_approval(library_id, pending["id"], mapping["version"])["effective"] is True
        client = LightRAGClient(
            fake_lightrag.url, api_key=LIGHTRAG_KEY, timeout=5, poll_timeout=10, poll_interval=0.01
        )
        index = NetworkIndexService(network_db.runtime_dsn, world.client.app.state.libraries, client)
        report = index.rebuild(first["id"])
        assert report["status"] == "succeeded", report
        assert report["generation"] == 1
        build = index.status(first["id"])
        pending_raw = next(
            document
            for document in build["documents"]
            if document["kind"] == "raw" and document["source_id"] == pending["id"]
        )
        pending_wiki = next(
            document
            for document in build["documents"]
            if document["kind"] == "wiki" and document["path"] == PENDING_PATH
        )
        mixed_wiki = next(
            document
            for document in build["documents"]
            if document["kind"] == "wiki" and document["path"] == MIXED_PATH
        )
        relations = next(
            document
            for document in build["documents"]
            if document["kind"] == "relations" and document["library_id"] == library_id
        )
        shared_source = world.sources["a"]["shared-notes.md"]
        approved_raw = next(
            document
            for document in build["documents"]
            if document["kind"] == "raw" and document["source_id"] == shared_source["id"]
        )
        approved_wiki = next(
            document
            for document in build["documents"]
            if document["kind"] == "wiki" and document["path"] == WIKI_PATH
        )

        # This legacy build has no release receipt. B joins its still-open round with a pending vote.
        assert service.select_library(second["id"], library_id)["first"] is True
        reshown = service.locate(second["id"], library_id, source_id=pending["id"])
        assert reshown["status"] == "pending"
        assert service.source_approval(library_id, pending["id"], mapping["version"]) == {
            "effective": False,
            "network_ids": [],
        }

        historical = index.query(first["id"], "zephyr42")
        assert historical["status"] == "empty"
        assert historical["documents"] == [] and historical["items"] == []
        healthy = index.query(first["id"], "velunara7")
        assert healthy["status"] == "mapped"
        paths = {document["file_source"] for document in healthy["documents"]}
        assert approved_raw["file_source"] in paths
        assert paths.isdisjoint(d["file_source"] for d in (pending_raw, pending_wiki, mixed_wiki, relations))

        query = NetworkQueryService(
            network_db.runtime_dsn, world.client.app.state.libraries, client, model=http_model
        )
        verify = query.graph_verifier(first["id"])
        assert verify(approved_raw["file_source"]) is True
        assert verify(approved_wiki["file_source"]) is True
        for document in (pending_raw, pending_wiki, mixed_wiki, relations):
            assert verify(document["file_source"]) is False, document["path"]

        pending_chunk = chunk_entry(inserted(fake_lightrag, pending_raw["file_source"]), reference_id="1")
        wiki_chunk = chunk_entry(inserted(fake_lightrag, pending_wiki["file_source"]), reference_id="2")
        approved_chunk = chunk_entry(inserted(fake_lightrag, approved_raw["file_source"]), reference_id="3")
        fake_lightrag.script(
            {
                "chunks": [pending_chunk, wiki_chunk, approved_chunk],
                "references": [],
                "entities": [
                    {
                        "entity_name": "mixed-pending-entity",
                        "description": "mixed-pending-entity-marker spanning pending and approved",
                        "file_path": f"{pending_raw['file_source']}<SEP>{approved_raw['file_source']}",
                    }
                ],
                "relationships": [],
            }
        )
        model_server.say_answer("answered", "velunara7 的合成盘点结果是 12 箱。[E1]")
        result = query.ask(first["id"], "velunara7 的合成盘点结果是什么？", today=TODAY)
        assert result["grounding_status"] == "grounded", result
        assert result["model_calls"] == 1
        assert [reference["source_id"] for reference in result["references"]] == [shared_source["id"]]
        assert all(reference["path"] != pending["path"] for reference in result["references"])
        check_reference(world, result["references"][0])
        assert {item["reason"] for item in result["rejected"]} == {"source-not-effective"}
        assert len(result["rejected"]) == 3
        prompt = model_prompt(model_server)
        assert "velunara7 的合成盘点结果是 12 箱。" in prompt
        for marker in (
            "zephyr42",
            PENDING_PATH,
            PENDING_NOTES.splitlines()[0],
            pending["id"],
            pending["path"],
            "mixed-pending-entity-marker",
        ):
            assert marker not in prompt

        # Once both networks explicitly approve this same version, the built content is usable
        # again, and the rebuilt index, answers, references and graph verification all include it.
        assert service.approve(second["id"], library_id, pending["id"], mapping["version"])["status"] == (
            "approved"
        )
        assert service.source_approval(library_id, pending["id"], mapping["version"])["effective"] is True
        restored = index.query(first["id"], "zephyr42")
        assert {d["file_source"] for d in restored["documents"]} == {
            d["file_source"] for d in (pending_raw, pending_wiki, mixed_wiki, relations)
        }
        # A current unlink preserves this real release; rejoining cannot reopen it.
        assert service.remove_library(second["id"], library_id)["removed"] is True
        assert service.select_library(second["id"], library_id)["first"] is True
        assert service.locate(second["id"], library_id, source_id=pending["id"])["status"] == "approved"
        assert service.source_approval(library_id, pending["id"], mapping["version"])["effective"] is True
        report = index.rebuild(first["id"])
        assert report["status"] == "succeeded", report
        assert report["generation"] == 2
        recovered = index.status(first["id"])["documents"]
        verify = query.graph_verifier(first["id"])
        assert all(verify(document["file_source"]) for document in recovered)
        recovered_pending = next(
            document
            for document in recovered
            if document["kind"] == "raw" and document["source_id"] == pending["id"]
        )
        recovered_approved = next(
            document
            for document in recovered
            if document["kind"] == "raw" and document["source_id"] == shared_source["id"]
        )
        fake_lightrag.script(
            {
                "chunks": [
                    chunk_entry(inserted(fake_lightrag, recovered_pending["file_source"]), reference_id="1"),
                    chunk_entry(inserted(fake_lightrag, recovered_approved["file_source"]), reference_id="2"),
                ],
                "references": [],
                "entities": [],
                "relationships": [],
            }
        )
        model_server.say_answer(
            "answered",
            "zephyr42 的合成盘点结果是 5 箱，velunara7 的合成盘点结果是 12 箱。[E1][E2]",
        )
        recovered_result = query.ask(first["id"], "velunara7 的合成盘点结果是什么？", today=TODAY)
        assert recovered_result["grounding_status"] == "grounded", recovered_result
        assert [reference["source_id"] for reference in recovered_result["references"]] == [
            pending["id"],
            shared_source["id"],
        ]
        assert recovered_result["rejected"] == []
        recovered_prompt = model_prompt(model_server)
        assert "zephyr42 的合成盘点结果是 5 箱。" in recovered_prompt
        assert "velunara7 的合成盘点结果是 12 箱。" in recovered_prompt
        assert pending["path"] in recovered_prompt

        # A changed body under a historical approval is no longer effective and cannot be shown
        # from the old build.
        library = world.client.app.state.libraries.get(library_id)
        changed_body = "# 待审记录\n\nzephyr42 的合成盘点结果改为 7 箱。\n"
        library.apply(
            {pending["path"]: rewritten_source(library, pending["path"], changed_body)},
            "ingest",
            "fixture: changed pending body",
        )
        assert service.source_approval(library_id, pending["id"], mapping["version"]) == {
            "effective": False,
            "network_ids": [],
        }
        fake_lightrag.script(
            {
                "chunks": [
                    chunk_entry(inserted(fake_lightrag, recovered_pending["file_source"]), reference_id="1"),
                    chunk_entry(inserted(fake_lightrag, recovered_approved["file_source"]), reference_id="2"),
                ],
                "references": [],
                "entities": [],
                "relationships": [],
            }
        )
        model_server.say_answer("answered", "velunara7 的合成盘点结果是 12 箱。[E1]")
        changed_result = query.ask(first["id"], "velunara7 的合成盘点结果是什么？", today=TODAY)
        assert changed_result["grounding_status"] == "grounded", changed_result
        assert [reference["source_id"] for reference in changed_result["references"]] == [shared_source["id"]]
        assert "content-mismatch" in {item["reason"] for item in changed_result["rejected"]}
        assert "zephyr42" not in model_prompt(model_server)
