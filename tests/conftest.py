"""Shared fixtures for the LL-F17 library-management baseline.

Environment:
  LORELIBRARY_TEST_DATABASE_URL        runtime login for the dedicated test database (required)
  LORELIBRARY_TEST_DATABASE_NAME       expected current_database() (default lore_library_test)
  LORELIBRARY_TEST_ADMIN_URL           migration authority as a libpq conninfo or URL, e.g.
                                       ``host=/path/to/run port=5432 user=postgres``; enables
                                       ``admin`` tests and, with the next two variables, the
                                       cleanup of run-owned content rows
  LORELIBRARY_TEST_CLUSTER_ID          pg_control_system().system_identifier of the private lab
                                       cluster; proven equal for both logins before content cleanup
  LORELIBRARY_TEST_ADMIN_TRANSPORT     ``socket`` (default) or ``tcp``; see ``admin_transport``

When the environment names no LORELIBRARY_TEST_DATABASE_URL, ``run_dsn`` reads the settings that
``scripts/dev-setup.sh`` generated on a Mac, ``~/.config/stellatopia/env/lore-library-test.env``, and
applies every name of that file which the environment does not set. An environment that sets the
variable never reads the file. Without the variable and without a usable file, the run still fails.
``admin_url`` reads that file the same way when the environment names no LORELIBRARY_TEST_ADMIN_URL
and the file is there, so a selection that needs only the migration authority does not skip;
without the file, the tests that need the authority are skipped as before.

Tests use synthetic records only and never reset the shared database. Known run-owned IDs
are removed at session teardown. Unattributed new rows are reported, never deleted.

Every service is reached over loopback and never through a proxy. macOS proxy settings are read by
httpx and urllib for loopback addresses as well, so ``127.0.0.1`` and ``localhost`` are excluded from
proxying before the first client exists. Exclusions already present in the environment are kept.
"""

import json
import os
import pathlib
import re
import secrets
import shutil
import socket
import subprocess
import sys
import time
import urllib.parse
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from unittest import mock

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

for _name in ("NO_PROXY", "no_proxy"):
    os.environ[_name] = ",".join(
        dict.fromkeys(
            [
                *(entry.strip() for entry in os.environ.get(_name, "").split(",")),
                "127.0.0.1",
                "localhost",
            ]
        )
    )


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

    def __init__(self, database_url, env_overrides=None, drop_config=False, env_allowlist=None):
        """``env_allowlist`` starts the service with only those ambient variables (real model runs)."""

        self.env_allowlist = env_allowlist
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
        ambient = os.environ.items()
        env_ = (
            {k: v for k, v in ambient if k in self.env_allowlist}
            if self.env_allowlist is not None
            else {k: v for k, v in ambient if not k.startswith("LORE_LIBRARY_")}
        )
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


def local_test_settings():
    """The settings file that ``scripts/dev-setup.sh`` generates on this Mac."""
    config = pathlib.Path(os.environ.get("XDG_CONFIG_HOME") or pathlib.Path.home() / ".config")
    return config / "stellatopia" / "env" / "lore-library-test.env"


def read_settings(path):
    """The ``NAME=value`` lines of a settings file, as under ``uv run --env-file``: blank lines and
    comments are skipped, and a pair of quotes around a value is removed."""
    settings = {}
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        name, separator, value = line.partition("=")
        if not separator or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name):
            pytest.fail(f"{path} line {number} is not NAME=value: {line!r}", pytrace=False)
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
            value = value[1:-1]
        settings[name] = value
    return settings


def load_local_test_settings():
    """Apply the settings that ``scripts/dev-setup.sh`` generated for this Mac.

    As under ``uv run --env-file``, a variable that the environment already sets is never replaced.
    A file that is missing or unusable is an environment error, like the unset variable.
    """
    path = local_test_settings()
    if not path.is_file():
        pytest.fail(
            f"{path} does not exist: set LORELIBRARY_TEST_DATABASE_URL, or run scripts/dev-setup.sh on macOS",
            pytrace=False,
        )
    try:
        settings = read_settings(path)
    except OSError as exc:
        pytest.fail(f"{path} cannot be read: {exc}", pytrace=False)
    for name, value in settings.items():
        os.environ.setdefault(name, value)


