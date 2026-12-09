"""Targeted regressions for LL-F17 lifecycle and migration integrity (F17-T09)."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from hashlib import sha256

import pytest
from fastapi.testclient import TestClient

from conftest import Service, assert_problem
from lore_library.app import create_app
from lore_library.config import connect_database
from lore_library.migrate import MIGRATIONS, apply

pytestmark = pytest.mark.admin


@pytest.mark.parametrize("mutation", [False, True])
def test_saturated_admission_expires_without_opening_connection(disposable, monkeypatch, mutation):
    d = disposable()
    apply(d.admin_dsn)
    monkeypatch.setenv("LORE_LIBRARY_DATABASE_URL", d.runtime_dsn)
    connections = []

    def connect():
        conn = connect_database(d.runtime_dsn)
        connections.append(conn)
        return conn

    app = create_app(connect=connect)
    with TestClient(app) as client:
        repo = app.state.repository

        def request():
            if mutation:
                return client.post("/v1/libraries", json={"name": "timed-out"})
            return client.get("/v1/libraries")

        # The approved local runtime has five login connections; the service admits four.
        # ExitStack unwinds before executor shutdown, so a missing deadline fails without hanging.
        with ThreadPoolExecutor(max_workers=1) as worker, ExitStack() as held:
            for _ in range(4):
                held.enter_context(repo.transaction())
            before = len(connections)
            response = worker.submit(request).result(timeout=8)
            assert_problem(response, 503, "urn:lorelibrary:problem:persistence-unavailable")
            assert len(connections) == before

        with d.runtime_connect() as conn:
            assert conn.execute("SELECT count(*) FROM library").fetchone()[0] == 0

        with pytest.raises(RuntimeError, match="controlled failure"):
            with repo.transaction():
                raise RuntimeError("controlled failure")

        # All slots must be usable again, not just one slot.
        with ExitStack() as held:
            for _ in range(4):
                held.enter_context(repo.transaction())
        assert client.post("/v1/libraries", json={"name": "after-recovery"}).status_code == 201

    assert connections and all(conn.closed for conn in connections)


def test_applied_sql_checksum_blocks_changed_history_and_later_migrations(disposable, tmp_path):
    d = disposable()
    original = MIGRATIONS / "0001_library.sql"
    migration = tmp_path / original.name
    original_bytes = original.read_bytes()
    migration.write_bytes(original_bytes)
    assert apply(d.admin_dsn, migrations_dir=tmp_path) == [migration.stem]
    assert apply(d.admin_dsn, migrations_dir=tmp_path) == []
    with d.admin_connect() as conn:
        recorded = conn.execute(
            "SELECT version, checksum FROM schema_migration ORDER BY version"
        ).fetchall()
    assert recorded == [(migration.stem, sha256(original_bytes).hexdigest())]

    migration.write_bytes(original_bytes + b"\n-- altered applied migration\n")
    (tmp_path / "0002_later.sql").write_text("CREATE TABLE forbidden_later (id int);\n")
    with pytest.raises(ValueError, match="checksum"):
        apply(d.admin_dsn, migrations_dir=tmp_path)

    with d.admin_connect() as conn:
        assert conn.execute("SELECT to_regclass('public.forbidden_later')").fetchone()[0] is None
        assert conn.execute("SELECT version, checksum FROM schema_migration").fetchall() == recorded


def test_startup_refuses_mismatched_migration_checksum(disposable):
    d = disposable()
    apply(d.admin_dsn)
    service = Service(d.runtime_dsn)
    service.start()
    service.stop()
    with d.admin_connect() as conn:
        conn.execute("UPDATE schema_migration SET checksum = %s", ("0" * 64,))
    refused = Service(d.runtime_dsn)
    status, output = refused.start_expecting_failure()
    assert status > 0, output
    assert "startup refused" in output.lower(), output
    assert "traceback" not in output.lower(), output
