"""Shared fixtures for the LL-F17 library-management baseline.

Environment:
  LORELIBRARY_TEST_DATABASE_URL        runtime login for the dedicated test database (required)
  LORELIBRARY_TEST_DATABASE_NAME       expected current_database() (default lore_library_test)
  LORELIBRARY_TEST_OTHER_DATABASE_URLS space-separated DSNs of other environments; connecting must fail
  LORELIBRARY_TEST_ADMIN_URL           migration authority as a libpq conninfo over the local Unix
                                       socket, e.g. ``host=/path/to/run port=5432 user=postgres``;
                                       enables ``admin`` tests

Tests use synthetic records only and never reset the shared database. Records created by a
run are removed at the end of the session by ID. Names created through this harness start with
a per-run prefix, so the suite tolerates records left by other runs.
"""

import os
import secrets
import socket
import subprocess
import sys
import time
import urllib.parse
import uuid
from dataclasses import dataclass

import httpx
import psycopg
import pytest
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo

RUN = uuid.uuid4().hex[:10]
PREFIX = f"f17-{RUN}-"
FIELDS = {"id", "name", "description", "status", "revision", "created_at", "updated_at"}
PROBLEM_TYPES = {
    400: "urn:lorelibrary:problem:malformed-json",
    404: "urn:lorelibrary:problem:library-not-found",
    409: "urn:lorelibrary:problem:library-archived",
    412: "urn:lorelibrary:problem:stale-revision",
    422: "urn:lorelibrary:problem:invalid-input",
    428: "urn:lorelibrary:problem:missing-precondition",
    500: "urn:lorelibrary:problem:internal-error",
}
UNAVAILABLE_TYPES = {
    "urn:lorelibrary:problem:persistence-unavailable",
    "urn:lorelibrary:problem:commit-outcome-unknown",
}
COLUMNS = "id::text, name, description, status, revision, created_at, updated_at"


def env(name, default=None):
    return os.environ.get(name, default)


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def dsn(database, user, password, host="127.0.0.1", port=5432):
    return f"postgresql://{user}:{urllib.parse.quote(password)}@{host}:{port}/{database}"


class Service:
    """One ``python -m lore_library`` process bound to loopback."""

    def __init__(self, database_url, env_overrides=None, drop_config=False):
        self.database_url = database_url
        self.port = free_port()
        self.env_overrides = env_overrides or {}
        self.drop_config = drop_config
        self.proc = None
        self.log = ""

    @property
    def base_url(self):
        return f"http://127.0.0.1:{self.port}"

    def _spawn(self):
        env_ = {k: v for k, v in os.environ.items() if not k.startswith("LORE_LIBRARY_")}
        env_.update(
            {
                "LORE_LIBRARY_DATABASE_URL": self.database_url,
                "LORE_LIBRARY_HOST": "127.0.0.1",
                "LORE_LIBRARY_PORT": str(self.port),
            }
        )
        if self.drop_config:
            env_ = {k: v for k, v in env_.items() if not k.startswith("LORE_LIBRARY_")}
        env_.update(self.env_overrides)
        self.proc = subprocess.Popen(
            [sys.executable, "-m", "lore_library"],
            env=env_,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
        )

    def start(self):
        self._spawn()
        with httpx.Client(base_url=self.base_url, timeout=1.0) as client:
            deadline = time.monotonic() + 20
            while time.monotonic() < deadline:
                if self.proc.poll() is not None:
                    self.log = self.proc.stdout.read()
                    raise RuntimeError(f"service exited early ({self.proc.returncode}):\n{self.log}")
                try:
                    r = client.get("/v1/libraries", params={"limit": 1})
                except httpx.HTTPError:
                    time.sleep(0.05)
                    continue
                if r.status_code != 200:
                    self.stop()
                    raise RuntimeError(f"service not ready: {r.status_code} {r.text}")
                return
        self.stop()
        raise RuntimeError(f"service not ready within 20s:\n{self.log}")

    def start_expecting_failure(self):
        """Start the process and return (exit_status, output); fails if it keeps running."""
        self._spawn()
        try:
            self.proc.wait(timeout=20)
        except subprocess.TimeoutExpired:
            self.stop()
            raise RuntimeError("service kept running with invalid configuration or schema") from None
        self.log = self.proc.stdout.read()
        return self.proc.returncode, self.log

    def stop(self):
        if self.proc is not None and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait(timeout=10)
        if self.proc is not None and self.proc.stdout is not None:
            self.log += self.proc.stdout.read()
        self.proc = None

    def restart(self):
        self.stop()
        self.start()