def test_setting(name, *, file_required):
    """The value of the test variable ``name``: from the environment, else from the generated settings.

    The environment wins, and then the file is not read. Only when the environment does not set
    ``name`` is the file applied, as ``load_local_test_settings`` does. Whether the file has to be
    there is the one difference between the two callers, hence ``file_required``: the test database
    is required, so a missing file is an environment error; the migration authority is optional, so
    without the file None is returned and the file is not read at all.
    """
    value = env(name)
    if not value:
        if file_required or local_test_settings().is_file():
            load_local_test_settings()
        value = env(name)
    return value


@pytest.fixture(scope="session")
def run_dsn():
    value = test_setting("LORELIBRARY_TEST_DATABASE_URL", file_required=True)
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
        self.initial_ids = self._ids()
        self.before_create = set()
        self.c.event_hooks["request"].append(self._before_creation)
        self.c.event_hooks["response"].append(self._track_creation)

    def _ids(self):
        return {row[0] for row in self.conn.execute("SELECT id FROM library")}

    def _before_creation(self, request):
        if request.method == "POST" and request.url.path == "/v1/libraries":
            self.before_create = self._ids()

    def _track_creation(self, response):
        if (
            response.request.method == "POST"
            and response.request.url.path == "/v1/libraries"
            and response.status_code == 201
        ):
            response.read()
            try:
                library_id = uuid.UUID(response.json()["id"])
                request = json.loads(response.request.content)
                name = request["name"].strip()
                description = request.get("description")
            except (ValueError, KeyError, TypeError, AttributeError):
                # Teardown reports any unattributed residue, without guessing ownership.
                return
            row = self.row(str(library_id))
            if (
                library_id not in self.initial_ids
                and library_id not in self.before_create
                and row is not None
                and row[1:3] == (name, description)
            ):
                self.created.add(library_id)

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
        owned_id = uuid.UUID(library_id)
        assert owned_id not in self._ids(), "Seed ID already exists"
        self.created.add(owned_id)
        try:
            self.conn.execute(
                "INSERT INTO library (id, name, description, status, revision) VALUES (%s, %s, %s, %s, %s)",
                (library_id, name if name is not None else PREFIX + "seed", description, status, 1),
            )
        except psycopg.errors.UniqueViolation:
            self.created.discard(owned_id)
            raise
        if created_at is not None:
            self.conn.execute(
                "UPDATE library SET created_at = %s, updated_at = %s WHERE id = %s",
                (created_at, created_at, library_id),
            )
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
            self.conn.execute("DELETE FROM library WHERE id = ANY(%s)", (list(self.created),))
        remaining = self._ids() - self.initial_ids
        assert not remaining, f"New rows remain; unknown ownership, not deleted: {sorted(remaining)}"


def assert_runtime_identity(conn):
    expected = "lore_library_test"
    assert env("LORELIBRARY_TEST_DATABASE_NAME", expected) == expected
    identity = conn.execute("SELECT current_database(), current_user").fetchone()
    assert identity == (expected, expected), "Unexpected test database or runtime role"
    privileges = conn.execute(
        "SELECT rolsuper, rolcreatedb, rolcreaterole, rolreplication, rolbypassrls "
        "FROM pg_roles WHERE rolname = current_user"
    ).fetchone()
    assert privileges == (False, False, False, False, False), "Unexpected privileged test login"


def assert_connect_denied(conninfo, database):
    # F51 verify.py classifies connection-time rejection by the server message:
    # psycopg does not reliably expose SQLSTATE for a failed connection.
    target = make_conninfo(conninfo, dbname=database, connect_timeout=5)
    try:
        with psycopg.connect(target):
            pytest.fail(f"Unexpected CONNECT access to {database}")
    except psycopg.OperationalError as exc:
        assert f'permission denied for database "{database}"' in str(exc).lower(), (
            f"CONNECT denial not established for {database} ({type(exc).__name__})"
        )


