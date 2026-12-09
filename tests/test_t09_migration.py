"""F17-T09 (LIB-09): migration authority, runtime privileges, startup validation, resource release."""

import importlib.util
import time

import httpx
import psycopg
import pytest

from conftest import Service

pytestmark = pytest.mark.admin
URL = "LORE_LIBRARY_DATABASE_URL"


def apply(*args, **kwargs):
    from lore_library.migrate import apply as migrate

    return migrate(*args, **kwargs)


def applied(*args, **kwargs):
    from lore_library.migrate import applied as versions

    return versions(*args, **kwargs)


def test_fresh_migration_repeat_and_runtime_authority(disposable):
    d = disposable()
    versions = apply(d.admin_dsn)
    assert versions and all(isinstance(v, str) and v for v in versions)
    assert versions == sorted(versions) and len(set(versions)) == len(versions)
    assert applied(d.admin_dsn) == versions
    assert apply(d.admin_dsn) == []  # repeated migration is a no-op
    assert applied(d.admin_dsn) == versions

    with d.runtime_connect() as runtime:
        tables = {
            r[0] for r in runtime.execute("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")
        }
        assert "library" in tables
        # The runtime login uses the migrated tables for row read/write only.
        runtime.execute("SELECT count(*) FROM library")
        for statement in (
            "CREATE TABLE f17_forbidden (id int)",
            "CREATE SCHEMA f17_forbidden",
            "ALTER TABLE library ADD COLUMN f17_forbidden int",
            "DROP TABLE library",
            "TRUNCATE library",
        ):
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                runtime.execute(statement)

    service = Service(d.runtime_dsn)
    service.start()
    try:
        with httpx.Client(base_url=service.base_url, timeout=15.0) as c:
            r = c.post("/v1/libraries", json={"name": "on-fresh-schema"})
            assert r.status_code == 201, r.text
            assert c.get(f"/v1/libraries/{r.json()['id']}").status_code == 200
    finally:
        service.stop()


def test_failed_migration_leaves_no_partial_schema(disposable, tmp_path):
    d = disposable()
    (tmp_path / "0001_ok.sql").write_text("CREATE TABLE f17_ok (id int);\n")
    (tmp_path / "0002_broken.sql").write_text(
        "CREATE TABLE f17_partial (id int);\nINSERT INTO f17_missing VALUES (1);\n"
    )
    with pytest.raises(psycopg.Error):
        apply(d.admin_dsn, migrations_dir=tmp_path)
    with d.admin_connect() as admin:
        tables = [r[0] for r in admin.execute("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")]
    assert set(tables) == {"f17_ok", "schema_migration"}
    versions = applied(d.admin_dsn, migrations_dir=tmp_path)
    assert len(versions) == 1
    (tmp_path / "0002_broken.sql").write_text("CREATE TABLE f17_partial (id int);\n")
    assert len(apply(d.admin_dsn, migrations_dir=tmp_path)) == 1
    assert len(applied(d.admin_dsn, migrations_dir=tmp_path)) == 2


def _refuses(service):
    assert importlib.util.find_spec("lore_library") is not None, "Product not implemented"
    status, output = service.start_expecting_failure()
    assert status > 0, output
    assert "traceback" not in output.lower(), output
    assert "no module named" not in output.lower(), output
    assert "modulenotfounderror" not in output.lower(), output
    with httpx.Client(timeout=1.0) as c:
        with pytest.raises(httpx.ConnectError):
            c.get(service.base_url)


@pytest.mark.parametrize(
    "url",
    [
        None,  # missing
        "",  # empty
        "not-a-url",
        "postgresql://",
        "postgresql://user:secret@127.0.0.1:1/none",  # nothing is listening
    ],
)
def test_startup_refuses_invalid_configuration_or_unavailable_database(url, disposable):
    # A successful startup with the same installed product separates invalid input
    # from a broken entry point.
    valid = disposable()
    apply(valid.admin_dsn)
    control = Service(valid.runtime_dsn)
    control.start()
    control.stop()
    overrides = {} if url is None else {URL: url}
    service = Service("unused", env_overrides=overrides, drop_config=url is None)
    _refuses(service)


def test_startup_refuses_missing_or_incompatible_schema(disposable):
    empty = disposable()
    _refuses(Service(empty.runtime_dsn))

    altered = disposable()
    apply(altered.admin_dsn)
    with altered.admin_connect() as admin:
        admin.execute("ALTER TABLE library DROP COLUMN revision")
    _refuses(Service(altered.runtime_dsn))

    unrecorded = disposable()
    apply(unrecorded.admin_dsn)
    with unrecorded.admin_connect() as admin:
        admin.execute("DELETE FROM schema_migration")
    _refuses(Service(unrecorded.runtime_dsn))

    # After migration, the previously empty database starts normally.
    apply(empty.admin_dsn)
    service = Service(empty.runtime_dsn)
    service.start()
    service.stop()


def test_connections_are_released_after_requests_and_shutdown(disposable):
    d = disposable(connection_limit=3)
    apply(d.admin_dsn)
    service = Service(d.runtime_dsn)
    service.start()

    def open_connections():
        return d.admin.execute(
            "SELECT count(*) FROM pg_stat_activity WHERE usename = %s", (d.role,)
        ).fetchone()[0]

    try:
        with httpx.Client(base_url=service.base_url, timeout=15.0) as c:
            for _ in range(5):
                assert c.get("/v1/libraries", params={"limit": 1}).status_code == 200
            before = open_connections()
            for _ in range(30):
                r = c.post("/v1/libraries", json={"name": "released"})
                assert r.status_code == 201, r.text
                assert c.get(f"/v1/libraries/{r.json()['id']}").status_code == 200
            assert open_connections() <= before < d.connection_limit
    finally:
        service.stop()
    deadline = time.monotonic() + 10
    while open_connections() and time.monotonic() < deadline:
        time.sleep(0.1)
    assert open_connections() == 0
