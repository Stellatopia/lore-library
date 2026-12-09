"""F17-T04 (LIB-05/07): archive, restore, stable identity, no permanent deletion."""

from conftest import PREFIX, assert_etag, assert_library, assert_problem


def test_archive_restore_lifecycle(libraries):
    created = libraries.create(PREFIX + "lifecycle", "kept").json()
    url = f"/v1/libraries/{created['id']}"
    assert created["id"] in [item["id"] for item in libraries.list_all()]

    r = libraries.c.post(f"{url}/archive", headers={"If-Match": '"1"'})
    assert r.status_code == 200, r.text
    assert_etag(r, 2)
    assert_library(
        r.json(),
        id=created["id"],
        name=created["name"],
        description="kept",
        status="archived",
        revision=2,
        created_at=created["created_at"],
    )

    # Archived libraries are excluded from the default listing but remain readable.
    assert created["id"] not in [item["id"] for item in libraries.list_all("active")]
    got = libraries.c.get(url)
    assert got.status_code == 200
    assert_etag(got, 2)
    assert got.json() == r.json()

    # Metadata changes to an archived library conflict and change nothing.
    r = libraries.c.patch(url, json={"name": PREFIX + "renamed"}, headers={"If-Match": '"2"'})
    assert_problem(r, 409)
    assert libraries.c.get(url).json() == got.json()

    # Repeating the command in the same state is a no-op.
    r = libraries.c.post(f"{url}/archive", headers={"If-Match": '"2"'})
    assert r.status_code == 200, r.text
    assert r.json() == got.json()
    assert_etag(r, 2)

    r = libraries.c.post(f"{url}/restore", headers={"If-Match": '"2"'})
    assert r.status_code == 200, r.text
    assert_etag(r, 3)
    assert_library(
        r.json(),
        id=created["id"],
        name=created["name"],
        description="kept",
        status="active",
        revision=3,
        created_at=created["created_at"],
    )
    assert created["id"] in [item["id"] for item in libraries.list_all()]
    assert created["id"] not in [item["id"] for item in libraries.list_all("archived")]

    r = libraries.c.post(f"{url}/restore", headers={"If-Match": '"3"'})
    assert r.status_code == 200, r.text
    assert r.json()["revision"] == 3 and r.json()["status"] == "active"

    # One record with a stable identity survived the whole round trip.
    final = libraries.c.get(url).json()
    assert final["name"] == created["name"] and final["created_at"] == created["created_at"]
    assert libraries.row(created["id"])[0] == created["id"]


def test_no_permanent_deletion_operation(libraries):
    created = libraries.create(PREFIX + "undeletable").json()
    url = f"/v1/libraries/{created['id']}"
    spec = libraries.c.get("/openapi.json")
    assert spec.status_code == 200
    paths = [p.replace("{library_id}", created["id"]) for p in spec.json()["paths"]]
    assert {url, f"{url}/archive", f"{url}/restore"} <= set(paths)
    # No documented route, and no route at all, removes a library.
    for path, item in spec.json()["paths"].items():
        assert "delete" not in item, path
    for path in paths:
        assert libraries.c.request("DELETE", path).status_code == 405, path
    assert libraries.c.post(f"{url}/archive", headers={"If-Match": '"1"'}).status_code == 200
    for path in paths:
        assert libraries.c.request("DELETE", path).status_code == 405, path
    assert libraries.c.get(url).status_code == 200
    assert libraries.row(created["id"]) is not None