@pytest.fixture(scope="session")
def db(run_dsn):
    with psycopg.connect(run_dsn, autocommit=True) as conn:
        assert_runtime_identity(conn)
        yield conn


@pytest.fixture(scope="session")
def source_root(tmp_path_factory):
    """The managed local root for original source bytes of the shared test service."""
    return tmp_path_factory.mktemp("source-root")


@pytest.fixture(scope="session")
def server(run_dsn, db, source_root):
    service = Service(run_dsn, env_overrides={"LORE_LIBRARY_SOURCE_ROOT": str(source_root)})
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


ADMIN_TRANSPORTS = ("socket", "tcp")


def admin_transport():
    """How the tests reach the migration authority: over the local Unix socket, or over loopback TCP.

    The socket is the default, as in CI. ``LORELIBRARY_TEST_ADMIN_TRANSPORT=tcp`` is for a cluster that
    runs in a container on macOS, where no host process can open the socket directory: the authority
    must then be the loopback endpoint, still without a password. TCP is never selected implicitly:
    the variable is absent for the default, and any other value is refused.
    """
    transport = env("LORELIBRARY_TEST_ADMIN_TRANSPORT", "socket")
    assert transport in ADMIN_TRANSPORTS, (
        f"LORELIBRARY_TEST_ADMIN_TRANSPORT must be one of {ADMIN_TRANSPORTS}: {transport!r}"
    )
    return transport


def verified_admin_conninfo(value):
    """The migration authority as libpq conninfo, refused unless it is the expected login and endpoint.

    ``admin_url`` and the cleanup connection prove the same things; the cluster identity is proven
    separately by the connection that writes (``verified_cleanup_connection``).
    """
    parameters = conninfo_to_dict(value)
    host = parameters.get("host", "")
    assert parameters.get("user") == "postgres", "migration authority must be the postgres login"
    if admin_transport() == "socket":
        assert host.startswith("/") and "," not in host and not parameters.get("hostaddr"), (
            "migration authority must use the local Unix socket directory"
        )
    else:
        assert host == "127.0.0.1" and "," not in host and not parameters.get("hostaddr"), (
            "migration authority must use the loopback TCP endpoint"
        )
    assert not parameters.get("password"), "migration authority must not carry a password"
    return make_conninfo(**parameters)


def authority_is_local():
    """Whether the migration authority connection has no server address: true only on the socket."""
    return admin_transport() == "socket"


@pytest.fixture(scope="session")
def admin_url():
    """The migration authority as a libpq conninfo; it must be the superuser on the expected endpoint."""
    # The authority is optional: without the generated settings file those tests skip as before.
    value = test_setting("LORELIBRARY_TEST_ADMIN_URL", file_required=False)
    if not value:
        pytest.skip("LORELIBRARY_TEST_ADMIN_URL is not set")
    return verified_admin_conninfo(value)


@pytest.fixture(scope="session")
def admin(admin_url):
    with psycopg.connect(f"{admin_url} dbname=postgres", autocommit=True) as conn:
        assert conn.execute(
            "SELECT current_database(), current_user, inet_server_addr() IS NULL, rolsuper "
            "FROM pg_roles WHERE rolname = current_user"
        ).fetchone() == ("postgres", "postgres", authority_is_local(), True), "Unexpected migration authority"
        yield conn