@pytest.fixture(scope="session")
def run_dsn():
    value = env("LORELIBRARY_TEST_DATABASE_URL")
    if not value:
        # The runtime test database is required by every behavioral criterion: an unset value
        # is an environment error, not a result, so the run must not exit 0 with everything skipped.
        pytest.fail("LORELIBRARY_TEST_DATABASE_URL is not set", pytrace=False)
    return value


class Libraries:
    """Harness over one served instance and one separate runtime connection."""

    def __init__(self, client, conn):
        self.c = client
        self.conn = conn
        self.created = set()
        self.c.event_hooks["response"].append(self._track_creation)

    def _track_creation(self, response):
        if (
            response.request.method == "POST"
            and response.request.url.path == "/v1/libraries"
            and response.status_code == 201
        ):
            response.read()
            self.created.add(uuid.UUID(response.json()["id"]))

    def create(self, name=..., description=..., expect=201):
        body = {}
        if name is not ...:
            body["name"] = name
        if description is not ...:
            body["description"] = description
        r = self.c.post("/v1/libraries", json=body)
        assert r.status_code == expect, r.text
        return r

    def seed(self, name=None, status="active", created_at=None, description=None):
        """Insert a committed library row directly (runtime row privilege)."""
        library_id = str(uuid.uuid4())
        self.conn.execute(
            "INSERT INTO library (id, name, description, status, revision) VALUES (%s, %s, %s, %s, %s)",
            (library_id, name if name is not None else PREFIX + "seed", description, status, 1),
        )
        if created_at is not None:
            self.conn.execute(
                "UPDATE library SET created_at = %s, updated_at = %s WHERE id = %s",
                (created_at, created_at, library_id),
            )
        self.created.add(uuid.UUID(library_id))
        return library_id

    def row(self, library_id):
        return self.conn.execute(f"SELECT {COLUMNS} FROM library WHERE id = %s", (library_id,)).fetchone()

    def rows(self):
        return self.conn.execute(f"SELECT {COLUMNS} FROM library ORDER BY created_at, id").fetchall()

    def list_all(self, status="all"):
        """Follow next_offset; returns every item of the filtered listing."""
        items, offset = [], None
        while True:
            params = {"status": status, "limit": 100}
            if offset is not None:
                params["offset"] = offset
            r = self.c.get("/v1/libraries", params=params)
            assert r.status_code == 200, r.text
            page = r.json()
            assert_page(page, 100, offset or 0)
            items.extend(page["items"])
            offset = page["next_offset"]
            if offset is None:
                return items

    def cleanup(self):
        if self.created:
            try:
                self.conn.execute("DELETE FROM library WHERE id = ANY(%s)", (list(self.created),))
            except psycopg.errors.UndefinedTable:
                pass


@pytest.fixture(scope="session")
def db(run_dsn):
    with psycopg.connect(run_dsn, autocommit=True) as conn:
        expected = env("LORELIBRARY_TEST_DATABASE_NAME", "lore_library_test")
        identity = conn.execute("SELECT current_database(), current_user").fetchone()
        assert expected == "lore_library_test", "Shared fixture must use the dedicated test database"
        assert identity == (expected, expected), "Unexpected test database or runtime role"
        privileges = conn.execute(
            "SELECT rolsuper, rolcreatedb, rolcreaterole FROM pg_roles WHERE rolname = current_user"
        ).fetchone()
        assert privileges == (False, False, False), "Unexpected privileged test login"
        yield conn


@pytest.fixture(scope="session")
def server(run_dsn, db):
    service = Service(run_dsn)
    service.start()
    yield service
    service.stop()


@pytest.fixture(scope="session")
def client(server):
    with httpx.Client(base_url=server.base_url, timeout=15.0) as c:
        yield c


