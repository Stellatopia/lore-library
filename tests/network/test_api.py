"""The general JSON API of knowledge networks (issue #503).

Real isolated PostgreSQL (a temporary database and least-privilege login per test) and real
``files`` storage in temporary directories. No LightRAG, model, page cookie or production data is
used; the page reads the same networks through the same service.
"""

from __future__ import annotations

import secrets
from contextlib import contextmanager
from urllib.parse import quote
from uuid import UUID, uuid4

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo

from lore_library import contracts, network_migrate
from lore_library.app import create_app
from lore_library.config import FILES

NETWORKS = "/v1/networks"
NETWORK_DATABASE_VARIABLE = "LORE_LIBRARY_NETWORK_DATABASE_URL"
PROBLEM = "application/problem+json"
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
]


class TemporaryDatabase:
    """A fresh database with its own least-privilege runtime login, as in ``test_membership``."""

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


@contextmanager
def service_at(root, runtime):
    root.mkdir(exist_ok=True)
    with TestClient(
        create_app(storage=FILES, library_root=root, runtime_dir=runtime),
        base_url="http://127.0.0.1",
    ) as client:
        yield client


def configured(monkeypatch, database):
    monkeypatch.setenv(NETWORK_DATABASE_VARIABLE, database.runtime_dsn)
    monkeypatch.delenv("LORE_LIBRARY_LIGHTRAG_URL", raising=False)


def problem(response):
    assert response.headers["content-type"].startswith(PROBLEM), response.text
    return response.json()


def test_create_list_and_get_share_one_network_with_the_page(tmp_path, monkeypatch, network_db):
    assert network_db.migrate() == MIGRATIONS
    configured(monkeypatch, network_db)
    with service_at(tmp_path / "libraries", tmp_path / "runtime") as client:
        assert not client.cookies  # no page cookie is needed
        created = client.post(NETWORKS, json={"name": "考勤"})
        assert created.status_code == 201, created.text
        body = created.json()
        assert set(body) == {"id", "name", "created_at"}
        assert str(UUID(body["id"])) == body["id"] and body["name"] == "考勤"
        assert body["created_at"].endswith("Z")
        assert created.headers["location"] == f"{NETWORKS}/{body['id']}"
        listed = client.get(NETWORKS)
        assert listed.status_code == 200 and listed.json() == {"items": [body]}
        one = client.get(f"{NETWORKS}/{body['id']}")
        assert one.status_code == 200 and one.json() == body
        # LightRAG is not configured, and the network is still manageable.
        assert client.app.state.network.index is None
        assert client.app.state.network.lightrag_error
        # The page reads the same network by the same id and name.
        page = client.get("/page/networks")
        assert page.status_code == 200 and body["id"] in page.text and "考勤" in page.text
        management = client.get(f"/page/networks/{body['id']}")
        assert management.status_code == 200 and "考勤" in management.text


def test_same_name_retry_returns_the_existing_network(tmp_path, monkeypatch, network_db):
    assert network_db.migrate() == MIGRATIONS
    configured(monkeypatch, network_db)
    with service_at(tmp_path / "libraries", tmp_path / "runtime") as client:
        first = client.post(NETWORKS, json={"name": "  synthetic-net  "})
        assert first.status_code == 201, first.text
        assert first.json()["name"] == "synthetic-net"
        second = client.post(NETWORKS, json={"name": "synthetic-net"})
        assert second.status_code == 201, second.text
        assert second.json() == first.json()
        assert client.get(NETWORKS).json() == {"items": [first.json()]}


def test_unknown_and_malformed_ids_are_refused_distinctly(tmp_path, monkeypatch, network_db):
    assert network_db.migrate() == MIGRATIONS
    configured(monkeypatch, network_db)
    missing = uuid4()
    with service_at(tmp_path / "libraries", tmp_path / "runtime") as client:
        unknown = client.get(f"{NETWORKS}/{missing}")
        assert unknown.status_code == 404, unknown.text
        body = problem(unknown)
        assert body["type"] == "urn:lorelibrary:problem:network-not-found"
        assert body["title"] == "Network not found" and body["status"] == 404
        assert body["detail"] == f"network-not-found: {missing}"
        malformed = client.get(f"{NETWORKS}/not-a-uuid")
        assert malformed.status_code == 422, malformed.text
        body = problem(malformed)
        assert body["type"] == "urn:lorelibrary:problem:invalid-input"