@dataclass
class Disposable:
    """A fresh database with its own least-privilege login, mirroring the F51 isolation contract.

    Migration/admin access uses the authority endpoint of ``admin_url``; the runtime login uses TCP.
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
    for other in ("postgres", "lore_library_test", "lore_library_dev", "template1"):
        assert_connect_denied(d.runtime_dsn, other)


@pytest.fixture
def disposable(admin, admin_url):
    """Yield a factory; only successfully created resources are eligible for teardown."""
    port = int(conninfo_to_dict(admin_url).get("port", 5432))
    made = []

    def make(connection_limit=5):
        d = Disposable(
            admin_url=admin_url,
            port=port,
            name=f"lore_library_f17_{uuid.uuid4().hex}",
            role=f"f17_{uuid.uuid4().hex}",
            password=secrets.token_urlsafe(32),
            connection_limit=connection_limit,
        )
        assert not admin.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (d.role,)).fetchone()
        assert not admin.execute("SELECT 1 FROM pg_database WHERE datname = %s", (d.name,)).fetchone()
        made.append(d)
        d.admin = admin
        # CREATE ROLE takes no bind parameters: compose the password with sql.Literal.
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
        d.role_created = True
        admin.execute(
            sql.SQL(
                "CREATE DATABASE {} OWNER postgres ENCODING 'UTF8' TEMPLATE template0 "
                "LC_COLLATE 'C.UTF-8' LC_CTYPE 'C.UTF-8'"
            ).format(sql.Identifier(d.name))
        )
        d.database_created = True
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
            # A failed CREATE may have an ambiguous outcome. Detect but never drop an
            # unconfirmed resource, including one created by a competing owner.
            database_present = (
                admin.execute("SELECT 1 FROM pg_database WHERE datname = %s", (d.name,)).fetchone()
                is not None
            )
            role_present = (
                admin.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (d.role,)).fetchone() is not None
            )
            if database_present or role_present:
                failures.append(
                    f"{d.name}: resource remains (database={database_present}, role={role_present})"
                )
        except psycopg.Error as e:
            failures.append(f"{d.name}: cleanup/ownership verification failed ({type(e).__name__})")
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


# ---- knowledge pipeline (LL-F18-F22) shared harness ---------------------------

CONTENT_TABLES = ("wiki_article", "raw_source")


def purge_content(conn, library_ids):
    """Remove run-owned source and Wiki rows before their libraries are deleted."""
    if library_ids:
        for table in CONTENT_TABLES:
            conn.execute(
                sql.SQL("DELETE FROM {} WHERE library_id = ANY(%s)").format(sql.Identifier(table)),
                (list(library_ids),),
            )


def cluster_identity(conn):
    """(database, login, cluster system identifier, local socket, superuser) of one connection."""
    return conn.execute(
        "SELECT current_database(), current_user, "
        "(SELECT system_identifier FROM pg_control_system()), "
        "inet_server_addr() IS NULL, rolsuper FROM pg_roles WHERE rolname = current_user"
    ).fetchone()


def verified_cleanup_connection(run_dsn, db):
    """The migration authority on the runtime login's own database, proven before any write.

    Both logins must name the same database of the explicitly identified cluster: the authority is
    a superuser (``admin_url``), the runtime login is the unprivileged test role, and
    the test DSN must not be the ambient shell default. The runtime login's own DELETE is not a
    fallback; the authority must not be the runtime login itself.
    """
    value = env("LORELIBRARY_TEST_ADMIN_URL")
    assert value, (
        "Run-owned content cleanup needs LORELIBRARY_TEST_ADMIN_URL: "
        "the runtime login's own DELETE is not a fallback"
    )
    expected_cluster = env("LORELIBRARY_TEST_CLUSTER_ID")
    assert expected_cluster, (
        "Run-owned content cleanup needs LORELIBRARY_TEST_CLUSTER_ID "
        "(pg_control_system().system_identifier of the private lab cluster)"
    )
    runtime = cluster_identity(db)
    parameters = conninfo_to_dict(verified_admin_conninfo(value))
    ambient = env("LORE_LIBRARY_DATABASE_URL")
    assert not ambient or make_conninfo(ambient) != make_conninfo(run_dsn), (
        "LORELIBRARY_TEST_DATABASE_URL is the ambient shell default, not an isolated test database"
    )
    parameters["dbname"] = runtime[0]
    conn = psycopg.connect(make_conninfo(**parameters), autocommit=True)
    try:
        authority = cluster_identity(conn)
        assert authority[0] == runtime[0], "Cleanup authority is not on the runtime login's database"
        local = authority_is_local()
        assert authority[1] == "postgres" and authority[3] is local and authority[4] is True, (
            "Unexpected cleanup authority"
        )
        assert authority[2] == runtime[2] == int(expected_cluster), (
            "Admin and runtime logins are not both on the identified private cluster"
        )
        assert runtime[1] != authority[1], "Cleanup authority must not be the runtime login"
    except BaseException:
        conn.close()
        raise
    return conn


@pytest.fixture(scope="session")
def content_cleanup(db, run_dsn):
    """Return ``purge(library_ids)`` with the verified migration authority on this test database."""
    with verified_cleanup_connection(run_dsn, db) as conn:
        yield lambda ids: purge_content(conn, ids)


class Owned:
    """Libraries created through one served instance, removed by their run-owned ids."""

    def __init__(self, client, conn, purge):
        self.c = client
        self.conn = conn
        self.purge = purge
        self.ids = set()

    def create(self, name=None):
        response = self.c.post("/v1/libraries", json={"name": name or PREFIX + "owned"})
        assert response.status_code == 201, response.text
        self.ids.add(uuid.UUID(response.json()["id"]))
        return response.json()

    def cleanup(self):
        self.purge(self.ids)
        if self.ids:
            self.conn.execute("DELETE FROM library WHERE id = ANY(%s)", (list(self.ids),))


@contextmanager
def owned_libraries(client, db, content_cleanup):
    """Libraries created through a test's own served instance, removed by their run-owned ids."""
    owned = Owned(client, db, content_cleanup)
    try:
        yield owned
    finally:
        owned.cleanup()