@pytest.fixture(scope="session")
def libraries(client, db):
    harness = Libraries(client, db)
    yield harness
    harness.cleanup()


@pytest.fixture(scope="session")
def admin_url():
    """The migration authority as a libpq conninfo or URL; it must be the local-socket superuser."""
    value = env("LORELIBRARY_TEST_ADMIN_URL")
    if not value:
        pytest.skip("LORELIBRARY_TEST_ADMIN_URL is not set")
    parameters = conninfo_to_dict(value)
    host = parameters.get("host", "")
    assert parameters.get("user") == "postgres", "migration authority must be the postgres login"
    assert host.startswith("/"), "migration authority must use the local Unix socket directory"
    assert not parameters.get("password"), "socket authority must not carry a password"
    return make_conninfo(**parameters)


@pytest.fixture(scope="session")
def admin(admin_url):
    with psycopg.connect(f"{admin_url} dbname=postgres", autocommit=True) as conn:
        assert conn.execute("SELECT rolsuper FROM pg_roles WHERE rolname = current_user").fetchone() == (
            True,
        )
        yield conn


@dataclass
class Disposable:
    """A fresh database with its own least-privilege login, mirroring the F51 isolation contract.

    Migration/admin access goes through the Unix socket; the runtime login uses TCP like F51.
    """

    admin_url: str
    port: int
    name: str
    role: str
    password: str
    connection_limit: int = 5
    database_created: bool = False
    role_created: bool = False

    @property
    def admin_dsn(self):
        return f"{self.admin_url} dbname={self.name}"

    @property
    def runtime_dsn(self):
        return dsn(self.name, self.role, self.password, "127.0.0.1", self.port)

    def admin_connect(self):
        return psycopg.connect(self.admin_dsn, autocommit=True)

    def runtime_connect(self):
        return psycopg.connect(self.runtime_dsn, autocommit=True)


def _verify_disposable_isolation(d):
    """The intended login reaches its own database and no other, with its own credentials."""
    with d.runtime_connect() as own:
        assert own.execute("SELECT current_database(), current_user").fetchone() == (d.name, d.role)
        assert own.execute(
            "SELECT rolsuper, rolcreatedb, rolcreaterole, rolbypassrls FROM pg_roles "
            "WHERE rolname = current_user"
        ).fetchone() == (False, False, False, False)
    denied = []
    for other in ("postgres", "lore_library_test", "lore_library_dev", "template1"):
        try:
            with psycopg.connect(dsn(other, d.role, d.password, "127.0.0.1", d.port), connect_timeout=5):
                pass
        except psycopg.OperationalError:
            denied.append(other)
    assert denied == ["postgres", "lore_library_test", "lore_library_dev", "template1"]


