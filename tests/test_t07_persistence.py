"""F17-T07 (LIB-07/09): durable identity, test-database authority and environment separation."""

from conftest import PREFIX, assert_connect_denied, assert_etag, assert_library, assert_runtime_identity


def test_runtime_login_is_the_expected_least_privilege_test_login(db):
    assert_runtime_identity(db)
    assert db.execute("SHOW search_path").fetchone()[0] == "public"
    assert db.execute(
        "SELECT has_database_privilege(current_database(), 'CREATE'), "
        "has_database_privilege(current_database(), 'TEMP'), "
        "has_schema_privilege('public', 'CREATE')"
    ).fetchone() == (False, False, False)
    # Actual negative DDL is exercised on owned disposable resources in T09.
    # Shared environments use read-only checks and the accepted F51 evidence.


def test_other_environment_databases_are_not_reachable(run_dsn, db):
    assert_runtime_identity(db)
    # Keep the known working endpoint and credential; change only the target database.
    for other in ("lore_library_dev", "ai_compose_kit_dev", "ai_compose_kit_test"):
        assert_connect_denied(run_dsn, other)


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