def assert_refuses_startup(service):
    status, output = service.start_expecting_failure()
    assert status > 0, output
    assert "startup refused" in output.lower(), output
    assert "traceback" not in output.lower(), output


ROOT = pathlib.Path(__file__).resolve().parents[1]


def files_under(root):
    """Relative paths of every non-directory entry below ``root``; symlinks are listed, not followed."""
    root = pathlib.Path(root)
    return sorted(
        str(path.relative_to(root)) for path in root.glob("**/*") if not path.is_dir() or path.is_symlink()
    )


UPLOAD_MEDIA = {"Content-Type": "application/octet-stream"}
TEST_MODEL = "test-provider/test-model"
TEST_CREDENTIAL = "test-driver-key"
UNRELATED_SECRET = "LL_TEST_UNRELATED_SECRET"


def seed_scripted_runtime_assets(runtime_dir):
    """Structural assets only for the scripted executable; not evidence of native SDK loading."""
    home = runtime_dir / "opencode"
    catalog = home / "cache" / "opencode" / "models.json"
    catalog.parent.mkdir(parents=True, exist_ok=True)
    catalog.write_text(
        json.dumps(
            {
                "synthetic": {
                    "id": "synthetic",
                    "name": "Synthetic",
                    "models": {
                        "test-model": {
                            "id": "test-model",
                            "name": "Synthetic model",
                            "limit": {"context": 200000, "output": 32000},
                        }
                    },
                }
            }
        ),
        encoding="utf-8",
    )
    config = home / "config" / "opencode"
    plugin = config / "node_modules" / "@opencode-ai" / "plugin"
    (plugin / "dist").mkdir(parents=True, exist_ok=True)
    metadata = {
        "name": "@opencode-ai/plugin",
        "version": "1.19.6",
        "type": "module",
        "main": "./dist/index.js",
        "exports": {".": "./dist/index.js"},
    }
    (plugin / "package.json").write_text(json.dumps(metadata), encoding="utf-8")
    (plugin / "dist" / "index.js").write_text("export {};\n", encoding="utf-8")
    package = {"name": "synthetic-runtime-fixture", "dependencies": {"@opencode-ai/plugin": "1.19.6"}}
    (config / "package.json").write_text(json.dumps(package), encoding="utf-8")
    lock = {
        "name": package["name"],
        "lockfileVersion": 3,
        "packages": {
            "": package,
            "node_modules/@opencode-ai/plugin": {"version": "1.19.6"},
        },
    }
    (config / "package-lock.json").write_text(json.dumps(lock), encoding="utf-8")


