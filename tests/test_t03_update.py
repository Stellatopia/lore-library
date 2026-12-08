"""F17-T03 (LIB-04/06/07): metadata update, revision, no-op, isolation."""

from conftest import PREFIX, assert_etag, assert_library, assert_matches_row


def test_partial_update_clear_noop_and_isolation(libraries):
    a = libraries.create(PREFIX + "A", "d1").json()
    b = libraries.create(PREFIX + "B", "untouched").json()
    b_before = libraries.c.get(f"/v1/libraries/{b['id']}").json()
    url = f"/v1/libraries/{a['id']}"

    # Only the supplied field changes.
    r = libraries.c.patch(url, json={"description": "d2"}, headers={"If-Match": '"1"'})
    assert r.status_code == 200, r.text
    assert_etag(r, 2)
    assert_library(r.json(), id=a["id"], name=a["name"], description="d2", status="active", revision=2)
    created_at = r.json()["created_at"]
    assert created_at == a["created_at"]
    first_updated = r.json()["updated_at"]

    r = libraries.c.patch(url, json={"name": PREFIX + "A2"}, headers={"If-Match": '"2"'})
    assert r.status_code == 200, r.text
    assert_etag(r, 3)
    assert_library(r.json(), name=PREFIX + "A2", description="d2", revision=3, created_at=created_at)

    # Explicit null clears the description.
    r = libraries.c.patch(url, json={"description": None}, headers={"If-Match": '"3"'})
    assert r.status_code == 200, r.text
    assert_etag(r, 4)
    assert_library(r.json(), name=PREFIX + "A2", description=None, revision=4)
    assert r.json()["created_at"] == created_at and r.json()["updated_at"] >= first_updated

    # A valid no-op keeps revision and timestamps.
    before = libraries.c.get(url).json()
    r = libraries.c.patch(url, json={"name": f"  {PREFIX}A2  "}, headers={"If-Match": '"4"'})
    assert r.status_code == 200, r.text
    assert_etag(r, 4)
    assert r.json() == before
    r = libraries.c.patch(url, json={"description": None, "name": PREFIX + "A2"}, headers={"If-Match": '"4"'})
    assert r.status_code == 200 and r.json() == before
    assert libraries.row(a["id"])[4] == 4 and libraries.row(a["id"])[2] is None
    assert_matches_row(before, libraries.row(a["id"]))

    # The second library is untouched, through the API and in storage.
    assert libraries.c.get(f"/v1/libraries/{b['id']}").json() == b_before
    assert libraries.row(b["id"])[1:] == (b_before["name"], "untouched", "active", 1)
