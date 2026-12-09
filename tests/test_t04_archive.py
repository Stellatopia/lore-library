"""F17-T04 (LIB-05/07): archive, restore, stable identity, no permanent deletion."""

from conftest import PREFIX, _instant, assert_etag, assert_library, assert_matches_row, assert_problem


def test_archive_restore_lifecycle(libraries):
    created = libraries.create(PREFIX + "lifecycle", "kept").json()
    url = f"/v1/libraries/{created['id']}"
    assert created["id"] in [item["id"] for item in libraries.list_all("active")]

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

    archived = r.json()
    assert _instant(archived["updated_at"]) >= _instant(created["updated_at"])
    assert_matches_row(archived, libraries.row(created["id"]))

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
    assert_matches_row(archived, libraries.row(created["id"]))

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
    restored = r.json()
    assert _instant(restored["updated_at"]) >= _instant(archived["updated_at"])
    assert_matches_row(restored, libraries.row(created["id"]))
    assert created["id"] in [item["id"] for item in libraries.list_all("active")]
    assert created["id"] not in [item["id"] for item in libraries.list_all("archived")]

    r = libraries.c.post(f"{url}/restore", headers={"If-Match": '"3"'})
    assert r.status_code == 200, r.text
    assert_etag(r, 3)
    assert r.json() == restored
    final = libraries.c.get(url)
    assert final.status_code == 200
    assert_etag(final, 3)
    assert final.json() == restored
    assert_matches_row(restored, libraries.row(created["id"]))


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
