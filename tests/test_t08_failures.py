"""F17-T08 (LIB-01/07/08): transaction failure, error mapping and unknown commit outcome."""

import time

import httpx
import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg import sql

from conftest import UNAVAILABLE_TYPES, Service, assert_etag, assert_problem

pytestmark = pytest.mark.admin


def apply(*args, **kwargs):
    from lore_library.migrate import apply as migrate

    return migrate(*args, **kwargs)


def _count_named(d, name):
    with d.runtime_connect() as conn:
        return conn.execute("SELECT count(*) FROM library WHERE name = %s", (name,)).fetchone()[0]


def test_statement_failure_before_commit_is_not_success(disposable):
    d = disposable()
    apply(d.admin_dsn)
    service = Service(d.runtime_dsn)
    service.start()
    try:
        with httpx.Client(base_url=service.base_url, timeout=15.0) as c:
            keep = c.post("/v1/libraries", json={"name": "kept"}).json()
            # A real constraint violation: the statement fails inside the transaction, before commit.
            with d.admin_connect() as admin:
                admin.execute("ALTER TABLE library ADD CONSTRAINT f17_reject CHECK (name <> 'reject-me')")
            try:
                r = c.post("/v1/libraries", json={"name": "reject-me", "description": "partial"})
                problem = assert_problem(r, 500)
                assert problem["type"] == "urn:lorelibrary:problem:internal-error"
            finally:
                with d.admin_connect() as admin:
                    admin.execute("ALTER TABLE library DROP CONSTRAINT f17_reject")

            # No partial mutation, verified on a separate connection; earlier data is intact.
            assert _count_named(d, "reject-me") == 0
            assert c.get(f"/v1/libraries/{keep['id']}").status_code == 200
            # The failure left the service usable.
            again = c.post("/v1/libraries", json={"name": "after-failure"})
            assert again.status_code == 201, again.text
            assert _count_named(d, "after-failure") == 1
    finally:
        service.stop()


class _CommitIsLost:
    """A real connection whose commit is interrupted, as happens when the connection drops."""

    def __init__(self, conn):
        self._conn = conn
        self.commits = 0

    def __getattr__(self, name):
        return getattr(self._conn, name)

    def commit(self):
        self.commits += 1
        self._conn.rollback()
        self._conn.close()
        raise psycopg.OperationalError("connection lost during commit")

    # An implementation may manage the transaction with ``with connection:``; psycopg commits
    # on a clean exit, so the fault must apply there too and not bypass the wrapper.
    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        if exc_type is None:
            self.commit()
        else:
            self._conn.__exit__(exc_type, exc, tb)
        return False


def test_unknown_commit_outcome_is_distinct_and_not_replayed(disposable, monkeypatch):
    d = disposable()
    apply(d.admin_dsn)
    monkeypatch.setenv("LORE_LIBRARY_DATABASE_URL", d.runtime_dsn)
    from lore_library.app import create_app

    lost = []
    armed = False

    def connect():
        conn = psycopg.connect(d.runtime_dsn)
        if not armed:
            return conn
        wrapper = _CommitIsLost(conn)
        lost.append(wrapper)
        return wrapper

    with TestClient(create_app(connect=connect)) as client:
        armed = True
        r = client.post("/v1/libraries", json={"name": "unknown-outcome"})
        problem = assert_problem(r, 503)
        assert problem["type"] == "urn:lorelibrary:problem:commit-outcome-unknown"
        time.sleep(0.5)
        # The mutation commit was attempted once; connection counts are not an oracle.
        assert sum(wrapper.commits for wrapper in lost) == 1
        armed = False
        # The outcome is genuinely unknown: zero or one committed row, never two.
        count = _count_named(d, "unknown-outcome")
        assert count in (0, 1)
        time.sleep(0.3)
        assert _count_named(d, "unknown-outcome") == count
        # A read afterwards uses a fresh connection and reports the real state.
        listed = client.get("/v1/libraries", params={"status": "all", "limit": 100})
        assert listed.status_code == 200
        matching = [i["name"] for i in listed.json()["items"] if i["name"] == "unknown-outcome"]
        assert matching == (["unknown-outcome"] if count else [])


def test_unavailable_database_is_reported_and_recovers(disposable):
    d = disposable(connection_limit=1)
    apply(d.admin_dsn)
    service = Service(d.runtime_dsn)
    service.start()
    limit = sql.SQL("ALTER ROLE {} CONNECTION LIMIT {}")
    role = sql.Identifier(d.role)
    try:
        with httpx.Client(base_url=service.base_url, timeout=15.0) as c:
            assert c.get("/v1/libraries", params={"limit": 1}).status_code == 200
            d.admin.execute(limit.format(role, sql.Literal(0)))
            d.admin.execute(
                "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                "WHERE usename = %s AND pid <> pg_backend_pid()",
                (d.role,),
            )
            problem = assert_problem(c.post("/v1/libraries", json={"name": "while-down"}), 503)
            assert problem["type"] in UNAVAILABLE_TYPES
            problem = assert_problem(c.get("/v1/libraries", params={"limit": 1}), 503)
            assert problem["type"] == "urn:lorelibrary:problem:persistence-unavailable"
            assert c.get("/v1/libraries/not-a-uuid").status_code == 422  # input errors still mapped
            d.admin.execute(limit.format(role, sql.Literal(1)))
            deadline = time.monotonic() + 15
            while time.monotonic() < deadline:
                try:
                    if c.get("/v1/libraries", params={"limit": 1}).status_code == 200:
                        break
                except httpx.HTTPError:
                    pass
                time.sleep(0.1)
            else:
                raise AssertionError("service did not recover after the database became reachable")
            created = c.post("/v1/libraries", json={"name": "after-recovery"})
            assert created.status_code == 201, created.text
            assert _count_named(d, "while-down") in (0, 1)
            assert _count_named(d, "after-recovery") == 1
    finally:
        service.stop()


def test_successful_create_is_visible_on_a_new_connection_and_process(disposable):
    d = disposable()
    apply(d.admin_dsn)
    service = Service(d.runtime_dsn)
    service.start()
    try:
        with httpx.Client(base_url=service.base_url, timeout=15.0) as c:
            r = c.post("/v1/libraries", json={"name": "durable"})
            assert r.status_code == 201, r.text
            assert_etag(r, 1)
            library_id = r.json()["id"]
        service.restart()
        with httpx.Client(base_url=service.base_url, timeout=15.0) as c:
            got = c.get(f"/v1/libraries/{library_id}")
            assert got.status_code == 200 and got.json()["name"] == "durable"
            assert _count_named(d, "durable") == 1
    finally:
        service.stop()