class Rig:
    """One served instance with its own managed source root and private runtime directory.

    The model is the scripted driver (``fake``); QMD is the real binary when ``qmd`` is given.
    The credential command prints a test key and touches ``marker`` when it runs.
    """

    def __init__(self, run_dsn, db, content_cleanup, fake, directory, *, model=True, qmd=""):
        self.fake = fake
        self.qmd = qmd
        self.db = db
        self.purge = content_cleanup
        self.directory = directory
        self.root = directory / "source-root"
        self.runtime = directory / "runtime"
        self.marker = directory / "credential-command-ran"
        self.root.mkdir(parents=True)
        self.service = Service(run_dsn)
        self.service.env_overrides = self._environment(model, qmd)
        self.c = None
        self.owned = None

    def _environment(self, model, qmd):
        values = {
            "LORE_LIBRARY_SOURCE_ROOT": str(self.root),
            "LORE_LIBRARY_RUNTIME_DIR": str(self.runtime),
            "LORE_LIBRARY_API_URL": self.service.base_url,
            "LORE_LIBRARY_TOKEN_COMMAND": f"sh -c 'echo {TEST_CREDENTIAL}; touch {self.marker}'",
            "LORE_LIBRARY_MODEL": TEST_MODEL,
            # Explicit synthetic endpoint; the scripted binary never contacts a provider.
            "LORE_LIBRARY_LLM_BASE_URL": "http://127.0.0.1:1/v1",
            UNRELATED_SECRET: "not-for-the-model",
        }
        if model:
            values["LORE_LIBRARY_OPENCODE_BIN"] = str(self.fake.bin)
        if qmd:
            values["LORE_LIBRARY_QMD_BIN"] = qmd
        return values

    def use_real_model(self, real, opencode_bin):
        """Replace the scripted model and its fake credential by the explicitly authorized real ones."""
        self.service.env_allowlist = REAL_SERVICE_ENV
        self.service.env_overrides = real_model_environment(
            real,
            runtime=self.runtime,
            source_root=self.root,
            qmd=self.qmd,
            api_url=self.base_url,
            opencode_bin=opencode_bin,
        )
        prepare_real_runtime(self.service.env_overrides, real, self.runtime)

    @property
    def base_url(self):
        return self.service.base_url

    def start(self):
        self.service.start()
        self.c = httpx.Client(base_url=self.base_url, timeout=60.0)
        self.owned = Owned(self.c, self.db, self.purge)
        return self

    def stop(self):
        if self.c is not None:
            self.c.close()
            self.c = None
            self.owned.cleanup()
            self.owned = None
        self.service.stop()

    def restart(self, drop=()):
        """A new process on the same database, runtime directory and source root, without ``drop``."""
        for name in drop:
            self.service.env_overrides.pop(name, None)
        self.service.restart()

    @staticmethod
    def url(library_id):
        return f"/v1/libraries/{library_id}"

    def library(self, name=None):
        return self.owned.create(name)

    def upload(self, library_id, filename, content):
        response = self.c.post(
            self.url(library_id) + "/sources",
            params={"filename": filename},
            content=content,
            headers=UPLOAD_MEDIA,
        )
        assert response.status_code == 201, response.text
        return response.json()

    def resolve(self, library_id, **ref):
        return self.c.post(self.url(library_id) + "/sources/resolve", json={"source_ref": ref})


@pytest.fixture(scope="session")
def qmd_bin():
    value = env("LORE_LIBRARY_TEST_QMD_BIN")
    if not value:
        pytest.skip("LORE_LIBRARY_TEST_QMD_BIN is not set")
    return value


@pytest.fixture(scope="module")
def fake(tmp_path_factory):
    from fake_opencode import Fake

    driver = Fake(tmp_path_factory.mktemp("fake-opencode"), model_key=TEST_CREDENTIAL)
    yield driver
    driver.close()