def test_invalid_names_and_bodies_create_nothing(tmp_path, monkeypatch, network_db):
    assert network_db.migrate() == MIGRATIONS
    configured(monkeypatch, network_db)
    with service_at(tmp_path / "libraries", tmp_path / "runtime") as client:
        for body in (
            {},
            {"name": 123},
            {"name": "   "},
            {"name": "a" * 121},
            {"name": "bad\0name"},
            {"name": "ok", "extra": 1},
        ):
            response = client.post(NETWORKS, json=body)
            assert response.status_code == 422, (body, response.text)
            assert problem(response)["type"] == "urn:lorelibrary:problem:invalid-input"
        malformed = client.post(NETWORKS, content=b"{", headers={"Content-Type": "application/json"})
        assert malformed.status_code == 400, malformed.text
        assert problem(malformed)["type"] == "urn:lorelibrary:problem:malformed-json"
        for body in (b'{"name": NaN}', b'{"name": Infinity}'):
            constant = client.post(NETWORKS, content=body, headers={"Content-Type": "application/json"})
            assert constant.status_code == 400, (body, constant.text)
            assert problem(constant)["type"] == "urn:lorelibrary:problem:malformed-json"
        surrogate = client.post(
            NETWORKS, content=b'{"name": "\\ud800"}', headers={"Content-Type": "application/json"}
        )
        assert surrogate.status_code == 422, surrogate.text
        assert problem(surrogate)["type"] == "urn:lorelibrary:problem:invalid-input"
        assert client.get(NETWORKS).json() == {"items": []}


def test_unconfigured_storage_is_answered_without_configuration_details(tmp_path, monkeypatch):
    monkeypatch.delenv(NETWORK_DATABASE_VARIABLE, raising=False)
    with service_at(tmp_path / "libraries", tmp_path / "runtime") as client:
        for response in (
            client.get(NETWORKS),
            client.post(NETWORKS, json={"name": "考勤"}),
            client.get(f"{NETWORKS}/{uuid4()}"),
        ):
            assert response.status_code == 503, response.text
            body = problem(response)
            assert body["type"] == "urn:lorelibrary:problem:persistence-unavailable"
            assert body["title"] == "Persistence unavailable"
            assert body["detail"] == "knowledge network storage is not configured"
            assert NETWORK_DATABASE_VARIABLE not in response.text
            assert str(tmp_path) not in response.text


def test_responses_do_not_leak_paths_configuration_or_database_errors(tmp_path, monkeypatch, network_db):
    assert network_db.migrate() == MIGRATIONS
    configured(monkeypatch, network_db)
    with service_at(tmp_path / "libraries", tmp_path / "runtime") as client:
        created = client.post(NETWORKS, json={"name": "leak-check"})
        assert created.status_code == 201, created.text
        network_id = created.json()["id"]
        responses = [
            created,
            client.get(NETWORKS),
            client.get(f"{NETWORKS}/{network_id}"),
            client.get(f"{NETWORKS}/{uuid4()}"),
            client.get(f"{NETWORKS}/not-a-uuid"),
        ]
        for response in responses:
            assert str(tmp_path) not in response.text
            assert network_db.runtime_dsn not in response.text
            assert "postgresql://" not in response.text
            assert "LORE_LIBRARY_" not in response.text
    unreachable = "postgresql://leakuser:leakpw@127.0.0.1:1/leak?connect_timeout=1"
    monkeypatch.setenv(NETWORK_DATABASE_VARIABLE, unreachable)
    with service_at(tmp_path / "other-libraries", tmp_path / "other-runtime") as client:
        response = client.get(NETWORKS)
        assert response.status_code == 503, response.text
        body = problem(response)
        assert body["type"] == "urn:lorelibrary:problem:persistence-unavailable"
        assert "leakpw" not in response.text and "leakuser" not in response.text
        assert str(tmp_path) not in response.text


def test_openapi_declares_the_three_operations_and_matches_the_routes(tmp_path, monkeypatch):
    monkeypatch.delenv(NETWORK_DATABASE_VARIABLE, raising=False)
    with service_at(tmp_path / "libraries", tmp_path / "runtime") as client:
        document = client.get("/openapi.json").json()
        collection = document["paths"][NETWORKS]
        assert set(collection) == {"get", "post"}
        assert collection["get"]["operationId"] == "listNetworks"
        assert collection["post"]["operationId"] == "createNetwork"
        item = document["paths"][f"{NETWORKS}/{{network_id}}"]["get"]
        assert item["operationId"] == "getNetwork"
        declared = {
            ("GET", NETWORKS, "listNetworks"),
            ("POST", NETWORKS, "createNetwork"),
            ("GET", f"{NETWORKS}/{{network_id}}", "getNetwork"),
        }
        assert declared <= contracts.declared(document)
        assert contracts.registered(client.app) == contracts.declared(document)

        def has_example(content):
            return "example" in content or bool(content.get("examples"))

        create = collection["post"]
        assert has_example(create["requestBody"]["content"]["application/json"])
        assert has_example(create["responses"]["201"]["content"]["application/json"])
        for status in ("400", "422", "500", "503"):
            media = create["responses"][status]["content"]["application/problem+json"]
            assert has_example(media), ("createNetwork", status)
        for status in ("200", "500", "503"):
            media = collection["get"]["responses"][status]["content"]
            media = media.get("application/json") or media["application/problem+json"]
            assert has_example(media), ("listNetworks", status)
        assert has_example(item["responses"]["200"]["content"]["application/json"])
        for status in ("404", "422", "500", "503"):
            media = item["responses"][status]["content"]["application/problem+json"]
            assert has_example(media), ("getNetwork", status)
