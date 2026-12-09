"""F17-T07 (LIB-07/09): durable identity, test-database authority and environment separation."""

import psycopg
import pytest

from conftest import PREFIX, assert_etag, assert_library, env


def test_runtime_login_is_the_expected_least_privilege_test_login(run_dsn):
    expected = env("LORELIBRARY_TEST_DATABASE_NAME", "lore_library_test")
    with psycopg.connect(run_dsn, autocommit=True) as conn:
        row = conn.execute(
            "SELECT current_database(), current_user, rolsuper, rolcreatedb, rolcreaterole, "
            "rolreplication, rolbypassrls FROM pg_roles WHERE rolname = current_user"
        ).fetchone()
        assert row[0] == expected, row
        assert row[2:] == (False, False, False, False, False), row
        assert conn.execute("SHOW search_path").fetchone()[0] == "public"
        # The runtime login works with data only; DDL and other logins are outside its authority.
        for statement in (
            "CREATE TABLE f17_forbidden (id int)",
            "CREATE SCHEMA f17_forbidden",
            "CREATE ROLE f17_forbidden",
            "CREATE DATABASE f17_forbidden",
        ):
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                conn.execute(statement)


def test_other_environment_databases_are_not_reachable(run_dsn):
    others = env("LORELIBRARY_TEST_OTHER_DATABASE_URLS", "").split()
    if not others:
        pytest.skip("LORELIBRARY_TEST_OTHER_DATABASE_URLS is not set")
    assert others, "at least one other environment is required for this check"
    for other in others:
        with pytest.raises(psycopg.OperationalError):
            psycopg.connect(other, connect_timeout=5)


def test_state_and_identity_survive_a_new_service_process(libraries, server):
    first = libraries.create(PREFIX + "durable-1", "survives").json()
    second = libraries.create(PREFIX + "durable-2").json()
    archived_url = f"/v1/libraries/{second['id']}"
    archived = libraries.c.post(f"{archived_url}/archive", headers={"If-Match": '"1"'}).json()
    before = {i: libraries.c.get(f"/v1/libraries/{i}").json() for i in (first["id"], second["id"])}
    server.restart()
    for library_id, body in before.items():
        r = libraries.c.get(f"/v1/libraries/{library_id}")
        assert r.status_code == 200
        assert_etag(r, body["revision"])
        assert_library(r.json(), id=library_id)
        assert r.json() == body
    assert before[second["id"]] == archived
    assert libraries.c.get(f"/v1/libraries/{first['id']}").headers["ETag"] == '"1"'
    # The new process still writes to the same durable records.
    r = libraries.c.patch(
        f"/v1/libraries/{first['id']}", json={"name": PREFIX + "durable-renamed"}, headers={"If-Match": '"1"'}
    )
    assert r.status_code == 200 and r.json()["revision"] == 2
    assert libraries.row(first["id"])[1] == PREFIX + "durable-renamed"
    # And archived libraries are still excluded from the default listing after restart.
    assert second["id"] not in [item["id"] for item in libraries.list_all("active")]