@pytest.fixture
def disposable(admin, admin_url):
    """Yields a factory; every resource is tracked from before its creation and dropped after."""
    port = int(conninfo_to_dict(admin_url).get("port", 5432))
    made = []

    def make(connection_limit=5):
        d = Disposable(
            admin_url=admin_url,
            port=port,
            name=f"lore_library_f17_{uuid.uuid4().hex[:8]}",
            role=f"f17_{uuid.uuid4().hex[:8]}",
            password=secrets.token_urlsafe(32),
            connection_limit=connection_limit,
        )
        made.append(d)
        d.admin = admin
        # CREATE ROLE takes no bind parameters: the password is passed as a server-side
        # string literal composed by psycopg, never interpolated into the statement text.
        d.role_created = True
        admin.execute(
            sql.SQL(
                "CREATE ROLE {} LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS "
                "CONNECTION LIMIT {} PASSWORD {}"
            ).format(
                sql.Identifier(d.role),
                sql.Literal(connection_limit),
                sql.Literal(d.password),
            )
        )
        d.database_created = True
        admin.execute(
            sql.SQL(
                "CREATE DATABASE {} OWNER postgres ENCODING 'UTF8' TEMPLATE template0 "
                "LC_COLLATE 'C.UTF-8' LC_CTYPE 'C.UTF-8'"
            ).format(sql.Identifier(d.name))
        )
        with d.admin_connect() as c:
            c.execute(sql.SQL("REVOKE ALL ON DATABASE {} FROM PUBLIC").format(sql.Identifier(d.name)))
            c.execute(
                sql.SQL("GRANT CONNECT ON DATABASE {} TO {}").format(
                    sql.Identifier(d.name), sql.Identifier(d.role)
                )
            )
            c.execute("REVOKE ALL ON SCHEMA public FROM PUBLIC")
            c.execute(sql.SQL("GRANT USAGE ON SCHEMA public TO {}").format(sql.Identifier(d.role)))
            c.execute(
                sql.SQL(
                    "ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT SELECT, INSERT, UPDATE, DELETE "
                    "ON TABLES TO {}"
                ).format(sql.Identifier(d.role))
            )
            c.execute(sql.SQL("ALTER ROLE {} SET search_path = public").format(sql.Identifier(d.role)))
        _verify_disposable_isolation(d)
        return d

    yield make

    failures = []
    for d in reversed(made):
        try:
            if d.database_created:
                admin.execute(
                    "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                    "WHERE datname = %s AND pid <> pg_backend_pid()",
                    (d.name,),
                )
                admin.execute(sql.SQL("DROP DATABASE IF EXISTS {}").format(sql.Identifier(d.name)))
                d.database_created = bool(
                    admin.execute("SELECT 1 FROM pg_database WHERE datname = %s", (d.name,)).fetchone()
                )
            if d.role_created:
                admin.execute(sql.SQL("DROP ROLE IF EXISTS {}").format(sql.Identifier(d.role)))
                d.role_created = bool(
                    admin.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (d.role,)).fetchone()
                )
        except psycopg.Error as e:
            failures.append(f"{d.name}: {type(e).__name__}")
        if d.database_created or d.role_created:
            failures.append(f"{d.name}: still present (database={d.database_created}, role={d.role_created})")
    assert not failures, f"disposable resources not removed: {failures}"


# ---- oracles -----------------------------------------------------------------


def assert_page(page, limit, offset):
    assert set(page) == {"items", "next_offset"}, page
    assert isinstance(page["items"], list) and len(page["items"]) <= limit
    if page["next_offset"] is not None:
        assert isinstance(page["next_offset"], int)
        assert page["next_offset"] == offset + len(page["items"]) and len(page["items"]) > 0
    for item in page["items"]:
        assert_library_shape(item)


def assert_library_shape(body):
    assert set(body) == FIELDS, body
    uuid.UUID(body["id"])
    assert body["status"] in ("active", "archived")
    assert isinstance(body["revision"], int) and body["revision"] >= 1
    assert isinstance(body["name"], str) and body["name"]
    assert body["description"] is None or isinstance(body["description"], str)
    created, updated = _instant(body["created_at"]), _instant(body["updated_at"])
    assert created <= updated


def _instant(value):
    from datetime import datetime

    assert isinstance(value, str) and value, value
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    assert parsed.tzinfo is not None, value
    return parsed


def assert_library(body, **expected):
    assert_library_shape(body)
    for key, value in expected.items():
        assert body[key] == value, (key, body[key], value)


def assert_etag(response, revision):
    assert response.headers.get("ETag") == f'"{revision}"', response.headers


def assert_problem(response, status, problem_type=None):
    assert response.status_code == status, response.text
    assert response.headers["content-type"].startswith("application/problem+json"), response.headers
    problem = response.json()
    assert set(problem) <= {"type", "title", "status", "detail", "instance"}, problem
    assert {"type", "title", "status"} <= set(problem), problem
    assert problem["status"] == status, problem
    assert isinstance(problem["type"], str) and isinstance(problem["title"], str)
    expected = problem_type or PROBLEM_TYPES.get(status)
    if expected:
        assert problem["type"] == expected, problem
    text = response.text.lower()
    for leak in ("select ", "insert into", "update library", "traceback", 'file "'):
        assert leak not in text, text
    return problem


def assert_matches_row(body, row):
    assert body == {
        "id": row[0],
        "name": row[1],
        "description": row[2],
        "status": row[3],
        "revision": row[4],
        "created_at": body["created_at"],
        "updated_at": body["updated_at"],
    }, (body, row)
    assert _instant(body["created_at"]) == row[5] and _instant(body["updated_at"]) == row[6], (body, row)