@pytest.fixture
def fresh(fake):
    """Each test starts with no queued model steps and no earlier observations."""
    fake.clear()
    yield


@pytest.fixture(scope="module")
def rigs(run_dsn, db, content_cleanup, fake, tmp_path_factory):
    """Factory for served instances with the scripted model; everything made is stopped at the end."""
    made = []

    def make(name, *, model=True, qmd="", real=None):
        directory = tmp_path_factory.mktemp("rig-" + name)
        rig = Rig(run_dsn, db, content_cleanup, fake, directory, model=model, qmd=qmd)
        made.append(rig)
        if real:
            rig.use_real_model(real, directory / "opencode")
        elif model:
            seed_scripted_runtime_assets(rig.runtime)
        return rig.start()

    yield make
    for rig in reversed(made):
        rig.stop()


@pytest.fixture(scope="module")
def rig(rigs, qmd_bin):
    """The scripted model, the real QMD and managed source storage on one loopback instance."""
    return rigs("pipeline", qmd=qmd_bin)


# ---- real OpenCode (opt-in; runtime safety of a real launch) --------------------

REAL_SERVICE_ENV = ("PATH", "LANG", "LC_ALL", "LC_CTYPE", "TZ")
REAL_SETTINGS = {
    "model": "LORE_LIBRARY_TEST_REAL_MODEL",
    "base_url": "LORE_LIBRARY_TEST_REAL_BASE_URL",
    "token_command": "LORE_LIBRARY_TEST_REAL_TOKEN_COMMAND",
    "opencode_bin": "LORE_LIBRARY_TEST_OPENCODE_BIN",
    "opencode_cache": "LORE_LIBRARY_TEST_OPENCODE_CACHE",
    "opencode_sdk": "LORE_LIBRARY_TEST_OPENCODE_SDK",
}
REAL_WRAPPER = """#!{python}
import os, sys
sys.path.insert(0, {tests_dir!r})
import child_env
child_env.record_file({record!r})
os.execv({real!r}, [{real!r}, *sys.argv[1:]])
"""


@dataclass(frozen=True)
class RealModel:
    """The explicitly authorized provider, model, credential source and preinstalled cache."""

    model: str
    base_url: str
    token_command: str
    opencode_bin: str
    opencode_cache: str
    opencode_sdk: str

    @property
    def provider(self):
        return self.model.split("/", 1)[0]

    @property
    def model_id(self):
        return self.model.split("/", 1)[1]


def real_model_runtime():
    """The real OpenCode settings, or no real launch at all.

    Without LORE_LIBRARY_TEST_LLM=1 nothing is launched. With it every setting must be explicit:
    an incomplete configuration is an error, never a skip and never a fallback to another provider.
    """
    if env("LORE_LIBRARY_TEST_LLM") != "1":
        pytest.skip("LORE_LIBRARY_TEST_LLM is not 1: no real OpenCode is launched")
    if sys.platform != "linux":
        pytest.skip(
            "Real OpenCode run refused: refuse_unless_offline proves the loopback-only network "
            "namespace through /sys/class/net, which only Linux provides"
        )
    missing = [name for name in REAL_SETTINGS.values() if not env(name)]
    assert not missing, f"Real OpenCode run refused; explicit settings missing: {missing}"
    model = env(REAL_SETTINGS["model"])
    assert model.count("/") == 1 and all(model.split("/")), (
        "Real OpenCode run refused: the model must be provider/model"
    )
    binary = env(REAL_SETTINGS["opencode_bin"])
    assert os.path.isfile(binary) and os.access(binary, os.X_OK), (
        "Real OpenCode run refused: the pinned binary is missing or not executable"
    )
    cache = env(REAL_SETTINGS["opencode_cache"])
    assert os.path.isdir(cache) and os.listdir(cache), (
        "Real OpenCode run refused: the preinstalled OpenCode cache is missing; "
        "an offline run cannot fetch the plugin SDK"
    )
    sdk = pathlib.Path(env(REAL_SETTINGS["opencode_sdk"]))
    assert all((sdk / name).is_file() for name in ("package.json", "package-lock.json"))
    assert (sdk / "node_modules" / "@opencode-ai" / "plugin" / "package.json").is_file(), (
        "Real OpenCode run refused: the preinstalled plugin SDK is missing"
    )
    return RealModel(
        model, env(REAL_SETTINGS["base_url"]), env(REAL_SETTINGS["token_command"]), binary, cache, str(sdk)
    )


def refuse_unless_offline(runtime_dir):
    """A real launch needs an enforced loopback-only boundary and no injected project instructions."""
    interfaces = sorted(os.listdir("/sys/class/net"))
    assert interfaces == ["lo"], (
        f"Real OpenCode run refused: this process is not confined to a loopback-only network "
        f"namespace (interfaces: {interfaces}); an unconfigured OpenCode would reach its own provider"
    )
    for directory in (runtime_dir, *runtime_dir.parents):
        assert not (directory / "AGENTS.md").exists(), (
            f"Real OpenCode run refused: {directory / 'AGENTS.md'} would be injected into the model context"
        )


def real_model_environment(real, *, runtime, source_root, qmd, api_url, opencode_bin):
    """The service configuration of a real run; ``opencode_bin`` is written as the observing wrapper."""
    opencode_bin.write_text(
        REAL_WRAPPER.format(
            python=sys.executable,
            tests_dir=str(ROOT / "tests"),
            record=str(opencode_bin.with_name("child")),
            real=real.opencode_bin,
        ),
        encoding="utf-8",
    )
    opencode_bin.chmod(0o700)
    return {
        "LORE_LIBRARY_SOURCE_ROOT": str(source_root),
        "LORE_LIBRARY_RUNTIME_DIR": str(runtime),
        "LORE_LIBRARY_API_URL": api_url,
        "LORE_LIBRARY_QMD_BIN": qmd,
        "LORE_LIBRARY_OPENCODE_BIN": str(opencode_bin),
        "LORE_LIBRARY_MODEL": real.model,
        "LORE_LIBRARY_LLM_BASE_URL": real.base_url,
        "LORE_LIBRARY_TOKEN_COMMAND": real.token_command,
    }


def prepare_real_runtime(overrides, real, runtime_dir):
    """Refuse an unsafe launch, preinstall the cache, then prove the isolated runtime before the
    service (and any OpenCode process) starts, using the product's own ``prepare``."""
    from lore_library.knowledge import opencode
    from lore_library.knowledge.runtime import PLUGIN_SOURCE, RuntimeSettings

    refuse_unless_offline(runtime_dir)
    cache = runtime_dir / "opencode" / "cache"
    shutil.copytree(real.opencode_cache, cache)
    config_dir = runtime_dir / "opencode" / "config" / "opencode"
    config_dir.mkdir(parents=True)
    for name in ("package.json", "package-lock.json"):
        shutil.copyfile(pathlib.Path(real.opencode_sdk) / name, config_dir / name)
    shutil.copytree(pathlib.Path(real.opencode_sdk) / "node_modules", config_dir / "node_modules")
    with mock.patch.dict(os.environ, overrides):
        opencode.prepare(RuntimeSettings.from_env())
    home = runtime_dir / "opencode"
    plugin = home / "plugin" / "index.js"
    assert plugin.read_bytes() == (PLUGIN_SOURCE / "index.js").read_bytes(), (
        "Real OpenCode run refused: the materialized plugin is not the product plugin"
    )
    config = json.loads((home / "config" / "opencode" / "opencode.json").read_text(encoding="utf-8"))
    assert config["model"] == real.model and config["plugin"] == [str(home / "plugin")]
    assert set(config["provider"]) == {real.provider}, "another provider must be configurable"
    assert set(config["provider"][real.provider]["models"]) == {real.model_id}
    assert config["provider"][real.provider]["options"]["baseURL"] == real.base_url
    assert config["permission"] and set(config["permission"].values()) == {"deny"}
    assert any(cache.iterdir()), "Real OpenCode run refused: the OpenCode cache was not preinstalled"
